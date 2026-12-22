"""Finding a folder by whatever name the caller happened to use.

The LIST responses below follow the layout of two different kinds of server,
with invented custom folders. They are the reason the matching is not a simple
lookup: one separates with '/', the other with '.', one spells Drafts
'Entw&APw-rfe' and the other keeps a Junk folder that carries no \\Junk flag.
"""

from __future__ import annotations

import sys
from contextlib import nullcontext
from datetime import datetime, timezone
from email import message_from_string
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.base import folder_key  # noqa: E402
from providers.gmail import GmailProvider  # noqa: E402
from providers.imap import (  # noqa: E402
    ImapProvider,
    _is_mail,
    _leaf,
    _placed_id,
    _split_hits,
    _when,
)

EXCHANGE = [
    b'(\\HasNoChildren) "/" Aufgaben',
    b'(\\HasNoChildren) "/" "Project Export 05.01.26"',
    b'(\\HasNoChildren \\Drafts) "/" Entw&APw-rfe',
    b'(\\HasNoChildren \\Trash) "/" "Gel&APY-schte Elemente"',
    b'(\\HasNoChildren \\Sent) "/" "Gesendete Elemente"',
    b'(\\HasNoChildren \\Junk) "/" Junk-E-Mail',
    b'(\\HasChildren) "/" Kalender',
    b'(\\HasNoChildren) "/" Kalender/Geburtstage',
    b'(\\Marked \\HasNoChildren) "/" INBOX',
]

DOTTED = [
    b'(\\HasChildren) "." INBOX',
    b'(\\HasNoChildren \\Archive) "." INBOX.Archive',
    b'(\\HasNoChildren) "." INBOX.Junk',
    b'(\\HasNoChildren \\Drafts) "." INBOX.Drafts',
    b'(\\HasNoChildren \\Marked \\Trash) "." INBOX.Trash',
    b'(\\HasNoChildren \\Sent) "." INBOX.Sent',
    b'(\\HasNoChildren \\Junk) "." INBOX.spam',
]


class FakeImap:
    """Answers LIST and nothing else. Every test here stops before SELECT."""

    def __init__(self, listing):
        self.listing = listing

    def list(self):
        return "OK", self.listing


def provider(listing, folder="INBOX"):
    """An ImapProvider without a server behind it.

    __init__ reads accounts.json and the keyring, neither of which belongs in
    a test, so the two attributes the folder code touches are set directly.
    """
    mailbox = object.__new__(ImapProvider)
    mailbox.folder = folder
    mailbox.host = "example.test"
    return mailbox, FakeImap(listing)


@pytest.mark.parametrize(
    "wanted, expected",
    [
        ("sent", "Gesendete Elemente"),
        ("Sent", "Gesendete Elemente"),
        ("enviados", "Gesendete Elemente"),
        ("Gesendete Elemente", "Gesendete Elemente"),
        ("drafts", "Entw&APw-rfe"),
        ("Entwürfe", "Entw&APw-rfe"),
        ("Entw&APw-rfe", "Entw&APw-rfe"),
        ("papelera", "Gel&APY-schte Elemente"),
        ("spam", "Junk-E-Mail"),
        ("Project Export 05.01.26", "Project Export 05.01.26"),
        ("Kalender/Geburtstage", "Kalender/Geburtstage"),
        ("Geburtstage", "Kalender/Geburtstage"),
    ],
)
def test_exchange_folders_answer_to_every_reasonable_name(wanted, expected):
    mailbox, conn = provider(EXCHANGE)

    assert mailbox._resolve_folder(conn, wanted) == expected


@pytest.mark.parametrize(
    "wanted, expected",
    [
        ("sent", "INBOX.Sent"),
        ("INBOX.Sent", "INBOX.Sent"),
        ("Gesendete Elemente", "INBOX.Sent"),
        ("drafts", "INBOX.Drafts"),
        ("trash", "INBOX.Trash"),
        ("archive", "INBOX.Archive"),
    ],
)
def test_dot_separated_folders_answer_to_every_reasonable_name(wanted, expected):
    mailbox, conn = provider(DOTTED)

    assert mailbox._resolve_folder(conn, wanted) == expected


