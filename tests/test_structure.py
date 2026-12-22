"""Reading a message's shape without downloading the message.

The BODYSTRUCTURE samples below keep the layout real IMAP servers answer
with; names and sizes are invented. The RFC leaves enough room that two
servers need not lay out the same mail the same way.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.structure import (  # noqa: E402
    decode,
    find_bodystructure,
    parse,
    parts,
    readable_part,
)

# A mail with nothing but a paragraph in it.
PLAIN = (
    '2 (UID 2 BODYSTRUCTURE ("text" "plain" ("charset" "utf-8") NIL NIL '
    '"quoted-printable" 3492 103 NIL NIL ("es") NIL))'
)

# The ordinary shape: the same text twice, once as markup.
ALTERNATIVE = (
    '9 (UID 9 BODYSTRUCTURE (("text" "plain" ("charset" "UTF-8") NIL NIL '
    '"base64" 4840 62 NIL NIL NIL NIL)("text" "html" ("charset" "UTF-8") NIL '
    'NIL "base64" 24256 310 NIL NIL NIL NIL) "alternative" ("boundary" "x") '
    "NIL NIL NIL))"
)

# Text twice, with two large PDFs under it.
WITH_ATTACHMENTS = (
    '16 (UID 16 BODYSTRUCTURE ((("text" "plain" ("charset" "UTF-8") NIL NIL '
    '"base64" 11010 141 NIL NIL NIL NIL)("text" "html" ("charset" "UTF-8") '
    'NIL NIL "base64" 58286 747 NIL NIL NIL NIL) "alternative" ("boundary" '
    '"a") NIL NIL NIL)("application" "octet-stream" NIL NIL NIL "base64" '
    '1500000 NIL ("attachment" ("filename" "drawing.pdf")) NIL NIL)'
    '("application" "octet-stream" NIL NIL NIL "base64" 8000000 NIL '
    '("attachment" ("filename" "offer.pdf")) NIL NIL) "mixed" ("boundary" '
    '"b") NIL NIL NIL))'
)

# A mail built around a logo, attached but drawn inside the text.
WITH_INLINE_IMAGE = (
    '1 (UID 1 BODYSTRUCTURE ((("text" "plain" ("charset" "utf-8") NIL NIL '
    '"quoted-printable" 1820 83 NIL NIL NIL NIL)(("text" "html" ("charset" '
    '"utf-8") NIL NIL "quoted-printable" 16072 298 NIL NIL NIL NIL)("image" '
    '"png" ("x-unix-mode" "0600" "name" "logo-tiny.png") '
    '"<auto_cid_0000000001>" NIL "base64" 25100 NIL ("inline" ("filename" '
    '"logo-tiny.png")) NIL NIL) "related" ("boundary" "r") NIL NIL '
    'NIL) "alternative" ("boundary" "a") NIL NIL NIL) "mixed" ("boundary" '
    '"m") NIL NIL NIL))'
)


def shape(raw):
    return parts(find_bodystructure(raw))


def test_a_mail_that_is_only_text_is_part_one():
    """FETCH BODY[1] is how the body of a non-multipart message is asked for.
    Numbering it anything else would fetch nothing."""
    found = shape(PLAIN)

    assert [p.number for p in found] == ["1"]
    assert found[0].mime_type == "text/plain"
    assert found[0].params["charset"] == "utf-8"


def test_the_text_is_preferred_over_the_markup_saying_the_same_thing():
    found = shape(ALTERNATIVE)

    assert [p.number for p in found] == ["1", "2"]
    assert readable_part(found).mime_type == "text/plain"


def test_nesting_numbers_the_parts_the_way_fetch_wants_them():
    found = shape(WITH_ATTACHMENTS)

    assert [p.number for p in found] == ["1.1", "1.2", "2", "3"]
    assert readable_part(found).number == "1.1"


def test_attachments_are_described_without_being_fetched():
    attached = [p for p in shape(WITH_ATTACHMENTS) if p.is_attachment]

    assert [p.filename for p in attached] == ["drawing.pdf", "offer.pdf"]
    assert [p.number for p in attached] == ["2", "3"]


def test_the_size_reported_is_the_file_not_the_encoding():
    """BODYSTRUCTURE counts the encoded octets. base64 spends four characters
    on every three bytes, so quoting it calls a 6 MB PDF an 8 MB one."""
    offer = [p for p in shape(WITH_ATTACHMENTS) if p.filename == "offer.pdf"][0]

    assert offer.size == 8_000_000
    assert offer.file_size == 6_000_000


def test_a_logo_drawn_inside_the_message_is_not_an_attachment():
    """Reporting one would put a signature image next to a contract."""
    found = shape(WITH_INLINE_IMAGE)
    logo = [p for p in found if p.filename == "logo-tiny.png"][0]

    assert logo.disposition == "inline"
    assert not logo.is_attachment
    assert readable_part(found).number == "1.1"


def test_a_quoted_string_keeps_its_parentheses_and_spaces():
    """Boundaries and filenames hold the characters the grammar is made of."""
    node = parse('(("text" "plain" ("name" "Q3 (final) report.pdf")))')

    assert node[0][2][1] == "Q3 (final) report.pdf"


def test_nil_is_not_the_word_nil():
    node = parse('("text" "plain" NIL)')

    assert node[2] is None


def test_a_line_with_no_structure_in_it_answers_nothing():
    assert find_bodystructure("7 (UID 7 FLAGS (\\Seen))") is None


@pytest.mark.parametrize(
    "encoding, raw, expected",
    [
        ("base64", b"QnVlbm9zIGTDrWFz", "Buenos días"),
        ("quoted-printable", b"Buenos d=C3=ADas", "Buenos días"),
        ("7bit", b"Buenos d\xc3\xadas", "Buenos días"),
        ("", b"Buenos d\xc3\xadas", "Buenos días"),
    ],
)
def test_a_fetched_part_arrives_encoded_and_has_to_be_read_back(
    encoding, raw, expected
):
    """BODY[1.1] hands back the body with no headers around it, so how it was
    encoded can only come from the structure."""
    assert decode(raw, encoding, "utf-8") == expected


def test_base64_that_the_sender_mangled_does_not_bring_down_the_read():
    assert decode(b"!!!not base64!!!", "base64", "utf-8")
