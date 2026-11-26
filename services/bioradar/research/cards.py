"""Insight cards (初步观点卡, PRD 08 4.3.2-4.3.4): a signal -> the model writes five columns -> BioCheck
checks every sentence -> what failed is removed -> stored. A round is: detect (research/detectors.py),
queue the signals, write cards for the best-ordered ones up to the day's quota.

Columns: 发生了什么 (facts, each citing a material), 为什么值得看 (reason tags), 逻辑 (each line fact or
inference), 反面和缺口, 可以往哪写. Materials are Fabric's own texts of the two fixed versions: the field diff
and the current version's text. The model writes; it never decides what is pushed up - the rules do."""

import logging
from datetime import UTC, datetime, timedelta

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
    "phase3": "三期试验",
    "bad_news": "坏消息类变化（终止、暂停、撤回、减员或换主要终点）",
}
TRIGGER_TEXT = {
    "new_registration": "新登记",
    "enrollment_drop": "计划人数大幅下降",
    "primary_outcome_change": "主要终点被改",
    "completion_delay": "主要完成日期推迟",
    "sponsor_change": "申办方变更",
}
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
    for h in signal["triggers"]:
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
    out += [TRIGGER_TEXT.get(h["kind"], "状态变为 " + h["kind"].split(":")[-1]) for h in signal["triggers"]]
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
        "signal": {k: signal[k] for k in ("object_key", "title", "triggers", "tags")},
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


def queue(signals: list[dict]) -> int:
    """Store new signals once per (type, version)."""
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
            sess.add(
                db.InsightSignal(
                    signal_type=sig["signal_type"],
                    object_key=sig["object_key"],
                    version_id=sig["version_id"],
                    from_version_id=sig["from_version_id"],
                    rules_version=sig["rules_version"],
                    payload=sig,
                    tags=sig["tags"],
                    order_key=sig["order_key"],
                )
            )
            added += 1
    return added


def write_due(s, *, now=None) -> dict:
    """Cards for queued signals in rule order, up to today's quota."""
    now = now or datetime.now(UTC)
    day = now.date().isoformat()
    quota = detectors.rules("s1")["quota"]["cards_per_day"]
    with db.session() as sess:
        made = (
            sess.scalar(
                select(func.count())
                .select_from(db.InsightCard)
                .where(db.InsightCard.day == day, db.InsightCard.status == "ready")
            )
            or 0
        )
        todo = list(sess.scalars(select(db.InsightSignal).where(db.InsightSignal.card_state == "queued")))
        todo.sort(key=lambda r: (r.order_key, r.created_at))
        payloads = [(r.id, r.payload) for r in todo]
    counts = {"ready": 0, "withheld": 0, "failed": 0}
    for signal_id, payload in payloads:
        if made >= quota:
            break
        card = write_card(s, payload)
        counts[card["status"]] += 1
        made += card["status"] == "ready"
        with db.session() as sess:
            sess.add(
                db.InsightCard(
                    signal_id=signal_id,
                    signal_type=payload["signal_type"],
                    day=day,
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
    """Detect -> queue -> write. The cursor moves only after the signals are stored."""
    s = settings()
    fabric, atlas = Fabric(s), Atlas(s)
    with db.session() as sess:
        after = _cursor(sess, "s1").value
    signals, cursor, counts = detectors.s1_round(fabric, atlas, after=after, now=now)
    counts["queued"] = queue(signals)
    with db.session() as sess:
        _cursor(sess, "s1").value = cursor
    counts["cards"] = write_due(s, now=now)
    log.info("insight s1 round: %s", counts)
    return counts


def card_view(card: db.InsightCard, marks=()) -> dict:
    return {
        "id": card.id,
        "signal_type": card.signal_type,
        "day": card.day,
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
    per_type = {"S1": detectors.rules("s1")["quota"]["brief_per_week"]}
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
    print(round_s1())
