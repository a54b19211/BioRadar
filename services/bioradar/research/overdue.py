"""B1 overdue silence (M9): trials whose estimated primary completion is long past while the registry
still shows them open. Atlas answers which trials are overdue, or due in the next four weeks (GET /api/due,
M8); this module keeps the gate (rules/b1.json), stores each newly overdue trial once as a B1 signal, and
fills the weekly brief.

    python -m bioradar.research.overdue --as-of 2026-11-26 --dry-run   print the counts, write nothing
    python -m bioradar.research.overdue                                store today's new B1 signals

B1 never makes a card (card_state none, disposition listed). One list of silent trials serves everyone: the
stored B1 signals that are not cleared (GET /api/overdue, the 业务全景 page, the current week of the weekly
brief). Every `intake` run brings it up to date with Atlas's answer as of today: a trial Atlas no longer lists
(its completion date moved on, or its status became completed / terminated / withdrawn) gets cleared_on and
cleared_reason and leaves the list (the signal itself is never deleted); one still listed takes today's
figures; a new one is added. A past week of the brief is asked of Atlas as of that week's Sunday; the current
week as of today, never a Sunday that has not come.

The order after a new census is: collect -> census -> `scripts/radar.sh run bioradar.research.overdue`."""

import argparse
import json
import logging
import sys
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select

from bioradar import db
from bioradar.adapters.atlas import Atlas
from bioradar.config import settings
from bioradar.research import cards, detectors, trial_view
from bioradar.vocab import phase_zh

log = logging.getLogger("bioradar")

LIMIT = 20000  # what Atlas may hand over in one answer (M8); less than that is never taken as the whole
CURSOR = "b1"  # insight_cursors.value 1 once the first run has stored the baseline (M9-R3)
TERMINAL = ("COMPLETED", "TERMINATED", "WITHDRAWN")
UPDATE_KINDS = ("never_updated", "updated_still_open")
LIST_MAX = 5000


class DueIncomplete(Exception):
    """Atlas did not give every trial it counted (truncated): storing part of them would be wrong."""


def rules() -> dict:
    return detectors.rules("b1")


def gate(item: dict, rule: dict | None = None) -> bool:
    """M9-R1: in scope (a China sponsor not waiting for review, or a Jiangsu site), has a company,
    is a key trial.
    A sponsor Atlas has no row for (needs_review null) is not in scope by its country."""
    g = (rule or rules())["gate"]
    country_ok = item.get("sponsor_country") in g["sponsor_country"] and item.get("needs_review") is False
    in_scope = country_ok or bool(item.get("jiangsu_site"))
    industry = item.get("lead_class") == g["industry_class"] or any(
        c.get("class") == g["industry_class"] for c in item.get("collaborators") or []
    )
    key = g["key_trial"]
    key_trial = key["phase"] in (item.get("phases") or []) or (
        item.get("allocation") == "RANDOMIZED"
        and (item.get("enrollment") or 0) >= key["randomized_min_enrollment"]
    )
    return in_scope and industry and key_trial


def today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(detectors.BEIJING).date()


def monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def fetch(atlas, as_of: date, window: str) -> tuple[list[dict], dict]:
    """The trials Atlas lists for `window` as of `as_of` that pass the gate, and the census snapshot used."""
    out = atlas.due(window, as_of.isoformat(), limit=LIMIT)
    if out.get("truncated") or out.get("count", 0) > len(out.get("items", [])):
        raise DueIncomplete(
            f"atlas_due_truncated: {out.get('count')} counted, {len(out.get('items', []))} given"
        )
    rule = rules()
    items = [i for i in out["items"] if gate(i, rule)]
    snapshot = {
        "pull_id": out.get("pull_id"),
        "pull_finished_at": out.get("pull_finished_at"),
        "as_of": out["as_of"],
    }
    return items, snapshot


def clear_reason(nct: str, as_of: date, view: dict | None = None) -> str:
    """Why a trial left the list, from the registry's current record (Fabric); `view` is that record as
    trial_view gives it."""
    try:
        fields = ((view or trial_view.trial_view(nct)) or {}).get("fields") or {}
    except Exception as exc:  # the list is still right without the reason
        log.warning("clear reason of %s: %s", nct, exc)
        return "原因待查（登记库暂时读不到）"
    status, due = fields.get("status"), fields.get("primary_completion_date")
    if status in TERMINAL:
        return f"试验状态变为“{cards.zh('status', status)}”"
    shown = cards._ymd(due)
    # a date only to the month is not yet due during that month
    if shown and (
        (shown[0], shown[1]) >= (as_of.year, as_of.month) if shown[2] is None else date(*shown) > as_of
    ):
        return f"主要完成日期改为 {due}，还没到"
    return "登记更新后不再算到期没有动静"


