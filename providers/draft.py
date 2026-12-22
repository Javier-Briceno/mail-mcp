"""The message itself, built once for every provider.

A draft is an ordinary RFC 5322 message that is stored instead of sent, so the
same bytes serve Gmail's drafts.create and an IMAP APPEND. Nothing in this file
touches a network.
"""

from __future__ import annotations

import mimetypes
import re
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import (
    format_datetime,
    getaddresses,
    make_msgid,
    parseaddr,
    parsedate_to_datetime,
)
from html import escape, unescape
from pathlib import Path
from typing import Any

BODY_LIMIT = 100_000
# An attachment travels whole inside the APPEND that stores the draft, and
# again inside the message when it is sent. Most servers refuse a mail over
# 25 MB, and base64 adds a third to whatever is counted here.
ATTACHMENT_LIMIT = 10_000_000
ATTACHED_LIMIT = 20_000_000
REFERENCE_LIMIT = 20
QUOTE_LIMIT = 10_000
# Markup is bulkier than the words in it, and a fragment that has to be cut
# mid-tag is worse than no markup at all, so past this the text is quoted.
HTML_QUOTE_LIMIT = 60_000

# Stands in for a line break while the tags are being removed, so the marker
# cannot be confused with a newline that was already in the text.
NEWLINE_MARK = "\x00nl\x00"

# English because it has to say something when the caller says nothing. The
# tool takes quote_intro precisely so a German or Spanish reply gets a line in
# its own language, which is what a person writing the mail would do.
DEFAULT_QUOTE_INTRO = "On {date}, {sender} wrote:"

# Outlook and OWA do not mark quoted lines at all. They draw a rule and repeat
# the original headers, in the language of the mailbox. Imitating that is what
# makes a draft sit unnoticed among the ones written by hand there.
OUTLOOK_RULE = "_" * 32
OUTLOOK_LABELS = {
    "outlook_de": {
        "from": "Von",
        "sent": "Gesendet",
        "to": "An",
        "cc": "Cc",
        "subject": "Betreff",
    },
    "outlook_en": {
        "from": "From",
        "sent": "Sent",
        "to": "To",
        "cc": "Cc",
        "subject": "Subject",
    },
    "outlook_es": {
        "from": "De",
        "sent": "Enviado",
        "to": "Para",
        "cc": "Cc",
        "subject": "Asunto",
    },
}

# Written out rather than taken from locale: the locale of a Windows process
# says nothing about the language of a mailbox, and these are all the names
# the header block can need.
DAY_NAMES = {
    "outlook_de": ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"),
    "outlook_en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
    "outlook_es": ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"),
}
MONTH_NAMES = {
    "outlook_de": ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli",
                   "August", "September", "Oktober", "November", "Dezember"),
    "outlook_en": ("January", "February", "March", "April", "May", "June", "July",
                   "August", "September", "October", "November", "December"),
    "outlook_es": ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
                   "agosto", "septiembre", "octubre", "noviembre", "diciembre"),
}


def long_date(date: str, style: str) -> str:
    """'Montag, 21. September 2026 15:08:45', the way OWA writes it."""
    try:
        moment = parsedate_to_datetime(date)
    except (TypeError, ValueError):
        return date

    day = DAY_NAMES[style][moment.weekday()]
    month = MONTH_NAMES[style][moment.month - 1]
    clock = moment.strftime("%H:%M:%S")
    if style == "outlook_es":
        return f"{day}, {moment.day} de {month} de {moment.year} {clock}"
    if style == "outlook_en":
        return f"{day}, {month} {moment.day}, {moment.year} {clock}"
    return f"{day}, {moment.day}. {month} {moment.year} {clock}"

# Re: and its German and Spanish cousins, so a reply to a reply does not stack
# prefixes the way forwarded chains do.
REPLY_PREFIXES = ("re:", "aw:", "antw:", "antwort:", "res:", "rv:")

