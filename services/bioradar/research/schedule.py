"""Scheduled runs of the insight job (M4): `python -m bioradar.research.schedule daily|weekly`.

daily  = S1 round (intake), S2 round (the CDE lists, M21), then today's urgent cards, then B1 overdue silence (M9).
weekly = last week's cards, S1 and S2 (the Monday before this week, Beijing time).
Every run leaves one row in insight_runs; a failure sets ok false, keeps the error and exits non-zero."""

import json
import logging
import sys
from datetime import UTC, date, datetime, timedelta

from bioradar import db
from bioradar.config import settings
from bioradar.research import cards, detectors, overdue, s2

log = logging.getLogger("bioradar")


def last_monday(now: datetime) -> date:
    """The Monday of the week before the one `now` falls in, by Beijing time."""
    today = now.astimezone(detectors.BEIJING).date()
    return today - timedelta(days=today.weekday() + 7)


def _daily(counts: dict, now: datetime) -> None:
    counts["round"] = cards.round_s1()
    counts["round_s2"] = s2.round_s2(now=now)
    counts["urgent"] = cards.write_urgent(settings(), now=now)
    counts["overdue"] = overdue.intake(now=now)


def _weekly(counts: dict, now: datetime) -> None:
    week = last_monday(now)
    counts["week"] = week.isoformat()
    counts["cards"] = cards.write_week(settings(), week, now=now)
    counts["cards_s2"] = cards.write_week(settings(), week, now=now, signal_type="S2")


JOBS = {"daily": _daily, "weekly": _weekly}


def run(kind: str, now: datetime | None = None) -> dict:
    """Run one job and record it. The start row is committed first, so a run in progress is visible; what the
    job finished before failing (the round of a daily) stays stored. Returns {kind, ok, counts[, error]}."""
    now = now or datetime.now(UTC)
    with db.session() as s:
        row = db.InsightRun(kind=kind, started_at=now)
        s.add(row)
        s.flush()
        run_id = row.id
    counts: dict = {}
    error = None
    try:
        JOBS[kind](counts, now)
    except Exception as exc:
        log.exception("insight %s failed", kind)
        error = (f"{type(exc).__name__}: {exc}")[:500]
    with db.session() as s:
        row = s.get(db.InsightRun, run_id)
        row.finished_at = db.now()
        row.ok = error is None
        row.counts = counts
        row.error = error
    out = {"kind": kind, "ok": error is None, "counts": counts}
    if error:
        out["error"] = error
    return out


def main(argv=None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] not in JOBS:
        sys.exit("usage: python -m bioradar.research.schedule daily|weekly")
    out = run(args[0])
    print(json.dumps(out, ensure_ascii=False, default=str))
    sys.exit(0 if out["ok"] else 1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
