"""Insight cards (初步观点卡, PRD 08 4.3.2-4.3.4): a signal -> the model writes five columns -> BioCheck
checks every sentence -> what failed is removed -> stored. A round is: detect (research/detectors.py),
queue the signals (a round writes no card); `--week` writes the week's cards for the queued card signals,
best-ordered first, up to the week's quota.

Columns: 发生了什么 (facts, each citing a material), 为什么值得看 (reason tags), 逻辑 (each line fact or
inference), 反面和缺口, 可以往哪写. Materials are Fabric's own texts of the two fixed versions: the field diff
and the current version's text. The model writes; it never decides what is pushed up - the rules do."""

import argparse
import logging
from datetime import UTC, date, datetime, timedelta

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from bioradar import db
from bioradar.adapters import llm, services
from bioradar.adapters.atlas import Atlas
from bioradar.adapters.fabric import Fabric
from bioradar.config import settings
from bioradar.research import detectors

log = logging.getLogger("bioradar")

TAG_TEXT = {
    "jiangsu": "涉及江苏（试验点在江苏）",
    "key_trial": "有份量的试验（三期或随机且计划人数≥200）",
    "stopped": "试验停止（终止、暂停或撤回）",
}
TRIGGER_TEXT = {
    "new_registration": "新登记",
    "enrollment_cut": "计划人数下调",
    "under_enrolled": "实际入组低于计划",
    "primary_outcome_swap": "主要终点有增删",
    "primary_outcome_wording": "主要终点只改了写法",
    "completion_delay": "主要完成日期推迟",
    "completion_earlier": "主要完成日期提前",
    "sponsor_change": "申办方变更",
    "results_posted": "结果已公布",
}
MAX_FAILED = 3
MATERIAL_CHARS = 6000


class Line(BaseModel):
    id: str = Field(description="f1、f2…（事实）或 i1、i2…（推断）")
    kind: str = Field(description="fact 或 inference")
    text: str
    cites: list[str] = Field(default=[], description="事实句引用的材料号，如 m1")
    uses: list[str] = Field(default=[], description="推断句用到的事实句号")


class CardDraft(BaseModel):
    happened: list[Line] = Field(description="发生了什么：2-5 条事实句，每条都要 cites")
    logic: list[Line] = Field(description="逻辑：一步一行，事实句 cites 材料，推断句 uses 事实句")
    counter: list[str] = Field(description="反面：不支持这个判断的材料或其他解释；没有就空")
    gaps: list[str] = Field(description="缺口：还缺什么材料才能确认")
    direction: str = Field(description="可以往哪写：一两句方向")


SYSTEM = """你是生物医药情报研究员的助手，按材料写一张"初步观点卡"，交给专家决定写不写。
规矩：
1. 事实句只复述材料里写明的东西，数字、日期、名称照抄，每句标出引用的材料号；材料没写的不许当事实。
2. 推断句写成"可能……"，只能建立在卡里的事实句上，标出用了哪几条事实句。
3. 登记状态或字段改变本身不等于药物失败、疗效或安全结论；要给出其他可能的解释（反面）。
4. 不打分，不预测概率。中文，简洁。"""


def materials(signal: dict) -> list[dict]:
    """m1: Fabric's field diff of the two fixed versions, one line per changed field (values as stored);
    m2: the current version's text. Both name the version they come from."""
    lines = [f"登记变化（上一版 {signal.get('from_version_id') or '无'}，本版 {signal['version_id']}）："]
    for c in signal["diff"]:
        if c.get("material"):
            old, new = detectors._value(c.get("old_value")), detectors._value(c.get("new_value"))
            lines.append(f"{c['field']}：{old} → {new}")
    for h in signal["events"]:
        if h["kind"] == "new_registration":
            lines.append(f"首次登记公布日期：{h['new']}")
    out = [{"id": "m1", "version_id": signal["version_id"], "text": "\n".join(lines)}]
    if signal.get("text"):
        out.append({"id": "m2", "version_id": signal["version_id"], "text": signal["text"][:MATERIAL_CHARS]})
    return out


def why(signal: dict) -> list[str]:
    trial = signal.get("trial") or {}
    sponsor = trial.get("sponsor") or {}
    method = "（模型判定）" if sponsor.get("country_method") == "model" else ""
    out = [f"申办方 {sponsor.get('name')} 是中国机构{method}", f"阶段 {'/'.join(trial.get('phase') or [])}"]
    out += [TRIGGER_TEXT.get(h["kind"], "状态变为 " + h["kind"].split(":")[-1]) for h in signal["events"]]
    out += [TAG_TEXT[t] for t in signal["tags"] if t in TAG_TEXT]
    return out


