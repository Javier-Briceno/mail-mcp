"""The message builder, checked without touching a mail server."""

from __future__ import annotations

import sys
from email import message_from_bytes, policy
from email.header import decode_header, make_header
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import providers.draft as draft  # noqa: E402
from providers.draft import (  # noqa: E402
    build_message,
    quote_intro_line,
    reply_notes,
    reply_references,
    reply_subject,
    summarize,
)

SENDER = "Carmen Muñoz <me@example.com>"


def parsed(message):
    """Round-trip through bytes, the way a mail server will read it."""
    return message_from_bytes(message.as_bytes())


def whole(message):
    """Read back with the modern API. get_body and iter_attachments live on
    EmailMessage, and message_from_bytes hands out the old class by default."""
    return message_from_bytes(message.as_bytes(), policy=policy.default)


def header(message, name):
    """Headers go out RFC 2047 encoded when they hold umlauts; read them back."""
    return str(make_header(decode_header(message[name])))


def test_plain_draft_carries_the_obvious_headers():
    message = parsed(
        build_message(
            sender=SENDER,
            to="someone@example.com",
            subject="Termin",
            body="Guten Tag,\n\nkurze Frage.\n",
        )
    )

    assert message["To"] == "someone@example.com"
    assert message["Subject"] == "Termin"
    assert message["In-Reply-To"] is None
    assert "kurze Frage" in message.get_payload(decode=True).decode("utf-8")


def test_umlauts_survive_the_round_trip():
    message = parsed(
        build_message(
            sender=SENDER,
            to="a@example.com",
            subject="Grüße",
            body="Entwürfe, Änderungen, größer.",
        )
    )

    assert header(message, "Subject") == "Grüße"
    body = message.get_payload(decode=True).decode(message.get_content_charset())
    assert "größer" in body


def test_reply_threads_on_the_headers_that_matter():
    message = parsed(
        build_message(
            sender=SENDER,
            body="Passt, danke.",
            reply={
                "message_id": "<abc@example.org>",
                "references": "<root@example.org>",
                "subject": "Raumänderung",
                "reply_to": "Prof <prof@example.org>",
            },
        )
    )

    assert message["In-Reply-To"] == "<abc@example.org>"
    assert message["References"] == "<root@example.org> <abc@example.org>"
    assert header(message, "Subject") == "Re: Raumänderung"
    assert message["To"] == "Prof <prof@example.org>"


def test_explicit_values_beat_the_reply_context():
    message = parsed(
        build_message(
            sender=SENDER,
            body="x",
            to="other@example.com",
            subject="Neues Thema",
            reply={
                "message_id": "<abc@example.com>",
                "references": "",
                "subject": "Altes Thema",
                "reply_to": "first@example.com",
            },
        )
    )

    assert message["To"] == "other@example.com"
    assert message["Subject"] == "Neues Thema"
    assert message["In-Reply-To"] == "<abc@example.com>"


@pytest.mark.parametrize(
    "subject, expected",
    [
        ("Rechnung", "Re: Rechnung"),
        ("Re: Rechnung", "Re: Rechnung"),
        ("AW: Rechnung", "AW: Rechnung"),
        ("", "Re:"),
    ],
)
def test_reply_subject_does_not_stack_prefixes(subject, expected):
    assert reply_subject(subject) == expected


def test_references_separated_by_commas_are_not_glued_together():
    """Some senders write them this way."""
    chain = "<a@example.com>,<b@example.com>"
    assert reply_references(chain, "<c@example.com>").split() == [
        "<a@example.com>",
        "<b@example.com>",
        "<c@example.com>",
    ]


def test_references_drop_repeats_and_keep_the_tail():
    chain = " ".join(f"<{n}@example.com>" for n in range(30))
    result = reply_references(chain, "<29@example.com>").split()

    assert len(result) == 20
    assert result[-1] == "<29@example.com>"


