"""What a caller sees when a tool fails.

These go through the MCP layer itself, because that layer is where the reason
used to be dropped. It passes on the text of a ToolError, but any other
exception becomes an UnexpectedToolError, which reaches the caller as a bare
'Error executing tool', without the reason.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import providers  # noqa: E402
import server  # noqa: E402
from providers.draft import build_message  # noqa: E402


class Mailbox:
    """Stands in for a provider. Drafting runs the real message builder."""

    def create_draft(self, **kwargs):
        return build_message(
            sender="me@example.com",
            body=kwargs["body"],
            to=kwargs["to"],
            attachments=kwargs["attachments"],
        )

    def list_folders(self):
        raise ConnectionResetError("the connection was closed by the remote host")


def failure(monkeypatch, tool: str, arguments: dict) -> str:
    monkeypatch.setattr(providers, "load", lambda provider, account: Mailbox())
    mcp = server.build_server("gmail", "someone")
    with pytest.raises(ToolError) as caught:
        asyncio.run(mcp.call_tool(tool, arguments))
    assert not isinstance(caught.value, UnexpectedToolError)
    return str(caught.value)


def test_a_missing_attachment_says_which_file(monkeypatch, tmp_path):
    missing = tmp_path / "certificate.pdf"

    text = failure(
        monkeypatch,
        "create_draft",
        {"body": "Hallo", "to": "a@example.com", "attachments": [str(missing)]},
    )

    assert "ValueError" in text
    assert "certificate.pdf" in text


def test_a_server_error_keeps_its_text(monkeypatch):
    text = failure(monkeypatch, "list_folders", {})

    assert "ConnectionResetError: the connection was closed" in text


def test_arguments_are_still_described_to_the_caller(monkeypatch):
    # functools.wraps has to carry the signature through, or the tool would
    # be advertised with no parameters at all.
    monkeypatch.setattr(providers, "load", lambda provider, account: Mailbox())
    mcp = server.build_server("gmail", "someone")
    tools = {tool.name: tool for tool in asyncio.run(mcp.list_tools())}
    properties = tools["create_draft"].input_schema["properties"]
    assert {"body", "to", "reply_to_thread_id", "attachments"} <= set(properties)