def test_a_folder_named_junk_wins_over_the_one_flagged_junk():
    """This server has both. Asking for 'Junk' by name must not hand back spam."""
    mailbox, conn = provider(DOTTED)

    assert mailbox._resolve_folder(conn, "Junk") == "INBOX.Junk"
    assert mailbox._resolve_folder(conn, "spam") == "INBOX.spam"


def test_no_folder_asked_for_means_the_configured_one():
    mailbox, conn = provider(EXCHANGE, folder="INBOX")

    assert mailbox._resolve_folder(conn, "") == "INBOX"
    assert mailbox._resolve_folder(conn, "   ") == "INBOX"


def test_an_unknown_folder_names_the_ones_that_exist():
    mailbox, conn = provider(EXCHANGE)

    with pytest.raises(RuntimeError) as failure:
        mailbox._resolve_folder(conn, "Posteingang von 2019")

    # The caller has to be able to fix the call from the error alone.
    assert "Gesendete Elemente" in str(failure.value)
    assert "Entwürfe" in str(failure.value)


def test_a_plain_search_skips_what_was_deleted_or_never_wanted():
    mailbox, conn = provider(EXCHANGE)

    swept = mailbox._searchable_folders(conn)

    assert "Gesendete Elemente" in swept
    assert "Entw&APw-rfe" in swept
    assert "Gel&APY-schte Elemente" not in swept
    assert "Junk-E-Mail" not in swept


def test_junk_without_a_flag_is_still_skipped():
    """This INBOX.Junk carries no flag; only its name gives it away."""
    mailbox, conn = provider(DOTTED)

    swept = mailbox._searchable_folders(conn)

    assert "INBOX.Junk" not in swept
    assert "INBOX.spam" not in swept
    assert "INBOX.Sent" in swept


def test_reading_one_thread_reaches_even_the_trash():
    mailbox, conn = provider(DOTTED)

    everywhere = mailbox._searchable_folders(conn, everywhere=True)

    assert "INBOX.Trash" in everywhere
    assert "INBOX.spam" in everywhere


ALLOWED = ["INBOX", "INBOX.Sent", "INBOX.Drafts"]


def test_a_thread_is_read_without_its_deleted_parts():
    hits = {"INBOX": [b"1", b"2"], "INBOX.Sent": [b"7"], "INBOX.Trash": [b"3", b"4"]}

    targets, elsewhere = _split_hits(hits, ALLOWED)

    assert targets == ["INBOX", "INBOX.Sent"]
    assert elsewhere == 2


def test_nothing_is_left_out_quietly():
    """The count is what the answer reports back, so a thread cannot lose a
    reply without saying so."""
    hits = {"INBOX": [b"1"]}

    assert _split_hits(hits, ALLOWED)[1] == 0


def test_a_thread_thrown_away_whole_is_still_read():
    """Every part of it is in the Trash. Hiding all of them would answer an id
    that plainly exists with an empty conversation."""
    hits = {"INBOX.Trash": [b"3", b"4"]}

    targets, elsewhere = _split_hits(hits, ALLOWED)

    assert targets == ["INBOX.Trash"]
    assert elsewhere == 0


def test_asking_for_the_trash_gets_only_the_trash():
    hits = {"INBOX": [b"1"], "INBOX.Trash": [b"3"]}

    targets, elsewhere = _split_hits(hits, ["INBOX.Trash"])

    assert targets == ["INBOX.Trash"]
    assert elsewhere == 1


# The notice Exchange returns from a calendar folder for entries it refuses
# to serve over IMAP.
EXCHANGE_STUB = message_from_string(
    "From: Microsoft Exchange Server 2010\r\n"
    "To: u123456 <carmen.munoz@student.example.com>\r\n"
    "Subject: Retrieval using the IMAP4 protocol failed for the following"
    " message:\r\n 4\r\n\r\n"
)

REAL_MAIL = message_from_string(
    "Date: Wed, 11 Feb 2026 13:30:02 +0100\r\n"
    "From: Mailing List <list@example.org>\r\n"
    "Message-ID: <abc@example.org>\r\n"
    "Subject: Reminder\r\n\r\n"
)


