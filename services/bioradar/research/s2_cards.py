"""S2 cards (M21-R5): the card of a list entry that is new on 突破性治疗 / 优先审评 / 附条件批准.

Written the way the S1 card is (12-01 wording): the program writes the fact sentence, the gate sentence and the
material, and checks its own sentence against the original's fields; the model only writes the counter, the gaps
and the direction, which go through BioCheck as view sentences. The card head 初步观点，结论由研究员下 is on the
page (BriefPage), not in the card body."""

import logging
from datetime import UTC, datetime

from bioradar.adapters import llm
from bioradar.adapters.atlas import Atlas
from bioradar.research import cards, detectors, s2
from bioradar.vocab import zh

log = logging.getLogger("bioradar")

LABEL = "可直接引用（官方栏目）"
URL_NOTE = "这类名单没有单条网址，这是官方栏目页，请按药品名称在页内找"
SOURCE_NOTE = "官方网站只显示最新一批，这条记录以我们当时存下的原件为准"
WHY_LAST = "名单只说明药审中心把这个品种列入了这张名单，不说明什么时候获批，也不是疗效或安全结论。"
GAP_LIST = "名单页只给药名、申请人和日期，没有适应症和审评结论，不能据此判断什么时候获批。"
GAP_CONDITIONAL = "名单只列适应症和批准日期，所附条件研究要做什么、什么时候完成，名单里没有写。"
JIANGSU_TEXT = "申请人名称含{words}（按名称判，不是注册地核实）"
NO_WEIGHT = "无（按名单本身进卡）"
ROWS = {  # the original's fields, in the order the material shows them
    "btd": ("受理号", "药品名称", "注册申请人", "申请日期", "公示日期", "公示阶段", "公示截止日期"),
    "priority": ("受理号", "药品名称", "注册申请人", "申请日期", "公示日期", "公示阶段", "公示截止日期"),
    "data_protection": (
        "受理号",
        "药品名称",
        "上市许可持有人",
        "批准文号",
        "批准日期",
        "数据保护期",
        "数据保护截止日期",
    ),
    "conditional": ("药品名称", "上市许可持有人"),
}

SYSTEM = """你是生物医药情报研究员的助手，按材料写一张"初步观点卡"里的三栏：反面、缺口、可以往哪写。交给专家决定写不写。
规矩：
1. 事实句、逻辑都由程序写好了，你不写。只写 counter、gaps、direction；happened 和 logic 留空列表。
2. 材料只有这张官方名单里这一条记录的栏目原文。名单收录不等于获批、不等于疗效或安全结论，也不给获批时间。
3. 缺口最多写 3 条，必须是这条记录具体缺的材料；对任何品种都能说的话不要写。
4. 反面、缺口和方向里不写材料里没有的名称（企业名、药名，中文名也一样）、分期、结论；材料里没有的，宁可不写。
5. 不打分，不预测概率。中文，简洁。"""
NOTE = "template_facts 是程序已写好的事实句；你不要写事实句和逻辑。"


def _day_label(rec: dict, event: dict) -> str:
    if rec["list"] == "conditional":
        return "最早批准日期" if event["kind"] == "list_new:conditional" else "批准日期"
    return "公示日期"


def m1_text(signal: dict, rec: dict) -> str:
    """The material: the entry's columns one per line, word for word as the original has them."""
    f = rec["fields"]
    seen = s2.beijing_day(signal.get("first_seen_at"))
    lines = []
    for key in ROWS[rec["list"]]:
        if f.get(key):
            lines.append(f"{key}：{f[key]}")
    for ind in rec["indications"]:
        lines.append(f"{ind['key']}：{ind['line']}")
    lines.append(f"名单：{rec['category']}")
    lines.append(f"版本号：{signal['version_id']}；我们首次采到：{seen.isoformat() if seen else '无'}")
    if signal.get("url"):
        lines.append(f"原文网址：{signal['url']}（{URL_NOTE}）")
    lines.append(f"说明：{SOURCE_NOTE}")
    return "\n".join(lines)


def jiangsu_text(signal: dict) -> str | None:
    """The Jiangsu label with the place names the applicant's name has: 申请人名称含“苏州”（按名称判…）."""
    if "jiangsu_applicant" not in (signal.get("tags") or []):
        return None
    words = s2.jiangsu_words(signal.get("applicant"))
    return JIANGSU_TEXT.format(words="、".join(f"“{w}”" for w in words) or "江苏地名")