# Each client writes its own. A German Outlook answers with AW:, and a draft
# that says Re: in that mailbox is visibly not from there.
REPLY_PREFIX = {
    "inline": "Re:",
    "outlook_de": "AW:",
    "outlook_en": "RE:",
    "outlook_es": "RE:",
}


def addresses(value: str | list[str] | None) -> str:
    """One header-ready address list, from a string or a list of strings."""
    if not value:
        return ""
    raw = value if isinstance(value, str) else ", ".join(value)
    pairs = [(name, addr) for name, addr in getaddresses([raw]) if addr]

    bad = [addr for _, addr in pairs if "@" not in addr or addr.startswith("@")]
    if bad:
        raise ValueError(f"not an email address: {', '.join(bad)}")
    return ", ".join(one_address(name, address) for name, address in pairs)


# The characters that force a display name to be quoted (RFC 5322 3.2.3).
SPECIALS = set('()<>@,;:"[]')


def one_address(name: str, address: str) -> str:
    """'Name <addr>', quoted where it has to be, still readable.

    formataddr would RFC 2047 encode a name with an umlaut right here, which
    is correct in a header and unreadable in a quote block. Quoting instead
    leaves the text alone; EmailMessage encodes it when it serialises.
    """
    if not name:
        return address
    if SPECIALS & set(name):
        name = '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"{name} <{address}>"


def readable_addresses(raw: str) -> str:
    """An address header, parsed first and decoded second.

    That order matters. A display name decodes to something like
    'Munoz Vega, Carmen', and the comma inside it is indistinguishable
    from the comma between two recipients once the quoting is gone. Parsing
    the encoded header first keeps the boundaries, so only the names are
    decoded afterwards.
    """
    out = []
    for name, address in getaddresses([raw or ""]):
        if "@" not in address:
            continue
        shown = str(make_header(decode_header(name))) if name else ""
        out.append(one_address(shown, address))
    return ", ".join(out)


def reply_subject(subject: str, style: str = "inline") -> str:
    """'Re: ' and the subject, spelled the way it arrived.

    Doubled spaces and other oddities in it belong to whoever wrote them and
    are kept: tidying the subject would put a line in the thread that nobody
    on either side ever wrote. Threading does not depend on it either way,
    since that is decided by In-Reply-To and References.
    """
    subject = (subject or "").strip()
    if subject.lower().startswith(REPLY_PREFIXES):
        return subject
    prefix = REPLY_PREFIX.get(style, "Re:")
    return f"{prefix} {subject}" if subject else prefix


def reply_references(references: str, message_id: str) -> str:
    """The ancestry of the message being answered, with it appended.

    Long threads grow this without limit, so only the tail is kept. The first
    entry is what most clients use to find the root, but losing it costs at
    worst a thread shown as its own conversation.
    """
    # Matched rather than split: some senders separate references with commas,
    # and splitting on whitespace would carry a glued pair into our own header.
    chain = re.findall(r"<[^>]+>", references or "")
    if message_id.strip():
        chain.append(message_id.strip())
    seen: list[str] = []
    for entry in chain:
        if entry not in seen:
            seen.append(entry)
    return " ".join(seen[-REFERENCE_LIMIT:])


def quote_intro_line(template: str, date: str, sender: str) -> str:
    """The attribution above the quote, from a template or already finished.

    A caller may pass the whole line written out, so an unknown placeholder is
    not an error: the template is then simply the line.
    """
    try:
        parsed = parsedate_to_datetime(date)
        shown = parsed.strftime("%d.%m.%Y %H:%M")
    except (TypeError, ValueError):
        shown = date

    name, address = parseaddr(sender)
    try:
        return template.format(date=shown, sender=name or address or sender)
    except (KeyError, IndexError):
        return template


def _shorten(text: str) -> str:
    trimmed = text.strip()
    if len(trimmed) > QUOTE_LIMIT:
        return trimmed[:QUOTE_LIMIT].rstrip() + "\n[...]"
    return trimmed


