"""Configure local dashboard credentials without storing a plaintext password."""

import argparse
from getpass import getpass
import json
import os
from pathlib import Path
import secrets
import sys

from werkzeug.security import generate_password_hash


def create_credentials(path, username, password):
    if not username.strip() or not password or len(password) > 256:
        raise ValueError("Enter a username and a password of at most 256 characters")
    data = {
        "username": username,
        "password_hash": generate_password_hash(password),
        "secret_key": secrets.token_hex(32),
    }
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
        handle.write("\n")


def load_credentials(path):
    info = path.stat()
    if not path.is_file() or info.st_mode & 0o077 or info.st_uid != os.getuid():
        raise ValueError(
            "The credentials file must be owned by the service user with mode 0600"
        )
    with path.open(encoding="utf-8") as handle:
        credentials = json.load(handle)
    if not (
        credentials["username"]
        and credentials["password_hash"].startswith("scrypt:")
        and len(credentials["secret_key"]) >= 64
    ):
        raise ValueError("Invalid dashboard credentials file")
    return credentials


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("username")
    parser.add_argument("--password-stdin", action="store_true")
    args = parser.parse_args()
    password = (
        sys.stdin.readline().removesuffix("\n") if args.password_stdin else getpass()
    )
    create_credentials(args.file, args.username, password)


if __name__ == "__main__":
    main()
