"""B1 overdue silence (M9): the gate, the daily intake (baseline, new ones, one transaction), the dry
run, the three
weekly-brief sections, GET /api/overdue. SQLite, a stand-in for Atlas /api/due, no network."""

import json
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from bioradar import db
from bioradar.adapters.fabric import Fabric
from bioradar.app import app
from bioradar.config import settings
from bioradar.research import brief, overdue

NOW = datetime(2026, 11, 26, 1, 0, tzinfo=UTC)  # Thursday 2026-11-26 09:00 Beijing, week of 2026-11-23
NEXT = datetime(2026, 11, 30, 1, 0, tzinfo=UTC)  # Monday 2026-11-30, the next week
WEEK = date(2026, 11, 23)


def item(nct, due="2026-01-10", **over):
    base = {
        "nct": nct,
        "title": "t " + nct,
        "status": "RECRUITING",
        "phases": ["PHASE3"],
        "lead_sponsor": "Acme Bio",
        "lead_class": "INDUSTRY",
        "collaborators": [],
        "sponsor_country": "CN",
        "needs_review": False,
        "allocation": None,
        "enrollment": None,
        "due_date": due,
        "overdue_days": 100,
        "kind": "open_recruiting",
        "update_kind": "never_updated",
        "last_update_posted": None,
        "jiangsu_site": False,
    }
    return {**base, **over}


class FakeAtlas:
    def __init__(self, overdue_items=(), upcoming=(), truncated=False):
        self.items = {"overdue": list(overdue_items), "upcoming": list(upcoming)}
        self.truncated = truncated
        self.calls = []

    def due(self, window, as_of, *, limit=20000):
        self.calls.append((window, as_of, limit))
        items = self.items[window]
        return {
            "as_of": as_of,
            "pull_id": 2,
            "pull_finished_at": "2026-11-28T19:15:26+00:00",
            "count": len(items) + (5 if self.truncated else 0),
            "truncated": self.truncated,
            "items": items,
        }


def signals():
    with db.session() as s:
        rows = list(
            s.scalars(
                select(db.InsightSignal)
                .where(db.InsightSignal.signal_type == "B1")
                .order_by(db.InsightSignal.version_id)
            )
        )
        s.expunge_all()
        return rows


def cursor():
    with db.session() as s:
        row = s.get(db.InsightCursor, "b1")
        return row.value if row else None


@pytest.mark.parametrize(
    "over,expected",
    [
        ({}, True),
        ({"sponsor_country": "US"}, False),
        ({"sponsor_country": "US", "jiangsu_site": True}, True),  # a Jiangsu site brings it in
        ({"needs_review": True}, False),
        ({"needs_review": None}, False),  # no sponsor row at Atlas
        ({"sponsor_country": "HK"}, True),
        ({"lead_class": "OTHER"}, False),
        ({"lead_class": "OTHER", "collaborators": [{"name": "x", "class": "INDUSTRY"}]}, True),
        ({"phases": ["PHASE2"]}, False),
        ({"phases": ["PHASE2"], "allocation": "RANDOMIZED", "enrollment": 199}, False),
        ({"phases": ["PHASE2"], "allocation": "RANDOMIZED", "enrollment": 200}, True),
        ({"phases": ["PHASE2"], "allocation": "NON_RANDOMIZED", "enrollment": 900}, False),
    ],
)
def test_gate_follows_the_three_conditions_of_r1(over, expected):
    assert overdue.gate(item("NCT1", **over)) is expected
    assert overdue.rules()["version"].startswith("b1.")


def test_intake_stores_the_baseline_once_then_only_new_ones_and_never_a_card():
    atlas = FakeAtlas([item("NCT01"), item("NCT02", sponsor_country="US")])  # NCT02 does not pass the gate
    out = overdue.intake(NOW, atlas)
    assert (out["overdue_gated"], out["new"], out["stock"]) == (1, 1, 1) and cursor() == 1
    again = overdue.intake(NOW, atlas)
    assert again["new"] == 0 and len(signals()) == 1
    atlas.items["overdue"].append(item("NCT03", due="2026-02-01", update_kind="updated_still_open"))
    later = overdue.intake(NEXT, atlas)
    assert (later["new"], later["stock"]) == (1, 0)
    first, second = signals()
    assert (first.version_id, first.payload["stock"], first.week) == ("NCT01@2026-01-10", True, WEEK)
    assert (second.version_id, second.payload["stock"], second.week) == (
        "NCT03@2026-02-01",
        False,
        date(2026, 11, 30),
    )
    for s in (first, second):
        assert (s.disposition, s.event_class, s.card_state, s.object_key) == (
            "listed",
            "overdue",
            "none",
            s.version_id[:5],
        )
        assert s.event_date == date.fromisoformat(s.version_id[6:]) and s.payload["nct"] == s.object_key
    with db.session() as s:
        assert s.scalar(select(db.InsightCard.id).where(db.InsightCard.signal_type == "B1")) is None


def test_a_first_run_with_nothing_to_store_still_sets_the_baseline_and_a_changed_due_date_is_a_new_signal():
    atlas = FakeAtlas([])
    overdue.intake(NOW, atlas)
    assert cursor() == 1 and signals() == []
    atlas.items["overdue"] = [item("NCT01", due="2026-01-10")]
    assert overdue.intake(NOW, atlas)["stock"] == 0
    atlas.items["overdue"] = [item("NCT01", due="2026-03-31")]  # the due date moved and passed again
    overdue.intake(NEXT, atlas)
    assert [s.version_id for s in signals()] == ["NCT01@2026-01-10", "NCT01@2026-03-31"]
    assert [s.payload["stock"] for s in signals()] == [False, False]


