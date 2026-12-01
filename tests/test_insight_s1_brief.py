"""The weekly brief, GET /api/brief (M3), on SQLite with a fake Fabric.latest."""

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from bioradar import db
from bioradar.adapters.fabric import Fabric, FabricError
from bioradar.app import app
from bioradar.config import settings
from bioradar.research import brief, cards

WEEK = date(2026, 11, 23)
T0 = datetime(2026, 11, 25, 8, tzinfo=UTC)
PASS = {"is_drug": True, "industry": True, "weights": ["key_trial"], "pass": True}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(
        Fabric, "latest", lambda self, source, *, is_demo: {"first_seen_at": "2026-11-25T01:30:00Z"}
    )
    c = TestClient(app)
    c.post("/api/session", json={"credential": settings().dev_credential})
    return c


def add(
    nct, *, disposition="card", week=WEEK, order=(1, 1, 1), day="2026-11-24", gate=None, events=None, **kw
):
    """A stored S1 signal; returns its id."""
    payload = {
        "title": "t " + nct,
        "url": "http://x/" + nct,
        "events": events if events is not None else [{"kind": "completion_delay", "class": "deviation"}],
        "trial": {"sponsor": {"name": "S " + nct}, "phase": ["PHASE2", "PHASE3"]},
    }
    with db.session() as s:
        row = db.InsightSignal(
            signal_type=kw.get("signal_type", "S1"),
            object_key=nct,
            version_id="v-" + nct,
            rules_version="s1.t",
            payload=payload,
            tags=[],
            order_key=list(order),
            card_state=kw.get("state", "none"),
            event_class="deviation",
            disposition=disposition,
            gate=PASS if gate is None else gate,
            event_date=date.fromisoformat(day) if day else None,
            week=week,
        )
        s.add(row)
        s.flush()
        return row.id


def add_card(signal_id, status, *, week=WEEK, check=None, at=T0):
    with db.session() as s:
        s.add(
            db.InsightCard(
                signal_id=signal_id,
                signal_type="S1",
                day="2026-11-25",
                week=week,
                status=status,
                body={},
                check=check or {},
                materials=[],
                tags=[],
                order_key=[1, 1, 1],
                rules_version="s1.t",
                created_at=at,
            )
        )


def get(client, week="2026-11-23"):
    return client.get("/api/brief", params={"week": week})


def test_week_must_be_a_monday_date(client):
    assert get(client, "2026-11-24").status_code == 400
    assert get(client, "23-11-2026").status_code == 400
    assert get(client, "2026-11-23").status_code == 200
    assert client.get("/api/brief").status_code == 422
    out = get(client, "2026-11-16").json()
    assert out["counts"] == {
        "cards": 0, "listed": 0, "ledger": 0, "over_quota": 0, "withheld": 0, "s2_cards": 0, "s2_listed": 0,
    }  # fmt: skip
    assert out["s2_cards"] == [] and out["s2_listed"] == []
    assert out["week"] == "2026-11-16" and set(out["ledger"]) == set(brief.LEDGER_GROUPS)


def test_the_old_brief_route_is_gone(client):
    assert client.get("/api/cards/brief", params={"week_start": "2026-11-23"}).status_code == 404


def test_it_needs_a_login():
    assert TestClient(app).get("/api/brief", params={"week": "2026-11-23"}).status_code in (401, 403)


def test_cards_are_this_weeks_ready_ones_in_rule_order(client):
    a = add("NCTA", order=(0, 1, 1), day="2026-11-20")
    b = add("NCTB", day="2026-11-24")
    c = add("NCTC", day="2026-11-20")
    d = add("NCTD", day="2026-11-24")
    e = add("NCTE", week=date(2026, 11, 16))
    for sid in (a, b, c, d):
        add_card(sid, "ready")
    add_card(b, "superseded")
    add_card(c, "withheld")
    add_card(e, "ready", week=date(2026, 11, 16))
    out = get(client).json()
    assert [x["nct"] for x in out["cards"]] == ["NCTA", "NCTB", "NCTD", "NCTC"]
    first = out["cards"][0]
    assert (
        first["event_date"] == "2026-11-20" and first["status"] == "ready" and first["week"] == "2026-11-23"
    )
    assert {"id", "body", "materials", "check", "marks"} <= set(
        first
    )  # the card view, plus nct and event_date


