"""Insight cards (初步观点卡, PRD 08 4.3.2-4.3.4): a signal -> the model writes five columns -> BioCheck
checks every sentence -> what failed is removed -> stored. A round is: detect (research/detectors.py),
queue the signals (a round writes no card); `--week` writes the week's cards for the queued card signals,
best-ordered first, up to the week's quota.

Columns: 发生了什么 (facts, each citing a material), 为什么值得看 (reason tags), 逻辑 (each line fact or
inference), 反面和缺口, 可以往哪写. Materials are Fabric's own texts of the two fixed versions: the field diff
and the current version's text. The model writes; it never decides what is pushed up - the rules do."""

import argparse
import json
import logging
import re
from datetime import UTC, date, datetime, timedelta

from pydantic import BaseModel, Field
from sqlalchemy import func, select

from bioradar import db
from bioradar.adapters import llm, services
from bioradar.adapters.atlas import Atlas
from bioradar.adapters.fabric import Fabric
from bioradar.config import settings
from bioradar.research import detectors
from bioradar.vocab import english_codes, phase_zh, zh

log = logging.getLogger("bioradar")

TRIGGER_TEXT = {
    "new_registration": "新登记",
    "enrollment_cut": "预计人数下调",
    "under_enrolled": "实际入组低于预计",
    "primary_outcome_swap": "主要终点有增删",
    "primary_outcome_wording": "主要终点只改了写法",
    "completion_delay": "主要完成日期推迟",
    "completion_earlier": "主要完成日期提前",
    "sponsor_change": "申办方变更",
    "results_posted": "结果已公布",
    "first_phase3": "疑似首个三期",
    "mnc_partner_new": "合作方首次出现跨国药企",
}


def event_text(kind: str) -> str:
    """An event's Chinese name; a status the table does not know reads as 状态变为 <status in Chinese>. The S2
    events (a list entry new on a CDE list, a stage change, one more indication) are named by research/s2.py."""
    if kind.startswith(("list_new:", "fda_")) or kind in ("stage_change", "stage_other", "conditional_new_indication"):
        from bioradar.research import s2

        return s2.event_text(kind)
    return TRIGGER_TEXT.get(kind) or "状态变为 " + zh("status", kind.split(":")[-1])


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
4. 不打分，不预测概率。中文，简洁。
5. "实际入组低于预计"和"预计人数下调"是两回事，按事件类型如实写。
6. template_facts 是程序按差分写好的事实句，照原样保留，不要改写；你另写的事实句最多 3 条。
7. 入组人数的“预计/实际”照 m1 写：登记写的是实际就不要写“是否达到计划”或“计划 N 人”。
8. 缺口最多写 3 条，每条必须是这个试验具体缺的材料或信息（对照 m1 里两版的旧值和新值来想）；
   "是否完成随访""是否完成主要终点评估"这类对任何试验都能说的话不要写。
9. 缺口、方向和反面里不写材料里没有的名称（企业名、药名，中文名也一样）、分期、结论；材料里没有的，宁可不写。
10. "疑似首个三期"只是按药名和疾病编码在美国登记库查出来的结果，不能写成"全球首个""首创"。
11. 申办方已由程序写在"为什么值得看"里，你的事实句、缺口、反面里不要再说一遍申办方。
12. 句子里的名称（药名、企业名、机构名）、分期、数字、日期必须是材料里原样有的写法；不要自己翻译或补中文名。
13. 不要写登记库的字段名（如 has_results、primary_completion_date），也不要写 true、false 这类程序写法；
    写成"尚未公布结果"这样的人话。
14. 状态、分期、申办方类别、预计/实际等一律写中文，不写英文代号（如 RECRUITING、PHASE2、ESTIMATED）。
15. 数字要连着它数的东西，照材料里的写法一起写（如"入组 442 人"、"推迟 1003 天"）；材料里没有这样写的数，不要写；
    "为什么值得看"里程序写的数（国家数、试验点数）材料里没有，不要拿来用。"""


NONE_TEXT = "无"
DRUG_TEXT = (("DRUG", "药物"), ("BIOLOGICAL", "生物制品"), ("GENETIC", "基因治疗"))
COUNTRY_METHOD = {"model": "模型判定", "model_sites": "模型判定（带试验点国家）", "reviewed": "已复核"}
MODEL_METHODS = ("model", "model_sites")
WHY_LAST = (
    "目前只按五条判断份量：关键试验、合作方有跨国药企、江苏有试验点、走出去、监管认定；"
    "授权交易、企业属地这两条还没接上。"
)
GAP_GAP = "两版登记更新相隔 {days} 天，变化具体发生在其间哪一天，登记库接口不提供。"
GAP_MODEL = "申办方国家是模型判定，未经人工复核。"
GAP_SOURCE = "还没有对照申办方自己的公告和新闻稿（公告还在采集中）。"
GAP_FIRST = (
    '"疑似首个三期"的查法：按药名 {drug} 和疾病编码 {mesh} 在美国登记库查，此前三期 0 个。'
    "药名别写法、联合用药、只在国内平台登记的三期，这样查不到。"
)
GAP_PREFIXES = (
    "两版登记更新相隔",
    "申办方国家是模型判定",
    "未核对申办方的公告和新闻稿",  # earlier wording: a card made then is still refreshed
    "还没有对照申办方自己的公告和新闻稿",
    '"疑似首个三期"的查法',
)
GAP_DAYS = 90
MAX_MODEL_FACTS = 3
MAX_MODEL_GAPS = 3
MAX_CITIES = 5


def _plain(value) -> str:
    """A value inside a sentence: a dict's name, 无 when absent."""
    if isinstance(value, dict):
        value = value.get("name")
    return NONE_TEXT if value is None or value == "" else str(value)


def _beijing_day(value) -> str:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return NONE_TEXT
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(detectors.BEIJING).date().isoformat()


FIELD_ZH = {
    "status": "试验状态",
    "why_stopped": "停止原因",
    "phase": "试验阶段",
    "study_type": "研究类型",
    "design_info": "试验设计",
    "enrollment": "入组人数",
    "enrollment_type": "入组人数类型",
    "start_date": "开始日期",
    "start_date_type": "开始日期类型",
    "primary_completion_date": "主要完成日期",
    "primary_completion_date_type": "主要完成日期类型",
    "completion_date": "完成日期",
    "completion_date_type": "完成日期类型",
    "conditions": "适应症",
    "interventions": "干预措施",
    "arm_groups": "试验组",
    "primary_outcomes": "主要终点",
    "secondary_outcomes": "次要终点",
    "eligibility": "入排标准",
    "locations": "试验点",
    "lead_sponsor": "主申办方",
    "collaborators": "合作方",
    "official_title": "正式标题",
    "organization_study_id": "机构试验编号",
    "secondary_ids": "其他编号",
    "has_results": "是否公布结果",
    "results_first_posted": "结果首次公布日期",
    "results_first_posted_type": "结果首次公布日期类型",
    "results_participant_flow": "结果：受试者流程",
    "results_baseline": "结果：基线",
    "results_outcome_measures": "结果：终点指标",
    "results_adverse_events": "结果：不良事件",
    "brief_summary": "简介",
    "_unmapped": "登记原件里的其他内容",
}
OTHER_FIELD = "其他字段"


def _other_fields(signal: dict, shown: set) -> str:
    """The other material fields of the update by their Chinese names; a field with no name here is
    called 其他字段, so no internal key reaches the material."""
    out: list[str] = []
    for c in signal.get("diff") or []:
        if c.get("material") and c.get("field") not in shown:
            name = FIELD_ZH.get(c.get("field"), OTHER_FIELD)
            if name not in out:
                out.append(name)
    return "，".join(out) or NONE_TEXT


SOURCE_NOTE = "官方网站只显示最新一版，上一版以我们当时存下的原件为准"