def check(s, draft: CardDraft, mats: list[dict]) -> tuple[dict, dict]:
    """BioCheck /v4/card. Returns (kept draft as dict, the check result). Fact sentences that are not
    supported are removed, and with them every inference that uses one (PRD 08 9)."""
    sentences, seen = [], set()
    for line in [*(x.model_copy(update={"kind": "fact"}) for x in draft.happened), *draft.logic]:
        if line.id not in seen:  # the model may repeat a happened fact in logic under the same id
            seen.add(line.id)
            sentences.append(line.model_dump())
    result = services._post(
        "biocheck",
        s.biocheck_url,
        s.biocheck_token,
        "/v4/card",
        {"sentences": sentences, "materials": mats},
        s.service_timeout_seconds,
    )
    verdict = {r["id"]: r["verdict"] for r in result.get("sentences") or []}
    good = {k for k, v in verdict.items() if v in ("supported", "ok")}

    def keep(line):
        return line.id in good and all(u in good for u in line.uses)

    body = draft.model_dump()
    body["happened"] = [line.model_dump() for line in draft.happened if keep(line)]
    shown = {line.id for line in draft.happened}  # a fact already in 发生了什么 is not shown again in 逻辑
    body["logic"] = [line.model_dump() for line in draft.logic if keep(line) and line.id not in shown]
    if not body["counter"]:
        body["counter"] = ["未找到反面材料"]
    return body, result


def write_card(s, signal: dict) -> dict:
    """One card for one signal: {status, body, check, materials, model}."""
    mats = materials(signal)
    payload = {
        "signal": {k: signal[k] for k in ("object_key", "title", "events", "tags")},
        "why": why(signal),
        "materials": mats,
    }
    draft, call = llm.chat_json(s, "insight_card", SYSTEM, payload, CardDraft, max_tokens=3000)
    if draft is None:
        return {"status": "failed", "body": {}, "check": {"error": call.get("error")}, "materials": mats}
    try:
        body, result = check(s, draft, mats)
    except services.ServiceError as exc:
        return {
            "status": "failed",
            "body": draft.model_dump(),
            "check": {"error": exc.args[0] if exc.args else str(exc)},
            "materials": mats,
        }
    body["why"] = why(signal)
    status = "ready" if body["happened"] else "withheld"  # no checked fact left: no card
    return {"status": status, "body": body, "check": result, "materials": mats, "model": call.get("model")}


def _cursor(sess, name) -> db.InsightCursor:
    row = sess.get(db.InsightCursor, name)
    if row is None:
        row = db.InsightCursor(name=name, value=0)
        sess.add(row)
    return row


def _day(text) -> date | None:
    return date.fromisoformat(text) if text else None


def queue(signals: list[dict]) -> int:
    """Store new signals once per (type, version), with a history row of the evaluation. A card signal waits
    as queued; the others need no card (none)."""
    added = 0
    with db.session() as sess:
        for sig in signals:
            exists = sess.scalar(
                select(db.InsightSignal.id).where(
                    db.InsightSignal.signal_type == sig["signal_type"],
                    db.InsightSignal.version_id == sig["version_id"],
                )
            )
            if exists:
                continue
            row = db.InsightSignal(
                signal_type=sig["signal_type"],
                object_key=sig["object_key"],
                version_id=sig["version_id"],
                from_version_id=sig["from_version_id"],
                rules_version=sig["rules_version"],
                payload=sig,
                tags=sig["tags"],
                order_key=sig["order_key"],
                card_state="queued" if sig["disposition"] == "card" else "none",
                event_class=sig["event_class"],
                disposition=sig["disposition"],
                gate=sig["gate"],
                event_date=_day(sig["event_date"]),
                week=_day(sig["week"]),
            )
            sess.add(row)
            sess.flush()
            sess.add(
                db.InsightSignalHistory(
                    signal_id=row.id,
                    rules_version=sig["rules_version"],
                    event_class=sig["event_class"],
                    disposition=sig["disposition"],
                    events=sig["events"],
                    gate=sig["gate"],
                    card_status=None,
                )
            )
            added += 1
    return added


