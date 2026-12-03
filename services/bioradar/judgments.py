"""People's judgments on Atlas objects, the radar's half (M60): the chain that follows a judgment, and the ranked
"等人核" list. Atlas keeps the judgment itself (core_engine/judgments.py there); nothing here writes Atlas data.

Follow chain after a company's country changes whether it counts as Chinese (this week's signals only; the weeks
already sent are not written again):
  1. Atlas names the trials the company sponsors;
  2. the S1 signals of those trials first seen this week (Monday on) are judged again with replay, under the
     history reason "country_judgment:<id>", in place, from the country Atlas now gives;
  3. the ones still worth a card get their cards written again with cards.redo (off the quota);
  4. the counts are kept in judgment_follow, which the trail page shows. A failure leaves the judgment as it is and
     the row says failed, so it can be run again (every step is safe to repeat).
A judgment on drugs (same / not same) touches no card in this first batch."""

import logging
import tempfile
import threading
from datetime import date

from sqlalchemy import func, select

from bioradar import db
from bioradar.research import overdue

log = logging.getLogger("bioradar")
WEIGHT_CARD, WEIGHT_SIGNAL, WEIGHT_TRIAL = 100, 10, 1
CHUNK = 400
BRIDGE_FIRST = True  # bridge candidates above every other row; False: only above the other company candidates


def this_monday(today: date | None = None) -> date:
    return overdue.monday(today or overdue.today())


def reason_of(kind: str, judgment_id: int) -> str:
    return f"{kind}_judgment:{judgment_id}"


def _chunks(items, n=CHUNK):
    items = list(items)
    for i in range(0, len(items), n):
        yield items[i : i + n]


def week_signals(ncts, monday: date) -> list[db.InsightSignal]:
    """This week's S1 signals (first seen on or after Monday) of these trials."""
    out = []
    with db.session() as s:
        for part in _chunks(ncts):
            out += list(
                s.scalars(
                    select(db.InsightSignal).where(
                        db.InsightSignal.signal_type == "S1",
                        db.InsightSignal.object_key.in_(part),
                        db.InsightSignal.week >= monday,
                    )
                )
            )
    return out


def follow_country(
    judgment_id: int,
    object_id: str,
    ncts: list[str],
    *,
    today=None,
    replay_fn=None,
    redo_fn=None,
    out_dir=None,
) -> dict:
    """The follow chain above for one judgment. replay_fn and redo_fn are the replay and the card rewriting
    (replaced in tests). Returns the counts it wrote to judgment_follow."""
    from bioradar.config import settings
    from bioradar.research import cards, replay

    replay_fn = replay_fn or replay.replay
    redo_fn = redo_fn or (lambda week, names: cards.redo(settings(), week, names))
    monday = this_monday(today)
    with db.session() as s:
        row = s.get(db.JudgmentFollow, judgment_id)
        if row is None:
            row = db.JudgmentFollow(
                judgment_id=judgment_id, kind="country", object_id=object_id, state="running", week=monday
            )
            s.add(row)
        else:
            row.state, row.finished_at = "running", None
    counts = {"signals_rejudged": 0, "cards_rewritten": 0, "failed": 0}
    state, detail = "done", {}
    try:
        names = sorted({sig.object_key for sig in week_signals(ncts, monday)})
        if names:
            report = replay_fn(
                only=names,
                week=monday.isoformat(),
                out_dir=out_dir or tempfile.gettempdir(),
                reason=reason_of("country", judgment_id),
            )
            counts["signals_rejudged"] = len(names) - report.get("errors", 0)
            counts["failed"] += report.get("errors", 0)
            keep = sorted(
                {sig.object_key for sig in week_signals(names, monday) if sig.disposition == "card"}
            )
            if keep:
                done = redo_fn(monday.isoformat(), keep)
                counts["cards_rewritten"] = done.get("ready", 0) + done.get("withheld", 0)
                counts["failed"] += done.get("failed", 0)
                detail["redo"] = done
            detail["now_out_of_card"] = [n for n in names if n not in keep]
        if counts["failed"]:
            state = "failed"
    except Exception as exc:  # noqa: BLE001 -- the judgment stands; the row says what did not finish
        log.warning("follow of judgment %s failed: %s", judgment_id, exc)
        state, detail["error"] = "failed", str(exc)[:200]
    with db.session() as s:
        row = s.get(db.JudgmentFollow, judgment_id)
        row.state, row.finished_at, row.detail = state, db.now(), detail
        row.signals_rejudged, row.cards_rewritten, row.failed = (
            counts[k] for k in ("signals_rejudged", "cards_rewritten", "failed")
        )
    return {"state": state, **counts}


