"""Quoting an HTML mail inside an HTML draft, markup and all."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.draft import HTML_QUOTE_LIMIT, build_message, html_fragment  # noqa: E402

ME = "carmen.munoz@student.example.com"

# A reply written by OWA: it carries a quote of its own, with a rule and
# bold labels that should survive into the next reply.
OWA_REPLY = """<html>
<head>
<meta http-equiv="Content-Type" content="text/html; charset=utf-8">
<style type="text/css" style="display:none;"><!-- P {margin-top:0;} --></style>
</head>
<body dir="ltr">
<div id="divtagdefaultwrapper" dir="ltr">
Antwort zum Entwurf.
<hr>
<b>Von:</b> Nora Beispiel<br>
<b>Betreff:</b> Zeitplan<br>
<br>
Hast du den Plan schon?</div>
</body>
</html>"""

THREAD = {
    "message_id": "<abc@example.org>",
    "references": "",
    "subject": "Zeitplan",
    "from": f"Carmen <{ME}>",
    "reply_to": f"Carmen <{ME}>",
    "to": f"Carmen <{ME}>",
    "cc": "",
    "date": "Wed, 18 Feb 2026 00:05:11 +0100",
    "body": "Antwort zum Entwurf.\nVon: Nora Beispiel\nHast du den Plan schon?",
    "body_html": OWA_REPLY,
}


def draft_html(reply):
    message = build_message(
        sender=ME,
        body="Vierter Durchgang.",
        reply=reply,
        own_addresses=[ME],
        quote_style="outlook_de",
        body_format="html",
    )
    return message.get_content()


def test_the_document_wrapper_is_stripped():
    fragment = html_fragment(OWA_REPLY)

    assert "<html" not in fragment
    assert "<head" not in fragment
    assert "<body" not in fragment
    assert "<meta" not in fragment


def test_the_style_block_cannot_leak_into_the_draft():
    fragment = html_fragment(OWA_REPLY)

    assert "<style" not in fragment
    assert "margin-top" not in fragment


def test_a_script_is_removed_before_anything_is_embedded():
    fragment = html_fragment("<body><p>Hallo</p><script>alert(1)</script></body>")

    assert "script" not in fragment
    assert "alert" not in fragment


def test_the_nested_quote_keeps_its_rule_and_its_bold():
    html = draft_html(THREAD)

    # Our own block, then the one the quoted mail brought with it.
    assert html.count("<hr>") == 2
    assert "<b>Von:</b> Nora Beispiel" in html
    assert "Hast du den Plan schon?" in html


def test_without_an_html_part_the_text_is_escaped_as_before():
    plain = dict(THREAD, body_html="", body="1 < 2")
    html = draft_html(plain)

    assert html.count("<hr>") == 1
    assert "1 &lt; 2" in html


def test_markup_too_big_to_embed_falls_back_to_text():
    huge = dict(THREAD, body_html="<body>" + "<p>x</p>" * HTML_QUOTE_LIMIT + "</body>")
    html = draft_html(huge)

    assert html.count("<hr>") == 1
    assert "Antwort zum Entwurf." in html
