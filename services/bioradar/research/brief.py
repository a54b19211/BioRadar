"""The weekly brief (M3): everything the radar holds for one week of S1 in one read - the cards, the signals
that deviated but did not pass the gate, the normal progress, what the quota left out, what was held back,
and how far the source has been read. It only reads the radar's tables (and Fabric's newest record for the
coverage); nothing is written."""

import logging
from datetime import UTC, date, datetime

from sqlalchemy import select

from bioradar import db
from bioradar.adapters.fabric import Fabric
from bioradar.config import settings
from bioradar.research import cards, detectors, overdue, s2
from bioradar.vocab import phase_zh

log = logging.getLogger("bioradar")

SOURCE = "clinicaltrials"
NOTE = "当前采集范围是最近更新过的全球药物试验，不是普查盘"
LEDGER_GROUPS = (
    "results_posted",
    "completed",
    "enrollment_closed",
    "recruiting",
    "new_registration",
    "other",
)
LEDGER_BY_EVENT = (
    ("results_posted", "results_posted"),
    ("status:COMPLETED", "completed"),
    ("status:ACTIVE_NOT_RECRUITING", "enrollment_closed"),
    ("status:RECRUITING", "recruiting"),
    ("new_registration", "new_registration"),
)
WITHHELD = "卡里的事实句没有通过核对，已扣下"
WITHHELD_TEMPLATE = "程序生成的事实句没有通过核对，需要人看"


def _newer_first(day: date | None) -> int:
    return -(day or date.min).toordinal()


def _rule_order(sig: db.InsightSignal) -> tuple:
    """M1-R7: order_key, newer event date first, then the registration number."""
    return (sig.order_key, _newer_first(sig.event_date), sig.object_key)


def _base(sig: db.InsightSignal) -> dict:
    payload = sig.payload or {}
    trial = payload.get("trial") or {}
    return {
        "nct": sig.object_key,
        "title": payload.get("title") or "",
        "sponsor": (trial.get("sponsor") or {}).get("name"),
        "phase": phase_zh(trial.get("phase")),
        "event_date": sig.event_date.isoformat() if sig.event_date else None,
    }


def _events(sig: db.InsightSignal) -> list[str]:
    return [cards.event_text(e["kind"]) for e in (sig.payload or {}).get("events") or []]


def not_passed(gate: dict | None) -> list[str]:
    """Why a signal did not pass the object gate, in fixed words; empty when it passed."""
    gate = gate or {}
    out = []
    if not gate.get("is_drug"):
        out.append("不是药物试验")
    if not gate.get("industry"):
        out.append("申办方和合作方里没有企业")
    if not gate.get("weights"):
        out.append("没有命中份量标签")
    return out


def _listed_row(sig: db.InsightSignal) -> dict:
    return {
        **_base(sig),
        "events": _events(sig),
        "not_passed": not_passed(sig.gate),
        "url": (sig.payload or {}).get("url"),
    }


def _ledger_group(sig: db.InsightSignal) -> str:
    kinds = {e.get("kind") for e in (sig.payload or {}).get("events") or []}
    return next((group for kind, group in LEDGER_BY_EVENT if kind in kinds), "other")


def _ledger(signals: list[db.InsightSignal]) -> dict[str, list[dict]]:
    """Normal progress in six groups, each signal in the first that fits; key trials first in a group."""
    groups: dict[str, list[db.InsightSignal]] = {name: [] for name in LEDGER_GROUPS}
    for sig in signals:
        groups[_ledger_group(sig)].append(sig)

    def order(sig):
        weights = (sig.gate or {}).get("weights") or []
        return ("key_trial" not in weights, _newer_first(sig.event_date), sig.object_key)

    return {
        name: [{**_base(s), "weights": (s.gate or {}).get("weights") or []} for s in sorted(rows, key=order)]
        for name, rows in groups.items()
    }


def _withheld(sess, signals: list[db.InsightSignal]) -> list[dict]:
    """Card signals with no ready card but a withheld one, with the reason."""
    cards_of: dict[str, list[db.InsightCard]] = {}
    ids = [s.id for s in signals]
    query = select(db.InsightCard).where(
        db.InsightCard.signal_id.in_(ids), db.InsightCard.status.in_(("ready", "withheld"))
    )
    for card in sess.scalars(query):
        cards_of.setdefault(card.signal_id, []).append(card)
    out = []
    for sig in sorted(signals, key=_rule_order):
        held = cards_of.get(sig.id, [])
        if not held or any(c.status == "ready" for c in held):
            continue
        latest = max(held, key=lambda c: c.created_at)
        reason = WITHHELD_TEMPLATE if (latest.check or {}).get("template_fact_rejected") else WITHHELD
        out.append({**_base(sig), "events": _events(sig), "reason": reason})
    return out


