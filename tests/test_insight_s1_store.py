"""S1 storage, weekly cards, replay and the /api/cards week filter (M1-R6, R8, R9, R10), on SQLite with a fake
Fabric, a fake card writer and a fake evaluate."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from bioradar import db
from bioradar.adapters.fabric import FabricError
from bioradar.app import app
from bioradar.config import settings
from bioradar.research import cards, detectors, replay

WEEK = date(2026, 11, 23)
OLD, NEW = "s1.old", "s1.new"
ORDER = ["jiangsu", "key_trial", "stopped"]
T0 = datetime(2026, 11, 25, 8, tzinfo=UTC)


def signal(nct, vid=None, *, disposition="card", order=(1, 1, 1), event_date="2026-11-24", week="2026-11-23"):
    return {
        "signal_type": "S1",
        "rules_version": NEW,
        "object_key": nct,
        "version_id": vid or "v-" + nct,
        "from_version_id": "v0",
        "title": "t " + nct,
        "events": [{"kind": "completion_delay", "class": "deviation"}],
        "event_class": "deviation" if disposition != "ledger" else "normal",
        "gate": {"pass": disposition == "card", "weights": []},
        "disposition": disposition,
        "tags": [],
        "order_key": list(order),
        "event_date": event_date,
        "week": week,
        "trial": {"sponsor": {"name": "X"}},
        "diff": [],
        "text": "",
    }


@pytest.fixture(autouse=True)
def rules_of_the_test(monkeypatch):
    rule = {"version": NEW, "order": ORDER, "quota": {"cards_per_week": 2}}
    monkeypatch.setattr(detectors, "rules", lambda name="s1": rule)
    monkeypatch.setattr(detectors, "mnc", lambda: {"orgs": []}, raising=False)


def add_signal(nct, *, state="queued", **kw):
    """A stored card signal (through queue), then its card_state forced."""
    sig = signal(nct, **kw)
    assert cards.queue([sig]) == 1
    with db.session() as s:
        row = s.scalar(select(db.InsightSignal).where(db.InsightSignal.object_key == nct))
        row.card_state = state
        return row.id


def add_card(signal_id, status, *, week=WEEK, at=T0):
    with db.session() as s:
        s.add(
            db.InsightCard(
                signal_id=signal_id,
                signal_type="S1",
                day="2026-11-25",
                week=week,
                status=status,
                body={},
                check={},
                materials=[],
                tags=[],
                order_key=[1, 1, 1],
                rules_version=NEW,
                created_at=at,
            )
        )


def states():
    with db.session() as s:
        return {r.object_key: r.card_state for r in s.scalars(select(db.InsightSignal))}


@pytest.fixture
def writer(monkeypatch):
    """cards.write_card replaced: records the order, answers the status set for the object (default ready)."""
    calls, answers = [], {}

    def fake(s, payload, current=None, previous=None):
        calls.append(payload["object_key"])
        status = answers.get(payload["object_key"], "ready")
        return {"status": status, "body": {"happened": []}, "check": {}, "materials": [], "model": "fake"}

    monkeypatch.setattr(cards, "write_card", fake)
    monkeypatch.setattr(cards, "_versions", lambda s, sig, fabric=None: ({}, None))
    return calls, answers


# --- R6/R8 queue ---


def test_queue_stores_once_with_columns_state_and_history():
    sigs = [signal("NCT1"), signal("NCT2", disposition="listed"), signal("NCT3", disposition="ledger")]
    assert cards.queue(sigs) == 3
    assert cards.queue(sigs + [signal("NCT4")]) == 1  # the same (type, version) is stored once
    with db.session() as s:
        rows = {r.object_key: r for r in s.scalars(select(db.InsightSignal))}
        assert {k: r.card_state for k, r in rows.items()} == {
            "NCT1": "queued",
            "NCT2": "none",
            "NCT3": "none",
            "NCT4": "queued",
        }
        one = rows["NCT1"]
        assert (one.event_class, one.disposition, one.gate) == ("deviation", "card", sigs[0]["gate"])
        assert (one.event_date, one.week) == (date(2026, 11, 24), WEEK)
        assert one.payload["events"] == sigs[0]["events"] and one.payload["title"] == "t NCT1"
        hist = list(s.scalars(select(db.InsightSignalHistory)))
        assert len(hist) == 4
        h = next(x for x in hist if x.signal_id == one.id)
        assert (h.rules_version, h.event_class, h.disposition) == (NEW, "deviation", "card")
        assert h.events == sigs[0]["events"] and h.gate == sigs[0]["gate"] and h.card_status is None
        assert h.evaluated_at is not None


# --- R8 write_week ---


def test_write_week_orders_by_order_key_then_newer_event_then_object_key(writer):
    calls, _ = writer
    add_signal("NCT5", order=(1, 1, 1), event_date="2026-11-20")
    add_signal("NCT4", order=(1, 1, 1), event_date="2026-11-24")
    add_signal("NCT3", order=(1, 1, 1), event_date="2026-11-24")
    add_signal("NCT2", order=(0, 1, 1), event_date="2026-11-01")
    out = cards.write_week(settings(), "2026-11-23", now=T0)
    assert calls == ["NCT2", "NCT3"]  # quota 2
    assert out == {"ready": 2, "withheld": 0, "failed": 0, "over_quota": 2}
    assert states() == {"NCT2": "done", "NCT3": "done", "NCT4": "over_quota", "NCT5": "over_quota"}
    with db.session() as s:
        made = list(s.scalars(select(db.InsightCard)))
        assert {c.week for c in made} == {WEEK} and {c.day for c in made} == {"2026-11-25"}


def test_write_week_stops_at_the_quota_of_that_week_only(writer):
    calls, _ = writer
    old_week = add_signal("NCT0", state="done", week="2026-11-16")
    add_card(old_week, "ready", week=date(2026, 11, 16))  # another week's card does not count
    add_card(old_week, "ready", week=date(2026, 11, 16))
    add_card(old_week, "ready", week=WEEK)  # one this week
    add_signal("NCT1")
    add_signal("NCT2")
    out = cards.write_week(settings(), "2026-11-23", now=T0)
    assert calls == ["NCT1"] and out["over_quota"] == 1


def test_write_week_with_nothing_to_write_ends_normally(writer):
    calls, _ = writer
    add_signal("NCT1", disposition="listed", state="none")
    assert cards.write_week(settings(), "2026-11-23", now=T0) == {
        "ready": 0,
        "withheld": 0,
        "failed": 0,
        "over_quota": 0,
    }
    assert calls == []


def test_write_week_leaves_signals_with_ready_or_withheld_cards_and_later_weeks(writer):
    calls, _ = writer
    add_card(add_signal("NCT1"), "ready", week=None)
    add_card(add_signal("NCT2"), "withheld", week=None)
    add_signal("NCT3", week="2026-11-30")  # a later week
    add_signal("NCT4", week="2026-11-16")  # an earlier week is still owed
    cards.write_week(settings(), "2026-11-23", now=T0)
    assert calls == ["NCT4"]
    assert states()["NCT3"] == "queued"


def test_write_week_retries_failed_until_three_failed_cards(writer):
    calls, answers = writer
    two = add_signal("NCT1", state="failed")
    three = add_signal("NCT2", state="failed")
    for _ in range(2):
        add_card(two, "failed")
    for _ in range(3):
        add_card(three, "failed")
    answers["NCT1"] = "failed"
    out = cards.write_week(settings(), "2026-11-23", now=T0)
    assert calls == ["NCT1"] and out["failed"] == 1
    assert states() == {"NCT1": "failed", "NCT2": "failed"}
    cards.write_week(settings(), "2026-11-23", now=T0)  # NCT1 now has three failed cards too
    assert calls == ["NCT1"]


def test_write_week_state_after_withheld_and_week_default_arguments(writer):
    _, answers = writer
    answers["NCT1"] = "withheld"
    add_signal("NCT1")
    out = cards.write_week(settings(), "2026-11-23")
    assert out["withheld"] == 1 and states() == {"NCT1": "done"}
    with db.session() as s:
        assert s.scalar(select(db.InsightCard.day)) == datetime.now(detectors.BEIJING).date().isoformat()


def test_card_view_has_the_week():
    add_card(add_signal("NCT1"), "ready")
    with db.session() as s:
        assert cards.card_view(s.scalar(select(db.InsightCard)))["week"] == "2026-11-23"
        s.scalar(select(db.InsightCard)).week = None
        assert cards.card_view(s.scalar(select(db.InsightCard)))["week"] is None


# --- R9 replay ---


class Fabric:
    def __init__(self, broken=()):
        self.broken = set(broken)

    def registry_changes(self, source, ids, **kw):
        if ids[0][2:] in self.broken:
            raise FabricError("down", "fabric down")
        return {ids[0]: {"from_version_id": "v0", "changes": []}}


@pytest.fixture
def verdicts(monkeypatch):
    """detectors.evaluate by object (the trial's nct); None = no event under the new rules."""
    found = {"__out__": set()}  # "__out__": the ncts that are out of scope under the new rules

    class TrialAtlas:  # Atlas as replay reads it: the trial again, with Atlas's verdict on the sponsor
        def __init__(self, *a):
            pass

        def trial(self, nct):
            return {"nct": nct, "phase": ["PHASE3"], "sponsor": {"china": True}}

    monkeypatch.setattr(replay, "Atlas", TrialAtlas)
    monkeypatch.setattr(
        detectors,
        "in_scope",
        lambda trial, facts, rule: (
            None if trial["nct"] in found["__out__"] else {"china_sponsor": True, "jiangsu_site": False}
        ),
    )
    monkeypatch.setattr(detectors, "fetch_version", lambda *a, **k: {"facts": {}}, raising=False)
    monkeypatch.setattr(detectors, "_first_posted", lambda *a, **k: None)
    monkeypatch.setattr(detectors, "evaluate", lambda **kw: found.get(kw["trial"]["nct"]), raising=False)
    return found


def verdict(disposition, kinds=("completion_delay",), **kw):
    return {
        "events": [{"kind": k, "class": "deviation"} for k in kinds],
        "event_class": "deviation" if disposition != "ledger" else "normal",
        "gate": {"pass": disposition == "card", "weights": ["key_trial"]},
        "disposition": disposition,
        "tags": ["key_trial"],
        "order_key": [1, 0, 1],
        "event_date": "2026-11-24",
        "week": "2026-11-23",
        **kw,
    }


def old_signal(nct, cards_of=(), *, version=OLD):
    """A signal as the previous rules left it: payload.triggers, no new columns."""
    payload = {
        "signal_type": "S1",
        "object_key": nct,
        "version_id": "v-" + nct,
        "title": "t " + nct,
        "triggers": [{"kind": "enrollment_drop"}, {"kind": "status:COMPLETED"}],
        "tags": ["phase3"],
        "order_key": [1, 0, 1, 0],
        "trial": {"nct": nct},
    }
    with db.session() as s:
        row = db.InsightSignal(
            signal_type="S1",
            object_key=nct,
            version_id="v-" + nct,
            from_version_id="v0",
            rules_version=version,
            payload=payload,
            tags=["phase3"],
            order_key=[1, 0, 1, 0],
            card_state="done" if cards_of else "queued",
            created_at=T0,
        )
        s.add(row)
        s.flush()
        sid = row.id
    for i, status in enumerate(cards_of):
        add_card(sid, status, week=None, at=T0 + timedelta(minutes=i))
    return sid


def card_rows():
    with db.session() as s:
        return sorted((c.signal_id, c.status, c.week) for c in s.scalars(select(db.InsightCard)))


def test_replay_updates_in_place_and_puts_the_cards_right(verdicts, tmp_path):
    a = old_signal("NCTA", ["failed", "ready", "withheld"])  # -> listed: ready superseded only
    b = old_signal("NCTB", ["ready"])  # -> card: kept, week filled
    c = old_signal("NCTC", ["failed"])  # -> card without a ready card: queued
    d = old_signal("NCTD", ["ready"])  # -> no event any more: ledger
    verdicts.update(NCTA=verdict("listed"), NCTB=verdict("card"), NCTC=verdict("card"))
    out = replay.replay(OLD, fabric=Fabric(), out_dir=str(tmp_path))
    assert out["errors"] == 0 and (out["from_rules"], out["to_rules"]) == (OLD, NEW)
    with db.session() as s:
        sig = {r.object_key: r for r in s.scalars(select(db.InsightSignal))}
        a_sig = sig["NCTA"]
        assert (a_sig.rules_version, a_sig.disposition, a_sig.event_class) == (NEW, "listed", "deviation")
        assert a_sig.week == WEEK and a_sig.event_date == date(2026, 11, 24)
        assert a_sig.tags == ["key_trial"] and a_sig.order_key == [1, 0, 1]
        assert "triggers" not in a_sig.payload and a_sig.payload["title"] == "t NCTA"
        assert a_sig.payload["events"][0]["kind"] == "completion_delay"
        assert a_sig.payload["rules_version"] == NEW and a_sig.payload["disposition"] == "listed"
        assert {k: v.card_state for k, v in sig.items()} == {
            "NCTA": "none",
            "NCTB": "done",
            "NCTC": "queued",
            "NCTD": "none",
        }
        ledger = sig["NCTD"]
        assert (ledger.disposition, ledger.event_class, ledger.gate) == ("ledger", "normal", {})
        assert ledger.payload["events"] == [] and ledger.rules_version == NEW
        cs = {(x.signal_id, x.status): x.week for x in s.scalars(select(db.InsightCard))}
    assert cs[(a, "superseded")] is None and (a, "ready") not in cs
    assert (a, "failed") in cs and (a, "withheld") in cs
    assert cs[(b, "ready")] == WEEK and cs[(c, "failed")] is None
    assert (d, "superseded") in cs


def test_replay_history_and_comparison(verdicts, tmp_path):
    a = old_signal("NCTA", ["failed", "ready"])
    old_signal("NCTB", ["failed"])
    verdicts.update(NCTA=verdict("listed"), NCTB=verdict("card"))
    out = replay.replay(OLD, fabric=Fabric(), out_dir=str(tmp_path))
    with db.session() as s:
        hist = list(s.scalars(select(db.InsightSignalHistory).order_by(db.InsightSignalHistory.evaluated_at)))
    assert len(hist) == 4
    old = next(h for h in hist if h.signal_id == a and h.rules_version == OLD)
    assert old.events == [{"kind": "enrollment_drop"}, {"kind": "status:COMPLETED"}]
    assert (old.card_status, old.event_class, old.disposition, old.gate) == ("ready", None, None, None)
    new = next(h for h in hist if h.signal_id == a and h.rules_version == NEW)
    assert (new.disposition, new.card_status) == ("listed", "superseded")  # no ready card left: the latest
    assert new.events[0]["kind"] == "completion_delay" and new.evaluated_at >= old.evaluated_at
    assert out["before"] == {"signals": 2, "cards_ready": 1}
    assert out["after"] == {"card": 1, "listed": 1, "ledger": 0}
    by = {r["nct"]: r for r in out["rows"]}
    assert by["NCTA"]["old_kinds"] == ["enrollment_drop", "status:COMPLETED"]
    assert by["NCTA"]["old_card_status"] == "ready" and by["NCTA"]["disposition"] == "listed"
    assert by["NCTB"]["old_card_status"] == "failed" and by["NCTB"]["gate"]["pass"] is True
    assert json.loads((tmp_path / f"s1-replay-{NEW}.json").read_text()) == {
        k: v for k, v in out.items() if k not in ("errors", "refresh")
    }


def test_replay_twice_changes_nothing(verdicts, tmp_path):
    old_signal("NCTA", ["ready"])
    old_signal("NCTB", ["failed"])
    old_signal("NCTC", [])
    verdicts.update(NCTA=verdict("card"), NCTB=verdict("listed"))

    def snapshot():
        with db.session() as s:
            sigs = [
                (r.object_key, r.rules_version, r.card_state, r.disposition, r.payload)
                for r in s.scalars(select(db.InsightSignal))
            ]
            hist = [
                (h.signal_id, h.rules_version, h.card_status)
                for h in s.scalars(select(db.InsightSignalHistory))
            ]
        return sorted(sigs, key=str), sorted(hist), card_rows()

    first = replay.replay(OLD, fabric=Fabric(), out_dir=str(tmp_path))
    before = snapshot()
    again = replay.replay(OLD, fabric=Fabric(), out_dir=str(tmp_path))
    assert snapshot() == before

    def plain(out):  # the refresh counts differ: the first run changes the card, the later ones find it right
        return {k: v for k, v in out.items() if k != "refresh"}

    assert plain(again) == plain(first)
    noarg = replay.replay(fabric=Fabric(), out_dir=str(tmp_path))  # nothing is left to replay
    assert plain(noarg) == {**plain(first), "from_rules": None} and snapshot() == before


def test_replay_skips_what_fabric_cannot_answer_and_counts_it(verdicts, tmp_path):
    old_signal("NCTA", ["ready"])
    old_signal("NCTB", ["ready"])
    verdicts.update(NCTA=verdict("card"), NCTB=verdict("card"))
    out = replay.replay(OLD, fabric=Fabric(broken={"NCTB"}), out_dir=str(tmp_path))
    assert out["errors"] == 1 and out["before"]["signals"] == 1
    with db.session() as s:
        row = s.scalar(select(db.InsightSignal).where(db.InsightSignal.object_key == "NCTB"))
        assert row.rules_version == OLD and "triggers" in row.payload
        assert (
            s.scalar(select(db.InsightSignalHistory).where(db.InsightSignalHistory.signal_id == row.id))
            is None
        )
    again = replay.replay(OLD, fabric=Fabric(), out_dir=str(tmp_path))  # a later run picks it up
    assert again["errors"] == 0 and again["before"]["signals"] == 2


def test_replay_without_from_rules_takes_every_other_version(verdicts, tmp_path):
    old_signal("NCTA", [], version="s1.older")
    old_signal("NCTB", [], version=OLD)
    verdicts.update(NCTA=verdict("ledger", kinds=("status:COMPLETED",)), NCTB=verdict("listed"))
    out = replay.replay(fabric=Fabric(), out_dir=str(tmp_path))
    assert out["from_rules"] is None and out["before"]["signals"] == 2
    assert out["after"] == {"card": 0, "listed": 1, "ledger": 1}
    with db.session() as s:
        assert {r.rules_version for r in s.scalars(select(db.InsightSignal))} == {NEW}


def test_replay_writes_no_card(verdicts, writer, tmp_path):
    calls, _ = writer
    old_signal("NCTC", ["failed"])
    verdicts.update(NCTC=verdict("card"))
    replay.replay(OLD, fabric=Fabric(), out_dir=str(tmp_path))
    assert calls == [] and [r[1] for r in card_rows()] == ["failed"]


# --- R10 API ---


def test_cards_api_week_filter_and_default_ready_only():
    sid = add_signal("NCT1")
    add_card(sid, "ready", week=WEEK)
    add_card(sid, "superseded", week=WEEK)
    add_card(sid, "ready", week=date(2026, 11, 16))
    client = TestClient(app)
    client.post("/api/session", json={"credential": settings().dev_credential})
    assert len(client.get("/api/cards").json()) == 2  # ready only
    week = client.get("/api/cards", params={"week": "2026-11-23"}).json()
    assert [(c["status"], c["week"]) for c in week] == [("ready", "2026-11-23")]
    assert client.get("/api/cards", params={"week": "2026-11-09"}).json() == []
    assert client.get("/api/cards", params={"week": "23-11-2026"}).status_code == 422


# --- M12: first_phase3 once per trial ---


def test_first_phase3_is_asked_once_per_trial_only_earlier_other_signals_count():
    from bioradar.research import upgrades

    a = signal("NCT9", "va")
    a["events"] = [{"kind": "first_phase3", "class": "upgrade"}]
    assert cards.queue([a, signal("NCT8", "vc")]) == 2
    assert upgrades.earlier_first_phase3("NCT9", "vb") is True
    assert upgrades.earlier_first_phase3("NCT9", "va") is False  # itself does not count
    assert upgrades.earlier_first_phase3("NCT8", "vb") is False  # no first_phase3 on it
    assert (
        upgrades.earlier_first_phase3("NCT9", "vb", datetime(2000, 1, 1)) is False
    )  # stored later than `before`


# --- M13: replay puts the signals that left the scope out of it ---


def test_replay_marks_out_of_scope_supersedes_ready_cards_and_lists_them(verdicts, tmp_path):
    a = old_signal("NCTA", ["failed", "ready", "withheld"])
    b = old_signal("NCTB", ["ready"])
    verdicts["__out__"].add("NCTA")
    verdicts.update(NCTB=verdict("card"))
    out = replay.replay(OLD, fabric=Fabric(), out_dir=str(tmp_path))
    assert out["out_of_scope"] == ["NCTA"] and out["after"]["out_of_scope"] == 1
    with db.session() as s:
        sig = {r.object_key: r for r in s.scalars(select(db.InsightSignal))}
        cs = {(x.signal_id, x.status) for x in s.scalars(select(db.InsightCard))}
    ours = sig["NCTA"]
    assert (ours.disposition, ours.card_state, ours.gate, ours.tags) == ("out_of_scope", "none", {}, [])
    assert ours.payload["trial"]["sponsor"] == {"china": True}  # the trial was read from Atlas again
    assert (
        (a, "superseded") in cs and (a, "ready") not in cs and (a, "failed") in cs and (a, "withheld") in cs
    )
    assert (b, "ready") in cs and sig["NCTB"].disposition == "card"


# --- 12-01 night: replay of the named signals only, of one week, and its read-only preview ---


def set_columns(nct, **columns):
    with db.session() as s:
        row = s.scalar(select(db.InsightSignal).where(db.InsightSignal.object_key == nct))
        for k, v in columns.items():
            setattr(row, k, v)


def test_replay_only_judges_the_named_signals_and_writes_its_own_file(verdicts, tmp_path):
    old_signal("NCTA", ["ready"])
    old_signal("NCTB", ["ready"])
    verdicts.update(NCTA=verdict("card"), NCTB=verdict("card"))
    out = replay.replay(only=["NCTA"], fabric=Fabric(), out_dir=str(tmp_path))
    assert out["before"]["signals"] == 1 and [r["nct"] for r in out["rows"]] == ["NCTA"]
    with db.session() as s:
        got = {r.object_key: r.rules_version for r in s.scalars(select(db.InsightSignal))}
    assert got == {"NCTA": NEW, "NCTB": OLD}  # the other one is not touched
    assert (tmp_path / f"s1-replay-{NEW}-only.json").exists()
    assert not (tmp_path / f"s1-replay-{NEW}.json").exists()


def test_replay_week_takes_the_signals_of_that_week_only(verdicts, tmp_path):
    old_signal("NCTA", [])
    old_signal("NCTB", [])
    set_columns("NCTA", week=WEEK)
    set_columns("NCTB", week=date(2026, 11, 16))
    verdicts.update(NCTA=verdict("listed"), NCTB=verdict("listed"))
    replay.replay(week="2026-11-23", fabric=Fabric(), out_dir=str(tmp_path))
    with db.session() as s:
        got = {r.object_key: r.rules_version for r in s.scalars(select(db.InsightSignal))}
    assert got == {"NCTA": NEW, "NCTB": OLD}


def test_preview_week_reports_what_would_change_and_changes_nothing(verdicts):
    from bioradar.research import replay_preview

    old_signal("NCTA", [])
    old_signal("NCTB", [], version=NEW)  # already on the current rules, and unchanged by them
    weights = {"pass": True, "weights": ["key_trial"]}
    set_columns("NCTA", week=WEEK, disposition="listed", gate={"pass": False, "weights": []})
    set_columns("NCTB", week=WEEK, disposition="card", gate=weights)
    verdicts.update(NCTA=verdict("card"), NCTB=verdict("card"))
    out = replay_preview.preview(week="2026-11-23", fabric=Fabric(), atlas=replay.Atlas())
    assert out["signals"] == 2 and out["errors"] == 0 and out["listed_to_card"] == ["NCTA"]
    assert out["changed"] == [
        {"nct": "NCTA", "old": "listed", "new": "card", "weights_old": [], "weights_new": ["key_trial"]}
    ]
    with db.session() as s:
        assert {r.object_key: r.rules_version for r in s.scalars(select(db.InsightSignal))} == {
            "NCTA": OLD,
            "NCTB": NEW,
        }
        assert s.scalar(select(db.InsightSignalHistory.id)) is None
