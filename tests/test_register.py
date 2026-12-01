"""M58 self sign-up: a viewer account only, the invite is the first three characters, the password is stored
as a hash only, and nothing is open without signing in."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from bioradar import db
from bioradar.app import app, invite_ok

GOOD = {"name": "reader.one", "credential": "long-enough-1", "invite": "CPU-anything at all"}


@pytest.mark.parametrize("invite,ok", [("CPU", True), ("cpu", True), ("CPUxyz 123", True), ("cpu-2026", True),
                                       ("Cpu", False), ("cPU", False), ("CP", False), ("", False), (" CPU", False),
                                       ("xCPU", False), ("СРU", False)])
def test_invite_rule_is_the_first_three_characters(invite, ok):
    assert invite_ok(invite) is ok


def test_register_makes_a_viewer_who_is_signed_in_and_can_read_but_not_write(monkeypatch):
    from bioradar.inventory import build, source  # this test is about access, not about Fabric being readable

    monkeypatch.setattr(source, "snapshot", lambda: dict(build.EMPTY_SNAPSHOT))
    c = TestClient(app)
    r = c.post("/api/register", json=GOOD)
    assert r.status_code == 200 and r.json() == {"signed_in": True, "name": "reader.one", "role": "viewer"}
    assert c.get("/api/session").json()["role"] == "viewer"
    assert c.get("/api/inventory").status_code == 200
    assert c.post("/api/cards/x/mark", json={"mark": "worth"}).status_code == 403
    assert c.post("/api/analyses", json={}).status_code == 403
    assert c.get("/api/users").status_code == 403
    # only the hash is kept
    with db.session() as s:
        user = s.scalar(select(db.User).where(db.User.name == "reader.one"))
        assert user.role == "viewer" and user.credential_hash.startswith("scrypt$")
        assert GOOD["credential"] not in user.credential_hash
    # sign out, then sign in again with the password
    assert c.post("/api/session/logout").json() == {"signed_in": False}
    assert c.get("/api/inventory").status_code == 401
    assert TestClient(app).post("/api/session", json={"name": "reader.one", "credential": GOOD["credential"]}).status_code == 200


def test_register_refuses_a_wrong_invite_a_short_password_a_bad_name_and_a_taken_name():
    c = TestClient(app)
    assert c.post("/api/register", json={**GOOD, "invite": "nope"}).status_code == 403
    assert c.post("/api/register", json={**GOOD, "credential": "short"}).status_code == 422
    assert c.post("/api/register", json={**GOOD, "name": "a b/c"}).status_code == 422
    assert c.post("/api/register", json={**GOOD, "name": ""}).status_code == 422
    assert c.post("/api/register", json={k: v for k, v in GOOD.items() if k != "invite"}).status_code == 422
    assert c.post("/api/register", json={**GOOD, "name": "admin"}).status_code == 409
    assert c.post("/api/register", json=GOOD).status_code == 200
    assert TestClient(app).post("/api/register", json=GOOD).status_code == 409
    with db.session() as s:
        assert s.scalar(select(db.User).where(db.User.name == "nope")) is None


def test_nothing_is_readable_without_signing_in_and_no_extra_field_makes_an_admin():
    anon = TestClient(app)
    for path in ("/api/inventory", "/api/inventory/numbers", "/api/inventory/cde", "/api/brief?week=2026-11-30",
                 "/api/cards", "/api/analyses", "/api/users"):
        r = anon.get(path)
        assert r.status_code == 401 and r.json() == {"detail": "请先登录"}, path
    assert anon.get("/api/session").json() == {"signed_in": False}
    r = anon.post("/api/register", json={**GOOD, "role": "admin"})
    assert r.status_code == 200 and r.json()["role"] == "viewer"
