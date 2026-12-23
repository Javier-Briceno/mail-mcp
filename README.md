# mail-mcp

[![tests](https://github.com/Javier-Briceno/mail-mcp/actions/workflows/tests.yml/badge.svg)](https://github.com/Javier-Briceno/mail-mcp/actions/workflows/tests.yml)

A local MCP server that lets an AI assistant search and read your mailbox and write drafts. It cannot send emails. It works with Gmail and IMAP, and each mailbox runs its own process.

## Example

`create_draft(body="Yes, Tuesday works.", reply_to_thread_id="t-42")` returns (shortened; produced by the real code against a stand-in Gmail API):

```json
{
  "to": "Nora Example <nora@example.org>",
  "subject": "Re: Meeting",
  "status": "saved as a draft. Nothing was sent.",
  "where": "the Drafts label",
  "recipients_from": "the sender of the message answered"
}
```

## How it works

```mermaid
flowchart LR
  A[MCP client] -- stdio --> S[server.py]
  S --> G[Gmail API]
  S --> I[IMAP over TLS]
```

Tools: `whoami`, `search_threads`, `get_thread`, `list_folders`, `create_draft`, `delete_draft`. Details and reasons: [docs/design.md](docs/design.md).

**Why it cannot send emails.** The server has no tool for sending, never calls a send endpoint and opens no SMTP connection. The mail provider does not enforce this. Google has no permission for drafts only (`gmail.compose` also allows sending), and an IMAP password gives full access.

## Setup

Needs Python 3.11 or later and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Javier-Briceno/mail-mcp
cd mail-mcp
uv sync --locked
```

Local files live in `%LOCALAPPDATA%\mail-mcp-local\` (elsewhere `~/.local/share/mail-mcp-local/`; `MAIL_MCP_HOME` overrides it).

**Gmail.** In the Google Cloud Console enable the Gmail API, add the scopes `gmail.readonly` and `gmail.compose`, and create an OAuth client with the redirect URI `http://127.0.0.1:8080/callback`. Save its JSON as `client_secret.json` in the folder above, then run `uv run python authorize.py personal`.

**IMAP.** Create `accounts.json` in the same folder, then store the password in the system keyring with `uv run python store_password.py user@example.com`.

```json
{"work": {"provider": "imap", "host": "imap.example.com", "user": "user@example.com"}}
```

**Register** (Claude Code; for IMAP use `--provider imap --account work`):

```bash
claude mcp add --scope user mail-personal -- uv run --directory /path/to/mail-mcp python server.py --provider gmail --account personal
```

## Tests

```bash
uv run --locked python -m pytest tests -q
```

162 tests passed on 2026-12-23. They cover message building, threading, quoting, folder names, MIME structure, retries and tool errors. None contacts a mail server.

## Limits

- IMAP needs a server certificate that the system trusts. Self-signed certificates are refused.
- `delete_draft` is final on Gmail. On IMAP it moves the draft to the trash.
- No sending, no editing of drafts, incoming attachments are listed but not read.
- Used on Windows. On Linux only the tests are checked.
- `create_draft` can attach any file the server process can read, and saving the draft uploads it to your mailbox. A mail with hidden instructions could try to make the assistant attach a private file. Let your client ask before each draft, and check attachments before you send.
- Mail text goes to whatever model your MCP client uses, and a mail can contain instructions aimed at that model.

## Use of AI

Most of the code was written with AI coding assistants. This repository starts from a clean copy, so it does not include the earlier commits.

## Licence

MIT