def gate_sentence(signal: dict, rec: dict | None = None) -> str:
    """The gates in one plain sentence: in scope; has weight; the event."""
    rule = s2.rules()
    event = next((e for e in signal.get("events") or [] if e.get("class") == "upgrade"), None) or {}
    seen = s2.beijing_day(signal.get("first_seen_at"))
    category = signal.get("category") or ""
    weight = jiangsu_text(signal) or NO_WEIGHT
    day_label = "最早批准日期" if event.get("kind") == "list_new:conditional" else "公示日期"
    when = f"{s2.NEW_STAGE_WORD}，{day_label} {event.get('date')} 在我们首次采到（{seen}）前 {rule['new_window_days']} 天内"
    return f"进范围：药审中心官方名单“{category}”；有份量：{weight}；事件：{when}"


def why(signal: dict, rec: dict, background: str | None = None) -> list[str]:
    """The gate sentence (which already says the Jiangsu label), the entry, the applicant, the background line."""
    out = [gate_sentence(signal, rec), f"名单：{rec['category']}"]
    if rec["stage"]:
        out.append(f"公示阶段：{rec['stage']}")
    out.append(f"{'持有人' if rec['applicant_key'] == '上市许可持有人' else '申请人'}：{rec['applicant']}")
    return [*out, *([background] if background else []), WHY_LAST]


def background_line(s, signal: dict, rec: dict, event: dict) -> str | None:
    """M21 补：the same acceptance number was announced before (Atlas lists every list entry of the number): one
    plain line, the card stays a new listing. None without a number, without an earlier entry, or when Atlas
    cannot say."""
    accept = (rec.get("accept_no") or "").strip()
    if not accept or accept == "无":
        return None
    try:
        got = Atlas(s).application_regulatory(accept) or {}
    except Exception as exc:  # the card is worth writing without it
        log.warning("s2 background of %s: %s", accept, exc)
        return None
    day = event.get("date") or ""
    before = []
    for item in got.get("regulatory") or []:
        when = (item.get("dates") or {}).get("公示日期") or item.get("source_date")
        if item.get("object_id") != signal["object_key"] and when and when < day:
            before.append((when, item))
    if not before:
        return None
    when, item = max(before, key=lambda x: (x[0], x[1].get("object_id") or ""))
    stage = zh("reg_stage", item.get("stage")) if item.get("stage") else ""
    return f"背景：同一受理号 {accept} 此前已于 {when} 公示（{stage}{zh('reg_list', item.get('list'))}）。"


def fixed_gaps(rec: dict) -> list[str]:
    return [GAP_CONDITIONAL if rec["list"] == "conditional" else GAP_LIST]


def program_check(signal: dict, rec: dict, event: dict, text: str, parts: list, m1: str) -> tuple[bool, str]:
    """The program's own check of its sentence against the original's fields (no model): every value is in the
    sentence and is its line of m1 word for word; the list, stage word, drug and applicant are the original's;
    for 附条件批准 the date is the earliest date of the entry's indications."""
    lines = m1.split("\n")
    for key, value in parts:
        if value not in text:
            return False, f"句子里没有它自己的值：{value}"
        if not any(line.startswith(f"{key}：{value}") for line in lines):
            return False, f"材料里没有这一行：{key}：{value}"
    if signal.get("drug_name") != rec["drug"] or signal.get("applicant") != rec["applicant"]:
        return False, "信号里的药名或申请人和原件现在的不一样"
    if f"名单：{rec['category']}" not in lines:
        return False, "材料里的名单和原件不一样"
    wrong = (
        _stage_wrong(rec, text)
        if rec["list"] in ("btd", "priority")
        else _indication_wrong(rec, event, text, lines)
    )
    if wrong:
        return False, wrong
    return True, "程序对着原件栏目核：" + "、".join(f"{k} {v}" for k, v in parts[:3])


def _stage_wrong(rec: dict, text: str) -> str | None:
    """btd / priority: the stage is one that is a listing and the sentence says it and the list in the table's words."""
    if rec["stage"] not in s2.rules()["stages_new"]:
        return f"公示阶段不是纳入：{rec['stage']}"
    if zh("reg_stage", rec["stage"]) not in text or zh("reg_list", rec["list"]) not in text:
        return f"阶段或名单的中文说法和原件不一致：{rec['stage']}"
    return None


