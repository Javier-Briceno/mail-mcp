"""A Gmail read over a connection that was closed while the server sat idle."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from googleapiclient.discovery import build

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.gmail import GmailProvider  # noqa: E402


class Response(dict):
    status = 200
    reason = "OK"


class DropsFirst:
    def __init__(self) -> None:
        self.attempts = 0

    def request(self, uri, method="GET", body=None, headers=None, **kwargs):
        self.attempts += 1
        if self.attempts == 1:
            raise ConnectionResetError(10054, "closed by the remote host")
        profile = {"emailAddress": "me@example.com", "messagesTotal": 1}
        return Response(status="200"), json.dumps(profile).encode()


def test_a_read_over_a_dropped_connection_is_tried_again(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    http = DropsFirst()
    mailbox = GmailProvider.__new__(GmailProvider)
    mailbox.api = build("gmail", "v1", http=http, static_discovery=True)
    mailbox._address = None

    assert mailbox.address() == "me@example.com"
    assert http.attempts == 2