def test_several_recipients_and_cc():
    message = parsed(
        build_message(
            sender=SENDER,
            to=["a@example.com", "Bee <b@example.com>"],
            cc="c@example.com",
            subject="s",
            body="b",
        )
    )

    assert message["To"] == "a@example.com, Bee <b@example.com>"
    assert message["Cc"] == "c@example.com"


@pytest.mark.parametrize(
    "kwargs, complaint",
    [
        ({"to": "a@example.com", "body": "   "}, "body"),
        ({"to": "a@example.com", "body": ""}, "body"),
        ({"to": "", "body": "text"}, "recipient"),
        ({"to": "not-an-address", "body": "text"}, "email address"),
    ],
)
def test_a_draft_that_cannot_be_right_is_refused(kwargs, complaint):
    with pytest.raises(ValueError, match=complaint):
        build_message(sender=SENDER, subject="s", **kwargs)


ORIGINAL = {
    "message_id": "<abc@example.org>",
    "references": "",
    "subject": "Zeitplan",
    "reply_to": "Nora Beispiel <nora@example.org>",
    "date": "Mon, 9 Feb 2026 10:35:36 +0100",
    "body": "Hallo Carmen,\n\nhast du den Plan schon?\n\nGruss\nNora",
}


def body_of(message):
    return parsed(message).get_payload(decode=True).decode("utf-8")


def test_a_reply_quotes_the_message_it_answers():
    text = body_of(
        build_message(
            sender=SENDER,
            body="Ja, ich schicke ihn heute.",
            reply=ORIGINAL,
            quote_intro="Am {date} schrieb {sender}:",
        )
    )

    assert text.startswith("Ja, ich schicke ihn heute.")
    assert "Am 09.02.2026 10:35 schrieb Nora Beispiel:" in text
    assert "> Hallo Carmen," in text
    assert "> hast du den Plan schon?" in text
    # Empty lines keep their marker but no trailing space.
    assert "> \n" not in text


def test_the_quote_can_be_turned_off():
    text = body_of(
        build_message(sender=SENDER, body="Kurz und ohne Zitat.", reply=ORIGINAL, quote=False)
    )

    assert text.strip() == "Kurz und ohne Zitat."


def test_a_new_mail_is_never_quoted():
    text = body_of(
        build_message(sender=SENDER, to="a@example.com", subject="s", body="Nur Text.")
    )

    assert ">" not in text


def test_an_intro_written_out_in_full_is_left_alone():
    assert (
        quote_intro_line("El lunes escribio Nora:", ORIGINAL["date"], ORIGINAL["reply_to"])
        == "El lunes escribio Nora:"
    )


def test_an_unparseable_date_is_shown_as_it_came():
    line = quote_intro_line("On {date}, {sender} wrote:", "gestern", "a@example.com")

    assert line == "On gestern, a@example.com wrote:"


def test_a_very_long_original_is_cut():
    long_reply = dict(ORIGINAL, body="x" * 40_000)
    text = body_of(build_message(sender=SENDER, body="Kurz.", reply=long_reply))

    assert "[...]" in text
    assert len(text) < 15_000


def test_every_draft_can_be_pointed_at():
    """Without a Message-ID the next reply to this thread has nothing to name.

    That is how a draft written here ends up outside the conversation it
    answers: the reply after it reads an empty header and starts over.
    """
    message = parsed(build_message(sender=SENDER, to="her@example.com", body="Hallo"))

    assert message["Message-ID"].startswith("<")
    assert message["Message-ID"].endswith("@example.com>")


def test_the_subject_keeps_the_spacing_it_arrived_with():
    """The sender wrote that doubled space, and a reply is not the place to
    correct their subject line."""
    assert reply_subject("Sizes 4 and 8  - quote") == "Re: Sizes 4 and 8  - quote"


SHARED = {
    "message_id": "<one@example.net>",
    "subject": "Quote request",
    "from": "Kim Sample <kim@example.net>",
    # A pattern seen with shared team mailboxes: one person's name over another
    # person's address.
    "reply_to": "Kim Sample <sales@example.net>",
    "to": "me@example.com",
    "cc": "",
    "date": "Tue, 10 Feb 2026 19:59:54 +0800",
    "body": "Please see attached.",
}