def note_no_follow(judgment_id: int, kind: str, object_id: str) -> dict:
    """A judgment that touches no signal or card (a same-drug one, or a country change that does not change who is
    Chinese): the trail still shows that nothing followed."""
    with db.session() as s:
        if s.get(db.JudgmentFollow, judgment_id) is None:
            s.add(
                db.JudgmentFollow(
                    judgment_id=judgment_id,
                    kind=kind,
                    object_id=object_id,
                    state="none",
                    finished_at=db.now(),
                )
            )
    return {"state": "none", "signals_rejudged": 0, "cards_rewritten": 0, "failed": 0}


def start_follow(judgment_id: int, object_id: str, ncts: list[str]) -> None:
    """Run the chain in the background; the page shows "正在重判" from the row's state."""
    with db.session() as s:
        if s.get(db.JudgmentFollow, judgment_id) is None:
            s.add(
                db.JudgmentFollow(
                    judgment_id=judgment_id,
                    kind="country",
                    object_id=object_id,
                    state="running",
                    week=this_monday(),
                )
            )
    threading.Thread(target=follow_country, args=(judgment_id, object_id, ncts), daemon=True).start()


def follow_of(ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    with db.session() as s:
        return {
            r.judgment_id: {
                "state": r.state,
                "signals_rejudged": r.signals_rejudged,
                "cards_rewritten": r.cards_rewritten,
                "failed": r.failed,
            }
            for r in s.scalars(select(db.JudgmentFollow).where(db.JudgmentFollow.judgment_id.in_(ids)))
        }


def impact_counts(ncts: set[str], monday: date) -> tuple[dict[str, int], dict[str, int]]:
    """Per trial: this week's signals (first seen on or after Monday) and the ready cards (of any week)."""
    sig, card = {}, {}
    with db.session() as s:
        for part in _chunks(sorted(ncts)):
            for key, n in s.execute(
                select(db.InsightSignal.object_key, func.count())
                .where(
                    db.InsightSignal.signal_type == "S1",
                    db.InsightSignal.object_key.in_(part),
                    db.InsightSignal.week >= monday,
                )
                .group_by(db.InsightSignal.object_key)
            ):
                sig[key] = n
            for key, n in s.execute(
                select(db.InsightSignal.object_key, func.count())
                .join(db.InsightCard, db.InsightCard.signal_id == db.InsightSignal.id)
                .where(
                    db.InsightCard.status == "ready",
                    db.InsightSignal.signal_type == "S1",
                    db.InsightSignal.object_key.in_(part),
                )
                .group_by(db.InsightSignal.object_key)
            ):
                card[key] = n
    return sig, card


def ranked(pending: dict, *, today=None, offset: int = 0, limit: int = 50) -> dict:
    """Atlas's pending list with the radar's impact added and sorted: score = 100 x cards + 10 x this week's
    signals + trials (the cards are the ready S1 cards of the trials the object touches). Same score: more
    trials, then the name. The counts are the whole list's, whatever the page."""
    rows = pending["rows"]
    sig, card = impact_counts({n for r in rows for n in r.get("ncts", [])}, this_monday(today))
    out = []
    for r in rows:
        ncts = r.get("ncts", [])
        signals, cards_ = sum(sig.get(n, 0) for n in ncts), sum(card.get(n, 0) for n in ncts)
        item = {k: v for k, v in r.items() if k not in ("ncts", "trials")}
        item["impact"] = {"trials": r.get("trials", len(ncts)), "signals": signals, "cards": cards_}
        if "applications" in r:  # company candidates: the application numbers count too, as many as trials
            item["impact"]["applications"] = r["applications"]
        item["score"] = (
            WEIGHT_CARD * cards_
            + WEIGHT_SIGNAL * signals
            + WEIGHT_TRIAL * item["impact"]["trials"]
            + WEIGHT_TRIAL * r.get("applications", 0)
        )
        out.append(item)
    # the same-drug bridge (one drug named on both sides) is the strongest company candidate and goes first (M66)
    first = lambda r: 0 if BRIDGE_FIRST and r.get("source") == "same_drug_bridge" else 1  # noqa: E731
    out.sort(
        key=lambda r: (
            first(r),
            -r["score"],
            -r["impact"]["trials"],
            r["object"]["name"] or "",
            r["object"]["id"],
        )
    )
    got = {
        "counts": pending["counts"],
        "rows": out[offset : offset + limit],
        "next": offset + limit if offset + limit < len(out) else None,
    }
    if pending.get("tally") is not None:  # Atlas 算好的整池计数和两条等式（筛选、翻页都不改它）
        got["tally"] = pending["tally"]
    return got