def _indication_wrong(rec: dict, event: dict, text: str, lines: list[str]) -> str | None:
    """conditional: the sentence quotes the indication of the earliest approval date, as one column of the original."""
    ind = s2.indication_of(rec, event)
    if ind is None or ind["date"] != min(i["date"] for i in rec["indications"] if i["date"]):
        return "适应症的批准日期不是这条记录最早的批准日期"
    if f"批准日期 {ind['date']}" not in text or f"{ind['key']}：{ind['line']}" not in lines:
        return "句子里的适应症和批准日期不是材料里这一行写的"
    if not ind["line"].startswith(f"{ind['text']}（批准日期 {ind['date']}"):
        return "适应症原文和批准日期不是原件同一栏里的"
    return None


def write_card(s, signal: dict, current: dict) -> dict:
    """One S2 card: {status, body, check, materials, model}. `current` is the entry's Fabric version."""
    if signal.get("list") in ("fda_crl", "fda_recall"):  # M23: the FDA letters and recalls
        from bioradar.research import s2_fda_cards

        return s2_fda_cards.write_card(s, signal, current)
    rec = s2.parse(current)
    event = next((e for e in signal.get("events") or [] if e.get("class") == "upgrade"), None)
    if rec is None or event is None:
        return {"status": "failed", "body": {}, "check": {"error": "not an S2 card entry"}, "materials": []}
    text, parts = s2.sentence(rec, event)
    m1 = m1_text(signal, rec)
    mats = [
        {
            "id": "m1",
            "version_id": signal["version_id"],
            "url": signal.get("url"),
            "label": LABEL,
            "text": m1,
        }
    ]
    fact = {"id": "f1", "kind": "fact", "text": text, "cites": ["m1"], "uses": []}
    why_lines = why(signal, rec, background_line(s, signal, rec, event))
    lost = cards.missing_values([(fact, [v for _, v in parts])], m1)
    if lost:  # a value of the sentence is not in the material: the card is held, the model is not asked
        body = {
            "happened": [fact],
            "logic": [],
            "counter": [],
            "gaps": fixed_gaps(rec),
            "direction": "",
            "why": why_lines,
        }
        why_not = {"template_fact_rejected": True, "missing_value": lost[0], "missing_values": lost}
        return {"status": "withheld", "body": body, "check": why_not, "materials": mats}
    ok, basis = program_check(signal, rec, event, text, parts, m1)
    program = {
        "f1": {
            "id": "f1",
            "verdict": cards.PROGRAM_OK if ok else cards.PROGRAM_NO,
            "reason": basis,
            "quote": "",
        }
    }
    payload = {
        "signal": {k: signal[k] for k in ("object_key", "title", "events", "tags")},
        "why": why_lines,
        "materials": mats,
        "template_facts": [fact],
        "note": NOTE,
    }
    draft, call = llm.chat_json(s, "insight_card", SYSTEM, payload, cards.CardDraft, max_tokens=3000)
    if draft is None:
        return {"status": "failed", "body": {}, "check": {"error": call.get("error")}, "materials": mats}
    draft = draft.model_copy(update={"happened": [cards.Line(**fact)], "logic": []})
    try:
        body, result = cards.check(s, draft, mats, program)
    except cards.services.ServiceError as exc:
        return {
            "status": "failed",
            "body": draft.model_dump(),
            "check": {"error": exc.args[0] if exc.args else str(exc)},
            "materials": mats,
        }
    body["why"] = why_lines
    body["gaps"] = [*body["gaps"][: cards.MAX_MODEL_GAPS], *fixed_gaps(rec)]
    rejected = "f1" not in {x["id"] for x in body["happened"]}
    if rejected:
        result["template_fact_rejected"] = True
    status = "withheld" if rejected else "ready"
    return {"status": status, "body": body, "check": result, "materials": mats, "model": call.get("model")}


def card_for(s, signal: dict, fabric) -> dict:
    """write_card with the entry's version read from Fabric; a version Fabric cannot give is a failed card."""
    try:
        cutoff = datetime.now(UTC).isoformat()
        current = detectors.fetch_version(
            fabric, signal["record_id"], signal["version_id"], cutoff, source=signal["source_id"]
        )
    except Exception as exc:  # any Fabric trouble: this signal's card fails, the week goes on
        log.warning("s2 card version of %s: %s", signal.get("object_key"), exc)
        return {"status": "failed", "body": {}, "check": {"error": f"fabric: {exc}"[:300]}, "materials": []}
    return write_card(s, signal, current)
