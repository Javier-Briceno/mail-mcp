"""Who a reply reaches, and how the original is quoted for each mailbox."""

from __future__ import annotations

import sys
from email import message_from_bytes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.draft import (  # noqa: E402
    build_message,
    long_date,
    readable_addresses,
    reply_recipients,
)

ME = "carmen.munoz@student.example.com"
LOGIN = "u123456@example.com"

THREAD = {
    "message_id": "<abc@example.org>",
    "references": "",
    "subject": "Übungen Gruppe 2",
    "from": "Nora Beispiel <nora.beispiel@student.example.com>",
    "reply_to": "Nora Beispiel <nora.beispiel@student.example.com>",
    "to": f'Mia Muster <Mia.Muster@example.org>, "Muñoz Vega, Carmen" <{ME}>',
    "cc": f'"Test, Paul" <paul.test@student.example.com>, <{LOGIN}>',
    "date": "Mon, 16 Feb 2026 15:08:45 +0100",
    "body": "Hi Mia,\n\nich kann mich erinnern.\n\nGruss\nNora",
}


def test_reply_all_keeps_everyone_but_me():
    to, cc = reply_recipients(THREAD, [ME, LOGIN], reply_all=True)

    assert "nora.beispiel@student.example.com" in to
    assert "Mia.Muster@example.org" in to
    assert ME not in to
    assert "paul.test@student.example.com" in cc
    # The login is this same mailbox under its other name.
    assert LOGIN not in cc


def test_without_reply_all_only_the_sender_is_left():
    to, cc = reply_recipients(THREAD, [ME, LOGIN], reply_all=False)

    assert to == "Nora Beispiel <nora.beispiel@student.example.com>"
    assert cc == ""


def test_answering_my_own_mail_still_has_a_recipient():
    mine = dict(THREAD, **{"from": f"Carmen <{ME}>", "reply_to": f"Carmen <{ME}>",
                           "to": f"Carmen <{ME}>", "cc": ""})

    to, cc = reply_recipients(mine, [ME, LOGIN], reply_all=True)

    assert ME in to
    assert cc == ""


def test_an_explicit_recipient_replaces_the_whole_list():
    message = build_message(
        sender=ME,
        body="x",
        to="only@example.com",
        reply=THREAD,
        own_addresses=[ME, LOGIN],
    )

    assert message["To"] == "only@example.com"
    assert message["Cc"] is None


def test_outlook_style_quotes_with_a_header_block():
    message = build_message(
        sender=ME, body="Ja, das passt.", reply=THREAD,
        own_addresses=[ME, LOGIN], quote_style="outlook_de",
    )
    text = message_from_bytes(message.as_bytes()).get_payload(decode=True).decode("utf-8")

    assert text.startswith("Ja, das passt.")
    assert "Von: Nora Beispiel" in text
    assert "Gesendet: Montag, 16. Februar 2026 15:08:45" in text
    assert "Betreff: Übungen Gruppe 2" in text
    assert "Hi Mia," in text
    # The Outlook shape marks nothing, so no line is prefixed.
    assert not any(line.startswith(">") for line in text.splitlines())


def test_inline_style_still_quotes_with_markers():
    message = build_message(
        sender=ME, body="Ja, das passt.", reply=THREAD,
        own_addresses=[ME, LOGIN], quote_style="inline",
    )
    text = message_from_bytes(message.as_bytes()).get_payload(decode=True).decode("utf-8")

    assert "> Hi Mia," in text
    assert "Von: Nora" not in text


def test_long_date_speaks_the_language_of_the_mailbox():
    stamp = "Mon, 16 Feb 2026 15:08:45 +0100"

    assert long_date(stamp, "outlook_de") == "Montag, 16. Februar 2026 15:08:45"
    assert long_date(stamp, "outlook_en") == "Monday, February 16, 2026 15:08:45"
    assert long_date(stamp, "outlook_es") == "lunes, 16 de febrero de 2026 15:08:45"
    assert long_date("gestern", "outlook_de") == "gestern"


