"""M4 card writing: --only, over_quota, withheld under the current rules, the day's urgent cards.
SQLite, a fake card writer."""

import itertools
import json
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import func, select

from bioradar import db
from bioradar.config import settings
from bioradar.research import cards, detectors

WEEK = date(2026, 11, 23)
VERSIONS = itertools.count()
NEW, OLD = "s1.new", "s1.old"
NOW = datetime(2026, 11, 24, 20, tzinfo=UTC)  # 04:00 on Wed 25 Nov in Beijing
T0 = datetime(2026, 11, 20, 8, tzinfo=UTC)


@pytest.fixture(autouse=True)
def rule(monkeypatch):
    quota = {"cards_per_week": 3, "urgent_per_day": 2}
    monkeypatch.setattr(
        detectors, "rules", lambda name="s1": {"version": NEW, "order": ["jiangsu"], "quota": quota}
    )
    return quota


@pytest.fixture
def writer(monkeypatch):
    """_card_for replaced: records the objects, answers `answers[nct]` (default ready)."""
    calls, answers = [], {}

    def fake(s, payload, fabric):
        calls.append(payload["object_key"])
        status = answers.get(payload["object_key"], "ready")
        return {"status": status, "body": {}, "check": {}, "materials": [], "model": "fake"}

    monkeypatch.setattr(cards, "_card_for", fake)
    return calls, answers


def add_signal(
    nct,
    *,
    state="queued",
    week=WEEK,
    tags=("jiangsu",),
    order=0,
    day="2026-11-24",
    rules=NEW,
    disposition="card",
):
    payload = {
        "signal_type": "S1",
        "object_key": nct,
        "tags": list(tags),
        "order_key": [order],
        "rules_version": "payload-" + rules,
    }
    with db.session() as s:
        row = db.InsightSignal(
            signal_type="S1",
            object_key=nct,
            version_id=f"v-{nct}-{next(VERSIONS)}",
            rules_version=rules,
            payload=payload,
            tags=list(tags),
            order_key=[order],
            card_state=state,
            event_class="deviation",
            disposition=disposition,
            gate={},
            event_date=date.fromisoformat(day),
            week=week,
        )
        s.add(row)
        s.flush()
        return row.id


def add_card(signal_id, status, *, week=WEEK, rules=NEW, day="2026-11-20", at=T0):
    with db.session() as s:
        s.add(
            db.InsightCard(
                signal_id=signal_id,
                signal_type="S1",
                day=day,
                week=week,
                status=status,
                body={},
                check={},
                materials=[],
                tags=[],
                order_key=[0],
                rules_version=rules,
                created_at=at,
            )
        )


def states():
    with db.session() as s:
        return {r.object_key: r.card_state for r in s.scalars(select(db.InsightSignal))}


def card_list():
    with db.session() as s:
        return sorted(
            (c.signal_id, c.status, c.rules_version, c.week, c.day) for c in s.scalars(select(db.InsightCard))
        )


# --- over_quota and --only ---


def test_over_quota_signals_are_not_picked_up_by_a_later_week(writer, rule):
    calls, _ = writer
    rule["cards_per_week"] = 1
    for i, nct in enumerate(["NCT1", "NCT2", "NCT3"]):
        add_signal(nct, order=i)
    assert cards.write_week(settings(), WEEK, now=NOW) == {
        "ready": 1,
        "withheld": 0,
        "failed": 0,
        "over_quota": 2,
    }
    assert states() == {"NCT1": "done", "NCT2": "over_quota", "NCT3": "over_quota"}
    assert cards.write_week(settings(), WEEK + timedelta(days=7), now=NOW)["ready"] == 0
    assert calls == ["NCT1"] and states()["NCT2"] == "over_quota"


def test_only_writes_an_over_quota_signal_off_the_quota_and_with_the_given_week(writer, rule):
    calls, _ = writer
    rule["cards_per_week"] = 1
    sid = add_signal("NCT2", state="over_quota", week=date(2026, 11, 16), rules=NEW)
    add_signal("NCT3", state="over_quota")  # another registration number: left alone
    add_card(add_signal("NCT9", state="done"), "ready")  # the week is full
    out = cards.write_only(settings(), WEEK, "NCT2", now=NOW)
    assert out == {"ready": 1, "withheld": 0, "failed": 0} and calls == ["NCT2"]
    rows = [c for c in card_list() if c[0] == sid]
    assert rows == [(sid, "ready", NEW, WEEK, "2026-11-25")]  # the week of the argument, the signal's rules
    assert states()["NCT2"] == "done" and states()["NCT3"] == "over_quota"