def test_listed_rows_say_what_did_not_pass(client):
    add("NCT1", disposition="listed", gate={"is_drug": False, "industry": False, "weights": []}, state="none")
    add(
        "NCT2",
        disposition="listed",
        day="2026-11-26",
        gate={"is_drug": True, "industry": False, "weights": ["jiangsu_site"]},
    )
    add("NCT3", disposition="listed", gate={"is_drug": True, "industry": True, "weights": []})
    add("NCT4", disposition="listed", gate={"is_drug": False, "industry": True, "weights": ["key_trial"]})
    add(
        "NCT5",
        disposition="listed",
        gate={"is_drug": True, "industry": True, "weights": []},
        events=[{"kind": "status:TERMINATED"}, {"kind": "enrollment_cut"}, {"kind": "status:SUSPENDED"}],
        week=date(2026, 11, 16),
    )
    add("NCT6", disposition="ledger")
    out = get(client).json()
    rows = {r["nct"]: r for r in out["listed"]}
    assert [r["nct"] for r in out["listed"]] == ["NCT2", "NCT1", "NCT3", "NCT4"]  # newer first, then nct
    assert rows["NCT1"]["not_passed"] == ["不是药物试验", "申办方和合作方里没有企业", "没有命中份量标签"]
    assert rows["NCT2"]["not_passed"] == ["申办方和合作方里没有企业"]
    assert rows["NCT3"]["not_passed"] == ["没有命中份量标签"]
    assert rows["NCT4"]["not_passed"] == ["不是药物试验"]
    assert rows["NCT1"] == {
        "nct": "NCT1",
        "title": "t NCT1",
        "sponsor": "S NCT1",
        "phase": "二/三期",
        "event_date": "2026-11-24",
        "events": ["主要完成日期推迟"],
        "not_passed": rows["NCT1"]["not_passed"],
        "url": "http://x/NCT1",
    }
    other = get(client, "2026-11-16").json()["listed"][0]
    assert other["events"] == ["状态变为 已终止", "预计人数下调", "状态变为 已暂停"]


def test_the_event_name_is_shared_with_the_card_why():
    assert cards.event_text("status:WITHDRAWN") == "状态变为 已撤回"
    assert cards.event_text("sponsor_change") == "申办方变更"


def ledger_signal(nct, kinds, *, weights=(), day="2026-11-24", gate=None):
    add(
        nct,
        disposition="ledger",
        day=day,
        events=[{"kind": k, "class": "normal"} for k in kinds],
        gate={"weights": list(weights)} if gate is None else gate,
    )


def test_ledger_has_six_groups_each_signal_in_the_first_that_fits(client):
    ledger_signal("NCT01", ["status:COMPLETED", "results_posted"])
    ledger_signal("NCT02", ["status:COMPLETED"], weights=["jiangsu_site"], day="2026-11-25")
    ledger_signal("NCT03", ["status:COMPLETED"], weights=["key_trial"], day="2026-11-01")
    ledger_signal("NCT04", ["status:COMPLETED"], day="2026-11-26")
    ledger_signal("NCT05", ["status:ACTIVE_NOT_RECRUITING", "status:RECRUITING", "new_registration"])
    ledger_signal("NCT06", ["status:RECRUITING", "new_registration"])
    ledger_signal("NCT07", ["new_registration"])
    ledger_signal("NCT08", ["completion_earlier"], gate={})
    ledger_signal("NCT09", [])
    out = get(client).json()
    names = {k: [r["nct"] for r in v] for k, v in out["ledger"].items()}
    assert names == {
        "results_posted": ["NCT01"],
        "completed": ["NCT03", "NCT04", "NCT02"],  # key trial first, then newer first
        "enrollment_closed": ["NCT05"],
        "recruiting": ["NCT06"],
        "new_registration": ["NCT07"],
        "other": ["NCT08", "NCT09"],
    }
    assert out["ledger"]["other"][0]["weights"] == []  # an empty gate
    row = out["ledger"]["completed"][0]
    assert row == {
        "nct": "NCT03",
        "title": "t NCT03",
        "sponsor": "S NCT03",
        "phase": "二/三期",
        "event_date": "2026-11-01",
        "weights": ["key_trial"],
    }
    assert out["counts"]["ledger"] == 9


