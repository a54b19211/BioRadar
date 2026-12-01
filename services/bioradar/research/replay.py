"""Replay S1 signals under the current rules (M1-R9), in place and without the model:

    python -m bioradar.research.replay [--from-rules VERSION] [--only NCT1,NCT2] [--week MONDAY]

Each signal of the old rules version is re-evaluated from Fabric's diff and version text, updated in place
(payload.events, event_class, gate, disposition, tags, order_key, event_date, week, rules_version), its card
state and cards put right, and its old and new evaluations kept in insight_signal_history. No card is
written; a signal that now needs one is queued for `cards --week`. The comparison file is built from the
history table, so running it again changes nothing and prints the same numbers. At the end the ready cards'
why and fixed gaps are refreshed (cards.refresh_why, M2-R8); its counts come back under `refresh`."""

import argparse
import json
import logging
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from bioradar import db
from bioradar.adapters.atlas import Atlas
from bioradar.adapters.fabric import CURRENT, Fabric
from bioradar.config import settings
from bioradar.research import cards, detectors, upgrades

log = logging.getLogger("bioradar")
OUT_DIR = "/data/tmp"


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _cleared(rule: dict, sig: db.InsightSignal, trial: dict, scope) -> dict:
    """The verdict for a signal with no event now: out of scope when `scope` is None (M13-R5), else a plain
    ledger entry."""
    return {
        "events": [],
        "event_class": "normal",
        "gate": {},
        "disposition": "ledger" if scope else "out_of_scope",
        "tags": [],
        "order_key": [1] * len(rule["order"]),
        "event_date": sig.event_date.isoformat() if sig.event_date else None,
        "week": sig.week.isoformat() if sig.week else None,
        "upgrade_check": None,
        "trial": trial,
        "scope": scope,
    }


def _evaluate(fabric, rule: dict, mnc: dict, sig: db.InsightSignal, atlas=None) -> dict:
    """The current rules' verdict on the signal's version, with the trial read from Atlas again (so it carries
    Atlas's `china`): out_of_scope, or its events; one with no event at all is a ledger entry."""
    payload, now = sig.payload, _aware(sig.created_at)
    cutoff = datetime.now(UTC).isoformat()
    trial = (atlas.trial(sig.object_key) if atlas else None) or payload.get("trial") or {}
    diff = (
        fabric.registry_changes(
            detectors.SOURCE, [sig.version_id], is_demo=False, mode=CURRENT, cutoff=cutoff
        ).get(sig.version_id)
        or {}
    )
    version = detectors.fetch_version(fabric, sig.object_key, sig.version_id, cutoff)
    scope = detectors.in_scope(trial, version.get("facts") or {}, rule)
    if scope is None:
        return _cleared(rule, sig, trial, None)
    first = (
        detectors._first_posted(fabric, sig.object_key, sig.version_id, cutoff)
        if not diff.get("from_version_id")
        else None
    )
    found = detectors.evaluate(
        trial=trial,
        version=version,
        diff=diff,
        first_posted=first,
        rule=rule,
        mnc_rule=mnc,
        now=now,
        atlas=atlas,
        previous_facts=upgrades.previous_loader(fabric, {"record_id": sig.object_key}, diff, cutoff),
        first_done=lambda nct: upgrades.earlier_first_phase3(nct, sig.version_id, sig.created_at),
        scope=scope,
    )
    return {**found, "trial": trial} if found is not None else _cleared(rule, sig, trial, scope)


def _card_status(rows: list[db.InsightCard]) -> str | None:
    """ready if any card is; else the latest card's status; None without a card."""
    if any(c.status == "ready" for c in rows):
        return "ready"
    return max(rows, key=lambda c: c.created_at).status if rows else None


def _has_row(sess, signal_id: str, rules_version: str, reason: str = "") -> bool:
    return (
        sess.scalar(
            select(db.InsightSignalHistory.id).where(
                db.InsightSignalHistory.signal_id == signal_id,
                db.InsightSignalHistory.rules_version == rules_version,
                db.InsightSignalHistory.reason == reason,
            )
        )
        is not None
    )


def _apply(sess, sig: db.InsightSignal, found: dict, rules_version: str, reason: str = "") -> None:
    """Steps 2-5 for one signal: the old row, the in-place update, the cards, the new row."""
    old = sig.rules_version
    rows = list(sess.scalars(select(db.InsightCard).where(db.InsightCard.signal_id == sig.id)))
    if not _has_row(sess, sig.id, old):
        sess.add(
            db.InsightSignalHistory(
                signal_id=sig.id,
                rules_version=old,
                events=sig.payload.get("triggers") or [],
                card_status=_card_status(rows),
                evaluated_at=sig.created_at,
            )
        )
    fields = {k: found[k] for k in ("events", "event_class", "gate", "disposition", "tags", "order_key")}
    fields.update(event_date=found["event_date"], week=found["week"], rules_version=rules_version)
    fields.update(
        upgrade_check=found.get("upgrade_check"),
        trial=found.get("trial") or sig.payload.get("trial"),
        scope=found.get("scope"),
    )
    sig.payload = {**{k: v for k, v in sig.payload.items() if k != "triggers"}, **fields}
    sig.rules_version, sig.tags, sig.order_key = rules_version, found["tags"], found["order_key"]
    sig.event_class, sig.disposition, sig.gate = found["event_class"], found["disposition"], found["gate"]
    sig.event_date, sig.week = cards._day(found["event_date"]), cards._day(found["week"])
    ready = [c for c in rows if c.status == "ready"]
    if found["disposition"] != "card":
        sig.card_state = "none"
        for c in ready:
            c.status = "superseded"
    else:
        sig.card_state = "done" if ready else "queued"
        for c in ready:
            c.week = sig.week
    if not _has_row(sess, sig.id, rules_version, reason):
        sess.add(
            db.InsightSignalHistory(
                signal_id=sig.id,
                rules_version=rules_version,
                reason=reason,
                event_class=found["event_class"],
                disposition=found["disposition"],
                events=found["events"],
                gate=found["gate"],
                card_status=_card_status(rows),
            )
        )


