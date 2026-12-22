"""Authorize one Gmail account and confirm which mailbox the token actually opens."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from providers.gmail import (  # noqa: E402
    COMPOSE_SCOPE,
    GmailProvider,
    authorize,
    client_secret_path,
    load_credentials,
    token_path,
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("account", help="short name, e.g. personal")
    parser.add_argument(
        "--force", action="store_true", help="run consent again even if a token exists"
    )
    args = parser.parse_args()

    if not client_secret_path().exists():
        sys.exit(f"OAuth client file missing. Put it at:\n  {client_secret_path()}")

    creds = load_credentials(args.account)
    # A token from before drafting existed can read but not write, so consent
    # runs again on its own rather than failing later at the first draft.
    if args.force or creds is None or COMPOSE_SCOPE not in (creds.scopes or []):
        authorize(args.account)

    who = GmailProvider(args.account).whoami()

    print(f"\naccount name : {who['account']}")
    print(f"mailbox      : {who['mailbox']}")
    print(f"messages     : {who['messages_total']}")
    print(f"granted      : {', '.join(who['scopes'])}")
    print(f"access       : {who['access']}")
    print(f"token stored : {token_path(args.account)}")


if __name__ == "__main__":
    main()
