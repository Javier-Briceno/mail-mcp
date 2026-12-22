"""IMAP over TLS: reading, and drafts written into the Drafts folder.

No OAuth here, so there are no scopes. On Gmail "read-only" is a rule Google
enforces; here it is a property of this file. Reading opens every folder
read-only and fetches with PEEK, so nothing is even marked as seen — but the
password itself is full access, and whoami() says so out loud.

Two things in this file write, and both stay inside Drafts: an APPEND that
stores a draft, and a MOVE that sends one to the Trash. The Drafts folder is
the only one ever opened for writing, and delete_draft refuses to touch a
message the server does not call a draft. There is no SMTP connection anywhere
in this file, so nothing here can put a message on the wire.
"""

from __future__ import annotations

import email
import imaplib
import re
import shlex
import ssl
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import Any, Iterator

import keyring

from .base import FOLDER_ALIASES, folder_key
from .draft import (
    build_message,
    html_to_text,
    one_address,
    readable_addresses,
    reply_notes,
    summarize,
)
from .store import load_account
from .structure import Part, decode, find_bodystructure, parts, readable_part

KEYRING_SERVICE = "mail-mcp-local"
BODY_LIMIT = 20_000
HEADER_FIELDS = "FROM TO CC SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO REPLY-TO"

# Servers that support SPECIAL-USE (RFC 6154) say which folder is which. Those
# that do not are matched by name, through the aliases in base.py.
SPECIAL_USE = {
    "drafts": "\\Drafts",
    "sent": "\\Sent",
    "trash": "\\Trash",
    "spam": "\\Junk",
    "archive": "\\Archive",
}

# Kept out of a search that did not name a folder: one holds what was thrown
# away, the other what was never wanted. Both stay reachable by asking for them.
SKIP_BY_DEFAULT = ("trash", "spam")


def _text(raw: str | None) -> str:
    """Headers arrive RFC 2047 encoded when they contain umlauts."""
    if not raw:
        return ""
    return str(make_header(decode_header(raw)))


def _when(message: Message) -> datetime:
    """The Date header as a moment that can be compared with another one.

    Mails arrive with Date headers that are missing, malformed, or written
    without a timezone. None of those should break a sort, so they are pushed
    to the far past and treated as UTC when the offset is the only thing absent.
    """
    try:
        moment = parsedate_to_datetime(message.get("Date", ""))
    except (TypeError, ValueError):
        moment = None
    if moment is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


def _decode_folder(name: str) -> str:
    """IMAP writes non-ASCII folder names in a modified UTF-7 (RFC 3501 5.1.3).

    It shifts with '&' instead of '+', and uses ',' where base64 would use '/'.
    So 'Entw&APw-rfe' is 'Entwürfe' and a bare '&-' is a literal ampersand.
    """
    if "&" not in name:
        return name

    def shift(match: re.Match[str]) -> str:
        payload = match.group(1)
        if not payload:
            return "&"
        return ("+" + payload.replace(",", "/") + "-").encode("ascii").decode("utf-7")

    return re.sub(r"&([A-Za-z0-9+,]*)-", shift, name)


def _quote(value: str) -> str:
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _is_mail(message: Message) -> bool:
    """Whether the server handed back a mail or an apology for one.

    Exchange exposes calendars and contacts over IMAP and then cannot serve
    them, answering with a stub From 'Microsoft Exchange Server 2010' whose
    subject is 'Retrieval using the IMAP4 protocol failed'. Those stubs carry
    neither a Date nor a Message-ID, which no real mail is missing both of,
    and matching on that rather than on the folder name keeps this free of
    guesses about which folders hold mail and what they are called.
    """
    return bool(
        (message.get("Date") or "").strip()
        or (message.get("Message-ID") or "").strip()
    )


def _split_hits(
    hits: dict[str, list[bytes]], allowed: list[str]
) -> tuple[list[str], int]:
    """Which folders holding a thread to read, and how many messages that leaves.

    Trash and Spam are left out - unless that would leave nothing. A
    conversation thrown away whole is still a conversation, and an empty answer
    for an id that plainly exists is worse than showing where it ended up.
    """
    targets = [target for target in hits if target in allowed]
    if not targets:
        targets = list(hits)
    elsewhere = sum(
        len(uids) for target, uids in hits.items() if target not in targets
    )
    return targets, elsewhere


def _leaf(name: str) -> str:
    """A folder's own name without its parent path. 'INBOX.Sent' is 'Sent'.

    The hierarchy separator is the server's choice: some use '/', others
    '.'. Both are cut here rather than asking which one is in force.
    """
    return _decode_folder(name).replace("/", ".").rsplit(".", 1)[-1].strip()


