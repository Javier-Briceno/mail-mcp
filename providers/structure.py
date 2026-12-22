"""Reading a message's shape from the server instead of downloading it.

BODYSTRUCTURE is the server's own description of a mail: which parts it has,
what each one is, how big, and what it is called. It costs a few hundred bytes
where the mail itself can cost megabytes, and it is what makes it possible to
ask for the paragraph without the 7 MB PDF attached under it.

The answer is not JSON. It is the parenthesised list IMAP writes everything in
(RFC 3501 4.3, 6.4.5), so it is tokenised here by hand.
"""

from __future__ import annotations

import base64
import binascii
import quopri
import re
from dataclasses import dataclass
from typing import Any

Node = list[Any] | str | None

# Where a part's own fields stop and the optional trailing ones begin. Before
# this index the meaning is fixed by position; after it, servers disagree
# enough that the disposition is found by looking rather than by counting.
FIXED_FIELDS = 7


def _tokenize(raw: str) -> list[str]:
    """Parentheses, quoted strings and bare atoms, in the order they appear."""
    return re.findall(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()]+', raw)


def parse(raw: str) -> Node:
    """The parenthesised list as nested Python lists.

    A quoted string becomes str, NIL becomes None, and everything else stays
    the text it was: sizes are read as numbers only where a number is meant,
    because a server that answers something unexpected should not raise here.
    """
    tokens = _tokenize(raw)
    position = 0

    def walk() -> Node:
        nonlocal position
        token = tokens[position]
        position += 1

        if token == "(":
            items: list[Any] = []
            while position < len(tokens) and tokens[position] != ")":
                items.append(walk())
            position += 1  # the ')'
            return items

        if token.startswith('"'):
            return token[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        if token.upper() == "NIL":
            return None
        return token

    while position < len(tokens):
        node = walk()
        if isinstance(node, list):
            return node
    return None


def find_bodystructure(raw: str) -> Node:
    """The BODYSTRUCTURE out of a whole FETCH line.

    The line also carries the UID and the keyword itself, neither of which is
    part of the structure: '12 (UID 12 BODYSTRUCTURE (("text" ...)))'.
    """
    marker = raw.upper().find("BODYSTRUCTURE")
    if marker < 0:
        return None
    return parse(raw[marker + len("BODYSTRUCTURE") :])


@dataclass
class Part:
    """One leaf of a message: a paragraph, a PDF, a signature."""

    number: str
    type: str
    subtype: str
    params: dict[str, str]
    encoding: str
    size: int
    disposition: str
    filename: str

    @property
    def mime_type(self) -> str:
        return f"{self.type}/{self.subtype}"

    @property
    def file_size(self) -> int:
        """Roughly what the file weighs once saved.

        BODYSTRUCTURE reports the encoded size, which is what crosses the
        wire. base64 spends four characters on every three bytes, so quoting
        that number would describe a 7 MB PDF as a 10 MB one.
        """
        if self.encoding.lower() == "base64":
            return self.size * 3 // 4
        return self.size

    @property
    def is_attachment(self) -> bool:
        """Something sent alongside the message rather than as the message.

        Having a name is the test, because plenty of clients attach a PDF and
        never say 'attachment' anywhere. Parts marked inline are excluded even
        so: those are the logos in a signature and the images a newsletter is
        built from, and listing ten of them buries the one file that was sent.
        """
        return bool(self.filename) and self.disposition.lower() != "inline"

    @property
    def is_text(self) -> bool:
        return self.type.lower() == "text" and not self.is_attachment


def _pairs(node: Node) -> dict[str, str]:
    """('charset' 'utf-8' 'name' 'x.pdf') as a dict, lowercased keys."""
    if not isinstance(node, list):
        return {}
    items = [item if isinstance(item, str) else "" for item in node]
    return {
        items[i].lower(): items[i + 1]
        for i in range(0, len(items) - 1, 2)
        if items[i]
    }


def _number(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def _disposition(node: list[Any], is_text: bool) -> tuple[str, str]:
    """The disposition and filename, found rather than counted to.

    RFC 3501 puts the disposition at a fixed offset that differs between text
    parts and the rest, and servers add trailing fields of their own. Scanning
    for the first ('attachment' (...)) shaped item survives both.
    """
    for item in node[FIXED_FIELDS + (1 if is_text else 0) :]:
        if (
            isinstance(item, list)
            and item
            and isinstance(item[0], str)
            and item[0].lower() in ("attachment", "inline")
        ):
            name = _pairs(item[1] if len(item) > 1 else None)
            return item[0], name.get("filename", "")
    return "", ""


def _leaf(node: list[Any], number: str) -> Part:
    kind = node[0] if isinstance(node[0], str) else ""
    subtype = node[1] if len(node) > 1 and isinstance(node[1], str) else ""
    params = _pairs(node[2] if len(node) > 2 else None)
    is_text = kind.lower() == "text"
    disposition, filename = _disposition(node, is_text)

    return Part(
        number=number,
        type=kind,
        subtype=subtype,
        params=params,
        encoding=node[5] if len(node) > 5 and isinstance(node[5], str) else "",
        size=_number(node[6] if len(node) > 6 else None),
        disposition=disposition,
        # Some clients name the file only in the content-type parameters.
        filename=filename or params.get("name", ""),
    )


def parts(node: Node, prefix: str = "") -> list[Part]:
    """Every leaf of the message, numbered the way FETCH BODY[...] wants.

    A multipart's children are 1, 2, 3 within it, so a part nested one level
    down is 1.2 and the body of a message that is not multipart at all is 1.
    """
    if not isinstance(node, list) or not node:
        return []

    if isinstance(node[0], list):
        found = []
        for index, child in enumerate(node, start=1):
            if not isinstance(child, list):
                break  # past the children; what follows is the subtype
            found += parts(child, f"{prefix}{index}.")
        return found

    return [_leaf(node, prefix.rstrip(".") or "1")]


def readable_part(found: list[Part]) -> Part | None:
    """The part a person would call the message itself.

    text/plain first, as the text the sender actually typed; failing that the
    HTML, which still has to be stripped afterwards. A mail with neither is
    something like a bare PDF forwarded with no words around it.
    """
    for part in found:
        if part.is_text and part.subtype.lower() == "plain":
            return part
    for part in found:
        if part.is_text and part.subtype.lower() == "html":
            return part
    return None


def decode(raw: bytes, encoding: str, charset: str) -> str:
    """One fetched part's bytes as text.

    Fetching BODY[1.1] hands back the part's body with no headers around it,
    so the transfer encoding and the charset have to come from the structure
    rather than from the message.
    """
    how = (encoding or "").lower()
    if how == "base64":
        try:
            raw = base64.b64decode(raw, validate=False)
        except (binascii.Error, ValueError):
            pass
    elif how == "quoted-printable":
        raw = quopri.decodestring(raw)

    return raw.decode(charset or "utf-8", "replace")