def test_only_skips_a_signal_with_a_ready_card_and_one_of_a_later_week_or_not_a_card_signal(writer):
    calls, _ = writer
    add_card(add_signal("NCT1", state="queued"), "ready")
    add_signal("NCT1", state="queued", week=date(2026, 11, 30))  # same nct, later week
    add_signal("NCT1", state="over_quota", disposition="listed")
    assert cards.write_only(settings(), WEEK, "NCT1", now=NOW) == {"ready": 0, "withheld": 0, "failed": 0}
    assert calls == []


def test_only_ignores_the_failed_card_limit_and_keeps_a_failed_result_failed(writer):
    calls, answers = writer
    sid = add_signal("NCT1", state="failed")
    for i in range(3):
        add_card(sid, "failed", at=T0 + timedelta(minutes=i))
    assert (
        cards.write_week(settings(), WEEK, now=NOW)["ready"] == 0 and calls == []
    )  # the week stops at three
    answers["NCT1"] = "failed"
    assert cards.write_only(settings(), WEEK, "NCT1", now=NOW)["failed"] == 1
    assert calls == ["NCT1"] and states()["NCT1"] == "failed"


def test_command_line_only_needs_a_week_and_goes_to_write_only(monkeypatch, capsys):
    for argv in (["--only", "NCT1"], ["--week", "2026-11-23", "--only", "NCT1", "--rewrite"]):
        with pytest.raises(SystemExit):
            cards.main(argv)
    monkeypatch.setattr(cards, "write_only", lambda s, week, nct: {"ready": 1, "nct": nct, "week": week})
    cards.main(["--week", "2026-11-23", "--only", "NCT7"])
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {
        "ready": 1,
        "nct": "NCT7",
        "week": "2026-11-23",
    }


# --- withheld ---


def test_withheld_under_an_older_rules_version_is_written_once_more_and_then_settles(writer):
    calls, answers = writer
    sid = add_signal("NCT1", state="queued", rules=NEW)
    add_card(sid, "withheld", rules=OLD)
    answers["NCT1"] = "withheld"
    assert cards.write_week(settings(), WEEK, now=NOW)["withheld"] == 1 and calls == ["NCT1"]
    assert sorted(c[1:3] for c in card_list()) == [
        ("withheld", NEW),
        ("withheld", OLD),
    ]  # the signal's column
    assert states()["NCT1"] == "done"
    with db.session() as s:
        s.scalar(select(db.InsightSignal)).card_state = "queued"  # a replay queues it again, same rules
    cards.write_week(settings(), WEEK, now=NOW)
    assert calls == ["NCT1"] and states()["NCT1"] == "done"  # not written again, settled


def test_withheld_under_the_current_rules_version_is_not_rewritten_and_is_marked_done(writer):
    calls, _ = writer
    add_card(add_signal("NCT1", state="queued"), "withheld", rules=NEW)
    add_card(add_signal("NCT2", state="failed"), "withheld", rules=NEW)
    add_signal("NCT3", state="queued")
    cards.write_week(settings(), WEEK, now=NOW)
    assert calls == ["NCT3"]
    assert states() == {"NCT1": "done", "NCT2": "done", "NCT3": "done"}


def test_withheld_judged_by_its_latest_card_and_a_ready_card_always_wins(writer):
    calls, _ = writer
    a = add_signal("NCTA", state="queued")
    add_card(a, "withheld", rules=NEW, at=T0)
    add_card(a, "withheld", rules=OLD, at=T0 + timedelta(hours=1))  # the latest is the old one
    b = add_signal("NCTB", state="queued")
    add_card(b, "withheld", rules=OLD)
    add_card(b, "ready", rules=OLD, at=T0 + timedelta(hours=1))
    cards.write_week(settings(), WEEK, now=NOW)
    assert calls == ["NCTA"]