def _criteria(query: str) -> list[str]:
    """Translate a small Gmail-shaped query into IMAP SEARCH criteria.

    Understands from:, to:, subject:, newer_than:7d and is:unread. Anything
    else becomes a full-text search.
    """
    if not query.strip():
        return ["ALL"]

    criteria: list[str] = []
    loose: list[str] = []

    for token in shlex.split(query):
        key, _, value = token.partition(":")
        key = key.lower()

        if value and key in ("from", "to", "subject"):
            criteria += [key.upper(), _quote(value)]
        elif value and key == "newer_than":
            days = int(re.sub(r"[^0-9]", "", value) or 1)
            since = datetime.now(timezone.utc) - timedelta(days=days)
            criteria += ["SINCE", _imap_date(since)]
        elif token.lower() in ("is:unread", "unseen"):
            criteria.append("UNSEEN")
        else:
            loose.append(token)

    if loose:
        criteria += ["TEXT", _quote(" ".join(loose))]
    return criteria or ["ALL"]


def _root_id(message: Message) -> str:
    """The message that started the conversation, which is what we call a thread.

    References are meant to be separated by whitespace. Senders who separate
    them with commas instead are common enough that splitting on whitespace
    hands back two ids glued into one, and the thread id is then a string no
    search will ever match.
    """
    references = re.findall(r"<[^>]+>", message.get("References") or "")
    if references:
        return references[0].strip("<>")
    return (message.get("Message-ID") or "").strip("<>")


def _belongs(message: Message, thread_id: str) -> bool:
    """Whether a message is the start of this conversation or a reply in it."""
    wanted = f"<{thread_id}>"
    if (message.get("Message-ID") or "").strip() == wanted:
        return True
    linked = (message.get("References") or "") + " " + (message.get("In-Reply-To") or "")
    return wanted in re.findall(r"<[^>]+>", linked)


IMAP_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
               "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _imap_date(moment: datetime) -> str:
    """'12-Nov-2026', spelled out by hand: strftime would follow the locale."""
    return f"{moment.day}-{IMAP_MONTHS[moment.month - 1]}-{moment.year}"


def _placed_id(thread_id: str) -> tuple[str, str]:
    """'INBOX.Trash:11' read back as the folder and UID it names.

    A message with no Message-ID - a draft, or a mail stripped of it on the
    way - has no id of its own, so search names it by where it sits. Read
    again as a header that name matches nothing, which is why an id in this
    shape is followed to its folder instead of searched for.
    """
    folder, _, uid = thread_id.rpartition(":")
    return (folder, uid) if folder and uid.isdigit() else ("", "")


def _decode_part(part: Message) -> str:
    payload = part.get_payload(decode=True) or b""
    return payload.decode(part.get_content_charset() or "utf-8", "replace")


def _body_html(message: Message) -> str:
    """The HTML part as it arrived, for quoting it without flattening it."""
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/html":
                return _decode_part(part)
        return ""

    if message.get_content_type() == "text/html":
        return _decode_part(message)
    return ""


def _body_text(message: Message) -> str:
    """The readable text of a mail, whatever shape it arrived in.

    A mail with only an HTML part is not exotic - every draft this program
    writes for OWA is one - so the single-part case has to strip tags too,
    not only the multipart one.
    """
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/plain":
                return _decode_part(part)
        for part in message.walk():
            if part.get_content_type() == "text/html":
                return html_to_text(_decode_part(part))
        return ""

    if message.get_content_type() == "text/html":
        return html_to_text(_decode_part(message))
    return _decode_part(message)


