"""Finding the replies of a conversation that the server's own search misses.

Some Exchange servers answer SEARCH HEADER MESSAGE-ID reliably, but a search on
References or In-Reply-To skips replies that carry the id. The fake below
behaves the same way, so the test does not depend on why it does. The thread
in it is invented.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from email import message_from_string
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers import imap  # noqa: E402
from providers.imap import ImapProvider, _belongs, _criteria, _imap_date  # noqa: E402

ROOT = "CAExample+w=1aB2@mail.example.com"

SENT = {
    b"11": (
        f"Message-ID: <a@student.example.com>\r\n"
        f"Date: Tue, 3 Feb 2026 18:12:05 +0100\r\n"
        f"References: <{ROOT}>\r\nIn-Reply-To: <{ROOT}>\r\n\r\n"
    ),
    b"12": (
        "Message-ID: <other@student.example.com>\r\n"
        "Date: Tue, 3 Feb 2026 19:00:00 +0100\r\n"
        "References: <somewhere-else@example.com>\r\n\r\n"
    ),
    b"15": (
        f"Message-ID: <b@student.example.com>\r\n"
        f"Date: Thu, 5 Feb 2026 09:41:30 +0100\r\n"
        f"References: <{ROOT}>\r\n <a@student.example.com>\r\n\r\n"
    ),
}


class FakeExchange:
    """One selected folder. Its References search only ever finds UID 407."""

    def uid(self, command, *args):
        if command == "SEARCH":
            criteria = args[1:]
            if criteria[0] == "SINCE":
                return "OK", [b" ".join(SENT)]
            return "OK", [b"15"]
        uids = args[0].split(b",")
        return "OK", [
            (b"%s (UID %s BODY[HEADER.FIELDS (...)]" % (u, u), SENT[u].encode())
            for u in uids
        ]


def mailbox():
    return object.__new__(ImapProvider)


def test_the_server_search_alone_misses_the_earlier_reply():
    assert mailbox()._thread_uids(FakeExchange(), ROOT) == [b"15"]


def test_replies_after_the_start_are_compared_here():
    since = datetime(2026, 2, 3, 9, 0, tzinfo=timezone.utc)

    found = mailbox()._thread_uids(FakeExchange(), ROOT, since)

    assert sorted(found) == [b"11", b"15"]


def test_a_reply_is_recognised_by_references_or_in_reply_to():
    reply = message_from_string(f"In-Reply-To: <{ROOT}>\r\n\r\n")
    start = message_from_string(f"Message-ID: <{ROOT}>\r\n\r\n")
    stranger = message_from_string(f"References: <x{ROOT}>\r\n\r\n")

    assert _belongs(reply, ROOT)
    assert _belongs(start, ROOT)
    assert not _belongs(stranger, ROOT)


def test_imap_dates_do_not_follow_the_locale():
    assert _imap_date(datetime(2026, 3, 5)) == "5-Mar-2026"


def test_newer_than_uses_the_same_date_format(monkeypatch):
    monkeypatch.setattr(imap, "_imap_date", lambda moment: "5-Mar-2026")

    assert _criteria("newer_than:7d") == ["SINCE", "5-Mar-2026"]
