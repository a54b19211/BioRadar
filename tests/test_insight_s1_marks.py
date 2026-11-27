"""Expert marks on cards (M5-R3): they follow the signal, are only appended, and show in every card view."""

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select

from bioradar import db
from bioradar.adapters.fabric import Fabric
from bioradar.app import app
from bioradar.config import settings

WEEK = date(2026, 11, 23)
T0 = datetime(2026, 11, 25, 8, tzinfo=UTC)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(Fabric, "latest", lambda self, source, *, is_demo: None)
    c = TestClient(app)
    assert c.post("/api/session", json={"credential": settings().dev_credential}).status_code == 200
    return c


def add_signal(nct="NCT1"):
    with db.session() as s:
        row = db.InsightSignal(
            signal_type="S1",
            object_key=nct,
            version_id="v-" + nct,
            rules_version="s1.t",
            payload={"title": "t"},
            tags=[],
            order_key=[1],
            card_state="done",
            event_class="deviation",
            disposition="card",
            gate={},
            event_date=date(2026, 11, 24),
            week=WEEK,
        )
        s.add(row)
        s.flush()
        return row.id


def add_card(signal_id, status="ready", minutes=0):
    with db.session() as s:
        card = db.InsightCard(
            signal_id=signal_id,
            signal_type="S1",
            day="2026-11-25",
            week=WEEK,
            status=status,
            body={},
            check={},
            materials=[],
            tags=[],
            order_key=[1],
            rules_version="s1.t",
            model="m-test",
            created_at=T0 + timedelta(minutes=minutes),
        )
        s.add(card)
        s.flush()
        return card.id


def mark(client, card_id, value):
    return client.post(f"/api/cards/{card_id}/mark", json={"mark": value})


def marks_of(client, card_id):
    return client.get(f"/api/cards/{card_id}").json()["marks"]


def test_every_mark_value_is_accepted_and_others_are_not(client):
    card = add_card(add_signal())
    for value in ("worth", "not_worth", "known", "none"):
        res = mark(client, card, value)
        assert res.status_code == 200 and res.json() == {"card_id": card, "mark": value}
    assert mark(client, card, "great").status_code == 422
    assert [m["mark"] for m in marks_of(client, card)] == ["worth", "not_worth", "known", "none"]


def test_a_mark_stores_the_signal_and_is_only_appended(client):
    sid = add_signal()
    card = add_card(sid)

    def rows():
        with db.session() as s:
            return s.scalar(select(func.count()).select_from(db.CardMark))

    for i, value in enumerate(("known", "none", "known"), 1):
        mark(client, card, value)
        assert rows() == i
    with db.session() as s:
        got = list(s.scalars(select(db.CardMark)))
        assert {m.signal_id for m in got} == {sid} and {m.card_id for m in got} == {card}
        assert {m.user_name for m in got} == {"admin"}
    assert mark(client, "no-such-card", "known").status_code == 404


def test_the_card_view_lists_the_marks_in_time_order_with_who_and_when(client):
    card = add_card(add_signal())
    mark(client, card, "known")
    mark(client, card, "none")
    got = marks_of(client, card)
    assert [m["mark"] for m in got][-2:] == ["known", "none"]
    assert client.get(f"/api/cards/{card}").json()["model"] == "m-test"
    assert got[0]["user"] == "admin" and got[0]["card_id"] == card and got[0]["at"] <= got[1]["at"]


def test_marks_follow_the_signal_to_the_card_that_replaced_the_old_one(client):
    sid = add_signal()
    old = add_card(sid, "superseded", minutes=0)
    mark(client, old, "worth")
    new = add_card(sid, "ready", minutes=5)
    mark(client, new, "known")
    other = add_card(add_signal("NCT2"))
    mark(client, other, "not_worth")
    got = marks_of(client, new)
    assert [(m["mark"], m["card_id"]) for m in got] == [("worth", old), ("known", new)]
    assert [m["mark"] for m in marks_of(client, other)] == ["not_worth"]


def test_the_card_list_and_the_week_brief_carry_the_marks(client):
    sid = add_signal()
    old = add_card(sid, "superseded")
    mark(client, old, "worth")
    new = add_card(sid, "ready", minutes=5)
    add_card(add_signal("NCT2"))  # no marks
    listed = client.get("/api/cards", params={"week": "2026-11-23"}).json()
    by = {c["id"]: c["marks"] for c in listed}
    assert [m["mark"] for m in by[new]] == ["worth"] and sorted(len(v) for v in by.values()) == [0, 1]
    cards = client.get("/api/brief", params={"week": "2026-11-23"}).json()["cards"]
    assert {c["id"]: [m["mark"] for m in c["marks"]] for c in cards}[new] == ["worth"]
    assert sorted(len(c["marks"]) for c in cards) == [0, 1]


def test_the_marks_are_read_in_one_query_for_many_cards(client):
    cards = [add_card(add_signal(f"NCT{i}")) for i in range(5)]
    for card in cards:
        mark(client, card, "known")
    seen = []
    event.listen(db.engine(), "before_cursor_execute", lambda *a: seen.append(a[2]))
    client.get("/api/cards", params={"week": "2026-11-23"})
    assert sum("card_marks" in q for q in seen) == 1


def test_a_viewer_cannot_mark(client):
    card = add_card(add_signal())
    made = client.post("/api/users", json={"name": "wang", "role": "viewer", "credential": "wang-secret-1"})
    assert made.status_code == 200
    viewer = TestClient(app)
    assert (
        viewer.post("/api/session", json={"name": "wang", "credential": "wang-secret-1"}).status_code == 200
    )
    assert mark(viewer, card, "known").status_code == 403
    assert viewer.get(f"/api/cards/{card}").status_code == 200  # reading is open to a viewer