def _cards(sess, week: date) -> list[dict]:
    rows = sess.execute(
        select(db.InsightCard, db.InsightSignal)
        .join(db.InsightSignal, db.InsightSignal.id == db.InsightCard.signal_id)
        .where(
            db.InsightCard.week == week,
            db.InsightCard.status == "ready",
            db.InsightCard.signal_type == "S1",
        )
    ).all()
    rows.sort(key=lambda r: _rule_order(r[1]))
    marks = cards.marks_of(sess, [card.signal_id for card, _ in rows])
    return [
        {
            **cards.card_view(card, marks.get(card.signal_id, [])),
            "nct": sig.object_key,
            "event_date": sig.event_date.isoformat() if sig.event_date else None,
        }
        for card, sig in rows
    ]


def _beijing(moment) -> str | None:
    try:
        when = datetime.fromisoformat(str(moment).replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(detectors.BEIJING).isoformat()


def _last_ok(kind: str) -> str | None:
    with db.session() as sess:
        done = sess.scalar(
            select(db.InsightRun.finished_at)
            .where(db.InsightRun.kind == kind, db.InsightRun.ok.is_(True))
            .order_by(db.InsightRun.finished_at.desc())
            .limit(1)
        )
    return _beijing(done.isoformat()) if done else None


def coverage(fabric=None) -> dict:
    """How far the source has been read: when Fabric first saw its newest version (Beijing time; null when
    Fabric cannot say), and when the daily and weekly runs last succeeded (M4-R5)."""
    last = None
    try:
        doc = (fabric or Fabric(settings())).latest(SOURCE, is_demo=False)
        last = _beijing(doc["first_seen_at"]) if doc and doc.get("first_seen_at") else None
    except Exception as exc:  # the brief is still worth reading without it
        log.warning("brief coverage: %s", exc)
    return {
        "source": SOURCE,
        "last_first_seen": last,
        "last_daily_ok": _last_ok("daily"),
        "last_weekly_ok": _last_ok("weekly"),
        "note": NOTE,
    }


def week_brief(week: date, fabric=None, atlas=None) -> dict:
    """The brief of the week starting on Monday `week`. overdue_stock and calendar are asked of Atlas now
    (M9-R5): when it cannot answer they are null and empty, and the rest is as usual."""
    with db.session() as sess:
        signals = list(
            sess.scalars(
                select(db.InsightSignal).where(
                    db.InsightSignal.signal_type == "S1", db.InsightSignal.week == week
                )
            )
        )
        ordered = sorted(signals, key=_rule_order)
        listed = [_listed_row(s) for s in ordered if s.disposition == "listed"]
        over_quota = [_listed_row(s) for s in ordered if s.card_state == "over_quota"]
        ledger = _ledger([s for s in signals if s.disposition == "ledger"])
        withheld = _withheld(sess, [s for s in ordered if s.disposition == "card"])
        ready = _cards(sess, week)
    s2_cards, s2_listed = s2.week_sections(week)
    calendar = [*overdue.calendar_of(week, atlas), *s2.calendar_of(week, atlas)]
    calendar.sort(key=lambda r: (r["due_date"], r.get("nct") or r.get("accept_no") or ""))
    return {
        "week": week.isoformat(),
        "cards": ready,
        "listed": listed,
        "ledger": ledger,
        "over_quota": over_quota,
        "withheld": withheld,
        "coverage": coverage(fabric),
        "overdue_new": overdue.new_of_week(week),
        "overdue_stock": overdue.stock_of(week, atlas),
        "s2_cards": s2_cards,
        "s2_listed": s2_listed,
        "calendar": calendar,
        "counts": {
            "cards": len(ready),
            "listed": len(listed),
            "ledger": sum(len(v) for v in ledger.values()),
            "over_quota": len(over_quota),
            "withheld": len(withheld),
            "s2_cards": len(s2_cards),
            "s2_listed": len(s2_listed),
        },
    }