def m1_text(signal: dict, current: dict | None, previous: dict | None) -> str:
    """Material m1 written by the program, line by line (M2-R1): ids and dates, the row(s) of each deviation
    event (the same function writes the template sentence, so every value of it is here), the other changed
    fields. No model touches it."""
    before = ((previous or {}).get("source_updated_at") or {}).get("value") or NONE_TEXT
    seen = signal.get("first_seen_at") or (current or {}).get("first_seen_at")
    lines = [
        f"登记号：{signal['object_key']}；标题：{signal.get('title') or ''}",
        f"本版登记更新公布日：{signal.get('event_date') or NONE_TEXT}；上一版登记更新公布日：{before}；"
        f"我们看到本版：{_beijing_day(seen)}",
        f"版本号：上一版 {signal.get('from_version_id') or NONE_TEXT}，本版 {signal['version_id']}",
    ]
    if signal.get("url"):
        lines.append(f"原文网址：{signal['url']}")
    lines.append(
        f"采集日：上一版 {_beijing_day((previous or {}).get('first_seen_at')) if previous else NONE_TEXT}，"
        f"本版 {_beijing_day(seen)}；{SOURCE_NOTE}"
    )
    parts = _parts(signal, _facts_of(current))
    if parts:
        lines.append("两版差别（旧 → 新）：")
    for p in parts:
        lines += p["rows"]
    lines.append(f"同一次更新里还改了：{_other_fields(signal, {f for p in parts for f in p['fields']})}")
    return "\n".join(lines)


def materials(signal: dict, current: dict | None = None, previous: dict | None = None) -> list[dict]:
    """m1: the program's own account of the change; m2: the current version's text. Both name the version."""
    url = signal.get("url")
    out = [
        {
            "id": "m1",
            "version_id": signal["version_id"],
            "url": url,
            "text": m1_text(signal, current, previous),
        }
    ]
    if signal.get("text"):
        text = signal["text"][:MATERIAL_CHARS]
        out.append({"id": "m2", "version_id": signal["version_id"], "url": url, "text": text})
    return out + _regulatory_material(signal)


REG_URL_NOTE = "这类名单没有单条网址，这是官方栏目页，请按药品名称在页内找"


def _regulatory_material(signal: dict) -> list[dict]:
    """m3, only for a signal with the regulatory weight: the CDE column page of each list the drug is on (the
    lists have no page of their own for one entry), with what the program found: drug, list date, stage."""
    rows = (signal.get("gate") or {}).get("regulatory") or []
    pages = detectors.rules("s2")["list_pages"] if rows else {}
    out = []
    for i, code in enumerate(dict.fromkeys(r.get("list") for r in rows), 1):
        matched = [r for r in rows if r.get("list") == code]
        lines = [
            f"药品：{r.get('drug')}；名单日期：{r.get('list_date')}；公示阶段：{zh('reg_stage', r.get('stage'))}"
            for r in matched
        ]
        version_id = next((r.get("version_id") for r in matched if r.get("version_id")), "")
        text = "\n".join(
            [f"名单：{zh('reg_list', code)}", *lines, f"原文网址：{pages.get(code)}（{REG_URL_NOTE}）"]
        )
        out.append(
            {
                "id": f"m{2 + i}",
                "version_id": version_id,
                "url": pages.get(code),
                "label": "可直接引用（官方栏目）",
                "text": text,
            }
        )
    return out


def _percent(old, new) -> int:
    """(old - new) / old * 100, rounded half up."""
    return (200 * (old - new) + old) // (2 * old)


def _outcome_raw(item) -> str:
    if isinstance(item, dict):
        item = item.get("measure") or item.get("name")
    return str(item)


def leftover_outcomes(added, removed) -> tuple[list[str], list[str]]:
    """The added and removed outcome names (original text) left after detectors.pair_outcomes."""
    left_added, left_removed = detectors.pair_outcomes(added, removed)
    return [_outcome_raw(x) for x in left_added], [_outcome_raw(x) for x in left_removed]


def _stop_reason(diff: list[dict]) -> str | None:
    for c in diff:
        new = detectors._value(c.get("new_value"))
        if c.get("field") == "why_stopped" and c.get("material") and new not in (None, ""):
            return str(new)
    return None


YEAR_ZH = {1: "一", 2: "两"}
DATE_FIELD = "primary_completion_date"


def _type_pair(diff: list[dict], facts: dict, field: str) -> tuple:
    """(old type, new type) of a typed field ("enrollment", "primary_completion_date"): the type's own
    change in the diff, else the type the version has (the same on both sides)."""
    name = f"{field}_type"
    for c in diff:
        if c.get("field") == name:
            return detectors._value(c.get("old_value")), detectors._value(c.get("new_value"))
    here = (facts or {}).get(name)
    return here, here


def _type_word(kind) -> str:
    """预计 / 实际 for a registry type, empty for none or one the table does not know."""
    return zh("value_type", kind) if kind in ("ESTIMATED", "ACTUAL") else ""


def _with_type(value, kind) -> str:
    word = _type_word(kind)
    return f"{value}（{word}）" if word else str(value)


def _ymd(text) -> tuple | None:
    found = re.fullmatch(r"(\d{4})-(\d{2})(?:-(\d{2}))?", str(text))
    return None if found is None else (int(found[1]), int(found[2]), int(found[3]) if found[3] else None)


def _span(months: int) -> str:
    years, rest = divmod(months, 12)
    if not years:
        return f"约 {rest} 个月"
    year_text = f"约{YEAR_ZH.get(years, years)}年"
    return f"{year_text} {rest} 个月" if rest else year_text


def shift_text(old, new) -> str | None:
    """How far the date moved, by the precision of the two dates: both to the day, a number of days; one of
    them only to the month, about so many months (a whole year is 约一年) with the note that the registry is
    exact to the month only. None when the dates are not both readable, or equal."""
    a, b = _ymd(old), _ymd(new)
    if a is None or b is None or a == b:
        return None
    if a[2] is not None and b[2] is not None:
        days = (date(*b) - date(*a)).days
        return f"{'推迟' if days > 0 else '提前'} {abs(days)} 天"
    months = (b[0] - a[0]) * 12 + b[1] - a[1]
    if months == 0:
        return "只是同一个月内的调整（登记只精确到月）"
    return f"{'推迟' if months > 0 else '提前'}{_span(abs(months))}（登记只精确到月）"


def _date_core(old, new, old_type, new_type) -> tuple[str, str, list[str]]:
    """(sentence after the head, m1 row, the values in the sentence) of a completion-date change."""
    o, n = _plain(old), _plain(new)
    shift = shift_text(o, n)
    old_text = _with_type(o, old_type)
    after = f"主要完成日期由 {old_text}{'' if old_text.endswith('）') else ' '}改为 {_with_type(n, new_type)}"
    row = f"主要完成日期：{_with_type(o, old_type)} → {_with_type(n, new_type)}"
    values = [o, n]
    if shift:
        after, row = f"{after}，{shift}", f"{row}；{shift}"
        values.append(shift)
    return after, row, values


def _enrollment_after(o, n, old_type, new_type) -> str:
    kinds = (old_type, new_type)
    if kinds == ("ESTIMATED", "ACTUAL"):
        return f"入组人数由预计 {o} 人改为实际 {n} 人"
    if kinds == ("ACTUAL", "ACTUAL"):
        return f"实际入组人数由 {o} 人改为 {n} 人"
    if kinds == ("ESTIMATED", "ESTIMATED"):
        return f"预计入组人数由 {o} 人改为 {n} 人"
    if kinds == ("ACTUAL", "ESTIMATED"):
        return f"入组人数由实际 {o} 人改回预计 {n} 人"
    return f"入组人数由 {o} 人改为 {n} 人"


def _enrollment_core(o, n, old_type, new_type, tail: str = "") -> tuple[str, str, list[str]]:
    row = f"入组人数：{_with_type(o, old_type)} → {_with_type(n, new_type)}{tail}"
    return _enrollment_after(o, n, old_type, new_type) + tail, row, [str(o), str(n)]


def _status_core(old, new) -> tuple[str, str, list[str]]:
    o, n = zh("status", _plain(old)), zh("status", _plain(new))
    return f"试验状态由“{o}”改为“{n}”", f"试验状态：{o} → {n}", [o, n]


def _delay_parts(e, head, diff, facts):
    old_type, new_type = _type_pair(diff, facts, DATE_FIELD)
    after, row, values = _date_core(e.get("old"), e.get("new"), old_type, new_type)
    return [row], f"{head}{after}。", values, [f"{DATE_FIELD}_type"]


def _stop_parts(e, head, diff, facts):
    after, row, values = _status_core(e.get("old"), e.get("new"))
    rows, text, extra, reason = [row], f"{head}{after}。", [], _stop_reason(diff)
    if reason:
        rows.append(f"登记的停止原因（why_stopped）：{reason}")
        text += f'登记的停止原因是："{reason}"。'
        values.append(reason)
        extra.append("why_stopped")
    return rows, text, values, extra


