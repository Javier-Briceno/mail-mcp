"""Gmail over the ordinary REST API: reading, and drafts that are never sent.

This talks to the ordinary Gmail API at gmail.googleapis.com.
"""

from __future__ import annotations

import base64
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from .base import folder_key
from .draft import (
    build_message,
    html_to_text,
    readable_addresses,
    reply_notes,
    summarize,
)
from .store import config_dir

# Gmail keeps no folders, only labels, and the well-known ones have fixed ids.
# There is no Archive: archived mail is simply mail without the INBOX label.
SYSTEM_LABEL = {
    "inbox": "INBOX",
    "sent": "SENT",
    "drafts": "DRAFT",
    "trash": "TRASH",
    "spam": "SPAM",
}

# Gmail leaves these out of a search that did not ask for them, in its own
# search box as much as in the API. Naming the label turns them back on.
HIDDEN_LABELS = ("SPAM", "TRASH")

READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
# Google has no drafts-only scope. gmail.compose covers drafts *and* sending,
# so on Gmail the no-send guarantee is now the same one IMAP always had: this
# code never calls users.messages.send and exposes no tool that could.
COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"
SCOPES = [READ_SCOPE, COMPOSE_SCOPE]

# 127.0.0.1 rather than localhost: on Windows localhost often resolves to ::1
# first, and the callback server would never be reached. Google also treats the
# two spellings as different addresses, so this must match what is registered.
CALLBACK_PORT = 8080
REDIRECT_URI = f"http://127.0.0.1:{CALLBACK_PORT}/callback"

BODY_LIMIT = 20_000

# The server sits idle for hours between calls, and by then Google has
# usually closed the kept-alive connection; the first request over it fails.
# Reads are retried. Creating or deleting a draft is not: a second attempt
# could do it twice.
RETRIES = 2


def client_secret_path() -> Path:
    return config_dir() / "client_secret.json"


def token_path(account: str) -> Path:
    return config_dir() / "tokens" / f"{account}.json"


