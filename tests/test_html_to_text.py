"""Reducing an HTML mail to the words in it, for quoting."""

from __future__ import annotations

import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.draft import html_to_text  # noqa: E402

# What OWA stored when it took one of our own HTML drafts.
OWA_MAIL = """<html>
<head>
<meta http-equiv="Content-Type" content="text/html; charset=utf-8">
<style type="text/css" style="display:none;"><!-- P {margin-top:0;} --></style>
</head>
<body dir="ltr">
<div id="divtagdefaultwrapper" style="font-size:12pt;" dir="ltr">
Antwort zum Entwurf, jetzt in HTML.
<hr>
<b>Von:</b> Mun&#771;oz Vega, Carmen<br>
<b>Betreff:</b> Beispiel <br>
<br>
Este es un texto de ejemplo. <br>
Sin más contenido. </div>
</body>
</html>"""


def test_the_tags_are_gone_and_the_words_are_left():
    text = html_to_text(OWA_MAIL)

    assert "<" not in text
    assert ">" not in text
    assert "Antwort zum Entwurf, jetzt in HTML." in text
    # The mail writes the tilde as a combining character, so the name is
    # normalised before comparing rather than assumed to be precomposed.
    assert "Von: " + unicodedata.normalize("NFC", "Muñoz Vega, Carmen") in (
        unicodedata.normalize("NFC", text)
    )
    assert "Este es un texto de ejemplo." in text


def test_the_style_block_does_not_leak_as_text():
    text = html_to_text(OWA_MAIL)

    assert "margin-top" not in text
    assert "display:none" not in text


def test_br_ends_a_line():
    text = html_to_text("eins<br>zwei<br />drei")

    assert text == "eins\nzwei\ndrei"


def test_entities_come_back_as_characters():
    assert html_to_text("<p>Gr&uuml;&szlig;e &amp; Dank</p>") == "Grüße & Dank"


def test_an_escaped_tag_is_not_treated_as_one():
    """Unescaping before stripping would swallow this line whole."""
    assert html_to_text("<p>schreib &lt;script&gt; hin</p>") == "schreib <script> hin"


def test_a_script_block_is_dropped_entirely():
    text = html_to_text("<p>Hallo</p><script>alert(1)</script><p>Tschüss</p>")

    assert "alert" not in text
    assert [line for line in text.splitlines() if line] == ["Hallo", "Tschüss"]


def test_plain_text_passes_through_unharmed():
    assert html_to_text("kein Markup hier") == "kein Markup hier"


def test_a_source_newline_after_br_makes_one_line_not_two():
    """How OWA writes it: every line ends with <br> and a real newline."""
    text = html_to_text("eins<br>\nzwei<br>\ndrei")

    assert text == "eins\nzwei\ndrei"


def test_indentation_in_the_markup_disappears():
    text = html_to_text("<div>\n    <p>eingerueckt</p>\n</div>")

    assert text == "eingerueckt"