def _todo(sess, week: date) -> list[db.InsightSignal]:
    """Card signals up to `week` still owed a card, in rule order: order_key, newer event_date, object_key."""
    rows = list(
        sess.scalars(
            select(db.InsightSignal).where(
                db.InsightSignal.disposition == "card",
                db.InsightSignal.week <= week,
                db.InsightSignal.card_state.in_(("queued", "failed")),
            )
        )
    )
    states = {}
    cards = select(db.InsightCard.signal_id, db.InsightCard.status).where(
        db.InsightCard.signal_id.in_([r.id for r in rows])
    )
    for signal_id, status in sess.execute(cards):
        states.setdefault(signal_id, []).append(status)

    def owed(r):
        got = states.get(r.id, [])
        return not {"ready", "withheld"} & set(got) and got.count("failed") < MAX_FAILED

    rows = [r for r in rows if owed(r)]
    rows.sort(key=lambda r: (r.order_key, -(r.event_date or date.min).toordinal(), r.object_key))
    return rows


def write_week(s, week, now=None) -> dict:
    """Cards for the card signals up to `week`, in rule order, until the week holds its quota of ready
    cards; the signals left over are marked over_quota. No lower bound: zero cards is a normal end."""
    now = now or datetime.now(UTC)
    wk = date.fromisoformat(week) if isinstance(week, str) else week
    quota = detectors.rules("s1")["quota"]["cards_per_week"]
    with db.session() as sess:
        made = (
            sess.scalar(
                select(func.count())
                .select_from(db.InsightCard)
                .where(db.InsightCard.week == wk, db.InsightCard.status == "ready")
            )
            or 0
        )
        todo = [(r.id, r.payload) for r in _todo(sess, wk)]
    counts = {"ready": 0, "withheld": 0, "failed": 0, "over_quota": 0}
    for signal_id, payload in todo:
        if made >= quota:
            counts["over_quota"] += 1
            with db.session() as sess:
                sess.get(db.InsightSignal, signal_id).card_state = "over_quota"
            continue
        card = write_card(s, payload)
        counts[card["status"]] += 1
        made += card["status"] == "ready"
        with db.session() as sess:
            sess.add(
                db.InsightCard(
                    signal_id=signal_id,
                    signal_type=payload["signal_type"],
                    day=now.date().isoformat(),
                    week=wk,
                    status=card["status"],
                    body=card["body"],
                    check=card["check"],
                    materials=card["materials"],
                    tags=payload["tags"],
                    order_key=payload["order_key"],
                    rules_version=payload["rules_version"],
                    model=card.get("model"),
                )
            )
            sess.get(db.InsightSignal, signal_id).card_state = (
                "failed" if card["status"] == "failed" else "done"
            )
    return counts


def round_s1(*, now=None) -> dict:
    """Detect -> queue. Writes no card (`--week` does). The cursor moves only after the signals are stored."""
    s = settings()
    fabric, atlas = Fabric(s), Atlas(s)
    with db.session() as sess:
        after = _cursor(sess, "s1").value
    signals, cursor, counts = detectors.s1_round(fabric, atlas, after=after, now=now)
    counts["queued"] = queue(signals)
    with db.session() as sess:
        _cursor(sess, "s1").value = cursor
    log.info("insight s1 round: %s", counts)
    return counts


def card_view(card: db.InsightCard, marks=()) -> dict:
    return {
        "id": card.id,
        "signal_type": card.signal_type,
        "day": card.day,
        "week": card.week.isoformat() if card.week else None,
        "status": card.status,
        "tags": card.tags,
        "rules_version": card.rules_version,
        "body": card.body,
        "materials": card.materials,
        "check": card.check,
        "created_at": card.created_at.isoformat(),
        "marks": [{"mark": m.mark, "user": m.user_name, "at": m.created_at.isoformat()} for m in marks],
    }


def brief(week_start: str) -> list[dict]:
    """The weekly brief: the week's ready cards, per signal type its quota, in rule order."""
    start = datetime.fromisoformat(week_start).date()
    days = [(start + timedelta(days=i)).isoformat() for i in range(7)]
    per_type = {"S1": detectors.rules("s1")["quota"]["cards_per_week"]}
    with db.session() as sess:
        rows = list(
            sess.scalars(
                select(db.InsightCard).where(db.InsightCard.day.in_(days), db.InsightCard.status == "ready")
            )
        )
        rows.sort(key=lambda r: (r.order_key, r.created_at))
        out, used = [], {}
        for r in rows:
            if used.get(r.signal_type, 0) < per_type.get(r.signal_type, 0):
                used[r.signal_type] = used.get(r.signal_type, 0) + 1
                out.append(card_view(r))
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description="S1 round (no argument) or the week's cards (--week)")
    parser.add_argument("--week", help="Monday of the week, YYYY-MM-DD")
    args = parser.parse_args()
    if args.week:
        date.fromisoformat(args.week)
        print(write_week(settings(), args.week))
    else:
        print(round_s1())
