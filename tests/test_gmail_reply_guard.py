"""Gmail reaches only one draft per conversation, so a second one is refused.

Made with a stub instead of a real mailbox: the rule is about what Gmail's web
client can display, which no live call would tell us anyway.
"""

from __future__ import annotations

import sys
from base64 import urlsafe_b64encode
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.gmail import GmailProvider  # noqa: E402


def message(name, *, draft=False, subject="Termin"):
    return {
        "id": name,
        "labelIds": ["DRAFT"] if draft else ["INBOX"],
        "payload": {
            "mimeType": "text/plain",
            "body": {"data": urlsafe_b64encode(f"Text von {name}".encode()).decode()},
            "headers": [
                {"name": "Message-ID", "value": f"<{name}@example.com>"},
                {"name": "Subject", "value": subject},
                {"name": "From", "value": "Wer Auch Immer <other@example.com>"},
                {"name": "Date", "value": "Mon, 9 Feb 2026 10:35:36 +0100"},
            ],
        },
    }


def provider_for(*messages):
    """A GmailProvider whose only live part is the thread it is given.

    The real code asks twice: the thread in metadata form to see which
    messages are drafts, then the one message it answers in full, for the
    text to quote.
    """
    thread = {"messages": list(messages)}

    class Api:
        wanted = ""
        asked_for = ""

        def users(self):
            return self

        def threads(self):
            self.wanted = "thread"
            return self

        def messages(self):
            self.wanted = "message"
            return self

        def get(self, **kwargs):
            self.asked_for = kwargs.get("id", "")
            return self

        def execute(self, num_retries=0):
            if self.wanted == "thread":
                return thread
            return next(m for m in messages if m["id"] == self.asked_for)

    provider = GmailProvider.__new__(GmailProvider)
    provider.api = Api()
    return provider


def test_context_comes_from_the_newest_real_message():
    context = provider_for(message("a"), message("b"))._reply_context("t1")

    assert context["message_id"] == "<b@example.com>"
    assert context["reply_to"] == "Wer Auch Immer <other@example.com>"
    assert context["subject"] == "Termin"
    assert context["body"] == "Text von b"
    assert context["date"] == "Mon, 9 Feb 2026 10:35:36 +0100"


def test_a_thread_that_already_has_a_draft_is_refused():
    provider = provider_for(message("a"), message("d", draft=True))

    with pytest.raises(RuntimeError, match="already has a draft"):
        provider._reply_context("t1")


def test_a_thread_of_nothing_but_drafts_is_refused():
    provider = provider_for(message("d", draft=True))

    with pytest.raises(RuntimeError, match="only drafts"):
        provider._reply_context("t1")


def test_an_empty_thread_is_refused():
    with pytest.raises(RuntimeError, match="no messages"):
        provider_for()._reply_context("t1")