def test_an_item_the_server_could_not_serve_is_not_a_result():
    """Exchange's Kalender and Kontakte are swept like any other folder, and
    what comes back from them is an error notice wearing a mail's headers."""
    assert not _is_mail(EXCHANGE_STUB)
    assert _is_mail(REAL_MAIL)


def test_a_draft_written_here_is_still_mail():
    """create_draft sets a Date but leaves Message-ID to whatever sends it, so
    the rule has to accept either one rather than demand both."""
    ours = message_from_string("Date: Wed, 11 Feb 2026 13:30:02 +0100\r\n\r\n")

    assert _is_mail(ours)


def test_the_leaf_is_the_folders_own_name():
    assert _leaf("INBOX.Sent") == "Sent"
    assert _leaf("Kalender/Geburtstage") == "Geburtstage"
    assert _leaf("Entw&APw-rfe") == "Entwürfe"
    assert _leaf("INBOX") == "INBOX"


def test_aliases_are_the_same_words_for_both_providers():
    assert folder_key("Gesendete Elemente") == "sent"
    assert folder_key("ENVIADOS") == "sent"
    assert folder_key("borradores") == "drafts"
    assert folder_key("Project Export 05.01.26") == ""


def dated(value):
    return message_from_string(f"Date: {value}\r\n\r\nbody")


def test_threads_sort_by_date_because_uids_are_per_folder():
    """A UID only orders arrivals inside the folder that issued it, so the
    message in Sent and the one in INBOX can only be compared by their Date."""
    older = _when(dated("Tue, 10 Feb 2026 14:06:08 +0530"))
    newer = _when(dated("Wed, 11 Feb 2026 20:49:46 +0800"))

    assert older < newer


def test_a_date_without_an_offset_is_read_as_utc():
    assert _when(dated("Tue, 10 Feb 2026 14:06:08")).tzinfo is not None


@pytest.mark.parametrize("broken", ["", "yesterday", "32 Foo 2026"])
def test_a_broken_date_sorts_oldest_instead_of_raising(broken):
    """Mail arrives with headers no standard allows. One of them must not be
    able to bring down a search that touched sixteen folders."""
    assert _when(dated(broken)) == datetime.min.replace(tzinfo=timezone.utc)


GMAIL_LABELS = [
    {"id": "INBOX", "name": "INBOX", "type": "system"},
    {"id": "SENT", "name": "SENT", "type": "system"},
    {"id": "DRAFT", "name": "DRAFT", "type": "system"},
    {"id": "SPAM", "name": "SPAM", "type": "system"},
    {"id": "TRASH", "name": "TRASH", "type": "system"},
    {"id": "UNREAD", "name": "UNREAD", "type": "system"},
    {"id": "YELLOW_STAR", "name": "YELLOW_STAR", "type": "system"},
    {"id": "CATEGORY_PROMOTIONS", "name": "CATEGORY_PROMOTIONS", "type": "system"},
    {"id": "Label_1234567890123456789", "name": "Receipts", "type": "user"},
]


def gmail():
    mailbox = object.__new__(GmailProvider)
    mailbox._label_cache = GMAIL_LABELS
    return mailbox


@pytest.mark.parametrize(
    "wanted, expected",
    [
        ("sent", "SENT"),
        ("enviados", "SENT"),
        ("Gesendete Elemente", "SENT"),
        ("drafts", "DRAFT"),
        ("papelera", "TRASH"),
        ("Receipts", "Label_1234567890123456789"),
        ("Label_1234567890123456789", "Label_1234567890123456789"),
    ],
)
def test_gmail_answers_to_the_same_names_as_imap(wanted, expected):
    assert gmail()._resolve_label(wanted) == expected


def test_gmail_says_what_archive_means_there_instead_of_failing_blankly():
    with pytest.raises(RuntimeError) as failure:
        gmail()._resolve_label("archive")

    assert "-in:inbox" in str(failure.value)


def test_only_labels_that_are_places_say_where_a_thread_is():
    """Gmail files read state, star colour and category as labels too. A
    thread reported as living in 'UNREAD' would be answering nothing."""
    places = gmail()._places()

    assert set(places) == {
        "INBOX",
        "SENT",
        "DRAFT",
        "SPAM",
        "TRASH",
        "Label_1234567890123456789",
    }


