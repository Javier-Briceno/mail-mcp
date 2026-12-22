"""The IMAP connection must check the server certificate."""

import ssl

import pytest

from providers import imap


def test_connection_verifies_certificate_and_host(monkeypatch):
    seen = {}

    def fake(host, port, ssl_context=None):
        seen["context"] = ssl_context
        raise ConnectionError("stop here")

    monkeypatch.setattr(imap.imaplib, "IMAP4_SSL", fake)
    box = object.__new__(imap.ImapProvider)
    box.host, box.port = "mail.example.org", 993
    with pytest.raises(ConnectionError):
        with box._connection():
            pass
    assert seen["context"].verify_mode == ssl.CERT_REQUIRED
    assert seen["context"].check_hostname
