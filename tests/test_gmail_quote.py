"""A Gmail reply quoted the way Gmail itself quotes.

Gmail folds a quote away behind its '...' only when it recognises it, and it
recognises its own markup: a div of class gmail_quote holding the attribution
line (gmail_attr) and a blockquote of class gmail_quote. A plain-text draft
has a '>' before each line, which Gmail shows in full, and which it also wraps hard
at about 70 characters when the draft is sent.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.draft import build_message  # noqa: E402

ME = "me@example.com"
REPLY = {
    "message_id": "<abc@example.com>",
    "references": "",
    "subject": "Termin",
    "from": "Jule Probe <j.probe@example.org>",
    "reply_to": "Jule Probe <j.probe@example.org>",
    "to": ME,
    "cc": "",
    "date": "Fri, 20 Feb 2026 10:58:00 +0100",
    "body": "Guten Tag,\npasst Ihnen der Dienstag?",
    "body_html": "<html><body><div>Guten Tag,</div><div>passt Ihnen der Dienstag?</div></body></html>",
}


def gmail_reply(**extra):
    return build_message(
        sender=ME,
        body="Hallo Frau Probe,\nja, Dienstag passt.",
        reply=REPLY,
        quote_style="inline",
        body_format="html",
        own_addresses=[ME],
        **extra,
    )


def test_the_quote_carries_the_markup_gmail_folds_away():
    html = gmail_reply().get_content()

    assert '<div class="gmail_quote gmail_quote_container">' in html
    assert '<div dir="ltr" class="gmail_attr">' in html
    assert '<blockquote class="gmail_quote"' in html
    assert "<div>passt Ihnen der Dienstag?</div>" in html


def test_the_new_text_comes_first_and_keeps_its_lines():
    html = gmail_reply().get_content()

    assert html.index("Dienstag passt.") < html.index("gmail_quote")
    assert "Hallo Frau Probe,<br>" in html
    assert "&gt;" not in html.split("gmail_quote")[0]


def test_the_attribution_names_the_author_not_the_reply_to():
    answered = dict(REPLY, reply_to="Team <team@example.com>")
    html = build_message(
        sender=ME,
        body="Danke.",
        reply=answered,
        quote_style="inline",
        body_format="html",
        own_addresses=[ME],
    ).get_content()

    attribution = html.split('class="gmail_attr">')[1].split("</div>")[0]
    assert "Jule Probe" in attribution
    assert "Team" not in attribution


def test_the_draft_is_one_html_part():
    message = gmail_reply()

    assert message.get_content_type() == "text/html"
    assert not message.is_multipart()