def test_a_reply_answers_none_of_the_three_folders_that_are_not_waiting():
    """A draft written here carries the References of the mail it answers.

    It is found by the same search and, written today, it is the newest
    message in the thread. Answering it would quote text that was never sent.
    What is in Trash was thrown away and what is in Spam was never wanted.
    """
    mailbox, conn = provider(DOTTED)

    answerable = mailbox._searchable_folders(conn, without=("drafts",))

    assert "INBOX.Drafts" not in answerable
    assert "INBOX.Trash" not in answerable
    assert "INBOX.spam" not in answerable
    assert "INBOX.Sent" in answerable
    assert "INBOX.Archive" in answerable


def test_drafts_are_left_out_by_name_as_well_as_by_flag():
    mailbox, conn = provider(EXCHANGE)

    answerable = mailbox._searchable_folders(conn, without=("drafts",))

    assert "Entw&APw-rfe" not in answerable


@pytest.mark.parametrize(
    "thread_id, expected",
    [
        ("INBOX.Trash:11", ("INBOX.Trash", "11")),
        ("Gesendete Elemente:4", ("Gesendete Elemente", "4")),
        # A Message-ID holds an '@' and no folder ever does, but one with a
        # colon in it must still not be read as a place.
        ("3f9a0b22@example.com", ("", "")),
        ("odd:id@example.com", ("", "")),
        ("11", ("", "")),
    ],
)
def test_an_id_naming_a_folder_and_a_uid_is_read_as_one(thread_id, expected):
    assert _placed_id(thread_id) == expected


def test_a_folder_that_is_not_there_is_not_an_error_when_the_id_may_be_a_header():
    """'odd:2' looks like a place until the server says it has no such folder."""
    mailbox, conn = provider(DOTTED)

    assert mailbox._resolve_quietly(conn, "odd") == ""
    assert mailbox._resolve_quietly(conn, "papelera") == "INBOX.Trash"


class FakeDraftFetch(FakeImap):
    """LIST, plus one UID FETCH answering with the flags it was built with."""

    def __init__(self, listing, flags):
        super().__init__(listing)
        self.flags = flags

    def uid(self, command, *args):
        head = b"1 (FLAGS (" + self.flags + b") BODY[HEADER.FIELDS (SUBJECT)]"
        return "OK", [(head, b"Subject: eine Frage"), b")"]


def test_a_message_the_server_calls_a_draft_can_be_removed():
    mailbox, _ = provider(DOTTED)
    conn = FakeDraftFetch(DOTTED, rb"\Seen \Draft")

    flags, headers = mailbox._draft_at(conn, "24", "INBOX.Drafts")

    assert "Draft" in flags
    assert headers["Subject"] == "eine Frage"


def test_real_mail_is_refused_even_when_it_sits_in_drafts():
    """The id is a number and nothing more. Without this check a wrong one
    would move somebody's mail to the trash."""
    mailbox, _ = provider(DOTTED)
    conn = FakeDraftFetch(DOTTED, rb"\Seen")

    with pytest.raises(ValueError, match="is not a draft"):
        mailbox._draft_at(conn, "24", "INBOX.Drafts")


@pytest.mark.parametrize("bad", ["no-soy-un-id", "", "INBOX.Drafts:", "23a"])
def test_an_id_that_is_not_a_uid_never_reaches_the_server(bad):
    """The check happens before the connection, so a typo costs no round trip
    and cannot select anything."""
    mailbox, _ = provider(DOTTED)

    with pytest.raises(ValueError, match="is not a draft id"):
        mailbox.delete_draft(bad)


@pytest.mark.parametrize("named", ["INBOX.Sent:24", "Does not exist:24"])
def test_a_draft_id_naming_another_folder_is_refused(named, monkeypatch):
    """The same number can belong to an unrelated draft."""
    mailbox, conn = provider(DOTTED)
    mailbox.drafts_folder = ""
    monkeypatch.setattr(mailbox, "_connection", lambda: nullcontext(conn))

    with pytest.raises(ValueError, match="Only drafts are deleted here"):
        mailbox.delete_draft(named)
