"""Put a mailbox password into Windows Credential Manager.

The password is typed here and goes straight into the credential store. It is
never written to a file in this project and never echoed back.
"""

from __future__ import annotations

import argparse
import getpass
import sys

import keyring

from providers.imap import KEYRING_SERVICE


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("user", help="the login, e.g. u123456@example.com")
    parser.add_argument("--show", action="store_true", help="only check whether one is stored")
    args = parser.parse_args()

    if args.show:
        stored = keyring.get_password(KEYRING_SERVICE, args.user)
        print(f"{args.user}: {'a password is stored' if stored else 'nothing stored'}")
        return

    password = getpass.getpass(f"Password for {args.user} (not shown as you type): ")
    if not password:
        sys.exit("nothing entered, nothing stored")

    keyring.set_password(KEYRING_SERVICE, args.user, password)
    print(f"stored for {args.user} in {keyring.get_keyring().__class__.__name__}")


if __name__ == "__main__":
    main()
