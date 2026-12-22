from __future__ import annotations

from .base import MailProvider

KNOWN = ("gmail", "imap")


def load(provider: str, account: str) -> MailProvider:
    if provider == "gmail":
        from .gmail import GmailProvider

        return GmailProvider(account)
    if provider == "imap":
        from .imap import ImapProvider

        return ImapProvider(account)
    raise SystemExit(f"unknown provider '{provider}'. known: {', '.join(KNOWN)}")