def _enrollment_parts(e, head, diff, facts):
    old, new = e.get("old"), e.get("new")
    pct = str(_percent(old, new))
    old_type, new_type = _type_pair(diff, facts, "enrollment")
    tail = f"，下调 {pct}%" if e.get("kind") == "enrollment_cut" else f"，比预计少 {pct}%"
    after, row, values = _enrollment_core(old, new, old_type, new_type, tail)
    return [row], f"{head}{after}。", [*values, pct], ["enrollment_type"]


def _swap_parts(e, head, diff, facts):
    detail = e.get("detail") or {}
    added, removed = leftover_outcomes(detail.get("added") or [], detail.get("removed") or [])
    a, r = "；".join(added) or NONE_TEXT, "；".join(removed) or NONE_TEXT
    text = f"{head}主要终点有增删：新增 {a}；删去 {r}。"
    return [f"主要终点：新增 {a}；删去 {r}"], text, [*added, *removed], []


def _sponsor_parts(e, head, diff, facts):
    o, n = _plain(e.get("old")), _plain(e.get("new"))
    return [f"主申办方：{o} → {n}"], f"{head}主申办方由 {o} 改为 {n}。", [o, n], []


def _mnc_new_parts(e, head, diff, facts):
    names = "、".join(e.get("new") or [])
    return [f"合作方：新增 {names}"], f"{head}合作方栏新增 {names}。", [names], []


def _first_checks(signal: dict) -> list[dict]:
    """The zero-count pairs of the first_phase3 event that go on the card (at most the rule's number)."""
    detail = next(
        (e.get("detail") or {} for e in signal.get("events") or [] if e.get("kind") == "first_phase3"), {}
    )
    limit = detectors.rules("s1")["upgrade"]["first_phase3"]["max_lines_on_card"]
    return (detail.get("checks") or [])[:limit]


def _first_phase3_parts(signal: dict) -> list[dict]:
    """One part per pair: sentence and m1 row say the same sponsor, date, drug, term and number (G8)."""
    trial, nct = signal.get("trial") or {}, signal["object_key"]
    sponsor = (trial.get("sponsor") or {}).get("name") or NONE_TEXT
    detail = next(e.get("detail") or {} for e in signal["events"] if e.get("kind") == "first_phase3")
    posted, phase = detail.get("first_posted") or NONE_TEXT, "/".join(trial.get("phase") or [])
    out = []
    for c in _first_checks(signal):
        drug, term, mesh = c.get("drug_query"), c.get("term"), c.get("mesh")
        row = (
            f"首次登记：主申办方 {sponsor}；首次公布日 {posted}；试验组药 {drug}；"
            f"适应症 {term}（{mesh}）；阶段 {phase}；登记号 {nct}"
        )
        text = f"{sponsor}在 {posted} 首次公布了 {drug} 治疗 {term} 的三期试验登记（{nct}）。"
        out.append({"rows": [row], "text": text, "values": [sponsor, posted, drug, term, nct], "fields": []})
    return out


PARTS = {
    "completion_delay": _delay_parts,
    "enrollment_cut": _enrollment_parts,
    "under_enrolled": _enrollment_parts,
    "primary_outcome_swap": _swap_parts,
    "sponsor_change": _sponsor_parts,
    "mnc_partner_new": _mnc_new_parts,
    **dict.fromkeys(detectors.STOPPED, _stop_parts),
}


def _parts_of(e: dict, day: str, diff: list[dict], facts: dict) -> dict | None:
    """For one deviation event: its m1 row(s), its template sentence (M2-R2) and the values filled into the
    sentence, all from one place so that the sentence and the row say the same. None: no template for it."""
    build = PARTS.get(e.get("kind"))
    if build is None:
        return None
    rows, text, values, extra = build(e, f"登记方在 {day} 公布的更新中，", diff, facts)
    return {"rows": rows, "text": text, "values": [day, *values], "fields": [e.get("field"), *extra]}


def _change(diff: list[dict], field: str) -> dict | None:
    return next((c for c in diff if c.get("field") == field and c.get("material")), None)


def _part(head: str, after: str, row: str, values: list[str], fields: list[str]) -> dict:
    return {"rows": [row], "text": f"{head}{after}。", "values": values, "fields": fields}


def _watched_parts(signal: dict, facts: dict, covered: set, day: str) -> list[dict]:
    """The three fields the radar watches (completion date, status, enrollment) that changed between the two
    versions and are not already written for an event: each as old -> new, from the registry diff alone."""
    diff, head, out = signal.get("diff") or [], f"登记方在 {day} 公布的更新中，", []
    date_change = _change(diff, DATE_FIELD)
    if date_change and DATE_FIELD not in covered:
        old, new = (detectors._value(date_change.get(k)) for k in ("old_value", "new_value"))
        after, row, values = _date_core(old, new, *_type_pair(diff, facts, DATE_FIELD))
        out.append(_part(head, after, row, [day, *values], [DATE_FIELD, f"{DATE_FIELD}_type"]))
    status = _change(diff, "status")
    if status and "status" not in covered:
        old, new = (detectors._value(status.get(k)) for k in ("old_value", "new_value"))
        after, row, values = _status_core(old, new)
        out.append(_part(head, after, row, [day, *values], ["status"]))
    count, kind = _change(diff, "enrollment"), _change(diff, "enrollment_type")
    if (count or kind) and "enrollment" not in covered:
        here = facts.get("enrollment")
        old = detectors._value(count.get("old_value")) if count else here
        new = detectors._value(count.get("new_value")) if count else here
        if detectors._is_int(old) and detectors._is_int(new):
            after, row, values = _enrollment_core(old, new, *_type_pair(diff, facts, "enrollment"))
            out.append(_part(head, after, row, [day, *values], ["enrollment", "enrollment_type"]))
    return out


def _parts(signal: dict, facts: dict | None = None) -> list[dict]:
    """The parts of the deviation and upgrade events, in event order (first_phase3 gives one per pair), then
    the watched fields that changed without being an event. `facts` are the current version's."""
    day, out, facts = signal.get("event_date") or NONE_TEXT, [], facts or {}
    for e in signal.get("events") or []:
        if e.get("kind") == "first_phase3":
            out += _first_phase3_parts(signal)
        elif e.get("class") in ("deviation", "upgrade"):
            part = _parts_of(e, day, signal.get("diff") or [], facts)
            out += [part] if part else []
    covered = {f for p in out for f in p["fields"]}
    return out + _watched_parts(signal, facts, covered, day)


def _facts_of(current: dict | None) -> dict:
    return (current or {}).get("facts") or {}


def template_facts_with_values(signal: dict, current: dict | None = None) -> list[tuple[dict, list[str]]]:
    """(fact sentence, the values filled into it) per event the table covers and per watched field that
    changed, f1 on, citing m1."""
    return [
        ({"id": f"f{i}", "kind": "fact", "text": p["text"], "cites": ["m1"], "uses": []}, p["values"])
        for i, p in enumerate(_parts(signal, _facts_of(current)), 1)
    ]


def template_facts(signal: dict, current: dict | None = None) -> list[dict]:
    return [fact for fact, _ in template_facts_with_values(signal, current)]


def missing_values(pairs: list[tuple[dict, list[str]]], m1: str) -> list[str]:
    """M2-R9: the values of the template sentences that are not word for word in m1."""
    return [v for _, values in pairs for v in values if v not in m1]


def _with_facts(draft: CardDraft, facts: list[dict]) -> CardDraft:
    """Template sentences first, then at most MAX_MODEL_FACTS of the model's; a model sentence that takes a
    template's id is dropped, and so is any logic line that restates a dropped one."""
    taken = {f["id"] for f in facts}
    own = [x for x in draft.happened if x.id not in taken][:MAX_MODEL_FACTS]
    dropped = {x.id for x in draft.happened} - taken - {x.id for x in own}
    return draft.model_copy(
        update={
            "happened": [*(Line(**f) for f in facts), *own],
            "logic": [x for x in draft.logic if x.id not in dropped],
        }
    )


def _drug_types(facts: dict) -> str:
    found = {i.get("type") for i in detectors._items(facts.get("interventions"))}
    return "、".join(text for key, text in DRUG_TEXT if key in found)


