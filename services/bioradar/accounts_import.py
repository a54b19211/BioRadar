"""The owner's account import: python -m bioradar.ops import-accounts <list.csv>.

The list has three columns, no matter whether the first line is a header: account name, role (student | teacher |
admin), group name (a student's or a teacher's group; empty for an admin). The groups and accounts are made here,
each new account gets a one-time initial credential and must change it at the first sign-in. The credentials go to
one file only (mode 600, in a mode 700 folder, outside the repository) and are never printed. An account that
exists is left as it is, so a second run with the same list changes nothing."""

import csv
import os
import re
import secrets
from datetime import date
from pathlib import Path

from sqlalchemy import select

from bioradar import db

ROLES = ("student", "teacher", "admin")
NAME = re.compile(r"^[\w.-]{1,80}$")
ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no look-alike characters
DEFAULT_DIR = Path("~/bioradar-accounts")


class BadList(Exception):
    pass


def read_list(path: str | Path) -> list[tuple[str, str, str]]:
    """The rows of the list, all checked; nothing is made when any row is wrong."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [[c.strip() for c in r] for r in csv.reader(f) if any(c.strip() for c in r)]
    if rows and len(rows[0]) >= 2 and rows[0][1] not in ROLES:
        rows = rows[1:]  # a header line
    out, seen, problems = [], set(), []
    for i, row in enumerate(rows, 1):
        name, role, group = (row + ["", "", ""])[:3]
        if not NAME.match(name):
            problems.append(f"第 {i} 行：账号名只能是字母、数字、汉字、_ . -")
        elif name in seen:
            problems.append(f"第 {i} 行：账号名重复")
        if role not in ROLES:
            problems.append(f"第 {i} 行：角色必须是 student、teacher 或 admin")
        elif role != "admin" and not group:
            problems.append(f"第 {i} 行：{role} 要写组名")
        elif role == "admin" and group:
            problems.append(f"第 {i} 行：admin 不属于任何组，组名留空")
        if len(group) > 80:
            problems.append(f"第 {i} 行：组名太长")
        seen.add(name)
        out.append((name, role, group))
    if problems:
        raise BadList("；".join(problems))
    if not out:
        raise BadList("名单是空的")
    return out


def new_credential() -> str:
    return "".join(secrets.choice(ALPHABET) for _ in range(12))


def write_credentials(rows: list[tuple[str, str, str, str]], folder: Path, day: date) -> Path:
    folder = folder.expanduser()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    path = folder / f"初始口令-{day:%Y%m%d}.csv"
    fresh = not path.exists()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    os.chmod(path, 0o600)
    with os.fdopen(fd, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if fresh:
            w.writerow(["账号名", "角色", "组名", "初始口令"])
        w.writerows(rows)
        f.flush()
        os.fsync(f.fileno())
    return path


def import_accounts(
    list_path, folder=DEFAULT_DIR, today: date | None = None, shared: str | None = None
) -> dict:
    """Make what is missing; returns counts and the credentials file (None when nothing new was made).
    With `shared` every new account gets that one initial credential (hash only) and no file is written."""
    from bioradar.app import hash_credential  # late: app imports a lot

    wanted = read_list(list_path)
    made, kept, groups_made, secrets_out = 0, 0, 0, []
    with db.session() as s:
        have = {u.name for u in s.scalars(select(db.User))}
        groups = {g.name: g for g in s.scalars(select(db.ReviewGroup))}
        for name, role, group in wanted:
            if name in have:
                kept += 1
                continue
            row = None
            if group:
                if group not in groups:
                    groups[group] = db.ReviewGroup(name=group)
                    s.add(groups[group])
                    s.flush()
                    groups_made += 1
                row = groups[group]
            credential = shared if shared is not None else new_credential()
            s.add(
                db.User(
                    name=name,
                    role=role,
                    group_id=row.id if row else None,
                    credential_hash=hash_credential(credential),
                    must_change_password=True,
                )
            )
            if shared is None:
                secrets_out.append((name, role, group, credential))
            made += 1
        s.flush()
        # the file first: when it cannot be written nothing is committed, and no account exists without its credential
        path = write_credentials(secrets_out, Path(folder), today or date.today()) if secrets_out else None
    return {"made": made, "kept": kept, "groups_made": groups_made, "file": str(path) if path else None}