def quote_block(text: str, intro: str) -> str:
    """Quoted the plain-text way: one '>' per line, under one attribution line.

    What Gmail and Roundcube write, and what RFC 3676 describes.
    """
    quoted = "\n".join(f"> {line}".rstrip() for line in _shorten(text).splitlines())
    return f"{intro}\n{quoted}"


def names_only(raw: str) -> str:
    """'Munoz Vega, Carmen' rather than the same with an address after it.

    What Outlook prints in its quote header. The address is one click away in
    the real client, and repeating it here is the giveaway that a machine
    wrote the block.
    """
    shown = []
    for name, address in getaddresses([raw or ""]):
        if "@" not in address:
            continue
        shown.append(str(make_header(decode_header(name))) if name else address)
    return ", ".join(shown)


def header_block(reply: dict[str, str], style: str) -> str:
    """Quoted the Outlook way: a rule, the original headers, then plain text.

    OWA writes this in HTML. The same shape in plain text is what makes a
    draft look native in that mailbox next to the ones written by hand.
    """
    labels = OUTLOOK_LABELS[style]
    sender = reply.get("from") or reply.get("reply_to", "")
    lines = [OUTLOOK_RULE, f"{labels['from']}: {names_only(sender)}"]

    sent = long_date(reply.get("date", ""), style)
    if sent:
        lines.append(f"{labels['sent']}: {sent}")
    if reply.get("to"):
        lines.append(f"{labels['to']}: {names_only(reply['to'])}")
    if reply.get("cc"):
        lines.append(f"{labels['cc']}: {names_only(reply['cc'])}")
    lines.append(f"{labels['subject']}: {reply.get('subject', '')}")

    return "\n".join(lines) + "\n\n" + _shorten(reply.get("body", ""))


def reply_recipients(
    reply: dict[str, str], own: tuple[str, ...] | list[str], reply_all: bool
) -> tuple[str, str]:
    """Who a reply goes to: (To, Cc).

    Reply-all keeps everyone the original reached, minus this mailbox itself —
    an address that answers itself is the classic way to send a mail twice.
    Duplicates are matched on the address alone, since the same person often
    appears once bare and once with a display name.
    """
    mine = {address.lower() for address in own if address}

    def collect(*sources: str) -> list[tuple[str, str]]:
        found: list[tuple[str, str]] = []
        seen: set[str] = set()
        for source in sources:
            for name, address in getaddresses([source or ""]):
                key = address.lower()
                # No '@' means the header was mangled somewhere upstream;
                # inventing a recipient out of it would be worse than losing it.
                if "@" not in address or key in seen or key in mine:
                    continue
                seen.add(key)
                found.append((name, address))
        return found

    answering = reply.get("reply_to") or reply.get("from", "")
    if not reply_all:
        first = collect(answering)
        return (one_address(*first[0]) if first else "", "")

    to = collect(answering, reply.get("to", ""))
    cc_seen = {address.lower() for _, address in to}
    cc = [pair for pair in collect(reply.get("cc", "")) if pair[1].lower() not in cc_seen]

    # Answering a mail this mailbox sent itself removes every recipient above.
    # The sender is then the only sane target left.
    if not to and not cc:
        to = [(name, address) for name, address in getaddresses([answering]) if address]

    return (
        ", ".join(one_address(name, address) for name, address in to),
        ", ".join(one_address(name, address) for name, address in cc),
    )