def _key_trial_line(signal: dict, facts: dict) -> str:
    phase = facts.get("phase")
    if "PHASE3" in (phase if isinstance(phase, list) else [phase]):
        return "关键试验：三期"
    size, kind = _planned_typed(signal, facts)
    if size is None:
        return "关键试验：随机对照，入组人数未登记"
    return f"关键试验：随机对照，{_type_word(kind)}入组 {size} 人"


def _planned_typed(signal: dict, facts: dict) -> tuple:
    """The enrollment the key-trial rule goes by (the larger of the two versions, detectors._planned) with the
    type (estimated / actual) of the version it comes from; the current version first on a tie."""
    diff = signal.get("diff") or []
    found = [(facts.get("enrollment"), facts.get("enrollment_type"))]
    old_type = _type_pair(diff, facts, "enrollment")[0]
    found += [
        (detectors._value(c.get("old_value")), old_type) for c in diff if c.get("field") == "enrollment"
    ]
    found = [x for x in found if detectors._is_int(x[0])]
    return max(found, key=lambda x: x[0]) if found else (None, None)


def _mnc_line(facts: dict) -> str:
    rule = detectors.mnc()
    names: list[str] = []
    for c in detectors._items(facts.get("collaborators")):
        name = str(c.get("name") or "")
        if c.get("class") == "INDUSTRY" and detectors.mnc_match(name, rule) and name not in names:
            names.append(name)
    return f"合作方有跨国药企：{'、'.join(names) or NONE_TEXT}"


def _jiangsu_line(facts: dict) -> str:
    cfg = detectors.rules("s1")["object_gate"]["weights"]["jiangsu_site"]
    sites = detectors.jiangsu_sites(facts, cfg)
    cities: list[str] = []
    for site in sites:
        city = str(site.get("city") or "")
        if city and city not in cities:
            cities.append(city)
    shown = f"（{'、'.join(cities[:MAX_CITIES])}）" if cities else ""
    return f"江苏试验点：{len(sites)} 个{shown}"


def _sponsor_origin(sponsor: dict) -> str:
    """The sponsor's side of the why line, from Atlas's verdict (M13): a Chinese institution (with the dual
    head office marked), or a foreign one that is in scope through its Jiangsu sites."""
    method = sponsor.get("country_method") or "未标注"
    how = COUNTRY_METHOD.get(method, method)
    if sponsor.get("china"):
        return f"中国机构（{how}）" + ("；中美双总部" if sponsor.get("dual_hq") else "")
    return f"申办方国家：{sponsor.get('country') or '未判'}（{how}）；因江苏有试验点进入范围"


def _abroad_line(facts: dict, trial: dict) -> str:
    cfg = detectors.rules("s1")["object_gate"]["weights"]["going_abroad"]
    found = detectors.abroad_countries(facts, trial, cfg)
    abroad, regions = detectors.site_countries_abroad(facts)
    names = "、".join(zh("country", c) for c in found[: cfg["max_shown"]])
    more = "等" if len(found) > cfg["max_shown"] else ""
    if len(found) == len(abroad):  # every country of the sites abroad is one the rule knows
        line = (
            f"走出去：境外试验点分布在 {len(abroad)} 个国家和地区（{names}{more}），都在“走出去”认定的国家里"
        )
    else:
        line = f"走出去：境外试验点分布在 {len(abroad)} 个国家和地区，其中{names}{more} {len(found)} 个在“走出去”认定的国家里"
    return line + (f"；另有{'、'.join(zh('country', r) for r in regions)}" if regions else "")


def _reg_words(row: dict) -> str:
    """One evidence row of the regulatory weight in the site's words: 突破性治疗品种，已纳入."""
    return f"{zh('reg_list', row.get('list'))}，{zh('reg_stage', row.get('stage'))}"


def _reg_text(gate: dict) -> str:
    seen: list[str] = []
    for row in (gate or {}).get("regulatory") or []:
        words = _reg_words(row)
        if words not in seen:
            seen.append(words)
    return f"监管认定（{'；'.join(seen)}）" if seen else "监管认定"


def _reg_line(signal: dict) -> str:
    """The evidence line of the weight, written by the program from the gate's rows. It names the CDE column
    the entry is on, not the internal object number (the column page is material m3). The lists are given per
    indication, not necessarily this trial's."""
    rows = (signal.get("gate") or {}).get("regulatory") or []
    parts = [
        f"{r.get('drug')} {r.get('list_date')} {zh('reg_list', r.get('list'))}"
        f"（按研发代号对上，{zh('reg_stage', r.get('stage'))}；名单原件见药审中心{zh('reg_list', r.get('list'))}栏目）"
        for r in rows
    ]
    names = list(dict.fromkeys(zh("reg_list", r.get("list")) for r in rows))
    return (
        "监管认定：" + "；".join(parts) + f"。这个药进过{'、'.join(names)}名单"
        "（名单按适应症给，不一定是这个试验的适应症）。"
    )


def _event_gate_text(e: dict, rule: dict) -> str:
    """One event as the last part of the gate sentence, with the rule's figure."""
    dev = rule["events"]["deviation"]
    kind = e.get("kind")
    if kind == "completion_delay":
        return f"主要完成日期推迟 {dev['primary_completion_delay_days']} 天以上"
    ratio = round(dev["enrollment_drop_ratio"] * 100)
    if kind == "enrollment_cut":
        return f"预计入组人数下调 {ratio}% 以上"
    if kind == "under_enrolled":
        return f"实际入组人数比预计少 {ratio}% 以上"
    if kind in detectors.STOPPED:
        return f"试验状态变为“{zh('status', kind.split(':')[-1])}”"
    return event_text(kind)


def gate_sentence(signal: dict, facts: dict) -> str:
    """The gates the signal went through, in one plain sentence: in scope; has weight; the event (the rule's
    figures come from s1.json)."""
    rule = detectors.rules("s1")
    trial = signal.get("trial") or {}
    scope = signal.get("scope") or {}
    reach = [phase_zh(trial.get("phase"))]
    reach += ["中国申办方"] * bool(scope.get("china_sponsor"))
    reach += ["江苏有试验点"] * bool(scope.get("jiangsu_site"))
    key = rule["object_gate"]["weights"]["key_trial"]
    weight_text = {
        "key_trial": "关键试验（三期）"
        if "PHASE3" in (trial.get("phase") or [])
        else f"关键试验（随机对照、入组不少于 {key['randomized_min_enrollment']} 人）",
        "mnc_partner": "合作方有跨国药企",
        "jiangsu_site": "江苏有试验点",
        "going_abroad": "走出去（境外有试验点）",
        "regulatory_designation": _reg_text(signal.get("gate") or {}),
    }
    weights = [weight_text[w] for w in (signal.get("gate") or {}).get("weights") or [] if w in weight_text]
    events = [
        _event_gate_text(e, rule)
        for e in signal.get("events") or []
        if e.get("class") in ("deviation", "upgrade")
    ]
    out = [f"进范围：{'、'.join(reach)}", f"有份量：{'、'.join(weights) or NONE_TEXT}"]
    return "；".join([*out, f"事件：{'、'.join(events)}"] if events else out)


def why(signal: dict, current: dict | None) -> list[str]:
    """为什么值得看, all by the program (M2-R3): the gates it went through in one sentence, the object, the
    sponsor, one line of evidence per weight the gate found, and the fixed last line."""
    facts = (current or {}).get("facts") or {}
    trial = signal.get("trial") or {}
    sponsor = trial.get("sponsor") or {}
    lead = facts.get("lead_sponsor")
    klass = (lead.get("class") if isinstance(lead, dict) else None) or "未登记"
    out = [
        gate_sentence(signal, facts),
        f"对象：{_drug_types(facts)}试验，{phase_zh(trial.get('phase'))}",
        f"申办方：{sponsor.get('name')}（登记库类别 {zh('sponsor_class', klass)}）；"
        f"{_sponsor_origin(sponsor)}",
    ]
    lines = {
        "key_trial": lambda: _key_trial_line(signal, facts),
        "mnc_partner": lambda: _mnc_line(facts),
        "jiangsu_site": lambda: _jiangsu_line(facts),
        "going_abroad": lambda: _abroad_line(facts, trial),
        "regulatory_designation": lambda: _reg_line(signal),
    }
    out += [lines[w]() for w in (signal.get("gate") or {}).get("weights") or [] if w in lines]
    return [*out, WHY_LAST]