# --- urgent ---


def urgent_world():
    ids = {n: add_signal(n, order=o) for n, o in [("NCTA", 0), ("NCTB", 1), ("NCTC", 2)]}
    add_signal("NCTD", tags=("key_trial",))  # no jiangsu tag
    add_signal("NCTE", week=date(2026, 11, 16))  # another week
    add_signal("NCTF", state="over_quota", order=5)
    add_signal("NCTG", state="none", disposition="listed")
    return ids


def test_urgent_writes_two_a_day_in_rule_order_with_the_signals_week(writer):
    calls, _ = writer
    urgent_world()
    assert cards.write_urgent(settings(), now=NOW) == {"ready": 2, "withheld": 0, "failed": 0}
    assert calls == ["NCTA", "NCTB"]
    assert {(c[3], c[4]) for c in card_list()} == {(WEEK, "2026-11-25")}  # Beijing's day, the signal's week
    assert cards.write_urgent(settings(), now=NOW)["ready"] == 0 and calls == [
        "NCTA",
        "NCTB",
    ]  # the day is used
    assert cards.write_urgent(settings(), now=NOW + timedelta(days=1))["ready"] == 1
    assert calls == ["NCTA", "NCTB", "NCTC"]
    assert states()["NCTF"] == "over_quota" and states()["NCTD"] == "queued"


def test_urgent_leaves_signals_with_a_ready_or_withheld_card_and_retries_a_failed_one(writer):
    calls, _ = writer
    add_card(add_signal("NCTA", order=0), "ready")
    add_card(add_signal("NCTB", order=1, state="done"), "withheld")
    add_card(add_signal("NCTC", order=2, state="failed"), "failed")
    add_signal("NCTD", order=3)
    cards.write_urgent(settings(), now=NOW)
    assert calls == ["NCTC", "NCTD"]


def test_urgent_does_nothing_when_the_week_is_full_and_does_not_mark_over_quota(writer):
    calls, _ = writer
    for i in range(3):
        add_card(add_signal(f"NCTR{i}", state="done", tags=()), "ready")
    add_signal("NCTA")
    assert cards.write_urgent(settings(), now=NOW) == {"ready": 0, "withheld": 0, "failed": 0}
    assert calls == [] and states()["NCTA"] == "queued"


def test_urgent_stops_when_a_card_fills_the_week(writer, rule):
    calls, _ = writer
    rule["cards_per_week"] = 1
    urgent_world()
    cards.write_urgent(settings(), now=NOW)
    assert calls == ["NCTA"]


def test_urgent_dry_run_lists_the_first_two_without_writing(writer, capsys):
    calls, _ = writer
    add_card(urgent_world()["NCTA"], "ready")  # a card does not matter to the preview

    def sizes():
        with db.session() as s:
            return [s.scalar(select(func.count()).select_from(t)) for t in (db.InsightSignal, db.InsightCard)]

    before = sizes()
    assert cards.urgent_preview(date(2026, 11, 26)) == ["NCTA", "NCTB"]
    assert cards.urgent_preview(date(2026, 11, 29)) == ["NCTA", "NCTB"]  # the Sunday: the same week
    assert cards.urgent_preview(date(2026, 11, 22)) == ["NCTE"]  # the Sunday before: last week
    cards.main(["--urgent", "--dry-run", "--as-of", "2026-11-26"])
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"urgent": ["NCTA", "NCTB"]}
    assert sizes() == before and calls == []


def test_command_line_urgent_and_its_combinations(writer, monkeypatch, capsys):
    for argv in (
        ["--dry-run"],
        ["--as-of", "2026-11-26"],
        ["--urgent", "--as-of", "2026-11-26"],
        ["--urgent", "--week", "2026-11-23"],
        ["--urgent", "--refresh-why"],
        ["--urgent", "--only", "NCT1"],
    ):
        with pytest.raises(SystemExit) as stop:
            cards.main(argv)
        assert stop.value.code == 2
    monkeypatch.setattr(cards, "write_urgent", lambda s: {"ready": 0, "withheld": 0, "failed": 0})
    cards.main(["--urgent"])
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"ready": 0, "withheld": 0, "failed": 0}