def test_a_name_with_a_comma_survives_decoding():
    """Encoded the way a mail server sends it."""
    raw = "=?utf-8?Q?Mu=C3=B1oz_Vega=2C_Carmen?= <carmen.munoz@student.example.com>"

    assert readable_addresses(raw) == (
        '"Muñoz Vega, Carmen" <carmen.munoz@student.example.com>'
    )


def test_two_recipients_stay_two():
    raw = (
        "=?utf-8?Q?Mu=C3=B1oz_Vega=2C_Carmen?= <a@example.org>, "
        "Mia Muster <b@example.org>"
    )

    to, _ = reply_recipients({"reply_to": "", "from": "", "to": raw, "cc": ""}, [], True)

    assert to.count("@") == 2


def test_a_sender_whose_name_holds_a_comma():
    """Some servers write the display name surname-first, comma and all."""
    from email.header import decode_header, make_header

    from providers.draft import one_address

    message = build_message(
        sender=one_address("Muñoz Vega, Carmen", ME),
        to="a@example.com",
        subject="s",
        body="b",
    )
    shown = str(make_header(decode_header(message_from_bytes(message.as_bytes())["From"])))

    assert shown == f"Muñoz Vega, Carmen <{ME}>"


def test_the_reply_prefix_follows_the_client():
    from providers.draft import reply_subject

    assert reply_subject("Zeitplan", "outlook_de") == "AW: Zeitplan"
    assert reply_subject("Zeitplan", "outlook_en") == "RE: Zeitplan"
    assert reply_subject("Zeitplan", "inline") == "Re: Zeitplan"
    # An answer to an answer keeps whatever prefix is already there.
    assert reply_subject("AW: Zeitplan", "inline") == "AW: Zeitplan"


def test_the_outlook_block_prints_names_without_addresses():
    message = build_message(
        sender=ME, body="Ja.", reply=THREAD,
        own_addresses=[ME, LOGIN], quote_style="outlook_de",
    )
    text = message_from_bytes(message.as_bytes()).get_payload(decode=True).decode("utf-8")

    assert "Von: Nora Beispiel" in text
    assert "nora.beispiel@student.example.com" not in text
    assert "An: Mia Muster, Muñoz Vega, Carmen" in text
    assert message["Subject"] == "AW: Übungen Gruppe 2"


def test_the_rule_sits_right_under_the_new_text():
    message = build_message(
        sender=ME, body="Ja.", reply=THREAD,
        own_addresses=[ME, LOGIN], quote_style="outlook_de",
    )
    lines = message.get_content().splitlines()

    assert lines[0] == "Ja."
    assert set(lines[1]) == {"_"}


def html_of(**kwargs):
    message = build_message(
        sender=ME, own_addresses=[ME, LOGIN], body_format="html", **kwargs
    )
    assert message.get_content_type() == "text/html"
    return message.get_content()


def test_html_draft_carries_the_markup_owa_uses():
    html = html_of(body="Ja, das passt.", reply=THREAD, quote_style="outlook_de")

    assert html.startswith("Ja, das passt.")
    assert "<hr>" in html
    assert "<b>Von:</b> Nora Beispiel" in html
    assert "<b>Gesendet:</b> Montag, 16. Februar 2026 15:08:45" in html
    assert "<b>Betreff:</b>" in html


def test_html_escapes_what_the_user_wrote():
    html = html_of(body="1 < 2 & 3 > 2", to="a@example.com", subject="s")

    assert "1 &lt; 2 &amp; 3 &gt; 2" in html
    assert "<script" not in html


def test_html_escapes_the_quoted_original_too():
    sneaky = dict(THREAD, body="<script>alert(1)</script> und ein & Zeichen")
    html = html_of(body="Ja.", reply=sneaky, quote_style="outlook_de")

    assert "&lt;script&gt;" in html
    assert "<script>" not in html


def test_line_breaks_become_br():
    html = html_of(body="Erste Zeile\nZweite Zeile", to="a@example.com", subject="s")

    assert "Erste Zeile<br>" in html


def test_plain_text_is_still_the_default():
    message = build_message(sender=ME, to="a@example.com", subject="s", body="Text")

    assert message.get_content_type() == "text/plain"