def html_to_text(markup: str) -> str:
    """An HTML mail reduced to the words in it, good enough to quote.

    Not a parser and not trying to be. It drops what never reads as text,
    marks the tags that end a line, removes the rest, and only then puts the
    entities back. That order matters: unescaping first would turn a written
    out '&lt;script&gt;' into a tag and the next step would eat it.
    """
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", markup)
    text = re.sub(r"(?i)<(?:br|hr)\s*/?>", NEWLINE_MARK, text)
    text = re.sub(r"(?i)</(?:p|div|tr|li|h[1-6]|blockquote)>", NEWLINE_MARK, text)
    text = re.sub(r"<[^>]+>", "", text)
    text = unescape(text)
    # In HTML a newline in the source is nothing but whitespace; the line
    # breaks a reader sees come from the tags alone. Collapsing everything
    # first is what stops one <br> at the end of a source line from turning
    # into two empty lines.
    text = re.sub(r"\s+", " ", text)
    text = text.replace(NEWLINE_MARK, "\n")
    text = "\n".join(line.strip() for line in text.splitlines())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def html_fragment(markup: str) -> str:
    """The part of an HTML mail that can be pasted inside another one.

    Everything belonging to the document rather than to its content has to
    go. A second <html> or <head> nested inside ours is not valid, <style>
    would leak its rules over the whole draft, and <script> has no business
    in a mail at all.
    """
    text = re.sub(r"(?is)<(script|style|head)[^>]*>.*?</\1>", "", markup)

    inside = re.search(r"(?is)<body[^>]*>(.*?)</body>", text)
    if inside:
        text = inside.group(1)

    text = re.sub(r"(?is)<!doctype[^>]*>", "", text)
    text = re.sub(r"(?is)</?(?:html|body|head|meta|link|base|title)[^>]*>", "", text)
    return text.strip()


def as_html(text: str) -> str:
    """Plain text as HTML, escaped, with the line breaks kept."""
    return escape(text).replace("\n", "<br>\n")


def html_quoted(reply: dict[str, str]) -> str:
    """The original for an HTML draft: its own markup when that is usable.

    Keeping the markup is what preserves a nested quote's rule and bold
    labels, so a reply to a reply looks the way the client wrote it. When
    there is no HTML part, or it is too big to embed whole, the text is
    escaped instead and the formatting is the price.
    """
    markup = reply.get("body_html", "")
    if markup and len(markup) <= HTML_QUOTE_LIMIT:
        fragment = html_fragment(markup)
        if fragment:
            return fragment
    return as_html(_shorten(reply.get("body", "")))


GMAIL_BLOCKQUOTE_STYLE = (
    "margin:0px 0px 0px 0.8ex;border-left:1px solid rgb(204,204,204);padding-left:1ex"
)


def html_inline_quote(reply: dict[str, str], intro: str) -> str:
    """The quote in the markup Gmail writes, which is what Gmail folds away.

    Gmail hides a quote behind its '...' only when it recognises it, and it
    recognises its own classes. Copied from replies written by hand in Gmail
    and compared raw, not reconstructed from documentation.
    """
    return (
        '<div class="gmail_quote gmail_quote_container">'
        f'<div dir="ltr" class="gmail_attr">{escape(intro)}<br></div>'
        f'<blockquote class="gmail_quote" style="{GMAIL_BLOCKQUOTE_STYLE}">'
        f"{html_quoted(reply)}</blockquote></div>"
    )


def html_header_block(reply: dict[str, str], style: str) -> str:
    """The Outlook quote block in the markup OWA itself uses.

    Only the shape is reproduced: the rule, the bold labels, the order of the
    fields. The original is quoted as its text, so formatting it carried of
    its own - links, bold, tables - arrives here as plain words.
    """
    labels = OUTLOOK_LABELS[style]
    rows = [
        f"<b>{labels['from']}:</b> {escape(names_only(reply.get('from') or reply.get('reply_to', '')))}"
    ]

    sent = long_date(reply.get("date", ""), style)
    if sent:
        rows.append(f"<b>{labels['sent']}:</b> {escape(sent)}")
    if reply.get("to"):
        rows.append(f"<b>{labels['to']}:</b> {escape(names_only(reply['to']))}")
    if reply.get("cc"):
        rows.append(f"<b>{labels['cc']}:</b> {escape(names_only(reply['cc']))}")
    rows.append(f"<b>{labels['subject']}:</b> {escape(reply.get('subject', ''))}")

    head = "<br>\n".join(rows)
    return f"<hr>\n{head}\n<br><br>\n{html_quoted(reply)}"