def _bring_up_to_date(stored: list, items: list[dict], as_of: date, snapshot: dict, why_of) -> int:
    """Refresh the stored B1 signals against the live list `items`; returns how many were newly cleared."""
    live = {f"{i['nct']}@{i['due_date']}": i for i in items}
    cleared = 0
    for row in stored:
        payload, item = row.payload or {}, live.get(row.version_id)
        if item is None:
            if not payload.get("cleared_on"):
                reason = why_of(payload.get("nct") or row.object_key, as_of)
                row.payload = {**payload, "cleared_on": as_of.isoformat(), "cleared_reason": reason}
                cleared += 1
        else:
            row.payload = {
                **item,
                "signal_type": "B1",
                "stock": bool(payload.get("stock")),
                "as_of": as_of.isoformat(),
                "pull_id": snapshot.get("pull_id"),
                "pull_finished_at": snapshot.get("pull_finished_at"),
            }
    return cleared


def would_clear(items: list[dict]) -> int:
    """How many stored, not yet cleared B1 signals the live list `items` no longer holds (reads only)."""
    live = {f"{i['nct']}@{i['due_date']}" for i in items}
    with db.session() as sess:
        rows = sess.scalars(select(db.InsightSignal).where(db.InsightSignal.signal_type == "B1"))
        return sum(1 for r in rows if r.version_id not in live and not (r.payload or {}).get("cleared_on"))


def intake(now: datetime | None = None, atlas=None, why_of=None) -> dict:
    """The daily step (M9-R2, R3): store each overdue trial that passes the gate once per (registration
    number,
    due date). The first run ever stores the baseline (stock true); later runs store only the new ones (stock
    false). Every run also brings the stored list up to date with Atlas's answer: a stored trial that is no
    longer listed gets payload.cleared_on, one that is listed again loses it, the others take the day's
    figures (overdue days, update kind ...). All of it in one transaction: a run that fails stores nothing
    and does not move the baseline."""
    as_of = today(now)
    items, snapshot = fetch(atlas or Atlas(settings()), as_of, "overdue")
    rule = rules()
    new = 0
    with db.session() as sess:
        cursor = sess.get(db.InsightCursor, CURSOR)
        first = cursor is None or not cursor.value
        stored = list(sess.scalars(select(db.InsightSignal).where(db.InsightSignal.signal_type == "B1")))
        have = {r.version_id for r in stored}
        cleared = _bring_up_to_date(stored, items, as_of, snapshot, why_of or clear_reason)
        for item in sorted(items, key=lambda i: (i["due_date"], i["nct"])):
            version_id = f"{item['nct']}@{item['due_date']}"
            if version_id in have:
                continue
            have.add(version_id)
            sess.add(
                db.InsightSignal(
                    signal_type="B1",
                    object_key=item["nct"],
                    version_id=version_id,
                    rules_version=rule["version"],
                    payload={**item, "signal_type": "B1", "stock": first, "as_of": as_of.isoformat()},
                    tags=[],
                    order_key=[],
                    card_state="none",
                    event_class="overdue",
                    disposition="listed",
                    gate={"pass": True},
                    event_date=date.fromisoformat(item["due_date"]),
                    week=monday(as_of),
                )
            )
            new += 1
        if cursor is None:
            sess.add(db.InsightCursor(name=CURSOR, value=1))
        else:
            cursor.value = 1
    log.info("insight b1 intake: %s new, baseline=%s", new, first)
    return {
        "as_of": as_of.isoformat(),
        "pull_id": snapshot["pull_id"],
        "overdue_gated": len(items),
        "new": new,
        "stock": new if first else 0,
        "cleared": cleared,
    }


def _row(item: dict) -> dict:
    return {
        "nct": item["nct"],
        "title": item.get("title") or "",
        "sponsor": item.get("lead_sponsor"),
        "phase": phase_zh(item.get("phases")),
        "due_date": item["due_date"],
        "overdue_days": item.get("overdue_days"),
        "kind": item.get("kind"),
        "update_kind": item.get("update_kind"),
        "last_update_posted": item.get("last_update_posted"),
        "sponsor_country": item.get("sponsor_country"),
        "jiangsu_site": bool(item.get("jiangsu_site")),
    }