def test_a_reply_says_which_message_it_answers():
    notes = reply_notes(SHARED, explicit_to=False)

    assert notes["answering"]["from"] == "Kim Sample <kim@example.net>"
    assert notes["answering"]["date"] == "Tue, 10 Feb 2026 19:59:54 +0800"


def test_a_reply_to_header_pointing_elsewhere_is_reported():
    notes = reply_notes(SHARED, explicit_to=False)

    assert "sales@example.net" in notes["recipients_from"]
    assert "kim@example.net" in notes["check"]


def test_a_recipient_given_by_hand_needs_no_warning():
    notes = reply_notes(SHARED, explicit_to=True)

    assert notes["recipients_from"] == "the to given in this call"
    assert "check" not in notes


def test_a_new_mail_reports_nothing_about_a_reply():
    assert reply_notes(None, explicit_to=True) == {}


def report(tmp_path):
    """A small PDF-by-name, which is all the type guess looks at."""
    file = tmp_path / "Project addendum.pdf"
    file.write_bytes(b"%PDF-1.4 not really one")
    return file


def test_an_attached_file_arrives_whole(tmp_path):
    message = whole(
        build_message(
            sender=SENDER,
            to="her@example.com",
            body="Attached.",
            attachments=[str(report(tmp_path))],
        )
    )

    assert message.is_multipart()
    part = list(message.iter_attachments())[0]
    assert part.get_filename() == "Project addendum.pdf"
    assert part.get_content_type() == "application/pdf"
    assert part.get_payload(decode=True) == b"%PDF-1.4 not really one"


def test_the_text_is_still_the_body_next_to_a_file(tmp_path):
    """multipart/mixed, not alternative: the file sits beside the text rather
    than standing in for it."""
    message = whole(
        build_message(
            sender=SENDER,
            to="her@example.com",
            body="Attached.",
            attachments=[str(report(tmp_path))],
        )
    )

    assert message.get_content_type() == "multipart/mixed"
    assert message.get_body(preferencelist=("plain",)).get_content().strip() == "Attached."


def test_a_draft_with_a_file_says_what_went_in(tmp_path):
    summary = summarize(
        build_message(
            sender=SENDER,
            to="her@example.com",
            body="Attached.",
            attachments=[str(report(tmp_path))],
        )
    )

    assert summary["attached"] == [{"filename": "Project addendum.pdf", "bytes": 23}]
    assert summary["body_lines"] == 1


def test_a_draft_without_files_says_nothing_about_them():
    summary = summarize(build_message(sender=SENDER, to="her@example.com", body="Hallo"))

    assert "attached" not in summary


def test_a_file_that_is_not_there_stops_the_draft(tmp_path):
    with pytest.raises(ValueError, match="no file at"):
        build_message(
            sender=SENDER,
            to="her@example.com",
            body="Attached.",
            attachments=[str(tmp_path / "never-written.pdf")],
        )


def test_a_folder_is_not_a_file(tmp_path):
    with pytest.raises(ValueError, match="is a folder"):
        build_message(
            sender=SENDER, to="her@example.com", body="x", attachments=[str(tmp_path)]
        )


def test_a_file_too_big_for_one_mail_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(draft, "ATTACHMENT_LIMIT", 10)

    with pytest.raises(ValueError, match="limit for one attachment"):
        build_message(
            sender=SENDER,
            to="her@example.com",
            body="x",
            attachments=[str(report(tmp_path))],
        )


def test_several_files_are_weighed_together(tmp_path, monkeypatch):
    """Each one small enough, all of them together too much."""
    monkeypatch.setattr(draft, "ATTACHED_LIMIT", 30)
    second = tmp_path / "second.pdf"
    second.write_bytes(b"%PDF-1.4 also not one")

    with pytest.raises(ValueError, match="limit for one message"):
        build_message(
            sender=SENDER,
            to="her@example.com",
            body="x",
            attachments=[str(report(tmp_path)), str(second)],
        )