def _gap_days(signal: dict, previous: dict | None) -> int | None:
    before = ((previous or {}).get("source_updated_at") or {}).get("value")
    try:
        return (
            date.fromisoformat(str(signal.get("event_date"))[:10]) - date.fromisoformat(str(before)[:10])
        ).days
    except ValueError:
        return None


def fixed_gaps(signal: dict, previous: dict | None) -> list[str]:
    """The gap sentences the program adds after the model's (M2-R4): the days between the two versions'
    update dates, a model-judged sponsor country, and the unchecked announcements."""
    out = []
    days = _gap_days(signal, previous)
    if days is not None and days > GAP_DAYS:
        out.append(GAP_GAP.format(days=days))
    if ((signal.get("trial") or {}).get("sponsor") or {}).get("country_method") in MODEL_METHODS:
        out.append(GAP_MODEL)
    out += [GAP_FIRST.format(drug=c.get("drug_query"), mesh=c.get("mesh")) for c in _first_checks(signal)]
    return [*out, GAP_SOURCE]


PROGRAM_OK, PROGRAM_NO = "程序核过", "程序没核过"
WATCHED_SHOWN = {  # the watched fields of the diff, and how a value of each is written in a template sentence
    DATE_FIELD: _plain,
    "status": lambda v: zh("status", _plain(v)),
    "enrollment": str,
}


def program_check(part: dict, diff: list[dict]) -> tuple[bool, str]:
    """M16: the program's own check of a sentence it wrote from the two versions' difference, with no model.
    Passes when every value of the sentence is in the sentence, and for each watched field of the sentence
    (completion date, status, enrollment) the difference's old and new values are the sentence's values."""
    missing = [v for v in part["values"] if v not in part["text"]]
    if missing:
        return False, f"句子里没有它自己的值：{'、'.join(missing)}"
    seen = []
    for field, show in WATCHED_SHOWN.items():
        change = _change(diff, field) if field in part["fields"] else None
        if change is None or (field == "enrollment" and not _change(diff, "enrollment")):
            continue
        old, new = (show(detectors._value(change.get(k))) for k in ("old_value", "new_value"))
        if old not in part["values"] or new not in part["values"]:
            return False, f"{field}：差别里是 {old} → {new}，句子写的和它不一样"
        seen.append(f"{field} {old} → {new}")
    basis = "；".join(seen) or "句子的每个值都写在句子里，且和 m1 的差别行同源"
    return True, f"程序对着两版差别核：{basis}"


def program_checks(signal: dict, current: dict | None) -> dict[str, dict]:
    """f1, f2 … (the template sentences, in the order template_facts writes them) -> the program's verdict."""
    out = {}
    for i, part in enumerate(_parts(signal, _facts_of(current)), 1):
        ok, basis = program_check(part, signal.get("diff") or [])
        out[f"f{i}"] = {
            "id": f"f{i}",
            "verdict": PROGRAM_OK if ok else PROGRAM_NO,
            "reason": basis,
            "quote": "",
        }
    return out


def _own_inference(line: Line, program: dict) -> dict | None:
    """The verdict of an inference that uses a sentence the program wrote and checked: bad when one of those
    did not pass, ok when all it uses are such sentences; None when BioCheck has to judge it (the rest of
    its `uses` are the model's facts)."""
    bad = next((u for u in line.uses if u in program and program[u]["verdict"] != PROGRAM_OK), None)
    if bad:
        reason = f"依据的事实句{bad}程序没核过，引用它的推断句一并不通过"
        return {"id": line.id, "verdict": "bad_inference", "reason": reason, "quote": ""}
    if all(u in program for u in line.uses):
        reason = "标为推断，依据的事实句都是程序写的且程序核过"
        return {"id": line.id, "verdict": "ok", "reason": reason, "quote": ""}
    return None


def _for_biocheck(draft: CardDraft, program: dict) -> tuple[list[dict], dict]:
    """(the sentences BioCheck is asked about, the verdicts the program gives itself): a template sentence is
    not sent, an inference over some is judged here or sent with only the other sentences in `uses`."""
    sentences, own, seen = [], {}, set()
    for line in [*(x.model_copy(update={"kind": "fact"}) for x in draft.happened), *draft.logic]:
        if line.id in seen:  # the model may repeat a happened fact in logic under the same id
            continue
        seen.add(line.id)
        if line.kind == "fact" and line.id in program:
            continue
        if line.kind == "inference" and any(u in program for u in line.uses):
            if verdict := _own_inference(line, program):
                own[line.id] = verdict
                continue
            line = line.model_copy(update={"uses": [u for u in line.uses if u not in program]})
        sentences.append(line.model_dump())
    return sentences, own


def _views(draft: CardDraft, mats: list[dict]) -> list[dict]:
    """M16: the model's gaps, counters and direction as view sentences citing every material; BioCheck
    looks up the names, phases and numbers they write in the materials (no true or false)."""
    cites = [m["id"] for m in mats]
    texts = {f"view-g{i}": x for i, x in enumerate(draft.gaps, 1)}
    texts |= {f"view-c{i}": x for i, x in enumerate(draft.counter, 1)} | {"view-d": draft.direction}
    return [
        {"id": i, "kind": "view", "text": x, "cites": cites, "uses": []}
        for i, x in texts.items()
        if x.strip()
    ]


LEAK_WORDS = re.compile(r"(?<![A-Za-z0-9])(true|false|null)(?![A-Za-z0-9])", re.IGNORECASE)
LEAK_SNAKE = re.compile(r"(?<![A-Za-z0-9_])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![A-Za-z0-9_])")
LEAK_FIELD = re.compile(
    r"(?<![A-Za-z0-9_])(" + "|".join(sorted(FIELD_ZH, key=len, reverse=True)) + r")\s*[:=：]"
)


LEAK_CODES = re.compile(
    r"(?<![A-Za-z0-9_])(" + "|".join(re.escape(c) for c in english_codes()) + r")(?![A-Za-z0-9_])"
)


def leaks(text: str) -> bool:
    """A sentence that shows a field name of the original (has_results, enrollment: ...), a program value
    (true, false) or an English code of the site's word table (RECRUITING, PHASE2, ESTIMATED ...): the program's
    rule, no model involved. NCT numbers, drug codes with a hyphen and the like are not field names."""
    text = str(text or "")
    return bool(
        LEAK_WORDS.search(text)
        or LEAK_SNAKE.search(text)
        or LEAK_FIELD.search(text)
        or LEAK_CODES.search(text)
    )


def _kept(line: Line, good: set, asked: set) -> bool:
    """A sentence stays when it is good, every sentence it uses is good, and a model fact that was also asked as a
    view (view-<id>) is good as a view too."""
    seen = f"view-{line.id}"
    return line.id in good and (seen not in asked or seen in good) and all(u in good for u in line.uses)


COUNT_PHRASE = re.compile(
    r"(\d[\d,]*(?:\.\d+)?)\s*([个家人天月年例条名周倍项种次所位]|[%％])(?:\s*([\u4e00-\u9fff]))?"
)


def count_phrases(text: str) -> list[str]:
    """The numbers of a sentence together with what they count, whitespace out: "5 个国家" -> "5个国", "240 人" ->
    "240人". After 个 one more character is kept (the thing counted); a bare number is not a phrase."""
    out = []
    for num, unit, tail in COUNT_PHRASE.findall(str(text or "")):
        out.append(num.replace(",", "") + unit + (tail if unit == "个" else ""))
    return out


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).replace(",", "")


def _unmatched_count(item: dict, mats: list[dict]) -> str | None:
    """The first number-with-its-noun of the sentence that is not in the materials it cites (word for word, white
    space aside); a number alone somewhere in the text does not make it so."""
    cited = [m for m in mats if m["id"] in (item.get("cites") or [])] or mats
    flat = _flat("\n".join(m["text"] for m in cited))
    return next((p for p in count_phrases(item["text"]) if p not in flat), None)