def test_a_failing_intake_stores_nothing_and_does_not_move_the_baseline():
    with pytest.raises(ValueError):
        overdue.intake(NOW, FakeAtlas([item("NCT01"), item("NCT02", due="bad")]))
    assert signals() == [] and cursor() is None


def test_an_answer_that_is_not_the_whole_list_is_an_error_not_a_smaller_store():
    with pytest.raises(overdue.DueIncomplete):
        overdue.intake(NOW, FakeAtlas([item("NCT01")], truncated=True))
    assert signals() == [] and cursor() is None


def test_intake_asks_for_the_most_atlas_gives(monkeypatch):
    atlas = FakeAtlas([item("NCT01")])
    overdue.intake(NOW, atlas)
    assert atlas.calls == [("overdue", "2026-11-26", 20000)]


def test_dry_run_prints_three_numbers_writes_nothing_and_a_stored_run_needs_today(monkeypatch, capsys):
    atlas = FakeAtlas(
        [item("NCT01"), item("NCT02", kind="followup_overdue"), item("NCT03", lead_class="OTHER")]
    )
    monkeypatch.setattr(overdue, "Atlas", lambda s: atlas)
    overdue.main(["--as-of", "2026-11-26", "--dry-run"])
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {
        "overdue": 2,
        "open_recruiting": 1,
        "followup_overdue": 1,
        "would_clear": 0,
    }
    assert signals() == [] and cursor() is None and atlas.calls[-1][1] == "2026-11-26"
    with pytest.raises(SystemExit) as stop:
        overdue.main(["--as-of", "2026-11-26"])
    assert stop.value.code == 2 and signals() == []


def test_brief_sections_new_this_week_stock_from_atlas_and_calendar_in_date_order(monkeypatch):
    monkeypatch.setattr(Fabric, "latest", lambda self, source, *, is_demo: None)
    atlas = FakeAtlas(
        [item("NCT01"), item("NCT02", due="2026-02-01", update_kind="updated_still_open")],
        [
            item("NCT09", due="2026-12-20", overdue_days=None),
            item("NCT08", due="2026-12-01", overdue_days=None),
            item("NCT07", due="2026-12-01", overdue_days=None, sponsor_country="US"),
        ],
    )
    overdue.intake(NOW, atlas)  # the baseline: both stock
    atlas.items["overdue"] += [
        item("NCT03", due="2026-03-01"),
        item("NCT04", due="2026-02-01", update_kind="updated_still_open"),
    ]
    overdue.intake(NOW, atlas)  # two new this week
    out = brief.week_brief(WEEK, atlas=atlas)
    assert [r["nct"] for r in out["overdue_new"]] == ["NCT04", "NCT03"]  # updated-and-still-open first
    assert (
        out["overdue_new"][0]["update_kind"] == "updated_still_open"
        and out["overdue_new"][0]["due_date"] == "2026-02-01"
    )
    stock = out["overdue_stock"]
    assert (stock["count"], stock["never_updated"], stock["updated_still_open"]) == (4, 2, 2)
    assert stock["count"] == stock["never_updated"] + stock["updated_still_open"]
    assert (stock["pull_id"], stock["as_of"]) == (2, "2026-11-29") and stock["pull_finished_at"].startswith(
        "2026-11-28"
    )
    assert [(r["nct"], r["due_date"]) for r in out["calendar"]] == [
        ("NCT08", "2026-12-01"),
        ("NCT09", "2026-12-20"),
    ]
    assert ("upcoming", "2026-11-29", 20000) in atlas.calls
    other = brief.week_brief(date(2026, 11, 30), atlas=atlas)
    assert other["overdue_new"] == []
    # the S1 sections do not see B1
    assert out["listed"] == [] and out["ledger"]["other"] == [] and out["counts"]["listed"] == 0


def test_brief_without_atlas_has_a_null_stock_and_an_empty_calendar_and_the_rest_as_usual(monkeypatch):
    monkeypatch.setattr(Fabric, "latest", lambda self, source, *, is_demo: None)
    out = brief.week_brief(WEEK)  # the conftest stand-in makes Atlas.due fail
    assert out["overdue_stock"] is None and out["calendar"] == [] and out["overdue_new"] == []
    assert out["cards"] == [] and "coverage" in out and out["counts"]["cards"] == 0


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(Fabric, "latest", lambda self, source, *, is_demo: None)
    c = TestClient(app)
    c.post("/api/session", json={"credential": settings().dev_credential})
    return c


def test_overdue_endpoint_filters_by_update_kind_and_stock_and_refuses_an_unknown_kind(client):
    atlas = FakeAtlas([item("NCT01"), item("NCT02", update_kind="updated_still_open")])
    overdue.intake(NOW, atlas)  # both stock
    atlas.items["overdue"].append(item("NCT03", due="2026-03-01", update_kind="updated_still_open"))
    overdue.intake(NEXT, atlas)
    names = lambda query: [r["nct"] for r in client.get("/api/overdue" + query).json()]  # noqa: E731
    assert names("") == ["NCT01", "NCT02", "NCT03"]
    assert names("?stock=true") == ["NCT01", "NCT02"] and names("?stock=false") == ["NCT03"]
    assert names("?update_kind=updated_still_open") == ["NCT02", "NCT03"]
    assert names("?update_kind=never_updated&stock=true") == ["NCT01"]
    assert names("?limit=1") == ["NCT01"]
    assert client.get("/api/overdue?update_kind=bad").status_code == 422
    row = client.get("/api/overdue?stock=false").json()[0]
    assert row["version_id"] == "NCT03@2026-03-01" and row["stock"] is False and row["week"] == "2026-11-30"
    brief_json = client.get("/api/brief?week=2026-11-23").json()
    assert (
        brief_json["overdue_stock"] is None
        and brief_json["calendar"] == []
        and len(brief_json["overdue_new"]) == 0
    )
