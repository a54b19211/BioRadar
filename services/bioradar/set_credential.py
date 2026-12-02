"""Owner command: set a new credential for an existing account, typed twice at the prompt (never a
command-line argument or an environment variable, so it stays out of shell history)."""

import getpass
import sys

from sqlalchemy import select

from bioradar import db

MIN_LENGTH = 10


class BadCredential(Exception):
    pass


def check(first: str, second: str, allow_short: bool = False) -> None:
    if first != second:
        raise BadCredential("两次输入不一致")
    if not first or (len(first) < MIN_LENGTH and not allow_short):
        raise BadCredential(f"口令至少 {MIN_LENGTH} 位")


def set_credential(name: str, credential: str, must_change: bool = False) -> bool:
    """Store the hash the way the login and accounts_import do; ends older sessions and clears the lock.
    False when the account does not exist (nothing is created)."""
    from bioradar.app import hash_credential  # late: app imports a lot

    with db.session() as s:
        user = s.scalar(select(db.User).where(db.User.name == name))
        if user is None:
            return False
        user.credential_hash = hash_credential(credential)
        user.failed_logins = 0
        user.locked_until = None
        user.session_version += 1
        if must_change:
            user.must_change_password = True
    return True


def run(name: str, must_change: bool = False, ask=getpass.getpass, allow_short: bool = False) -> None:
    with db.session() as s:
        if s.scalar(select(db.User.id).where(db.User.name == name)) is None:
            sys.exit(f"账号不存在：{name}")
    first = ask("新口令：")
    second = ask("再输一遍：")
    try:
        check(first, second, allow_short)
    except BadCredential as exc:
        sys.exit(str(exc))
    if not set_credential(name, first, must_change):
        sys.exit(f"账号不存在：{name}")
    sys.stdout.write(f"已更新 {name}\n")