def read_attachment(path: str) -> tuple[str, str, str, bytes]:
    """One file as the four things a MIME part is made of.

    The type is guessed from the name, which is what every mail client does.
    A guess that fails becomes application/octet-stream: the recipient is then
    offered the file to save rather than shown something wrong inline.
    """
    file = Path(path).expanduser()
    if not file.exists():
        raise ValueError(f"no file at {file}")
    if file.is_dir():
        raise ValueError(f"{file} is a folder. Attach the files in it by name.")

    data = file.read_bytes()
    if len(data) > ATTACHMENT_LIMIT:
        raise ValueError(
            f"{file.name} is {len(data) // 1000} kB, and the limit for one "
            f"attachment is {ATTACHMENT_LIMIT // 1000} kB"
        )

    guessed, _ = mimetypes.guess_type(file.name)
    maintype, _, subtype = (guessed or "application/octet-stream").partition("/")
    return file.name, maintype, subtype, data


def read_attachments(paths: tuple[str, ...] | list[str] | None) -> list[tuple[str, str, str, bytes]]:
    """Every file to attach, read before a single byte is sent anywhere.

    All of them or none: a draft that arrived with three of the four files
    asked for would be the kind of thing nobody notices until it is sent.
    """
    files = [read_attachment(path) for path in paths or () if str(path).strip()]

    total = sum(len(data) for *_, data in files)
    if total > ATTACHED_LIMIT:
        raise ValueError(
            f"{len(files)} attachments come to {total // 1000} kB, and the "
            f"limit for one message is {ATTACHED_LIMIT // 1000} kB"
        )
    return files


def build_message(
    *,
    sender: str,
    body: str,
    to: str | list[str] = "",
    subject: str = "",
    cc: str | list[str] = "",
    bcc: str | list[str] = "",
    reply: dict[str, str] | None = None,
    quote: bool = True,
    quote_intro: str = "",
    quote_style: str = "inline",
    reply_all: bool = True,
    own_addresses: tuple[str, ...] | list[str] = (),
    body_format: str = "text",
    attachments: tuple[str, ...] | list[str] | None = None,
) -> EmailMessage:
    """One draft. `reply` is the context of the message being answered.

    Given a reply context, an omitted recipient or subject is taken from it;
    anything passed explicitly wins, and the message being answered is quoted
    underneath unless quote is off.

    body_format 'html' writes a single text/html part instead of text/plain,
    for a mailbox whose client composes in HTML. The body given here is plain
    text either way; nobody has to hand this function markup.
    """
    if not body or not body.strip():
        raise ValueError("a draft needs a body")
    # Read first: a file that is missing or too big should stop the draft
    # before it is written, not after it is sitting in the Drafts folder.
    files = read_attachments(attachments)
    if len(body) > BODY_LIMIT:
        raise ValueError(f"body is {len(body)} characters, limit is {BODY_LIMIT}")

    to_line = addresses(to)
    cc_line = addresses(cc)
    subject_line = (subject or "").strip()
    html = body_format == "html"
    text = as_html(body.rstrip()) if html else body.rstrip()

    if reply:
        subject_line = subject_line or reply_subject(reply.get("subject", ""), quote_style)

        # An explicit recipient wins whole: asking for a particular To and then
        # being given four more addresses would be a nasty surprise.
        if not to_line:
            to_line, inherited_cc = reply_recipients(reply, own_addresses, reply_all)
            cc_line = cc_line or inherited_cc

        # Without this a reply reads as a message out of nowhere, and in a
        # Drafts folder it is indistinguishable from a new mail. The threading
        # headers are invisible; the quote is what a reader actually sees.
        if quote and reply.get("body"):
            if html and quote_style in OUTLOOK_LABELS:
                text = f"{text}\n{html_header_block(reply, quote_style)}"
            elif quote_style in OUTLOOK_LABELS:
                # One newline, not two: OWA draws the rule straight under the
                # last line of the new text, with no empty line between.
                text = f"{text}\n{header_block(reply, quote_style)}"
            else:
                # Named after who wrote the mail. Reply-To says where answers
                # go, which for a shared team address is someone else.
                intro = quote_intro_line(
                    quote_intro or DEFAULT_QUOTE_INTRO,
                    reply.get("date", ""),
                    reply.get("from") or reply.get("reply_to", ""),
                )
                if html:
                    text = (
                        f'<div dir="ltr">{text}</div>\n<br>\n'
                        f"{html_inline_quote(reply, intro)}"
                    )
                else:
                    text = f"{text}\n\n{quote_block(reply['body'], intro)}"

    if not to_line:
        raise ValueError("no recipient: pass to, or a reply_to_thread_id to take it from")

    message = EmailMessage()
    message["From"] = addresses(sender) or sender
    message["To"] = to_line
    if cc_line:
        message["Cc"] = cc_line
    if bcc:
        message["Bcc"] = addresses(bcc)
    message["Subject"] = subject_line
    message["Date"] = format_datetime(datetime.now(timezone.utc).astimezone())
    # A draft without one is a message nothing can point at. It is answered
    # here as often as it is sent: a reply written to this same conversation
    # tomorrow reads this header to say what it answers, and an empty one
    # leaves that reply hanging outside the thread.
    message["Message-ID"] = make_msgid(domain=parseaddr(sender)[1].rpartition("@")[2] or None)

    if reply and reply.get("message_id"):
        message["In-Reply-To"] = reply["message_id"]
        message["References"] = reply_references(
            reply.get("references", ""), reply["message_id"]
        )

    # One part either way, never multipart/alternative: a draft is edited by
    # hand afterwards in a webmail client, and two parts would drift apart.
    message.set_content(text + "\n", subtype="html" if html else "plain", charset="utf-8")

    # Files make it multipart/mixed, which is a different thing: the text is
    # still the one and only body, with the files beside it rather than as a
    # second version of it.
    for name, maintype, subtype, data in files:
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return message


