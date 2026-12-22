"""Where local settings and credentials live. None of this belongs in the repo."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def config_dir() -> Path:
    override = os.environ.get("MAIL_MCP_HOME")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.local/share")
    return Path(base) / "mail-mcp-local"


def accounts_path() -> Path:
    return config_dir() / "accounts.json"


def load_account(account: str) -> dict[str, Any]:
    path = accounts_path()
    if not path.exists():
        raise SystemExit(f"no accounts file at {path}")

    accounts = json.loads(path.read_text(encoding="utf-8"))
    if account not in accounts:
        known = ", ".join(sorted(accounts)) or "none"
        raise SystemExit(f"account '{account}' is not in {path}. known: {known}")
    return accounts[account]