def _without_leaks(sentences: list[dict], own: dict, mats: list[dict]) -> tuple[list[dict], dict]:
    """The sentences that show a field name or a true / false are out by rule (a verdict "leak"), and so are those
    with a number whose thing counted is not next to it in the material (a verdict "number_not_in_material")."""
    for item in sentences:
        if leaks(item["text"]):
            reason = "句子里出现了原件的字段名、英文代号或 true、false 这类写法"
            own[item["id"]] = {"id": item["id"], "verdict": "leak", "reason": reason, "quote": ""}
        elif (bad := _unmatched_count(item, mats)) is not None:
            reason = f"“{bad}”（数字连着它数的东西）在所引材料里原样找不到"
            own[item["id"]] = {
                "id": item["id"],
                "verdict": "number_not_in_material",
                "reason": reason,
                "quote": "",
            }
    return [x for x in sentences if x["id"] not in own], own


INDEX_MARK = re.compile(r"\[\d+\]")


def _service_materials(mats: list[dict]) -> list[dict]:
    """The materials as BioCheck gets them: no url, no label, and the list-position marks of the version text
    ("[5] description: ...") out: a bare 5 there is a position, not a number of the trial."""
    return [
        {**{k: v for k, v in m.items() if k not in ("url", "label")}, "text": INDEX_MARK.sub("", m["text"])}
        for m in mats
    ]


def _fact_views(draft: CardDraft, program: dict, mats: list[dict]) -> list[dict]:
    """The model's own fact sentences once more as view sentences: BioCheck looks up the names, phases, numbers and
    dates they write in the materials they cite, and the fact stays only when it finds them all there (a Chinese
    name made up for an English one is not found: dropped, better than let through)."""
    out, seen = [], set()
    for line in [*draft.happened, *draft.logic]:
        if line.kind != "fact" or line.id in program or line.id in seen:
            continue
        seen.add(line.id)
        cites = line.cites or [m["id"] for m in mats]
        out.append({"id": f"view-{line.id}", "kind": "view", "text": line.text, "cites": cites, "uses": []})
    return out


def _kept_views(texts: list[str], prefix: str, good: set) -> list[str]:
    return [x for i, x in enumerate(texts, 1) if f"view-{prefix}{i}" in good]


def check(s, draft: CardDraft, mats: list[dict], program: dict | None = None) -> tuple[dict, dict]:
    """BioCheck /v4/card. Returns (kept draft as dict, the check result). Fact sentences that are not
    supported are removed, and with them every inference that uses one (PRD 08 9). `program` holds the
    verdicts of the sentences the program wrote itself (program_checks): those are not sent to BioCheck.
    The model's gaps, counters and direction go as view sentences; one naming what is not there is dropped."""
    program = program or {}
    sentences, own = _for_biocheck(draft, program)
    candidates = sentences + _views(draft, mats) + _fact_views(draft, program, mats)
    sentences, own = _without_leaks(candidates, own, mats)
    answer = {"sentences": []}
    if sentences:
        answer = services._post(
            "biocheck",
            s.biocheck_url,
            s.biocheck_token,
            "/v4/card",
            {
                "sentences": sentences,
                "materials": _service_materials(mats),
            },  # BioCheck 只收 id、文本等，原文网址和标签留在卡里
            s.service_timeout_seconds,
        )
    result = {**answer, "sentences": [*program.values(), *own.values(), *(answer.get("sentences") or [])]}
    good = {r["id"] for r in result["sentences"] if r["verdict"] in ("supported", "ok", PROGRAM_OK)}

    asked = {x["id"] for x in sentences} | set(own)
    body = draft.model_dump()
    body["happened"] = [line.model_dump() for line in draft.happened if _kept(line, good, asked)]
    shown = {line.id for line in draft.happened}  # a fact already in 发生了什么 is not shown again in 逻辑
    body["logic"] = [
        line.model_dump() for line in draft.logic if _kept(line, good, asked) and line.id not in shown
    ]
    body["gaps"] = _kept_views(
        draft.gaps, "g", good
    )  # a view naming what the materials do not have is deleted
    body["counter"] = _kept_views(draft.counter, "c", good) or ["未找到反面材料"]
    body["direction"] = draft.direction if "view-d" in good else ""
    return body, result


NOTE = (
    "template_facts 是程序已写好的事实句，不要改写或重复；你的新事实句最多 3 条，"
    "编号从 f{n} 起；逻辑里可以引用 template_facts 的编号。"
)


def write_card(s, signal: dict, current: dict | None = None, previous: dict | None = None) -> dict:
    """One card for one signal: {status, body, check, materials, model}. `current` and `previous` are the
    two versions' Fabric documents (previous None for a first version)."""
    mats = materials(signal, current, previous)
    pairs = template_facts_with_values(signal, current)
    facts = [fact for fact, _ in pairs]
    why_lines = why(signal, current)
    lost = missing_values(pairs, mats[0]["text"])
    if lost:  # M2-R9: a template value with no source in m1; the card is held, the model is not asked
        body = {"happened": facts, "logic": [], "counter": [], "gaps": fixed_gaps(signal, previous)}
        body |= {"direction": "", "why": why_lines}
        why_not = {"template_fact_rejected": True, "missing_value": lost[0], "missing_values": lost}
        return {"status": "withheld", "body": body, "check": why_not, "materials": mats}
    payload = {
        "signal": {k: signal[k] for k in ("object_key", "title", "events", "tags")},
        "why": why_lines,
        "materials": mats,
        "template_facts": facts,
        "note": NOTE.format(n=len(facts) + 1),
    }
    draft, call = llm.chat_json(s, "insight_card", SYSTEM, payload, CardDraft, max_tokens=3000)
    if draft is None:
        return {"status": "failed", "body": {}, "check": {"error": call.get("error")}, "materials": mats}
    draft = _with_facts(draft, facts)
    try:
        body, result = check(s, draft, mats, program_checks(signal, current))
    except services.ServiceError as exc:
        return {
            "status": "failed",
            "body": draft.model_dump(),
            "check": {"error": exc.args[0] if exc.args else str(exc)},
            "materials": mats,
        }
    body["why"] = why_lines
    body["gaps"] = [*body["gaps"][:MAX_MODEL_GAPS], *fixed_gaps(signal, previous)]
    kept = {x["id"] for x in body["happened"]}
    rejected = not {f["id"] for f in facts} <= kept  # a program-written sentence BioCheck refused
    if rejected:
        result["template_fact_rejected"] = True
    status = "withheld" if rejected or not body["happened"] else "ready"  # no checked fact left: no card
    return {"status": status, "body": body, "check": result, "materials": mats, "model": call.get("model")}


def _versions(s, signal: dict, fabric=None) -> tuple[dict, dict | None]:
    """The signal's version document and its previous one (None for a first version), from Fabric."""
    fabric = fabric or Fabric(s)
    cutoff = datetime.now(UTC).isoformat()
    current = detectors.fetch_version(fabric, signal["object_key"], signal["version_id"], cutoff)
    before = signal.get("from_version_id")
    previous = detectors.fetch_version(fabric, signal["object_key"], before, cutoff) if before else None
    return current, previous


def _card_for(s, payload: dict, fabric) -> dict:
    """write_card with the versions fetched; a version Fabric cannot give is a failed card. An S2 signal (a
    CDE list entry) is written by research/s2_cards.py."""
    if payload.get("signal_type") == "S2":
        from bioradar.research import s2_cards

        return s2_cards.card_for(s, payload, fabric)
    try:
        current, previous = _versions(s, payload, fabric)
    except Exception as exc:  # any Fabric trouble: this signal's card fails, the week goes on
        log.warning("card versions of %s: %s", payload.get("object_key"), exc)
        return {"status": "failed", "body": {}, "check": {"error": f"fabric: {exc}"[:300]}, "materials": []}
    return write_card(s, payload, current, previous)


def _cursor(sess, name) -> db.InsightCursor:
    row = sess.get(db.InsightCursor, name)
    if row is None:
        row = db.InsightCursor(name=name, value=0)
        sess.add(row)
    return row


def _day(text) -> date | None:
    return date.fromisoformat(text) if text else None


def _owes_card(sig: dict, hold_before: date | None) -> bool:
    if sig["disposition"] != "card":
        return False
    return not (hold_before and sig.get("week") and _day(sig["week"]) < hold_before)


def queue(signals: list[dict], hold_before: date | None = None) -> int:
    """Store new signals once per (type, version), with a history row of the evaluation. A card signal waits
    as queued; the others need no card (none). With `hold_before` (a reread, M13) a card signal of an older
    week is only recorded: it gets no card."""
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
                card_state="queued" if _owes_card(sig, hold_before) else "none",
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


