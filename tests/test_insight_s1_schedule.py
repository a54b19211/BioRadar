"""Scheduled runs (M4): insight_runs rows, the daily and weekly jobs, brief coverage, the systemd units."""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from bioradar import db
from bioradar.research import brief, cards, overdue, s2, schedule

UNITS = Path(__file__).resolve().parents[1] / "ops" / "systemd"
# Monday 2026-11-30 08:00 Beijing time
MON_8AM = datetime(2026, 11, 30, 0, 0, tzinfo=UTC)


def runs():
    with db.session() as s:
        rows = list(s.scalars(select(db.InsightRun).order_by(db.InsightRun.started_at)))
        s.expunge_all()
        return rows


@pytest.fixture
def fakes(monkeypatch):
    calls = {}
    monkeypatch.setattr(cards, "round_s1", lambda **kw: calls.setdefault("round", {"signals": 3}))
    monkeypatch.setattr(
        cards, "write_urgent", lambda s, now=None: calls.setdefault("urgent", {"ready": 1}), raising=False
    )

    monkeypatch.setattr(s2, "round_s2", lambda now=None: calls.setdefault("round_s2", {"signals": 1}))

    def write_week(s, week, now=None, signal_type="S1"):
        calls["week"] = week
        return {"ready": 2} if signal_type == "S1" else {"ready": 1}

    monkeypatch.setattr(cards, "write_week", write_week)
    monkeypatch.setattr(overdue, "intake", lambda now=None: calls.setdefault("overdue", {"new": 0}))
    return calls


def test_daily_ok(fakes, capsys):
    with pytest.raises(SystemExit) as ex:
        schedule.main(["daily"])
    assert ex.value.code == 0
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert last == {
        "kind": "daily",
        "ok": True,
        "counts": {
            "round": {"signals": 3},
            "round_s2": {"signals": 1},
            "urgent": {"ready": 1},
            "overdue": {"new": 0},
        },
    }
    (row,) = runs()
    assert (row.kind, row.ok, row.error) == ("daily", True, None)
    assert row.finished_at is not None
    assert row.counts == last["counts"]


def test_daily_urgent_fails_keeps_round(monkeypatch, fakes, capsys):
    def boom(s, now=None):
        raise RuntimeError("urgent broke")

    monkeypatch.setattr(cards, "write_urgent", boom, raising=False)
    with pytest.raises(SystemExit) as ex:
        schedule.main(["daily"])
    assert ex.value.code == 1
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["ok"] is False
    (row,) = runs()
    assert row.ok is False
    assert "urgent broke" in row.error
    assert row.finished_at is not None
    assert row.counts == {"round": {"signals": 3}, "round_s2": {"signals": 1}}


def test_daily_overdue_fails_keeps_the_s1_steps(monkeypatch, fakes):
    def down(now=None):
        raise RuntimeError("atlas down")

    monkeypatch.setattr(overdue, "intake", down)
    out = schedule.run("daily")
    assert out["ok"] is False and "atlas down" in out["error"]
    (row,) = runs()
    assert row.ok is False and row.counts == {"round": {"signals": 3}, "round_s2": {"signals": 1}, "urgent": {"ready": 1}}


def test_error_text_is_cut(monkeypatch, fakes):
    monkeypatch.setattr(cards, "round_s1", lambda **kw: (_ for _ in ()).throw(ValueError("x" * 2000)))
    out = schedule.run("daily")
    assert out["ok"] is False
    assert len(runs()[0].error) == 500


def test_weekly_uses_last_monday(fakes):
    out = schedule.run("weekly", now=MON_8AM)
    assert fakes["week"] == date(2026, 11, 23)
    assert out["counts"] == {"week": "2026-11-23", "cards": {"ready": 2}, "cards_s2": {"ready": 1}}
    assert runs()[0].kind == "weekly"


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 11, 29, 15, 59, tzinfo=UTC), date(2026, 11, 16)),  # Sunday 23:59 Beijing
        (datetime(2026, 11, 29, 16, 0, tzinfo=UTC), date(2026, 11, 23)),  # Monday 00:00 Beijing
        (datetime(2026, 12, 2, 3, 0, tzinfo=UTC), date(2026, 11, 23)),  # Wednesday
    ],
)
def test_last_monday_edges(moment, expected):
    assert schedule.last_monday(moment) == expected


def test_start_row_visible_while_running(monkeypatch, fakes):
    seen = []
    monkeypatch.setattr(cards, "round_s1", lambda **kw: seen.append(runs()) or {})
    schedule.run("daily")
    (row,) = seen[0]
    assert row.kind == "daily"
    assert row.ok is None
    assert row.finished_at is None


def test_usage_error():
    with pytest.raises(SystemExit) as ex:
        schedule.main(["hourly"])
    assert ex.value.code != 0


def add_run(kind, ok, finished):
    with db.session() as s:
        s.add(
            db.InsightRun(kind=kind, started_at=finished - timedelta(minutes=1), finished_at=finished, ok=ok)
        )


def test_coverage_last_ok():
    cov = brief.coverage(fabric=_NoFabric())
    assert cov["last_daily_ok"] is None
    assert cov["last_weekly_ok"] is None
    add_run("daily", True, datetime(2026, 11, 24, 23, 30, tzinfo=UTC))
    add_run("daily", True, datetime(2026, 11, 25, 23, 30, tzinfo=UTC))
    add_run("daily", False, datetime(2026, 11, 26, 23, 30, tzinfo=UTC))  # failed: not counted
    add_run("weekly", False, datetime(2026, 11, 27, 0, 0, tzinfo=UTC))
    cov = brief.coverage(fabric=_NoFabric())
    assert cov["last_daily_ok"] == "2026-11-26T07:30:00+08:00"
    assert cov["last_weekly_ok"] is None
    add_run("weekly", True, datetime(2026, 11, 22, 16, 0, tzinfo=UTC))
    assert brief.coverage(fabric=_NoFabric())["last_weekly_ok"] == "2026-11-23T00:00:00+08:00"


class _NoFabric:
    def latest(self, source, *, is_demo):
        raise RuntimeError("down")


def unit(name):
    return (UNITS / name).read_text()


def test_timer_units():
    daily, weekly = unit("bioradar-insight-daily.timer"), unit("bioradar-insight-weekly.timer")
    assert "OnCalendar=*-*-* 07:30:00 Asia/Shanghai" in daily
    assert "OnCalendar=Mon *-*-* 08:00:00 Asia/Shanghai" in weekly
    for text in (daily, weekly):
        assert "Persistent=true" in text
        assert "WantedBy=timers.target" in text


@pytest.mark.parametrize("kind", ["daily", "weekly"])
def test_service_units(kind):
    text = unit(f"bioradar-insight-{kind}.service")
    assert "Type=oneshot" in text
    assert f"-m bioradar.research.schedule {kind}\n" in text
    assert "EnvironmentFile=%h/.config/bioradar/radar.env" in text
