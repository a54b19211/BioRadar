"""Replay, then read the change feed again from the start under the current rules (M13-R5).

    python -m bioradar.research.reread [--from-rules VERSION] [--dry-run]

1. Replay: the signals of the old rules version are evaluated again in place, with the trial read
   from Atlas again; those no longer in scope become out_of_scope (their ready cards superseded).
2. Reread: the feed is read from the start (a cursor of its own, `r:<rules version>`; the S1 cursor
   is not touched). Versions that already have a signal are skipped. Only trials Atlas already holds
   are read (no sync: it would ask the model about every new sponsor). A version counts as "new" at
   the time the feed first showed it. New card signals of the last `reread.recent_weeks` weeks queue
   as usual; older ones are only recorded and get no card. The weekly card quota does not change.
3. /data/tmp/s1-reread-<rules version>.json: out_of_scope (nct list), new_signals (card/listed/
   ledger), new_by_jiangsu_site, new_cards (nct list: the cards this adds). The last line of output
   has the same four and the counts of the run. --dry-run reads and counts but writes nothing (no
   replay, no signal, no cursor, no file): run it first to see how many cards would be added.
Can be stopped and run again: it goes on from its cursor."""

import argparse
import json
import logging
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from bioradar import db
from bioradar.adapters.atlas import Atlas
from bioradar.adapters.fabric import Fabric
from bioradar.config import settings
from bioradar.research import cards, detectors, replay

log = logging.getLogger("bioradar")
OUT_DIR = "/data/tmp"


def hold_before(rule: dict, today: date) -> date:
    """The first Monday whose new card signals still queue: this week and the `recent_weeks - 1` before it."""
    monday = today - timedelta(days=today.weekday())
    return monday - timedelta(weeks=rule["reread"]["recent_weeks"] - 1)


def _known_versions() -> set[str]:
    with db.session() as sess:
        rows = sess.scalars(select(db.InsightSignal.version_id).where(db.InsightSignal.signal_type == "S1"))
        return set(rows)


def _cursor_value(name: str) -> int:
    with db.session() as sess:
        row = sess.get(db.InsightCursor, name)
        return row.value if row else 0


def _save_cursor(name: str, value: int) -> None:
    with db.session() as sess:
        cards._cursor(sess, name).value = value


def read_feed(fabric, atlas, rule: dict, *, dry_run: bool, now: datetime) -> tuple[list[dict], dict]:
    """Read the feed to its end; returns the new signals (stored unless dry_run) and the summed counts."""
    name, held_from = f"r:{rule['version']}", hold_before(rule, now.astimezone(detectors.BEIJING).date())
    cursor, known = _cursor_value(name), _known_versions()
    signals, totals = [], {}
    while True:
        batch, end, counts = detectors.s1_round(fabric, atlas, after=cursor, now=now, skip=known, reread=True)
        for key, value in counts.items():
            totals[key] = totals.get(key, 0) + value
        if end == cursor:
            return signals, totals
        if not dry_run:
            cards.queue(batch, held_from)
            _save_cursor(name, end)
        known |= {sig["version_id"] for sig in batch}
        signals, cursor = signals + batch, end


def report(signals: list[dict], out_of_scope: list[str], held_from: date) -> tuple[dict, int]:
    """The four keys of the output file, and how many new card signals were only recorded (too old)."""
    by_disposition = {"card": 0, "listed": 0, "ledger": 0}
    for sig in signals:
        by_disposition[sig["disposition"]] = by_disposition.get(sig["disposition"], 0) + 1
    asked = [s for s in signals if s["disposition"] == "card" and cards._owes_card(s, held_from)]
    body = {
        "out_of_scope": sorted(out_of_scope),
        "new_signals": by_disposition,
        "new_by_jiangsu_site": sum(not (s.get("scope") or {}).get("china_sponsor") for s in signals),
        "new_cards": sorted(s["object_key"] for s in asked),
    }
    return body, by_disposition["card"] - len(asked)


def reread(
    from_rules: str | None = None,
    *,
    dry_run: bool = False,
    fabric=None,
    atlas=None,
    now=None,
    out_dir: str = OUT_DIR,
) -> dict:
    started, now = time.monotonic(), now or datetime.now(UTC)
    rule = detectors.rules("s1")
    fabric, atlas = fabric or Fabric(settings()), atlas or Atlas(settings())
    replayed = {"out_of_scope": [], "errors": 0}
    if not dry_run:
        replayed = replay.replay(from_rules, fabric=fabric, atlas=atlas, out_dir=out_dir)
    signals, counts = read_feed(fabric, atlas, rule, dry_run=dry_run, now=now)
    held_from = hold_before(rule, now.astimezone(detectors.BEIJING).date())
    body, held = report(signals, replayed["out_of_scope"], held_from)
    if not dry_run:
        Path(out_dir, f"s1-reread-{rule['version']}.json").write_text(
            json.dumps(body, ensure_ascii=False, indent=1)
        )
    return {
        **body,
        "dry_run": dry_run,
        "versions_read": counts.get("versions", 0),
        "not_in_atlas": counts.get("not_in_atlas", 0),
        "skipped_known": counts.get("skipped_known", 0),
        "held_old_cards": held,
        "errors": replayed["errors"],
        "seconds": round(time.monotonic() - started, 1),
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description="Replay, then reread the feed under the current S1 rules")
    parser.add_argument("--from-rules", help="rules version of the signals to replay")
    parser.add_argument("--dry-run", action="store_true", help="count what a reread would add; write nothing")
    args = parser.parse_args()
    print(json.dumps(reread(args.from_rules, dry_run=args.dry_run), ensure_ascii=False))