def _report(sess, from_rules: str | None, to_rules: str, only: list[str] | None = None) -> dict:
    """The comparison, read from the history table: each signal's old row against its latest row."""
    hist: dict[str, list[db.InsightSignalHistory]] = {}
    for h in sess.scalars(select(db.InsightSignalHistory).order_by(db.InsightSignalHistory.evaluated_at)):
        hist.setdefault(h.signal_id, []).append(h)
    names = {i: k for i, k in sess.execute(select(db.InsightSignal.id, db.InsightSignal.object_key))}
    rows, ready, after = [], 0, {"card": 0, "listed": 0, "ledger": 0}
    for signal_id, items in hist.items():
        if only is not None and names.get(signal_id) not in only:
            continue
        old = [
            h for h in items if (h.rules_version == from_rules if from_rules else h.rules_version != to_rules)
        ]
        if not old:
            continue
        first, last = old[0], items[-1]
        ready += first.card_status == "ready"
        after[last.disposition] = after.get(last.disposition, 0) + 1
        rows.append(
            {
                "nct": names[signal_id],
                "old_kinds": [e.get("kind") for e in first.events],
                "old_card_status": first.card_status,
                "events": last.events,
                "gate": last.gate,
                "disposition": last.disposition,
            }
        )
    rows.sort(key=lambda r: r["nct"])
    return {
        "from_rules": from_rules,
        "to_rules": to_rules,
        "before": {"signals": len(rows), "cards_ready": ready},
        "after": after,
        "out_of_scope": [row["nct"] for row in rows if row["disposition"] == "out_of_scope"],
        "rows": rows,
    }


def pick(sess, from_rules=None, only=None, week=None) -> list[str]:
    """The ids of the S1 signals to judge again: the named ones (`only`, registration numbers; whatever their
    rules version), else those of `from_rules` (all not on the current version without it), and with `week`
    (a Monday) only those first seen that week."""
    q = select(db.InsightSignal.id).where(db.InsightSignal.signal_type == "S1")
    if only is not None:
        q = q.where(db.InsightSignal.object_key.in_(only))
    elif from_rules:
        q = q.where(db.InsightSignal.rules_version == from_rules)
    else:
        q = q.where(db.InsightSignal.rules_version != detectors.rules("s1")["version"])
    if week is not None:
        q = q.where(db.InsightSignal.week == cards._day(week))
    return list(sess.scalars(q.order_by(db.InsightSignal.created_at, db.InsightSignal.id)))


def replay(
    from_rules: str | None = None,
    *,
    only: list[str] | None = None,
    week: str | None = None,
    fabric=None,
    atlas=None,
    out_dir: str = OUT_DIR,
    reason: str = "",
) -> dict:
    """Re-evaluate the S1 signals of `from_rules` (all not on the current version without it), or only the named
    ones (`only`) or those of one week, write the comparison file and return it with `errors`, the signals Fabric
    could not answer for (skipped) (`reason` is kept on the history row it writes, M60), and `refresh`, the counts of the why refresh (of the named trials only when
    `only` is given)."""
    rule, mnc = detectors.rules("s1"), detectors.mnc()
    current = rule["version"]
    fabric = fabric or Fabric(settings())
    atlas = atlas or Atlas(settings())
    with db.session() as sess:
        ids = pick(sess, from_rules, only, week)
    errors = 0
    for signal_id in ids:
        try:
            with db.session() as sess:
                sig = sess.get(db.InsightSignal, signal_id)
                found = _evaluate(fabric, rule, mnc, sig, atlas)
                _apply(sess, sig, found, current, reason)
        except Exception as exc:  # one signal Fabric cannot answer for must not stop the batch
            errors += 1
            log.warning("replay skipped %s: %s", signal_id, exc)
    with db.session() as sess:
        report = _report(sess, from_rules, current, only)
    suffix = "-only" if only is not None else ""  # a partial replay does not overwrite the whole one's file
    Path(out_dir, f"s1-replay-{current}{suffix}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1)
    )
    try:  # M2-R8: the kept cards get the current why and fixed gaps; a failure here is not the replay's
        refresh = cards.refresh_why(fabric=fabric, only=only)
    except Exception as exc:
        log.warning("refresh-why after replay failed: %s", exc)
        refresh = {"error": str(exc)[:200]}
    return {**report, "errors": errors, "refresh": refresh}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description="Replay S1 signals under the current rules")
    parser.add_argument("--from-rules", help="rules version of the signals to replay")
    parser.add_argument("--only", help="registration numbers (comma-separated): judge these signals only")
    parser.add_argument("--week", help="Monday: judge the signals of that week only")
    args = parser.parse_args()
    names = [x for x in args.only.split(",") if x] if args.only else None
    print(json.dumps(replay(args.from_rules, only=names, week=args.week), ensure_ascii=False))
