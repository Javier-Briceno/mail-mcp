"""Mail MCP server: reading and drafting. One process serves one mailbox.

The tools are the same whichever provider is behind them, so a second mailbox
on a different system does not mean a second vocabulary.
"""

from __future__ import annotations

import argparse
import functools
import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

import providers  # noqa: E402


def reported(lock: threading.Lock) -> Callable:
    """One tool call at a time, and a failure that says what failed.

    The MCP library hides the text of any exception that is not a ToolError,
    so a refused draft, a missing attachment or a server error all used to
    arrive as a bare 'Error executing tool'. The lock is there because tools
    run in worker threads and the Gmail client shares one HTTP connection,
    which is not safe to use from two threads at once.
    """

    def wrap(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def call(*args: Any, **kwargs: Any) -> Any:
            with lock:
                try:
                    return fn(*args, **kwargs)
                except Exception as exc:
                    raise ToolError(f"{type(exc).__name__}: {exc}") from exc

        return call

    return wrap


def build_server(provider_name: str, account: str) -> MCPServer:
    mailbox = providers.load(provider_name, account)
    mcp = MCPServer(f"mail-{account}")
    guarded = reported(threading.Lock())

    @mcp.tool()
    @guarded
    def whoami() -> dict[str, Any]:
        """Which mailbox this server is really connected to, asked of the server itself."""
        return mailbox.whoami()

    @mcp.tool()
    @guarded
    def search_threads(
        query: str, max_results: int = 10, folder: str = ""
    ) -> list[dict[str, Any]]:
        """Search this mailbox.

        On Gmail the query is Gmail search syntax: 'from:someone@example.com',
        'newer_than:2d', 'is:unread', 'subject:invoice after:2026/09/01'.
        Returns one entry per thread, each saying in 'folders' where it sits.
        Use get_thread for the full text.

        Without a folder this reads the whole mailbox except Trash and Spam,
        sent mail included. Pass folder to look in one place only: either the
        name as list_folders reports it ('Gesendete Elemente', 'INBOX.Sent',
        'Receipts') or one of 'inbox', 'sent', 'drafts', 'trash', 'spam',
        'archive', which every mailbox understands whatever it calls them.
        Trash and Spam are only read when named this way.
        """
        return mailbox.search_threads(query, max_results, folder)

    @mcp.tool()
    @guarded
    def get_thread(thread_id: str, folder: str = "") -> dict[str, Any]:
        """Full text of every message in one thread, oldest first.

        The whole conversation, gathered from wherever its parts are filed:
        what arrived and what was answered from Sent. Each message says which
        folder it came from.

        Trash and Spam are left out, as in search_threads, but never silently:
        'not_shown' appears in the answer when there was something there.
        Pass folder to read those parts, or to read one folder only.
        """
        return mailbox.get_thread(thread_id, folder)

    @mcp.tool()
    @guarded
    def list_folders() -> list[dict[str, Any]]:
        """Folders in this mailbox, called labels on Gmail.

        Each one reports how many messages it holds and whether a search that
        names no folder reaches it. Any of these names can be passed to
        search_threads as folder.
        """
        return mailbox.list_folders()

    @mcp.tool()
    @guarded
    def create_draft(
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
        """Save a draft in this mailbox. It is never sent.

        Addresses are comma separated. For a reply, pass the thread_id from
        search_threads or get_thread as reply_to_thread_id: the draft then
        lands inside that conversation, and the recipient and subject come
        from its newest message unless given here.

        A reply quotes the message it answers underneath the new text, the way
        any mail client does. quote_intro is the line above that quote; write
        it in the language of the reply, for example
        'Am {date} schrieb {sender}:' or 'El {date}, {sender} escribio:'.
        Both placeholders are optional. quote=False leaves the quote out, and
        quote_style overrides the mailbox default: 'inline' for one '>' per
        line as Gmail and Roundcube write it, or 'outlook_de', 'outlook_en',
        'outlook_es' for the ruled header block that Outlook and OWA write.

        A reply goes to everyone the original reached, minus this mailbox.
        reply_all=False answers the sender alone. Passing `to` explicitly
        replaces the whole list.

        body_format follows the mailbox and rarely needs passing: 'text' for
        plain text, 'html' for a mailbox whose client composes in HTML. Gmail
        drafts are HTML unless told otherwise, so that Gmail folds the quote
        away as it does with its own. The body argument is plain text in both
        cases.

        attachments are paths to files on this machine, each one read and
        carried inside the draft. The type is guessed from the name. One file
        may be 10 MB and all of them together 20 MB, because the whole thing
        travels inside the draft and again inside the mail when it is sent.

        This server has no tool that sends. Delivery stays a human act.
        """
        return mailbox.create_draft(
            body=body,
            to=to,
            subject=subject,
            cc=cc,
            bcc=bcc,
            reply_to_thread_id=reply_to_thread_id,
            quote=quote,
            quote_intro=quote_intro,
            quote_style=quote_style,
            reply_all=reply_all,
            body_format=body_format,
            attachments=attachments,
        )

    @mcp.tool()
    @guarded
    def delete_draft(draft_id: str) -> dict[str, Any]:
        """Remove one draft from this mailbox. Nothing else.

        draft_id is what create_draft answered with. On IMAP it can also be the
        id search_threads shows for a draft. Only a draft can be removed this
        way.

        What happens to it depends on the mailbox. On Gmail the deletion is
        final: the draft does not go to the trash and cannot be recovered. On
        IMAP it is moved to the trash folder and can be put back from there
        until the trash is emptied. The answer says which of the two happened.

        There is still no tool that sends. Delivery stays a human act.
        """
        return mailbox.delete_draft(draft_id)

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", default=os.environ.get("MAIL_MCP_PROVIDER", "gmail"))
    parser.add_argument("--account", default=os.environ.get("MAIL_MCP_ACCOUNT"))
    args = parser.parse_args()

    if not args.account:
        raise SystemExit("pass --account NAME or set MAIL_MCP_ACCOUNT")

    build_server(args.provider, args.account).run()


if __name__ == "__main__":
    main()