def new_of_week(week: date) -> list[dict]:
    """M9-R5 overdue_new: the B1 signals stored in `week` that are not baseline, updated ones first."""
    with db.session() as sess:
        sigs = list(
            sess.scalars(
                select(db.InsightSignal).where(
                    db.InsightSignal.signal_type == "B1", db.InsightSignal.week == week
                )
            )
        )
    rows = [_row(s.payload) for s in sigs if not (s.payload or {}).get("stock")]
    rows.sort(key=lambda r: (r["update_kind"] != "updated_still_open", r["due_date"], r["nct"]))
    return rows


def as_of_for(week: date, now: datetime | None = None) -> date:
    """The day a week's figures are as of: that week's Sunday, or today when the week is not over."""
    return min(week + timedelta(days=6), today(now))


def stock_of(week: date, atlas=None, now: datetime | None = None) -> dict | None:
    """M9-R5 overdue_stock: how many trials are silent, by update kind, with the census snapshot and the
    day it is as of. The current week reads the stored list (the one /api/overdue and the 业务全景 page
    read), so the numbers are the same; a week that is over is asked of Atlas as of its Sunday. None when
    it cannot be said."""
    as_of = as_of_for(week, now)
    if as_of >= today(now):
        rows = listing(limit=LIST_MAX)
        kinds = [r.get("update_kind") for r in rows]
        snap = {k: (rows[0].get(k) if rows else None) for k in ("pull_id", "pull_finished_at")}
        return {
            "count": len(rows),
            **{k: kinds.count(k) for k in UPDATE_KINDS},
            **snap,
            "as_of": as_of.isoformat(),
        }
    try:
        items, snap = fetch(atlas or Atlas(settings()), as_of, "overdue")
    except Exception as exc:  # the rest of the brief is still worth reading
        log.warning("brief overdue_stock: %s", exc)
        return None
    kinds = [i.get("update_kind") for i in items]
    return {"count": len(items), **{k: kinds.count(k) for k in UPDATE_KINDS}, **snap}


def calendar_of(week: date, atlas=None, now: datetime | None = None) -> list[dict]:
    """M9-R5 calendar: what Atlas lists as due in the four weeks after the day the week's figures are as of
    (see as_of_for), through the same gate, earliest first. Empty when Atlas cannot say."""
    try:
        items, _ = fetch(atlas or Atlas(settings()), as_of_for(week, now), "upcoming")
    except Exception as exc:
        log.warning("brief calendar: %s", exc)
        return []
    return sorted((_row(i) for i in items), key=lambda r: (r["due_date"], r["nct"]))


def listing(
    update_kind: str | None = None, stock: bool | None = None, limit: int = 2000, cleared: bool = False
) -> list[dict]:
    """M9-R6, GET /api/overdue: the B1 signals still on the list (not cleared), oldest due date first; by
    update kind and stock. `cleared` gives the ones that left it instead, with cleared_on and
    cleared_reason."""
    with db.session() as sess:
        sigs = list(sess.scalars(select(db.InsightSignal).where(db.InsightSignal.signal_type == "B1")))
    sigs.sort(key=lambda s: (s.event_date or date.min, s.object_key))
    out = []
    for s in sigs:
        p = s.payload or {}
        if bool(p.get("cleared_on")) != cleared:
            continue
        if (update_kind and p.get("update_kind") != update_kind) or (
            stock is not None and bool(p.get("stock")) != stock
        ):
            continue
        out.append({**p, "version_id": s.version_id, "week": s.week.isoformat() if s.week else None})
        if len(out) >= limit:
            break
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="bioradar.research.overdue")
    ap.add_argument("--as-of", help="YYYY-MM-DD; default today (Beijing)")
    ap.add_argument("--dry-run", action="store_true", help="print the counts, write nothing")
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        as_of = date.fromisoformat(args.as_of) if args.as_of else today()
    except ValueError:
        ap.error("--as-of must be a date, YYYY-MM-DD")
    if args.dry_run:
        items, _ = fetch(Atlas(settings()), as_of, "overdue")
        kinds = [i["kind"] for i in items]
        out = {
            "overdue": len(items),
            "open_recruiting": kinds.count("open_recruiting"),
            "followup_overdue": kinds.count("followup_overdue"),
            "would_clear": would_clear(items),
        }
    elif as_of != today():
        ap.error("only today can be stored; a past or future --as-of needs --dry-run")
    else:
        out = intake()
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