def test_over_quota_rows_have_the_listed_format(client):
    add("NCT1", state="over_quota", order=(0, 1, 1))
    add("NCT2", state="over_quota", gate={"is_drug": True, "industry": False, "weights": []})
    add("NCT3", state="done")
    add("NCT4", state="over_quota", week=date(2026, 11, 16))
    out = get(client).json()
    assert [r["nct"] for r in out["over_quota"]] == ["NCT1", "NCT2"]
    assert out["over_quota"][0]["not_passed"] == []
    assert out["over_quota"][1]["not_passed"] == ["申办方和合作方里没有企业", "没有命中份量标签"]
    assert out["counts"]["over_quota"] == 2


def test_withheld_signals_with_the_reason(client):
    a = add("NCTA")
    b = add("NCTB")
    c = add("NCTC")
    d = add("NCTD")
    e = add("NCTE", disposition="listed")
    add("NCTF")  # no card at all
    add_card(a, "withheld", check={"template_fact_rejected": True})
    add_card(b, "withheld")
    add_card(c, "withheld")
    add_card(c, "ready", at=T0 + timedelta(minutes=1))  # a ready card: not withheld
    add_card(d, "withheld", check={"template_fact_rejected": True}, at=T0)
    add_card(d, "withheld", check={}, at=T0 + timedelta(minutes=5))  # the latest one counts
    add_card(e, "withheld")
    out = get(client).json()
    by = {r["nct"]: r for r in out["withheld"]}
    assert sorted(by) == ["NCTA", "NCTB", "NCTD"]
    assert by["NCTA"]["reason"] == "程序生成的事实句没有通过核对，需要人看"
    assert by["NCTB"]["reason"] == by["NCTD"]["reason"] == "卡里的事实句没有通过核对，已扣下"
    assert set(by["NCTA"]) == {"nct", "title", "sponsor", "phase", "event_date", "events", "reason"}
    assert out["counts"]["withheld"] == 3 and out["counts"]["cards"] == 1


def test_counts_cover_every_section(client):
    add_card(add("NCT1"), "ready")
    add("NCT2", disposition="listed")
    ledger_signal("NCT3", ["new_registration"])
    add("NCT4", state="over_quota")
    add_card(add("NCT5"), "withheld")
    assert get(client).json()["counts"] == {
        "cards": 1,
        "listed": 1,
        "ledger": 1,
        "over_quota": 1,
        "withheld": 1,
        "s2_cards": 0,
        "s2_listed": 0,
    }


def test_coverage_is_the_newest_first_seen_in_beijing_time(client, monkeypatch):
    out = get(client).json()["coverage"]
    assert out == {
        "source": "clinicaltrials",
        "last_first_seen": "2026-11-25T09:30:00+08:00",
        "last_daily_ok": None,
        "last_weekly_ok": None,
        "note": "当前采集范围是最近更新过的全球药物试验，不是普查盘",
    }
    seen = {}

    def latest(self, source, *, is_demo):
        seen.update(source=source, is_demo=is_demo)
        return None

    monkeypatch.setattr(Fabric, "latest", latest)
    assert get(client).json()["coverage"]["last_first_seen"] is None and seen == {
        "source": "clinicaltrials",
        "is_demo": False,
    }

    def down(self, source, *, is_demo):
        raise FabricError("down", "fabric down")

    monkeypatch.setattr(Fabric, "latest", down)
    res = get(client)
    assert res.status_code == 200 and res.json()["coverage"]["last_first_seen"] is None
    monkeypatch.setattr(
        Fabric, "latest", lambda self, source, *, is_demo: {"first_seen_at": "2026-11-25T12:00:00"}
    )
    assert get(client).json()["coverage"]["last_first_seen"] == "2026-11-25T20:00:00+08:00"


def test_the_brief_writes_nothing(client):
    add_card(add("NCT1"), "ready")
    add("NCT2", disposition="listed")
    add_card(add("NCT3"), "withheld")

    def sizes():
        with db.session() as s:
            return [s.scalar(select(func.count()).select_from(t)) for t in (db.InsightSignal, db.InsightCard)]

    before = sizes()
    get(client)
    assert sizes() == before