def _today(now: datetime) -> date:
    """The Beijing date of the instant (G5)."""
    return now.astimezone(detectors.BEIJING).date()


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _rule_order(r: db.InsightSignal) -> tuple:
    return (r.order_key, -(r.event_date or date.min).toordinal(), r.object_key)


def _history(sess, signals: list[db.InsightSignal]) -> dict[str, list[db.InsightCard]]:
    """The cards of the signals, oldest first, by signal id."""
    out: dict[str, list[db.InsightCard]] = {}
    query = select(db.InsightCard).where(db.InsightCard.signal_id.in_([r.id for r in signals]))
    for card in sess.scalars(query.order_by(db.InsightCard.created_at, db.InsightCard.id)):
        out.setdefault(card.signal_id, []).append(card)
    return out


def _owed(r: db.InsightSignal, got: list[db.InsightCard]) -> bool:
    """M4-R8: no ready card; a withheld card written under the rules the signal is on now settles it (the
    signal is marked done), an older one does not; failed cards stop at MAX_FAILED."""
    if any(c.status == "ready" for c in got):
        return False
    held = [c for c in got if c.status == "withheld"]
    if held and held[-1].rules_version == r.rules_version:
        r.card_state = "done"
        return False
    return sum(c.status == "failed" for c in got) < MAX_FAILED


def _todo(sess, week: date, signal_type: str = "S1") -> list[db.InsightSignal]:
    """Card signals of one type up to `week` still owed a card, in rule order: order_key, newer event_date,
    object_key. An over_quota signal waits for a person (`--only`); it is not picked up here."""
    rows = list(
        sess.scalars(
            select(db.InsightSignal).where(
                db.InsightSignal.signal_type == signal_type,
                db.InsightSignal.disposition == "card",
                db.InsightSignal.week <= week,
                db.InsightSignal.card_state.in_(("queued", "failed")),
            )
        )
    )
    cards_of = _history(sess, rows)
    return sorted((r for r in rows if _owed(r, cards_of.get(r.id, []))), key=_rule_order)


def _store(signal_id: str, payload: dict, rules_version: str, card: dict, wk: date, day: date) -> None:
    """Keep the written card and set the signal's card_state."""
    with db.session() as sess:
        sess.add(
            db.InsightCard(
                signal_id=signal_id,
                signal_type=payload["signal_type"],
                day=day.isoformat(),
                week=wk,
                status=card["status"],
                body=card["body"],
                check=card["check"],
                materials=card["materials"],
                tags=payload["tags"],
                order_key=payload["order_key"],
                rules_version=rules_version,
                model=card.get("model"),
            )
        )
        sess.get(db.InsightSignal, signal_id).card_state = "failed" if card["status"] == "failed" else "done"


def _ready_count(sess, wk: date, signal_type: str = "S1") -> int:
    """The week's ready cards of one signal type (each type has its own quota)."""
    query = select(func.count()).select_from(db.InsightCard)
    where = (
        db.InsightCard.week == wk,
        db.InsightCard.status == "ready",
        db.InsightCard.signal_type == signal_type,
    )
    return sess.scalar(query.where(*where)) or 0


def write_week(s, week, now=None, signal_type: str = "S1") -> dict:
    """Cards for the card signals of one type up to `week`, in rule order, until the week holds that type's
    quota of ready cards (rules/<type>.json); the signals left over are marked over_quota. No lower bound:
    zero cards is a normal end."""
    now = now or datetime.now(UTC)
    wk = date.fromisoformat(week) if isinstance(week, str) else week
    quota = detectors.rules(signal_type.lower())["quota"]["cards_per_week"]
    with db.session() as sess:
        made = _ready_count(sess, wk, signal_type)
        todo = [(r.id, r.payload, r.rules_version) for r in _todo(sess, wk, signal_type)]
    counts = {"ready": 0, "withheld": 0, "failed": 0, "over_quota": 0}
    fabric = Fabric(s)
    for signal_id, payload, rules_version in todo:
        if made >= quota:
            counts["over_quota"] += 1
            with db.session() as sess:
                sess.get(db.InsightSignal, signal_id).card_state = "over_quota"
            continue
        card = _card_for(s, payload, fabric)
        counts[card["status"]] += 1
        made += card["status"] == "ready"
        _store(signal_id, payload, rules_version, card, wk, _today(now))
    return counts


def write_only(s, week, nct: str, now=None) -> dict:
    """M4-R7, a person's top-up: the card signal of `nct` (week not later than `week`) that is queued, failed
    or over_quota gets a card, whatever the week's quota; one with a ready card is left. Written with the
    card's week = `week`. The limit of failed cards does not apply: a person asked."""
    now = now or datetime.now(UTC)
    wk = date.fromisoformat(week) if isinstance(week, str) else week
    with db.session() as sess:
        rows = list(
            sess.scalars(
                select(db.InsightSignal).where(
                    db.InsightSignal.object_key == nct,
                    db.InsightSignal.disposition == "card",
                    db.InsightSignal.week <= wk,
                    db.InsightSignal.card_state.in_(("queued", "failed", "over_quota")),
                )
            )
        )
        cards_of = _history(sess, rows)
        todo = [
            (r.id, r.payload, r.rules_version)
            for r in sorted(rows, key=_rule_order)
            if not any(c.status == "ready" for c in cards_of.get(r.id, []))
        ]
    counts = {"ready": 0, "withheld": 0, "failed": 0}
    fabric = Fabric(s)
    for signal_id, payload, rules_version in todo:
        card = _card_for(s, payload, fabric)
        counts[card["status"]] += 1
        _store(signal_id, payload, rules_version, card, wk, _today(now))
    return counts


def _urgent_rows(sess, wk: date) -> list[db.InsightSignal]:
    """The week's card signals with the jiangsu tag, in rule order."""
    rows = sess.scalars(
        select(db.InsightSignal).where(
            db.InsightSignal.disposition == "card",
            db.InsightSignal.week == wk,
            db.InsightSignal.signal_type == "S1",
        )
    )
    return sorted((r for r in rows if "jiangsu" in (r.tags or [])), key=_rule_order)


def write_urgent(s, now=None) -> dict:
    """M4-R3, the day's cards: a card signal of this week (Beijing) with the jiangsu tag and no ready or
    withheld card (queued or failed) gets one, in rule order, at most `urgent_per_day` cards a day, and none
    once the week holds its quota of ready cards (what is left waits for Monday's `--week`)."""
    now = now or datetime.now(UTC)
    today = _today(now)
    wk = _monday(today)
    rule = detectors.rules("s1")["quota"]
    with db.session() as sess:
        made = _ready_count(sess, wk)
        written = sess.scalar(
            select(func.count())
            .select_from(db.InsightCard)
            .where(db.InsightCard.day == today.isoformat(), db.InsightCard.week == wk)
        )
        rows = [r for r in _urgent_rows(sess, wk) if r.card_state in ("queued", "failed")]
        cards_of = _history(sess, rows)
        todo = [
            (r.id, r.payload, r.rules_version)
            for r in rows
            if not {"ready", "withheld"} & {c.status for c in cards_of.get(r.id, [])}
        ]
    slots = rule["urgent_per_day"] - (written or 0)
    counts = {"ready": 0, "withheld": 0, "failed": 0}
    fabric = Fabric(s)
    for signal_id, payload, rules_version in todo:
        if slots <= 0 or made >= rule["cards_per_week"]:
            break
        card = _card_for(s, payload, fabric)
        counts[card["status"]] += 1
        made += card["status"] == "ready"
        slots -= 1
        _store(signal_id, payload, rules_version, card, wk, today)
    return counts


def urgent_preview(as_of: date) -> list[str]:
    """What `--urgent` would take on `as_of`: the first `urgent_per_day` jiangsu card signals of that date's
    week, whether or not they have a card. Reads only."""
    with db.session() as sess:
        rows = _urgent_rows(sess, _monday(as_of))
        return [r.object_key for r in rows[: detectors.rules("s1")["quota"]["urgent_per_day"]]]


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


def marks_of(sess, signal_ids) -> dict[str, list[db.CardMark]]:
    """The marks on all the cards of each signal, oldest first, in one query (M5-R3)."""
    out: dict[str, list[db.CardMark]] = {}
    ids = list(set(signal_ids))
    if ids:
        query = select(db.CardMark).where(db.CardMark.signal_id.in_(ids))
        for mark in sess.scalars(query.order_by(db.CardMark.created_at, db.CardMark.id)):
            out.setdefault(mark.signal_id, []).append(mark)
    return out


