"""What every mail provider has to offer, so server.py never cares which one it got."""

from __future__ import annotations

from typing import Any, Protocol

# The same folder is spelled differently in every language and differently
# again on every server: Sent is 'Gesendete Elemente' on a German Exchange,
# 'INBOX.Sent' on many IMAP hosts and the label 'SENT' on Gmail. These are the
# words a caller may reasonably type; each provider maps the key to its own
# spelling.
FOLDER_ALIASES: dict[str, tuple[str, ...]] = {
    "inbox": ("inbox", "posteingang", "bandeja de entrada"),
    "sent": (
        "sent",
        "sent items",
        "gesendet",
        "gesendete elemente",
        "gesendete objekte",
        "enviados",
        "elementos enviados",
    ),
    "drafts": ("drafts", "draft", "entwürfe", "entwuerfe", "entwurf", "borradores"),
    "trash": (
        "trash",
        "deleted items",
        "papelera",
        "gelöschte elemente",
        "geloeschte elemente",
    ),
    "spam": ("spam", "junk", "junk e-mail", "junk-e-mail", "correo no deseado"),
    "archive": ("archive", "archiv", "archivo", "archivados"),
}

ALIAS_KEY = {alias: key for key, aliases in FOLDER_ALIASES.items() for alias in aliases}


def folder_key(wanted: str) -> str:
    """Which of the well-known folders a caller meant, or '' for none of them."""
    return ALIAS_KEY.get(wanted.strip().lower(), "")


class MailProvider(Protocol):
    label: str

    def whoami(self) -> dict[str, Any]:
        """Which mailbox this really is, asked of the server rather than assumed."""

    def search_threads(
        self, query: str, max_results: int, folder: str = ""
    ) -> list[dict[str, Any]]:
        ...

    def get_thread(self, thread_id: str, folder: str = "") -> dict[str, Any]:
        ...

    def list_folders(self) -> list[dict[str, Any]]:
        """Folders, or labels on Gmail. Same idea, different word."""

    def create_draft(
        self,
        body: str,
        to: str = "",
        subject: str = "",
        cc: str = "",
        bcc: str = "",
        reply_to_thread_id: str = "",
        quote: bool = True,
        quote_intro: str = "",
        quote_style: str = "",
        reply_all: bool = True,
        body_format: str = "",
        attachments: list[str] | None = None,
    ) -> dict[str, Any]:
        """Save a draft in the mailbox. No provider may send it."""

    def delete_draft(self, draft_id: str) -> dict[str, Any]:
        """Remove one draft, and only a draft. IMAP moves it to the trash; on
        Gmail the deletion is final."""