def reply_notes(reply: dict[str, str] | None, explicit_to: bool) -> dict[str, Any]:
    """What a reply decided on its own, said out loud so it can be checked.

    Two things are chosen here out of headers nobody sees: which message is
    being answered, and who the answer goes to. Both are invisible in the
    finished draft - a wrong recipient looks exactly like a right one - so
    both are reported back with the draft instead of being assumed correct.
    """
    if not reply:
        return {}

    notes: dict[str, Any] = {
        "answering": {
            "from": reply.get("from", ""),
            "date": reply.get("date", ""),
            "subject": reply.get("subject", ""),
        }
    }

    sender = parseaddr(reply.get("from", ""))[1].lower()
    asked = parseaddr(reply.get("reply_to", ""))[1].lower()

    if explicit_to:
        notes["recipients_from"] = "the to given in this call"
    elif asked and asked != sender:
        notes["recipients_from"] = f"the Reply-To header of that message: {asked}"
        # The pairing that looks wrong is usually the sender's own: a shared
        # team mailbox is written as one person's name over another person's
        # address. Repeating it is correct and still worth a second look.
        notes["check"] = (
            f"that message is written from {sender} but asks for answers at "
            f"{asked}. Any name shown next to that address was written by the "
            f"sender, not matched to it here."
        )
    else:
        notes["recipients_from"] = "the sender of the message answered"
    return notes


def summarize(message: EmailMessage, **extra: Any) -> dict[str, Any]:
    """What the caller gets back, so the resolved recipient is visible."""
    # get_content() answers for one part and raises on a message made of
    # several, so the body is asked for as the body rather than as the whole.
    body = message.get_body(preferencelist=("plain", "html")) or message
    summary = {
        "to": message["To"],
        "cc": message["Cc"] or "",
        "bcc": message["Bcc"] or "",
        "subject": message["Subject"],
        "in_reply_to": message["In-Reply-To"] or "",
        "body_lines": len(body.get_content().splitlines()),
        "status": "saved as a draft. Nothing was sent.",
    }

    attached = [
        {
            "filename": part.get_filename() or "",
            "bytes": len(part.get_payload(decode=True) or b""),
        }
        for part in message.iter_attachments()
    ]
    if attached:
        summary["attached"] = attached
    summary.update(extra)
    return summary
