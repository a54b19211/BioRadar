from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from bioradar import db, ops, set_credential
from bioradar.app import app, hash_credential

OLD, NEW = "old-credential-1", "brand-new-secret-9"


def make(name="carol", **fields):
    with db.session() as s:
        s.add(db.User(name=name, role="admin", credential_hash=hash_credential(OLD), **fields))


def login(name, credential):
    c = TestClient(app)
    return c, c.post("/api/session", json={"name": name, "credential": credential})


def answers(*texts):
    it = iter(texts)
    return lambda _prompt: next(it)


def row(name="carol"):
    with db.session() as s:
        u = s.scalar(select(db.User).where(db.User.name == name))
        s.expunge(u)
        return u


def test_mismatch_is_refused_and_nothing_changes():
    make()
    with pytest.raises(SystemExit):
        set_credential.run("carol", ask=answers(NEW, NEW + "x"))
    assert login("carol", OLD)[1].status_code == 200


def test_too_short_is_refused():
    make()
    with pytest.raises(SystemExit):
        set_credential.run("carol", ask=answers("short-123", "short-123"))
    assert login("carol", OLD)[1].status_code == 200


def test_new_hash_logs_in_old_session_dies_lock_cleared(capsys):
    make(failed_logins=3)
    old, got = login("carol", OLD)
    assert got.status_code == 200 and old.get("/api/session").json()["signed_in"]
    version = row().session_version
    with db.session() as s:
        s.scalar(select(db.User).where(db.User.name == "carol")).locked_until = datetime(
            2999, 1, 1, tzinfo=UTC
        )
    set_credential.run("carol", ask=answers(NEW, NEW))
    out = capsys.readouterr().out
    assert out == "已更新 carol\n" and NEW not in out
    u = row()
    assert u.session_version == version + 1 and u.failed_logins == 0 and u.locked_until is None
    assert not u.must_change_password
    assert old.get("/api/session").json() == {"signed_in": False}
    assert login("carol", OLD)[1].status_code == 401
    assert login("carol", NEW)[1].status_code == 200


def test_must_change_flag_and_unknown_account(capsys):
    make()
    set_credential.run("carol", must_change=True, ask=answers(NEW, NEW))
    assert row().must_change_password
    with pytest.raises(SystemExit):
        set_credential.run("nobody", ask=answers(NEW, NEW))
    with db.session() as s:
        assert s.scalar(select(db.User).where(db.User.name == "nobody")) is None


def test_ops_dispatch_takes_no_credential_argument():
    with pytest.raises(SystemExit):
        ops.set_credential_command(["carol", NEW])


def test_allow_short_lifts_the_minimum_only_when_asked():
    make()
    with pytest.raises(SystemExit):
        set_credential.run("carol", ask=answers("abc", "abc"))
    set_credential.run("carol", ask=answers("abc", "abc"), allow_short=True)
    assert login("carol", "abc")[1].status_code == 200
    with pytest.raises(SystemExit):
        set_credential.run("carol", ask=answers("", ""), allow_short=True)


def test_import_with_a_shared_credential_writes_no_file(tmp_path):
    from bioradar import accounts_import

    lst = tmp_path / "l.csv"
    lst.write_text(
        "账号名,角色,组名\nstu1,student,第1组\nstu2,student,第1组\ntea1,teacher,第1组\n", encoding="utf-8"
    )
    make("stu1")
    out = tmp_path / "out"
    done = accounts_import.import_accounts(lst, out, shared="abc")
    assert (done["made"], done["kept"], done["file"]) == (2, 1, None)
    assert not out.exists()
    for n in ("stu2", "tea1"):
        assert row(n).must_change_password and row(n).credential_hash.startswith("scrypt$")
        assert login(n, "abc")[1].status_code == 200
    assert login("stu1", "abc")[1].status_code == 401  # the existing one is left alone


def test_ops_ask_credential_needs_two_equal_answers(tmp_path, monkeypatch, capsys):
    import getpass

    lst = tmp_path / "l.csv"
    lst.write_text("stu9,student,第1组\n", encoding="utf-8")
    it = iter(["abc", "abd"])
    monkeypatch.setattr(getpass, "getpass", lambda _p: next(it))
    with pytest.raises(SystemExit):
        ops.import_accounts([str(lst), "--ask-credential", "--out-dir", str(tmp_path / "o")])
    with db.session() as s:
        assert s.scalar(select(db.User).where(db.User.name == "stu9")) is None
    it = iter(["abc", "abc"])
    ops.import_accounts([str(lst), "--ask-credential", "--out-dir", str(tmp_path / "o")])
    out = capsys.readouterr().out
    assert out == "新建 1 个、已存在跳过 0 个\n" and "abc" not in out