def program_fact_ids(check: dict | None) -> set[str]:
    """The ids of the sentences the program wrote and checked itself: the check record gives them the verdict
    程序核过 / 程序没核过 (program_checks); every other sentence went to the model's check."""
    return {
        r["id"]
        for r in (check or {}).get("sentences") or []
        if isinstance(r, dict) and r.get("verdict") in (PROGRAM_OK, PROGRAM_NO)
    }


def without_model_facts(body: dict, check: dict | None) -> dict:
    """The body without the fact sentences the model wrote, and without the inferences that rest on one of them
    (a card not yet rewritten under the as-written check). The program's sentences stay."""
    own = program_fact_ids(check)

    def rest_on_model(line: dict) -> bool:
        if line.get("kind") == "fact":
            return line.get("id") not in own
        return any(u not in own for u in line.get("uses") or [])

    return {
        **body,
        "happened": [x for x in body.get("happened") or [] if not rest_on_model(x)],
        "logic": [x for x in body.get("logic") or [] if not rest_on_model(x)],
    }


def card_view(card: db.InsightCard, marks=()) -> dict:
    body = card.body
    if card.signal_type == "S1" and settings().hide_model_facts and isinstance(body, dict):
        body = without_model_facts(body, card.check)
    return {
        "id": card.id,
        "signal_type": card.signal_type,
        "day": card.day,
        "week": card.week.isoformat() if card.week else None,
        "status": card.status,
        "tags": card.tags,
        "rules_version": card.rules_version,
        "body": body,
        "materials": card.materials,
        "check": card.check,
        "model": card.model,
        "created_at": card.created_at.isoformat(),
        "marks": [
            {"mark": m.mark, "user": m.user_name, "at": m.created_at.isoformat(), "card_id": m.card_id}
            for m in marks
        ],
    }


def rewrite_week(week, signal_type: str = "S1", only: list[str] | None = None) -> int:
    """M2-R7: the week's ready and withheld cards of one signal type (S1, or S2 for the CDE lists) become
    superseded and their card signals go back to queued, so the next write_week writes them again. Returns the
    number of cards superseded. `only` (object keys) limits it to the cards of those signals."""
    wk = date.fromisoformat(week) if isinstance(week, str) else week
    done = 0
    with db.session() as sess:
        old = list(
            sess.scalars(
                select(db.InsightCard).where(
                    db.InsightCard.week == wk,
                    db.InsightCard.signal_type == signal_type,
                    db.InsightCard.status.in_(("ready", "withheld")),
                )
            )
        )
        for card in old:
            signal = sess.get(db.InsightSignal, card.signal_id)
            if only is not None and (signal is None or signal.object_key not in only):
                continue
            card.status = "superseded"
            done += 1
            if signal is not None and signal.disposition == "card":
                signal.card_state = "queued"
    return done


def redo(s, week, names: list[str], signal_type: str = "S1", now=None) -> dict:
    """Write again the cards of exactly these objects (registration numbers for S1, Atlas object ids for S2): their
    ready and withheld cards of the week become superseded, then each is written off the quota (write_only). No
    other signal of the week or of an earlier week is touched or written."""
    out = {"superseded": rewrite_week(week, signal_type, only=names), "ready": 0, "withheld": 0, "failed": 0}
    for name in names:
        for key, n in write_only(s, week, name, now=now).items():
            out[key] += n
    return out


def _refresh_one(card_id: str, payload: dict, s, fabric) -> bool:
    """Rewrite the why and the fixed gaps of one ready card; True when the card changed."""
    current, previous = _versions(s, payload, fabric)
    new_why = why(payload, current)
    with db.session() as sess:
        card = sess.get(db.InsightCard, card_id)
        gaps = [g for g in card.body.get("gaps") or [] if not str(g).startswith(GAP_PREFIXES)]
        gaps += fixed_gaps(payload, previous)
        if card.body.get("why") == new_why and card.body.get("gaps") == gaps:
            return False
        card.body = {**card.body, "why": new_why, "gaps": gaps}
    return True


def refresh_why(fabric=None, only: list[str] | None = None) -> dict:
    """M2-R8: for the ready S1 cards, rebuild body.why and the fixed gap sentences from the signal as it
    stands now. No model, no other column; a card already right is not written. A card whose versions Fabric
    cannot give is skipped. `only` (registration numbers) limits it to the cards of those trials."""
    s = settings()
    fabric = fabric or Fabric(s)
    counts = {"refreshed": 0, "unchanged": 0, "skipped": 0}
    query = (
        select(db.InsightCard.id, db.InsightSignal.payload)
        .join(db.InsightSignal, db.InsightSignal.id == db.InsightCard.signal_id)
        .where(db.InsightCard.status == "ready", db.InsightCard.signal_type == "S1")
        .order_by(db.InsightCard.created_at, db.InsightCard.id)
    )
    if only is not None:
        query = query.where(db.InsightSignal.object_key.in_(only))
    with db.session() as sess:
        todo = list(sess.execute(query))
    for card_id, payload in todo:
        try:
            changed = _refresh_one(card_id, payload, s, fabric)
        except Exception as exc:  # one card must not stop the rest
            counts["skipped"] += 1
            log.warning("refresh-why skipped card %s: %s", card_id, exc)
            continue
        counts["refreshed" if changed else "unchanged"] += 1
    return counts


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="S1 round (no argument), the week's cards (--week [--rewrite | --only NCT]), "
        "the day's cards (--urgent [--dry-run --as-of DATE]) or --refresh-why"
    )
    parser.add_argument("--week", help="Monday of the week, YYYY-MM-DD")
    parser.add_argument(
        "--rewrite", action="store_true", help="with --week: supersede the week's cards first"
    )
    parser.add_argument("--only", help="with --week: write only this registration number, off the quota")
    parser.add_argument(
        "--redo",
        help="with --week: supersede and write again the cards of these NCT numbers (comma-separated) only",
    )
    parser.add_argument("--urgent", action="store_true", help="the day's cards for jiangsu deviations")
    parser.add_argument("--dry-run", action="store_true", help="with --urgent: list, write nothing")
    parser.add_argument("--as-of", help="with --urgent --dry-run: the date, YYYY-MM-DD")
    parser.add_argument(
        "--refresh-why", action="store_true", help="rebuild why and fixed gaps of ready cards"
    )
    return parser


def _check_week_args(parser, args) -> None:
    if (args.rewrite or args.only or args.redo) and not args.week:
        parser.error("--rewrite, --only and --redo need --week")
    if args.redo and (args.rewrite or args.only):
        parser.error("--redo is not used with --rewrite or --only")
    if args.rewrite and args.only:
        parser.error("--rewrite and --only are not used together")


def _check_args(parser, args) -> None:
    _check_week_args(parser, args)
    if (args.dry_run or args.as_of) and not args.urgent:
        parser.error("--dry-run and --as-of go with --urgent")
    if args.as_of and not args.dry_run:
        parser.error("--as-of goes with --dry-run")
    if (args.urgent and args.refresh_why) or (
        (args.urgent or args.refresh_why) and (args.week or args.rewrite)
    ):
        parser.error("--urgent and --refresh-why are used on their own")


def _emit(data: dict) -> None:
    print(json.dumps(data, ensure_ascii=False))


def main(argv=None) -> None:
    parser = _parser()
    args = parser.parse_args(argv)
    _check_args(parser, args)
    if args.urgent and args.dry_run:
        as_of = date.fromisoformat(args.as_of) if args.as_of else _today(datetime.now(UTC))
        _emit({"urgent": urgent_preview(as_of)})
    elif args.urgent:
        _emit(write_urgent(settings()))
    elif args.refresh_why:
        _emit(refresh_why())
    elif args.week and args.redo:
        date.fromisoformat(args.week)
        _emit(redo(settings(), args.week, [x for x in args.redo.split(",") if x]))
    elif args.week and args.only:
        date.fromisoformat(args.week)
        _emit(write_only(settings(), args.week, args.only))
    elif args.week:
        date.fromisoformat(args.week)
        done = {"superseded": rewrite_week(args.week)} if args.rewrite else {}
        _emit({**done, **write_week(settings(), args.week)})
    else:
        _emit(round_s1())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