class ImapProvider:
    label = "imap"

    def __init__(self, account: str) -> None:
        settings = load_account(account)
        self.account = account
        self.host = settings["host"]
        self.port = int(settings.get("port", 993))
        self.user = settings["user"]
        self.folder = settings.get("folder", "INBOX")
        self.drafts_folder = settings.get("drafts_folder")
        self.display_name = settings.get("name", "")
        # The login is not always the address. Some servers use two
        # different strings, and only one of them belongs in a From header.
        self.address = settings.get("address", self.user)
        self.aliases = [self.address, self.user, *settings.get("aliases", [])]
        self.quote_style = settings.get("quote_style", "inline")
        self.body_format = settings.get("format", "text")

        password = keyring.get_password(KEYRING_SERVICE, self.user)
        if password is None:
            raise SystemExit(
                f"No password in the system keyring for {self.user}.\n"
                f"Store it once with:\n"
                f"  uv run python store_password.py {self.user}"
            )
        self._password = password

    @contextmanager
    def _connection(self) -> Iterator[imaplib.IMAP4_SSL]:
        """Logged in, nothing selected. APPEND and LIST need no selected folder."""
        # Without a context imaplib accepts any server certificate.
        conn = imaplib.IMAP4_SSL(
            self.host, self.port, ssl_context=ssl.create_default_context()
        )
        try:
            conn.login(self.user, self._password)
            yield conn
        finally:
            try:
                conn.logout()
            except Exception:
                pass

    @contextmanager
    def _mailbox(self, folder: str = "") -> Iterator[imaplib.IMAP4_SSL]:
        with self._connection() as conn:
            self._select(conn, self._resolve_folder(conn, folder))
            yield conn

    def _select(
        self, conn: imaplib.IMAP4_SSL, folder: str, readonly: bool = True
    ) -> None:
        """Open a folder. The name is quoted: 'Gesendete Elemente' has a space
        in it, and an unquoted SELECT of it is a syntax error.

        Read-only unless asked otherwise, which only delete_draft does and only
        for the Drafts folder. Everything else in this file could not write if
        it tried: the server refuses it on a mailbox opened this way.
        """
        try:
            status, data = conn.select(_quote(folder), readonly=readonly)
        except imaplib.IMAP4.error as failure:
            raise RuntimeError(f"cannot open folder {folder!r}: {failure}") from failure
        if status != "OK":
            raise RuntimeError(f"cannot open folder {folder!r}: {data!r}")

    def _resolve_folder(self, conn: imaplib.IMAP4_SSL, wanted: str) -> str:
        """The server's own spelling of a folder, from whatever the caller typed.

        Takes the raw id ('INBOX.Sent', 'Entw&APw-rfe'), the readable name
        ('Entwürfe'), the leaf of a path ('Sent'), or an alias in any of the
        three languages it knows ('sent', 'papelera').

        A name the caller actually typed wins over a SPECIAL-USE flag. A
        server can have both an INBOX.Junk and an INBOX.spam carrying
        \\Junk, and asking for 'Junk' should not quietly hand back the other one.
        """
        target = wanted.strip()
        if not target:
            return self.folder

        folders = self._folders_raw(conn)
        for _, name in folders:
            if name == target:
                return name

        low = target.lower()
        for _, name in folders:
            if _decode_folder(name).lower() == low or _leaf(name).lower() == low:
                return name

        key = folder_key(target)
        if key:
            flag = SPECIAL_USE.get(key, "")
            for flags, name in folders:
                if flag and flag.lower() in flags.lower():
                    return name
            for _, name in folders:
                if _leaf(name).lower() in FOLDER_ALIASES[key]:
                    return name

        seen = ", ".join(_decode_folder(name) for _, name in folders) or "none"
        raise RuntimeError(
            f"no folder '{wanted}' on {self.host}. Folders there: {seen}"
        )

    def _capabilities(self, conn: imaplib.IMAP4_SSL) -> set[str]:
        """What the server can do, asked after the login rather than before it.

        imaplib keeps the list from the greeting, and a server advertises less
        to a stranger: some say nothing about MOVE or UIDPLUS there and support
        both once they know who is asking.
        """
        status, data = conn.capability()
        if status != "OK":
            return set()
        return set(b" ".join(data).decode().upper().split())

    def _resolve_quietly(self, conn: imaplib.IMAP4_SSL, wanted: str) -> str:
        """The server's spelling of a folder, or '' where the caller has another
        reading of the same string to fall back on."""
        try:
            return self._resolve_folder(conn, wanted)
        except RuntimeError:
            return ""

    def _searchable_folders(
        self,
        conn: imaplib.IMAP4_SSL,
        everywhere: bool = False,
        without: tuple[str, ...] = (),
    ) -> list[str]:
        """Every folder a search reaches when the caller named none.

        \\Noselect entries are containers that hold other folders and no mail;
        opening one is an error rather than an empty result.

        Trash and Junk are left out unless everywhere is set, which is the rule
        Gmail already follows. `without` names more of the well-known folders
        to leave out whatever everywhere says, for a caller that knows one of
        them cannot hold what it is after. All of them are recognised by name
        as well as by flag: a server can have an INBOX.Junk carrying no flag
        at all, and going by the flag alone would sweep it anyway.
        """
        skip = (() if everywhere else SKIP_BY_DEFAULT) + tuple(without)
        skip_flags = [SPECIAL_USE[key] for key in skip if key in SPECIAL_USE]
        skip_names = {alias for key in skip for alias in FOLDER_ALIASES[key]}

        chosen = []
        for flags, name in self._folders_raw(conn):
            low = flags.lower()
            if "\\noselect" in low:
                continue
            if any(flag.lower() in low for flag in skip_flags):
                continue
            if _leaf(name).lower() in skip_names:
                continue
            chosen.append(name)
        return chosen

    def _thread_uids(
        self, conn: imaplib.IMAP4_SSL, thread_id: str, since: datetime | None = None
    ) -> list[bytes]:
        """UIDs in the selected folder belonging to one conversation.

        There is no thread id on IMAP. The conversation exists only as the
        Message-ID that started it, repeated in the References of every reply.

        The server's own header search is not enough. Exchange finds a message
        by its Message-ID every time, but a search on References or
        In-Reply-To skips replies that plainly carry the id: answers sent from
        OWA have been missing from it while another one, from the same thread,
        was found. So with `since` known, everything that
        arrived from then on is read here and its headers compared directly.
        """
        quoted = _quote(f"<{thread_id}>")
        found = self._search(
            conn,
            ["OR", "HEADER", "MESSAGE-ID", quoted, "HEADER", "REFERENCES", quoted],
        )
        if since is None:
            return found

        # A day earlier: SINCE compares the server's arrival date, in its own
        # time zone, at the resolution of whole days.
        recent = self._search(conn, ["SINCE", _imap_date(since - timedelta(days=1))])
        already = set(found)
        missed = [uid for uid in recent if uid not in already]
        for uid, message in self._fetch_headers(conn, missed):
            if _belongs(message, thread_id):
                found.append(uid.encode())
        return found

    def _thread_since(
        self, conn: imaplib.IMAP4_SSL, thread_id: str, folders: list[str]
    ) -> datetime | None:
        """When the conversation began, so the replies can be looked for after it.

        The first message is found by its Message-ID, which every server
        searches reliably. If it is gone, the earliest reply the server's own
        search turns up stands in. With neither there is nothing to compare
        against, and None leaves the search as it was.
        """
        quoted = _quote(f"<{thread_id}>")
        earliest: datetime | None = None
        for target in folders:
            try:
                self._select(conn, target)
            except RuntimeError:
                continue
            uids = self._search(
                conn,
                ["OR", "HEADER", "MESSAGE-ID", quoted, "HEADER", "REFERENCES", quoted],
            )
            for _, message in self._fetch_headers(conn, uids):
                moment = _when(message)
                if moment.year > 1 and (earliest is None or moment < earliest):
                    earliest = moment
        return earliest

    def _search(self, conn: imaplib.IMAP4_SSL, criteria: list[str]) -> list[bytes]:
        status, data = conn.uid("SEARCH", None, *criteria)
        if status != "OK":
            raise RuntimeError(f"IMAP search failed: {data!r}")
        return data[0].split() if data and data[0] else []

    def _fetch_headers(
        self, conn: imaplib.IMAP4_SSL, uids: list[bytes]
    ) -> list[tuple[str, Message]]:
        if not uids:
            return []
        # UID is asked for explicitly: this server does not volunteer it, and
        # without it there is no way to order the results by arrival.
        status, data = conn.uid(
            "FETCH", b",".join(uids), f"(UID BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])"
        )
        if status != "OK":
            raise RuntimeError(f"IMAP fetch failed: {data!r}")

        out = []
        for item in data:
            if not isinstance(item, tuple):
                continue
            uid_match = re.search(rb"UID (\d+)", item[0])
            uid = uid_match.group(1).decode() if uid_match else ""
            out.append((uid, email.message_from_bytes(item[1])))
        return out

    def _count(self, conn: imaplib.IMAP4_SSL, folder: str) -> int:
        """How many messages a folder holds, without selecting it."""
        status, data = conn.status(_quote(folder), "(MESSAGES)")
        found = re.search(rb"MESSAGES\s+(\d+)", data[0]) if status == "OK" else None
        return int(found.group(1)) if found else -1

    def _fetch_bodies(
        self, conn: imaplib.IMAP4_SSL, uids: list[bytes]
    ) -> list[tuple[str, Message, str, list[Part]]]:
        """Each message's headers, its text, and a list of what is attached.

        The attachments are described, never fetched. A mail can carry two
        PDFs and a video: megabytes, of which a few kilobytes are the paragraph
        a person wrote. Asking the server for its shape first costs a few hundred
        bytes and makes the difference between the two.
        """
        if not uids:
            return []

        status, data = conn.uid(
            "FETCH", b",".join(uids), "(UID BODYSTRUCTURE BODY.PEEK[HEADER])"
        )
        if status != "OK":
            raise RuntimeError(f"IMAP fetch failed: {data!r}")

        shapes: dict[str, tuple[Message, list[Part]]] = {}
        for item in data:
            if not isinstance(item, tuple):
                continue
            described = item[0].decode("utf-8", "replace")
            found = re.search(r"UID (\d+)", described)
            if not found:
                continue
            shapes[found.group(1)] = (
                email.message_from_bytes(item[1]),
                parts(find_bodystructure(described)),
            )

        # Grouped by part number rather than one FETCH per message: the text
        # is part '1' in most mails and '1.1' in most of the rest, so a whole
        # conversation usually comes back in one or two commands.
        chosen: dict[str, Part] = {}
        grouped: dict[str, list[str]] = {}
        for uid, (_, found) in shapes.items():
            part = readable_part(found)
            if part:
                chosen[uid] = part
                grouped.setdefault(part.number, []).append(uid)

        bodies: dict[str, str] = {}
        for number, group in grouped.items():
            status, fetched = conn.uid(
                "FETCH", ",".join(group).encode(), f"(UID BODY.PEEK[{number}])"
            )
            if status != "OK":
                continue
            for item in fetched:
                if not isinstance(item, tuple):
                    continue
                found = re.search(rb"UID (\d+)", item[0])
                if not found:
                    continue
                uid = found.group(1).decode()
                part = chosen[uid]
                bodies[uid] = decode(
                    item[1], part.encoding, part.params.get("charset", "")
                )

        out = []
        for uid in (raw.decode() for raw in uids):
            if uid not in shapes:
                continue
            headers, found = shapes[uid]
            text = bodies.get(uid, "")
            # A sender who wrote no plain text left only markup to read.
            if uid in chosen and chosen[uid].subtype.lower() == "html":
                text = html_to_text(text)
            out.append((uid, headers, text, [p for p in found if p.is_attachment]))
        return out

    def whoami(self) -> dict[str, Any]:
        with self._connection() as conn:
            total = self._count(conn, self.folder)
            searched = len(self._searchable_folders(conn))

        return {
            "account": self.account,
            "provider": self.label,
            "mailbox": self.address,
            "login": self.user,
            "server": f"{self.host}:{self.port}",
            "default_folder": self.folder,
            "messages_in_default_folder": total,
            "reading": (
                f"a search with no folder covers {searched} folders; "
                f"Trash and Junk only when named. list_folders shows them all"
            ),
            "access": "read, and drafts appended to the Drafts folder",
            "enforced_by": "this client, not the server: the password is full access",
            "sending": "no SMTP connection exists in this code",
        }

    def _sweep(
        self, conn: imaplib.IMAP4_SSL, folder: str, criteria: list[str], per_folder: int
    ) -> list[tuple[str, str, Message]]:
        """Run one search across the folders the caller asked for.

        A folder the server refuses to open is skipped rather than allowed to
        fail the whole search: Exchange exposes things over IMAP that are not
        mailboxes, and one of them should not hide the other fifteen.
        """
        if folder.strip():
            targets = [self._resolve_folder(conn, folder)]
        else:
            targets = self._searchable_folders(conn)

        found: list[tuple[str, str, Message]] = []
        for target in targets:
            try:
                self._select(conn, target)
            except RuntimeError:
                continue
            uids = self._search(conn, criteria)[::-1][:per_folder]
            for uid, message in self._fetch_headers(conn, uids):
                if _is_mail(message):
                    found.append((target, uid, message))
        return found

    def search_threads(
        self, query: str, max_results: int, folder: str = ""
    ) -> list[dict[str, Any]]:
        with self._connection() as conn:
            # Headroom on both counts: several messages collapse into one
            # thread, and one conversation is spread over several folders.
            found = self._sweep(conn, folder, _criteria(query), max_results * 4)

        threads: dict[str, dict[str, Any]] = {}
        seen: set[str] = set()
        for target, uid, message in found:
            # The same mail filed in two folders is one mail. Only a
            # Message-ID can say so; UIDs are numbered per folder.
            identity = (message.get("Message-ID") or "").strip()
            if identity and identity in seen:
                continue
            seen.add(identity)

            root = _root_id(message) or f"{target}:{uid}"
            moment = _when(message)
            entry = threads.setdefault(
                root,
                {
                    "thread_id": root,
                    "message_count": 0,
                    "subject": _text(message.get("Subject")) or "(no subject)",
                    "from": _text(message.get("From")),
                    "date": message.get("Date", ""),
                    "folders": [],
                    "_moment": moment,
                },
            )
            entry["message_count"] += 1
            where = _decode_folder(target)
            if where not in entry["folders"]:
                entry["folders"].append(where)

            # A thread is shown by its newest message. Across folders that has
            # to be decided by the Date header: the UID only orders arrivals
            # within the one folder that issued it.
            if moment >= entry["_moment"]:
                entry.update(
                    _moment=moment,
                    subject=_text(message.get("Subject")) or "(no subject)",
                    date=message.get("Date", ""),
                    **{"from": _text(message.get("From"))},
                )

        newest_first = sorted(
            threads.values(), key=lambda t: t["_moment"], reverse=True
        )
        for entry in newest_first:
            del entry["_moment"]
        return newest_first[:max_results]

    def get_thread(self, thread_id: str, folder: str = "") -> dict[str, Any]:
        with self._connection() as conn:
            # An id that names a folder and a UID is read there directly. It
            # belongs to a message that has no Message-ID to be found by, and
            # searching for one is how a mail that plainly exists - the trash
            # holds it, search listed it - came back as nothing at all.
            named, uid = _placed_id(thread_id)
            here = self._resolve_quietly(conn, named) if named else ""

            if here:
                hits: dict[str, list[bytes]] = {here: [uid.encode()]}
                targets, elsewhere = [here], 0
            else:
                # Which folders hold a piece of this conversation, asked before
                # anything is read. A SEARCH costs one round trip; the FETCH
                # that follows can cost megabytes, so only the wanted folders
                # get one.
                if folder.strip():
                    allowed = [self._resolve_folder(conn, folder)]
                    candidates = allowed
                else:
                    allowed = self._searchable_folders(conn)
                    candidates = self._searchable_folders(conn, everywhere=True)

                since = self._thread_since(conn, thread_id, candidates)
                hits = {}
                for target in candidates:
                    try:
                        self._select(conn, target)
                    except RuntimeError:
                        continue
                    uids = self._thread_uids(conn, thread_id, since)
                    if uids:
                        hits[target] = uids

                targets, elsewhere = _split_hits(hits, allowed)

            messages = []
            seen: set[str] = set()
            for target in targets:
                try:
                    self._select(conn, target)
                except RuntimeError:
                    continue
                for uid, parsed, body, attached in self._fetch_bodies(
                    conn, hits[target]
                ):
                    identity = (parsed.get("Message-ID") or "").strip()
                    if identity and identity in seen:
                        continue
                    seen.add(identity)

                    truncated = len(body) > BODY_LIMIT
                    messages.append(
                        {
                            "message_id": identity or f"{target}:{uid}",
                            "folder": _decode_folder(target),
                            "date": parsed.get("Date", ""),
                            "from": _text(parsed.get("From")),
                            "to": _text(parsed.get("To")),
                            "cc": _text(parsed.get("Cc")),
                            "subject": _text(parsed.get("Subject")),
                            "body": body[:BODY_LIMIT]
                            + ("\n[... truncated]" if truncated else ""),
                            "attachments": [
                                {
                                    "filename": _text(part.filename),
                                    "type": part.mime_type,
                                    "bytes": part.file_size,
                                }
                                for part in attached
                            ],
                            "_moment": _when(parsed),
                        }
                    )

        # Oldest first, the order a conversation is read in. The folders were
        # visited in the server's order, which says nothing about time.
        messages.sort(key=lambda m: m["_moment"])
        for message in messages:
            del message["_moment"]

        answer = {
            "thread_id": thread_id,
            "message_count": len(messages),
            "messages": messages,
        }
        # Said out loud rather than left out quietly: a reply that is missing
        # from a conversation changes what the conversation appears to say.
        if elsewhere:
            answer["not_shown"] = (
                f"{elsewhere} more message(s) of this thread are in Trash or "
                f"Spam. Read them with folder='trash' or folder='spam'."
            )
        return answer

    def _find_drafts_folder(self, conn: imaplib.IMAP4_SSL) -> str:
        """Where this server keeps drafts, asked rather than guessed.

        A wrong guess here would file the draft somewhere the user never looks,
        so an unrecognised layout is an error with the folder list attached
        instead of a fallback to INBOX.
        """
        if self.drafts_folder:
            return self.drafts_folder

        try:
            return self._resolve_folder(conn, "drafts")
        except RuntimeError as missing:
            raise RuntimeError(
                f"{missing} Add a 'drafts_folder' key to this account in "
                f"accounts.json."
            ) from missing

    def _reply_context(
        self, conn: imaplib.IMAP4_SSL, thread_id: str, since: datetime | None = None
    ) -> dict[str, str]:
        """What a reply has to carry from the newest message in the thread.

        There is no threadId on IMAP. The conversation exists only in the
        In-Reply-To and References headers, so they are read here and written
        back out by build_message.
        """
        # The message being answered need not be in INBOX. A thread picked out
        # of Sent or Archive is still a thread, and refusing to reply to it
        # because of where it is filed would be an accident of storage.
        #
        # Three folders are left out, and for the same reason: what is in them
        # is not what the conversation is waiting on. A draft carries the same
        # References as the mail it answers and, written today, is the newest
        # thing in the thread - so the second reply to a conversation would
        # answer the first reply instead of the other side, quoting text that
        # was never sent and reading a Message-ID a draft may not have. A
        # message in Trash was thrown away, and one in Spam was never wanted.
        #
        # Missing a reply here is worse than in get_thread: the draft would
        # answer the message before it, quoting it as the latest word.
        folders = self._searchable_folders(conn, without=("drafts",))
        if since is None:
            since = self._thread_since(conn, thread_id, folders)
        found: list[tuple[str, str, Message]] = []
        for target in folders:
            try:
                self._select(conn, target)
            except RuntimeError:
                continue
            for uid, message in self._fetch_headers(
                conn, self._thread_uids(conn, thread_id, since)
            ):
                found.append((target, uid, message))

        if not found:
            raise RuntimeError(
                f"no message of thread '{thread_id}' in this mailbox that can be "
                f"answered. Drafts do not count: a reply to one would answer "
                f"text that was never sent."
            )

        folder, uid, newest = max(found, key=lambda item: _when(item[2]))
        # The UID is numbered by the folder that issued it, so the fetch below
        # only means anything with that same folder selected again.
        self._select(conn, folder)

        # The search above fetched headers only. The text to quote is a second
        # fetch, still with PEEK so reading it does not mark the mail as seen.
        body = ""
        markup = ""
        status, fetched = conn.uid("FETCH", uid, "(BODY.PEEK[])")
        if status == "OK":
            for item in fetched:
                if isinstance(item, tuple):
                    answered = email.message_from_bytes(item[1])
                    body = _body_text(answered)
                    markup = _body_html(answered)
                    break

        return {
            "message_id": (newest.get("Message-ID") or "").strip(),
            "references": newest.get("References") or "",
            "subject": _text(newest.get("Subject")),
            "from": readable_addresses(newest.get("From")),
            "reply_to": readable_addresses(
                newest.get("Reply-To") or newest.get("From")
            ),
            "to": readable_addresses(newest.get("To")),
            "cc": readable_addresses(newest.get("Cc")),
            "date": newest.get("Date", ""),
            "body": body,
            "body_html": markup,
        }

    def _drafts_in_thread(
        self, conn: imaplib.IMAP4_SSL, thread_id: str, since: datetime | None = None
    ) -> int:
        """How many drafts of this conversation are already lying around.

        Nothing here deletes one, so a second draft of the same reply does not
        replace the first: it joins it. Counting them is the only way the
        caller learns there is something to clean up by hand.
        """
        try:
            self._select(conn, self._find_drafts_folder(conn))
        except RuntimeError:
            return 0
        return len(self._thread_uids(conn, thread_id, since))

    def create_draft(
        self,
        body: str,
        to: str = "",
        subject: str = "",
        cc: str = "",
        bcc: str = "",
        reply_to_thread_id: str = "",
        quote: bool = True,
        quote_intro: str = "",
        quote_style: str = "",
        reply_all: bool = True,
        body_format: str = "",
        attachments: list[str] | None = None,
    ) -> dict[str, Any]:
        sender = one_address(self.display_name, self.address)

        with self._connection() as conn:
            since = (
                self._thread_since(
                    conn, reply_to_thread_id, self._searchable_folders(conn)
                )
                if reply_to_thread_id
                else None
            )
            reply = (
                self._reply_context(conn, reply_to_thread_id, since)
                if reply_to_thread_id
                else None
            )
            message = build_message(
                sender=sender,
                body=body,
                to=to,
                subject=subject,
                cc=cc,
                bcc=bcc,
                reply=reply,
                quote=quote,
                quote_intro=quote_intro,
                quote_style=quote_style or self.quote_style,
                attachments=attachments,
                reply_all=reply_all,
                own_addresses=self.aliases,
                body_format=body_format or self.body_format,
            )

            # Counted before the APPEND, so the draft being written now is not
            # one of them.
            waiting = (
                self._drafts_in_thread(conn, reply_to_thread_id, since)
                if reply_to_thread_id
                else 0
            )

            folder = self._find_drafts_folder(conn)
            # \Seen as well as \Draft: an unread mark on something written here
            # would show up as new mail the user never received.
            status, data = conn.append(
                _quote(folder),
                "(\\Draft \\Seen)",
                imaplib.Time2Internaldate(time.time()),
                message.as_bytes(),
            )

        if status != "OK":
            raise RuntimeError(f"APPEND to {folder} failed: {data!r}")

        # UIDPLUS servers answer with [APPENDUID <validity> <uid>]; others say
        # nothing useful, and an empty id is better than a made-up one.
        answer = data[0] if data and isinstance(data[0], bytes) else b""
        found = re.search(rb"APPENDUID \d+ (\d+)", answer)
        notes = reply_notes(reply, explicit_to=bool(to.strip()))
        if waiting:
            notes["also_in_drafts"] = (
                f"{waiting} earlier draft(s) of this conversation are still in "
                f"{_decode_folder(folder)}. Nothing here removes them."
            )
        return summarize(
            message,
            draft_id=found.group(1).decode() if found else "",
            mailbox=self.address,
            where=_decode_folder(folder),
            **notes,
        )

    def delete_draft(self, draft_id: str) -> dict[str, Any]:
        """Move one draft to Trash. It is the only thing here that unwrites.

        Deleting on IMAP is a flag and then an EXPUNGE, and an EXPUNGE takes
        every message in the folder that carries the flag - including ones
        another client marked and has not expunged yet. So the draft is moved
        instead, which is what the mail client does when you delete one there,
        and it stays in the Trash where it can be put back.

        Only the Drafts folder is ever opened for writing, and only a message
        the server itself calls a draft is touched. A UID is a number and
        nothing more; without that check a wrong one would move real mail.
        """
        named, uid = _placed_id(draft_id)
        uid = uid or draft_id.strip()
        if not uid.isdigit():
            raise ValueError(
                f"'{draft_id}' is not a draft id. Pass the number create_draft "
                f"answered with, or the 'INBOX.Drafts:23' form search reports."
            )

        with self._connection() as conn:
            folder = self._find_drafts_folder(conn)
            if named and self._resolve_quietly(conn, named) != folder:
                raise ValueError(
                    f"'{draft_id}' names {named}, which is not this mailbox's "
                    f"Drafts folder. Only drafts are deleted here."
                )

            self._select(conn, folder, readonly=False)
            flags, headers = self._draft_at(conn, uid, folder)

            trash = self._resolve_folder(conn, "trash")
            if "MOVE" in self._capabilities(conn):
                status, data = conn.uid("MOVE", uid, _quote(trash))
            else:
                # Without MOVE the same thing takes three commands, and the
                # last one has to be UID EXPUNGE: a bare EXPUNGE would also
                # take whatever else in this folder is marked deleted.
                status, data = conn.uid("COPY", uid, _quote(trash))
                if status == "OK":
                    conn.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
                    if "UIDPLUS" not in self._capabilities(conn):
                        raise RuntimeError(
                            f"{self.host} supports neither MOVE nor UIDPLUS, so a "
                            f"draft cannot be removed from here without risking "
                            f"other messages. Delete it in the mail client."
                        )
                    status, data = conn.uid("EXPUNGE", uid)

        if status != "OK":
            raise RuntimeError(f"could not move draft {uid} to {trash}: {data!r}")

        return {
            "draft_id": uid,
            "subject": _text(headers.get("Subject")),
            "to": _text(headers.get("To")),
            "was": _decode_folder(folder),
            "flags": flags,
            "status": f"moved to {_decode_folder(trash)}. Nothing was sent, and "
            f"it can be put back from there.",
        }

    def _draft_at(
        self, conn: imaplib.IMAP4_SSL, uid: str, folder: str
    ) -> tuple[str, Message]:
        """The flags and headers of a UID that has to be a draft to be returned.

        The mailbox has to be selected already. Both answers matter: nothing
        there at all means the id is wrong, and something there that is not a
        draft means the id belongs to real mail.
        """
        status, data = conn.uid(
            "FETCH", uid, "(FLAGS BODY.PEEK[HEADER.FIELDS (SUBJECT TO DATE)])"
        )
        if status != "OK":
            raise RuntimeError(f"cannot read {uid} in {folder}: {data!r}")

        for item in data:
            if not isinstance(item, tuple):
                continue
            found = re.search(rb"FLAGS \(([^)]*)\)", item[0])
            flags = found.group(1).decode() if found else ""
            if "\\Draft" not in flags:
                raise ValueError(
                    f"{uid} in {_decode_folder(folder)} is not a draft: the "
                    f"server calls it ({flags}). Nothing was touched."
                )
            return flags, email.message_from_bytes(item[1])

        raise RuntimeError(f"no message {uid} in {_decode_folder(folder)}")

    def _folders_raw(self, conn: imaplib.IMAP4_SSL) -> list[tuple[str, str]]:
        """(flags, name) per folder, with the name still in the server's spelling."""
        status, data = conn.list()
        if status != "OK":
            return []

        folders = []
        for raw in data:
            match = re.match(rb'\((?P<flags>[^)]*)\) "(?P<sep>[^"]*)" (?P<name>.+)', raw)
            if match:
                flags = match.group("flags").decode()
                name = match.group("name").decode().strip('"')
                folders.append((flags, name))
        return folders

    def list_folders(self) -> list[dict[str, Any]]:
        """Every folder, with what it holds and whether a plain search reaches it.

        The count is the point: without it there is no way to tell the folder
        worth reading from the twelve Exchange leaves the server invents.
        """
        with self._connection() as conn:
            folders = self._folders_raw(conn)
            swept = set(self._searchable_folders(conn))
            listed = []
            for flags, name in folders:
                selectable = "\\noselect" not in flags.lower()
                listed.append(
                    {
                        "id": name,
                        "name": _decode_folder(name),
                        "type": "folder",
                        "messages": self._count(conn, name) if selectable else 0,
                        "searched_by_default": name in swept,
                        "flags": flags,
                    }
                )
        return listed