def _wait_for_code(expected_state: str) -> str:
    captured: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            captured.update(
                {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            )
            good = "code" in captured and captured.get("state") == expected_state
            message = (
                "Authorized. You can close this tab."
                if good
                else "Authorization failed. Check the terminal."
            )
            body = f"<html><body><p>{message}</p></body></html>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    with HTTPServer(("127.0.0.1", CALLBACK_PORT), Handler) as server:
        server.handle_request()

    if "error" in captured:
        raise RuntimeError(f"Google returned an error: {captured['error']}")
    # Any page open in the browser can fire a request at this port. Only the
    # real redirect carries back the random state we sent.
    if captured.get("state") != expected_state:
        raise RuntimeError("state did not match the one we sent - aborted")
    if "code" not in captured:
        raise RuntimeError(f"no authorization code in callback: {captured}")
    return captured["code"]


def authorize(account: str) -> Credentials:
    flow = Flow.from_client_secrets_file(
        str(client_secret_path()), scopes=SCOPES, redirect_uri=REDIRECT_URI
    )
    # offline is what asks Google for a refresh token at all; without it the
    # access token expires in an hour and nothing can renew it.
    auth_url, state = flow.authorization_url(
        access_type="offline", prompt="consent", include_granted_scopes="false"
    )

    print(f"Sign in as the account you want to call '{account}'.")
    print(f"If no browser opens, paste this:\n{auth_url}\n")
    webbrowser.open(auth_url)

    flow.fetch_token(code=_wait_for_code(state))
    save_credentials(account, flow.credentials)
    return flow.credentials


def save_credentials(account: str, creds: Credentials) -> None:
    path = token_path(account)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(creds.to_json(), encoding="utf-8")


def load_credentials(account: str) -> Credentials | None:
    path = token_path(account)
    if not path.exists():
        return None

    # No scope list passed on purpose: the file records what Google actually
    # granted, and overriding it here would make an old read-only token claim
    # it can write.
    creds = Credentials.from_authorized_user_file(str(path))
    if creds.valid:
        return creds
    if creds.expired and creds.refresh_token:
        # Testing-mode OAuth apps lose their refresh tokens after 7 days.
        # A dead token means consent again, the same as having none.
        try:
            creds.refresh(Request())
        except RefreshError:
            return None
        save_credentials(account, creds)
        return creds
    return None


def _headers(message: dict[str, Any], *names: str) -> dict[str, str]:
    wanted = {n.lower() for n in names}
    found = {}
    for header in message.get("payload", {}).get("headers", []):
        key = header["name"].lower()
        if key in wanted:
            found[key] = header["value"]
    return found


def _decode(part: dict[str, Any]) -> str:
    data = part.get("body", {}).get("data")
    if not data:
        return ""
    return base64.urlsafe_b64decode(data).decode("utf-8", "replace")


def _body_html(payload: dict[str, Any]) -> str:
    """The HTML part as it arrived, for quoting it without flattening it."""
    if payload.get("mimeType", "").startswith("text/html"):
        return _decode(payload)

    for part in payload.get("parts") or []:
        found = _body_html(part)
        if found:
            return found
    return ""


def _attachments(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """What was sent alongside the message, from what the API already said.

    Nothing extra is fetched: format='full' hands back an attachmentId and a
    size in place of the bytes, so Gmail never had the problem IMAP did. The
    parts were simply going unread. Inline images are left out, the same rule
    the IMAP side follows, so a signature logo does not read as a document.
    """
    found = []
    for part in payload.get("parts") or []:
        found += _attachments(part)

    name = payload.get("filename", "")
    body = payload.get("body", {})
    if name and body.get("attachmentId"):
        disposition = next(
            (
                header["value"]
                for header in payload.get("headers", [])
                if header["name"].lower() == "content-disposition"
            ),
            "",
        )
        if not disposition.lower().startswith("inline"):
            found.append(
                {
                    "filename": name,
                    "type": payload.get("mimeType", ""),
                    "bytes": body.get("size", -1),
                }
            )
    return found


def _body_text(payload: dict[str, Any]) -> str:
    """Prefer text/plain; fall back to stripped HTML for senders who omit it."""
    mime = payload.get("mimeType", "")
    if mime.startswith("text/plain"):
        return _decode(payload)

    for part in payload.get("parts") or []:
        text = _body_text(part)
        if text:
            return text

    if mime.startswith("text/html"):
        return html_to_text(_decode(payload))
    return ""


class GmailProvider:
    label = "gmail"

    def __init__(self, account: str) -> None:
        creds = load_credentials(account)
        if creds is None:
            raise SystemExit(
                f"No usable token for '{account}'.\n"
                f"Run: uv run python authorize.py {account}"
            )
        self.account = account
        self.scopes = list(creds.scopes or [])
        self.api = build("gmail", "v1", credentials=creds, cache_discovery=False)
        self._address: str | None = None
        self._label_cache: list[dict[str, Any]] | None = None

    @property
    def can_draft(self) -> bool:
        return COMPOSE_SCOPE in self.scopes

    def _require_compose(self) -> None:
        if self.scopes and not self.can_draft:
            raise RuntimeError(
                f"the token for '{self.account}' only grants reading. "
                f"Consent once more: uv run python authorize.py {self.account} --force"
            )

    def address(self) -> str:
        """This mailbox's own address, asked once and remembered."""
        if self._address is None:
            self._address = self.api.users().getProfile(userId="me").execute(num_retries=RETRIES)[
                "emailAddress"
            ]
        return self._address

    def whoami(self) -> dict[str, Any]:
        profile = self.api.users().getProfile(userId="me").execute(num_retries=RETRIES)
        self._address = profile["emailAddress"]
        return {
            "account": self.account,
            "provider": self.label,
            "mailbox": profile["emailAddress"],
            "messages_total": profile["messagesTotal"],
            "access": "read and save drafts" if self.can_draft else "read-only",
            "scopes": self.scopes,
            "sending": "no tool in this server can send",
        }

    def _labels(self) -> list[dict[str, Any]]:
        """Every label, fetched once. A mailbox does not relabel itself mid-call."""
        if self._label_cache is None:
            self._label_cache = (
                self.api.users().labels().list(userId="me").execute(num_retries=RETRIES).get("labels", [])
            )
        return self._label_cache

    def _label_names(self) -> dict[str, str]:
        return {label["id"]: label["name"] for label in self._labels()}

    def _places(self) -> dict[str, str]:
        """Labels that say where a mail is, as against what is true about it.

        Gmail makes no distinction: INBOX, UNREAD, YELLOW_STAR and
        CATEGORY_PROMOTIONS are all labels. Only the five system labels that
        behave like folders, plus the ones the user made, answer 'where is it'.
        """
        wanted = set(SYSTEM_LABEL.values())
        return {
            label["id"]: label["name"]
            for label in self._labels()
            if label["id"] in wanted or label.get("type") == "user"
        }

    def _resolve_label(self, wanted: str) -> str:
        """The label id behind whatever the caller typed.

        Takes the id ('SENT', 'Label_1234567890123456789'), the name as it
        reads in the sidebar ('Receipts'), or an alias in any of the three
        languages it knows ('enviados', 'papelera').
        """
        target = wanted.strip()
        labels = self._labels()

        low = target.lower()
        for label in labels:
            if label["id"].lower() == low or label["name"].lower() == low:
                return label["id"]

        key = folder_key(target)
        if key in SYSTEM_LABEL:
            return SYSTEM_LABEL[key]
        if key == "archive":
            raise RuntimeError(
                "Gmail has no Archive label. Archived mail is mail without the "
                "INBOX label; search for it with the query '-in:inbox'."
            )

        seen = ", ".join(label["name"] for label in labels) or "none"
        raise RuntimeError(f"no label '{wanted}' in this mailbox. Labels: {seen}")

    def search_threads(
        self, query: str, max_results: int, folder: str = ""
    ) -> list[dict[str, Any]]:
        listing: dict[str, Any] = {
            "userId": "me",
            "q": query,
            "maxResults": max_results,
        }
        if folder.strip():
            label = self._resolve_label(folder)
            listing["labelIds"] = [label]
            # A labelIds listing does not reach Spam or Trash on its own, even
            # when the label asked for *is* Spam or Trash.
            listing["includeSpamTrash"] = label in HIDDEN_LABELS

        listed = self.api.users().threads().list(**listing).execute(num_retries=RETRIES)
        places = self._places()

        threads = []
        for stub in listed.get("threads", []):
            detail = (
                self.api.users()
                .threads()
                .get(
                    userId="me",
                    id=stub["id"],
                    format="metadata",
                    metadataHeaders=["From", "To", "Subject", "Date"],
                )
                .execute(num_retries=RETRIES)
            )
            messages = detail.get("messages", [])
            newest = messages[-1] if messages else {}
            head = _headers(newest, "from", "to", "subject", "date")
            # Where the conversation sits, in the words the sidebar uses.
            where = sorted(
                {
                    places[label]
                    for message in messages
                    for label in message.get("labelIds", [])
                    if label in places
                }
            )
            threads.append(
                {
                    "thread_id": stub["id"],
                    "message_count": len(messages),
                    "subject": head.get("subject", "(no subject)"),
                    "from": head.get("from", ""),
                    "date": head.get("date", ""),
                    "folders": where,
                    "snippet": newest.get("snippet", stub.get("snippet", "")),
                }
            )
        return threads

    def get_thread(self, thread_id: str, folder: str = "") -> dict[str, Any]:
        detail = (
            self.api.users()
            .threads()
            .get(userId="me", id=thread_id, format="full")
            .execute(num_retries=RETRIES)
        )
        found = detail.get("messages", [])

        if folder.strip():
            wanted = self._resolve_label(folder)
            kept = [m for m in found if wanted in m.get("labelIds", [])]
        else:
            kept = [
                m
                for m in found
                if not set(m.get("labelIds", [])) & set(HIDDEN_LABELS)
            ]
        # A conversation that was thrown away whole is still a conversation.
        if not kept:
            kept = found
        elsewhere = len(found) - len(kept)

        places = self._places()
        messages = []
        for message in kept:
            head = _headers(message, "from", "to", "cc", "subject", "date")
            body = _body_text(message.get("payload", {}))
            truncated = len(body) > BODY_LIMIT
            messages.append(
                {
                    "message_id": message["id"],
                    "folder": ", ".join(
                        sorted(
                            places[label]
                            for label in message.get("labelIds", [])
                            if label in places
                        )
                    ),
                    "date": head.get("date", ""),
                    "from": head.get("from", ""),
                    "to": head.get("to", ""),
                    "cc": head.get("cc", ""),
                    "subject": head.get("subject", ""),
                    "body": body[:BODY_LIMIT] + ("\n[... truncated]" if truncated else ""),
                    "attachments": _attachments(message.get("payload", {})),
                }
            )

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

    def _reply_context(self, thread_id: str) -> dict[str, str]:
        """What a reply has to carry from the message it answers."""
        detail = (
            self.api.users()
            .threads()
            .get(
                userId="me",
                id=thread_id,
                format="metadata",
                metadataHeaders=[
                    "Message-ID",
                    "References",
                    "Subject",
                    "From",
                    "Reply-To",
                ],
            )
            .execute(num_retries=RETRIES)
        )
        messages = detail.get("messages", [])
        if not messages:
            raise RuntimeError(f"thread '{thread_id}' has no messages")

        # Gmail's own interface reaches only one draft per conversation. A
        # second one is created happily by the API and is then unreachable in
        # the web client: it cannot be opened, edited or deleted there. So the
        # answer has to come from a message that was really sent or received.
        answerable = [m for m in messages if "DRAFT" not in m.get("labelIds", [])]
        if not answerable:
            raise RuntimeError(
                f"thread '{thread_id}' contains only drafts. Replying to a draft "
                f"would leave a second one that Gmail cannot open."
            )
        if len(answerable) < len(messages):
            raise RuntimeError(
                f"thread '{thread_id}' already has a draft. Gmail can only reach "
                f"one per conversation, so finish or discard that one first."
            )

        # The scan above is metadata only; the text to quote needs one more
        # call, for the single message being answered rather than the thread.
        answered = (
            self.api.users()
            .messages()
            .get(userId="me", id=answerable[-1]["id"], format="full")
            .execute(num_retries=RETRIES)
        )
        head = _headers(
            answered,
            "message-id",
            "references",
            "subject",
            "from",
            "reply-to",
            "to",
            "cc",
            "date",
        )
        return {
            "message_id": head.get("message-id", ""),
            "references": head.get("references", ""),
            "subject": head.get("subject", ""),
            "from": readable_addresses(head.get("from", "")),
            "reply_to": readable_addresses(
                head.get("reply-to") or head.get("from", "")
            ),
            "to": readable_addresses(head.get("to", "")),
            "cc": readable_addresses(head.get("cc", "")),
            "date": head.get("date", ""),
            "body": _body_text(answered.get("payload", {})),
            "body_html": _body_html(answered.get("payload", {})),
        }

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
        self._require_compose()

        reply = self._reply_context(reply_to_thread_id) if reply_to_thread_id else None
        message = build_message(
            sender=self.address(),
            body=body,
            to=to,
            subject=subject,
            cc=cc,
            bcc=bcc,
            reply=reply,
            quote=quote,
            quote_intro=quote_intro,
            quote_style=quote_style or "inline",
            attachments=attachments,
            reply_all=reply_all,
            own_addresses=[self.address()],
            # HTML by default: Gmail composes in it, folds away only a quote in
            # its own markup, and hard-wraps a plain-text draft at about 70
            # characters when it is sent.
            body_format=body_format or "html",
        )

        payload: dict[str, Any] = {
            "message": {"raw": base64.urlsafe_b64encode(message.as_bytes()).decode()}
        }
        # threadId is what puts the draft inside the conversation in Gmail's own
        # interface; the In-Reply-To header is what the recipient's client reads.
        if reply_to_thread_id:
            payload["message"]["threadId"] = reply_to_thread_id

        created = self.api.users().drafts().create(userId="me", body=payload).execute()
        return summarize(
            message,
            draft_id=created["id"],
            thread_id=created.get("message", {}).get("threadId", ""),
            mailbox=self.address(),
            where="the Drafts label",
            **reply_notes(reply, explicit_to=bool(to.strip())),
        )

    def delete_draft(self, draft_id: str) -> dict[str, Any]:
        """Delete one draft. On Gmail this cannot be undone, and here is why.

        The IMAP mailboxes move a draft to Trash, where it can be fetched back.
        Trashing on Gmail is users.messages.trash, which needs gmail.modify -
        the scope that can also trash real mail, and it was refused with a 403
        when this was tried. gmail.compose grants drafts.delete and nothing
        gentler, and the API says plainly that it does not simply trash it.

        Asking for gmail.modify to make deleting reversible would widen what
        these tokens can reach far beyond drafts, which is the wrong trade for
        a draft. So this is permanent, and the answer says so out loud.
        """
        self._require_compose()

        draft = (
            self.api.users()
            .drafts()
            .get(userId="me", id=draft_id, format="metadata")
            .execute(num_retries=RETRIES)
        )
        message = draft.get("message", {})
        head = _headers(message, "subject", "to")

        self.api.users().drafts().delete(userId="me", id=draft_id).execute()
        return {
            "draft_id": draft_id,
            "subject": head.get("subject", ""),
            "to": head.get("to", ""),
            "was": "the Drafts label",
            "status": "deleted for good. Nothing was sent, and unlike the IMAP "
            "mailboxes Gmail keeps no copy: this one cannot be undone.",
        }

    def list_folders(self) -> list[dict[str, Any]]:
        """Every label, with how much is in it.

        labels.list answers without any counts, so each one is asked for
        separately. That is one request per label, which is why the list is
        cached: a caller that lists and then searches pays for it once.
        """
        listed = []
        for stub in self._labels():
            detail = (
                self.api.users().labels().get(userId="me", id=stub["id"]).execute(num_retries=RETRIES)
            )
            listed.append(
                {
                    "id": stub["id"],
                    "name": stub["name"],
                    "type": stub.get("type", ""),
                    "messages": detail.get("messagesTotal", -1),
                    "searched_by_default": stub["id"] not in HIDDEN_LABELS,
                }
            )
        return listed
