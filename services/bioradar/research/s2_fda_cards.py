"""S2 cards of the FDA letters and recalls (M23-R4): the card of a complete response letter from a Chinese company
and of a recall of a Chinese company's product.

Written the way the CDE list card is (research/s2_cards.py): the program writes the fact sentence, the gate sentence
and the material, and checks its own sentence against the original's fields. A letter's reason is only ever the
letter's own words: the model picks up to three sentences of the letter's text, the program keeps those that are
word for word in it (white space aside) and are no longer than the rule says, and writes them as 信中写道：“…”.
A sentence that does not match is dropped whole, never repaired and never summed up."""

import logging
import re

from pydantic import Field

from bioradar.adapters import llm
from bioradar.adapters.fabric import Fabric
from bioradar.research import cards, parse_gate, s2, s2_fda
from bioradar.vocab import zh

log = logging.getLogger("bioradar")

LABEL = "原件字段"
TEXT_LABEL = "信件全文（扫描识别，可能有错字和断行）"
GAP_CRL = "申请人打不打算重新提交、什么时候提交，信里没有。"
GAP_RECALL = "召回涉及的产品有没有在中国上市、企业有没有回应，这条记录里没有。"
NO_URL = "库里没有这封信的网址，只有信件全文和文件名；原文在美国药监局公开的完整回应函数据库里，可按申请号查"
URL_RECALL = "原文在美国药监局公开的召回数据库里，可按召回编号查。"
WHY_LAST_CRL = (
    "完整回应函是美国药监局审评后告知申请人“这次申请按现在的样子不能批准”、并列出要解决的问题的信；"
    "不等于最终不批准，也不是对疗效或安全的最终结论。"
)
WHY_LAST_RECALL = "召回记录只说明药监局对这批产品的分类和原因，不说明企业在中国的管线或产品是否受影响。"
MAX_SHOWN = 300  # a product description or a reason longer than this is cut in the sentence (the material has it whole)

SYSTEM_CRL = """你是生物医药情报研究员的助手，按材料写一张"初步观点卡"里的几栏，交给专家决定写不写。
规矩：
1. 事实句、逻辑由程序写好了，你不写；happened 和 logic 留空列表。
2. reasons：从材料 m2（信件全文）里逐字摘出最多 3 句写明为什么不批准的原话；每句不超过 200 个字符，一个字都不要改、不要补、不要翻译、不要概括；信里没写原因就留空列表。
3. counter、gaps、direction：只写这封信具体缺的材料和可以往哪写；完整回应函不等于最终不批准。缺口最多 3 条。
4. 反面、缺口和方向里不写材料里没有的名称（企业名、药名，中文名也一样）、分期、结论；材料里没有的，宁可不写。
5. 不打分，不预测概率。中文，简洁。
6. 不出现英文代号和原件的字段名。"""
SYSTEM_RECALL = """你是生物医药情报研究员的助手，按材料写一张"初步观点卡"里的三栏：反面、缺口、可以往哪写。交给专家决定写不写。
规矩：
1. 事实句、逻辑都由程序写好了，你不写。只写 counter、gaps、direction；happened 和 logic 留空列表。
2. 材料只有美国药监局这一条召回记录的字段原文。召回分类和原因照材料，不判断严重程度，不说明对中国市场或管线的影响。
3. 缺口最多写 3 条，必须是这条记录具体缺的材料；对任何召回都能说的话不要写。
4. 反面、缺口和方向里不写材料里没有的名称（企业名、药名，中文名也一样）、数字、结论；材料里没有的，宁可不写。
5. 不打分，不预测概率。中文，简洁。
6. 不出现英文代号和原件的字段名。"""
NOTE = "template_facts 是程序已写好的事实句；你不要写事实句和逻辑。"


class CrlDraft(cards.CardDraft):
    reasons: list[str] = Field(
        default=[], description="信件全文里写明不批准原因的原句，逐字，最多 3 句，每句不超过 200 字符"
    )


def squash(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def verified_reasons(candidates: list[str], text: str, rule: dict) -> list[str]:
    """The sentences that are in the letter's text word for word (white space aside) and short enough, in the
    order given, at most the rule's number; a quote mark around a sentence is not part of it."""
    cfg = rule["fda"]
    body, out = squash(text), []
    for raw in candidates or []:
        one = squash(raw).strip("\"'“”")
        if not one or len(one) > cfg["reason_max_chars"] or one in out:
            continue
        if one in body:
            out.append(one)
        if len(out) >= cfg["reason_max_sentences"]:
            break
    return out


def clip(text: str) -> tuple[str, str]:
    """(the part of a long value the sentence shows, the mark that it was cut)."""
    return (text, "") if len(text) <= MAX_SHOWN else (text[:MAX_SHOWN], "…")


def recall_word(classification: str) -> str:
    return zh("recall_class", classification) if classification else "未分级"


def jiangsu_text(signal: dict) -> str | None:
    """The Jiangsu weight in the gate sentence: where it is (a letter: the company's name or address; a recall: the
    firm's address) and how it was judged."""
    j = signal.get("jiangsu")
    if not j or not j.get("words"):
        return None
    where = "公司名或地址在江苏" if signal["list"] == s2_fda.CRL else "企业地址在江苏"
    return f"{where}（{j.get('note') or '按名称判，不是注册地核实'}）"


def gate_sentence(signal: dict) -> str:
    seen = s2.beijing_day(signal.get("first_seen_at"))
    if signal["list"] == s2_fda.CRL:
        crl = signal["crl"]
        how = crl.get("country_method") or "无"
        weight = f"收信公司判为中国企业（{how}）"
        if t := jiangsu_text(signal):
            weight += f"、{t}"
        when = f"新公开的完整回应函（我们 {seen} 首次采到，信函日期 {crl.get('letter_date')}）"
        return f"进范围：美国药监局完整回应函；有份量：{weight}；事件：{when}"
    r = signal["recall"]
    parts = ["一级召回"] if r["classification"] == "Class I" else []
    if t := jiangsu_text(signal):
        parts.append(t)
    when = f"新公布的召回（我们 {seen} 首次采到，公布日 {r.get('publish_date')}）"
    return f"进范围：美国药监局药品召回，召回企业所在国家为 {r['country']}；有份量：{'、'.join(parts)}；事件：{when}"


def why(signal: dict) -> list[str]:
    if signal["list"] == s2_fda.CRL:
        return [gate_sentence(signal), "信函类型：完整回应函", WHY_LAST_CRL]
    r = signal["recall"]
    out = [gate_sentence(signal), f"召回分类：{recall_word(r['classification'])}"]
    if signal.get("city_note"):
        out.append(signal["city_note"])
    return [*out, WHY_LAST_RECALL]


def fixed_gaps(signal: dict) -> list[str]:
    return [GAP_CRL if signal["list"] == s2_fda.CRL else GAP_RECALL]


# ---- the material and the sentence ---------------------------------------------------------------------------


def letter_url(current: dict) -> str | None:
    """A web address of the letter itself if the stored original has one (Fabric's source_url or a url field of
    the facts); None when it has none."""
    f = current.get("facts") or {}
    for value in (current.get("source_url"), f.get("url"), f.get("file_url"), f.get("letter_url")):
        if value and str(value).startswith("http"):
            return str(value)
    return None


def crl_material(
    signal: dict, current: dict, rule: dict, *, include_letter: bool = True
) -> tuple[str, str, str, list[tuple]]:
    """(m1 text, m2 text, the fact sentence, [(m1 line name, value) the sentence carries]).
    When `include_letter` is False (PDF parse gate not passed), `facts.text` is never read."""
    crl = s2_fda.crl_of(current)
    seen = s2.beijing_day(signal.get("first_seen_at"))
    seen = seen.isoformat() if seen else "无"
    nums = "、".join(crl["application_numbers"]) or "无"
    raw = crl["letter_date_raw"]
    lines = [
        f"信函日期：{crl['letter_date']}"
        + (f"（原件写作 {raw}）" if raw and raw != crl["letter_date"] else ""),
        f"公司名称：{crl['company']}",
        f"申请号：{nums}",
        f"信函类型：{crl['letter_type']}（{zh('letter_type', crl['letter_type'])}）",
        f"文件名：{crl['file_name'] or '无'}",
        f"版本号：{signal['version_id']}",
        f"我们首次采到：{seen}",
    ]
    own = letter_url(current)
    lines.append(f"原文网址：{own}" if own else f"原文网址：{NO_URL}")
    lines.append(f"原件回看路径：{parse_gate.original_path(signal['version_id'])}")
    if not include_letter:
        lines.append(f"PDF 解析质量门：{parse_gate.CRL_HELD_NOTE}")
    text = (
        f"美国药监局（FDA）公开的完整回应函：信函日期 {crl['letter_date']}，我们首次采到 {seen}，"
        f"公司 {crl['company']}，申请号 {nums}。"
    )
    parts = [
        ("信函日期", crl["letter_date"]),
        ("我们首次采到", seen),
        ("公司名称", crl["company"]),
        ("申请号", nums),
    ]
    letter = ""
    if include_letter:
        letter = ((current.get("facts") or {}).get("text") or "")[: rule["fda"]["crl_text_chars"]]
    return "\n".join(lines), letter, text, parts


def recall_material(signal: dict, current: dict) -> tuple[str, str, list[tuple], list[tuple] | None]:
    """(m1 text, the fact sentence, its parts, the second sentence's (text, parts) or None)."""
    r = s2_fda.recall_of(current)
    seen = s2.beijing_day(signal.get("first_seen_at"))
    seen = seen.isoformat() if seen else "无"
    word = recall_word(r["classification"])
    place = f"{r['city']}，{r['country']}" if r["city"] else r["country"]
    also = signal.get("also") or []
    numbers = [n for n in [r["recall_number"], *(a.get("recall_number") for a in also)] if n]
    lines = [
        f"召回企业：{r['firm']}",
        f"所在地：{place}",
        f"召回分类：{word}（原件写作 {r['classification'] or '无'}）",
        f"召回编号：{'、'.join(dict.fromkeys(numbers)) or '无'}",
        f"事件号：{r['event_id'] or '无'}",
        f"产品描述：{r['product']}",
        f"召回原因：{r['reason']}",
        f"公布日期：{r['publish_date']}",
    ]
    if r["initiation_date"]:
        lines.append(f"召回开始日期：{r['initiation_date']}")
    n = 1 + len(also)
    lines.append(f"同一召回事件的产品条目数：{n}")
    lines += [f"其他产品条目：{a.get('recall_number') or '无编号'}，{a.get('product') or '无'}" for a in also]
    lines += [
        f"版本号：{signal['version_id']}",
        f"我们首次采到：{seen}",
        URL_RECALL,
    ]
    product, p_cut = clip(r["product"])
    reason, r_cut = clip(r["reason"])
    text = (
        f"美国药监局（FDA）在 {r['publish_date']} 公布召回：召回企业 {r['firm']}（{place}）的产品 {product}{p_cut} "
        f"被列为{word}；召回原因原文：“{reason}”{r_cut}。"
    )
    parts = [
        ("公布日期", r["publish_date"]), ("召回企业", r["firm"]), ("所在地", place),
        ("产品描述", product), ("召回分类", word), ("召回原因", reason),
    ]  # fmt: skip
    more = None
    if n > 1:
        more = (
            f"同一召回事件（事件号 {r['event_id']}）共 {n} 个产品条目。",
            [("事件号", r["event_id"]), ("同一召回事件的产品条目数", str(n))],
        )
    return "\n".join(lines), text, parts, more


def program_check(parts: list[tuple], text: str, m1: str) -> tuple[bool, str]:
    """Every value of the sentence is in it and is its line of m1 word for word."""
    lines = m1.split("\n")
    for key, value in parts:
        if not value or value not in text:
            return False, f"句子里没有它自己的值：{value}"
        if not any(line.startswith(f"{key}：{value}") for line in lines):
            return False, f"材料里没有这一行：{key}：{value}"
    return True, "程序对着原件字段核：" + "、".join(f"{k} {v}" for k, v in parts[:3])


def _verdict(ok: bool, reason: str, fid: str, quote: str = "") -> dict:
    return {
        "id": fid,
        "verdict": cards.PROGRAM_OK if ok else cards.PROGRAM_NO,
        "reason": reason,
        "quote": quote,
    }


def _resolve_crl_parse_gate(
    s,
    signal: dict,
    current: dict,
    *,
    fabric=None,
    parse_gate_passed: bool | None = None,
) -> tuple[bool, dict | None]:
    """Verify whether an `fda_crl` version passed Fabric's PDF parse quality gate (fail-closed)."""
    if parse_gate_passed is not None:
        default = (
            {"status": parse_gate.PASSED_STATUS}
            if parse_gate_passed
            else {"status": "暂缓", "reason": "parse_gate_held"}
        )
        return parse_gate_passed, current.get("parse_gate") or default
    marked = parse_gate.version_has_passed_mark(current)
    if marked is not None:
        default = (
            {"status": parse_gate.PASSED_STATUS}
            if marked
            else {"status": "暂缓", "reason": "parse_gate_held"}
        )
        return marked, current.get("parse_gate") or default
    vid = signal.get("version_id") or ""
    if fabric is not None:
        return parse_gate.check_version_passed(fabric, vid, s2_fda.CRL)
    if getattr(s, "fabric_url", "") and getattr(s, "fabric_read_token", ""):
        client = Fabric(s)
        try:
            return parse_gate.check_version_passed(client, vid, s2_fda.CRL)
        finally:
            client.client.close()
    return False, {"status": "暂缓", "reason": "parse_gate_unverified"}


def _prepare_materials(
    signal: dict, current: dict, rule: dict, *, crl_card: bool, gate_passed: bool
) -> tuple[dict | None, list[dict], list[tuple], str, str]:
    """Build materials and template sentences, or return an early withheld card when source fields drifted."""
    if crl_card:
        m1, letter, text, parts = crl_material(signal, current, rule, include_letter=gate_passed)
        crl = s2_fda.crl_of(current)
        if crl["company"] != signal["crl"]["company"] or crl["letter_date"] != signal["crl"]["letter_date"]:
            err = {
                "status": "withheld",
                "body": {},
                "check": {"error": "信号里的公司或信函日期和原件现在的不一样"},
                "materials": [],
            }
            return err, [], [], "", ""
        own = letter_url(current)
        orig = parse_gate.original_path(signal["version_id"])
        mats = [
            {
                "id": "m1",
                "version_id": signal["version_id"],
                "url": own,
                "original_path": orig,
                "label": LABEL,
                "text": m1,
            }
        ]
        if gate_passed:
            mats.append(
                {
                    "id": "m2",
                    "version_id": signal["version_id"],
                    "url": own,
                    "label": TEXT_LABEL,
                    "text": letter,
                }
            )
        return None, mats, [(text, parts)], m1, letter
    m1, text, parts, more = recall_material(signal, current)
    r = s2_fda.recall_of(current)
    if r["firm"] != signal["recall"]["firm"] or r["classification"] != signal["recall"]["classification"]:
        err = {
            "status": "withheld",
            "body": {},
            "check": {"error": "信号里的企业或分类和原件现在的不一样"},
            "materials": [],
        }
        return err, [], [], "", ""
    mats = [{"id": "m1", "version_id": signal["version_id"], "url": None, "label": LABEL, "text": m1}]
    sentences = [(text, parts), *([more] if more else [])]
    return None, mats, sentences, m1, ""


def _build_template_facts(sentences: list[tuple], m1: str) -> tuple[list[dict], list[tuple], dict]:
    """Build template facts and run deterministic field checks against m1."""
    facts, pairs, program = [], [], {}
    for i, (sentence, sparts) in enumerate(sentences, 1):
        fact = {"id": f"f{i}", "kind": "fact", "text": sentence, "cites": ["m1"], "uses": []}
        facts.append(fact)
        pairs.append((fact, [v for _, v in sparts]))
        ok, basis = program_check(sparts, sentence, m1)
        program[fact["id"]] = _verdict(ok, basis, fact["id"])
    return facts, pairs, program


def _held_crl_card(
    signal: dict,
    current: dict,
    mats: list[dict],
    facts: list[dict],
    program: dict,
    why_lines: list[str],
    gate_info: dict | None,
) -> dict:
    """Pure m1 metadata card for an fda_crl version held by the PDF parse gate (0 LLM calls, no m2)."""
    ok = all(v["verdict"] == cards.PROGRAM_OK for v in program.values())
    body = {
        "happened": facts,
        "logic": [],
        "counter": ["完整回应函不等于最终不批准，具体原因需回看原件确认。"],
        "gaps": [parse_gate.CRL_HELD_NOTE, *fixed_gaps(signal)],
        "direction": "",
        "why": why_lines,
        "parse_gate_held": True,
        "parse_gate_note": parse_gate.CRL_HELD_NOTE,
        "original_url": letter_url(current),
        "original_path": parse_gate.original_path(signal["version_id"]),
    }
    check = {
        "sentences": list(program.values()),
        "parse_gate_held": True,
        "parse_gate": gate_info,
        "note": parse_gate.CRL_HELD_NOTE,
    }
    if not ok:
        check["template_fact_rejected"] = True
    return {
        "status": "ready" if ok else "withheld",
        "body": body,
        "check": check,
        "materials": mats,
        "model": None,
        "parse_gate_held": True,
        "parse_gate": gate_info,
    }


def _append_crl_reasons(
    happened: list[cards.Line], draft, letter: str, rule: dict, program: dict
) -> None:
    """Attach verbatim letter reasons (f2..f4) when a CRL version has passed the PDF parse gate."""
    for quote in verified_reasons(getattr(draft, "reasons", []), letter, rule):
        fid = f"f{len(happened) + 1}"
        happened.append(cards.Line(id=fid, kind="fact", text=f"信中写道：“{quote}”", cites=["m2"], uses=[]))
        program[fid] = _verdict(True, "程序对着信件全文逐字核过这一句", fid, quote)


def _finish_model_card(
    s,
    signal: dict,
    *,
    crl_card: bool,
    mats: list[dict],
    facts: list[dict],
    letter: str,
    rule: dict,
    program: dict,
    why_lines: list[str],
    gate_info: dict | None,
) -> dict:
    """Run model drafting and BioCheck verification for a recall card or a parse-gate-passed CRL card."""
    payload = {
        "signal": {k: signal[k] for k in ("object_key", "title", "events", "tags")},
        "why": why_lines,
        "materials": mats,
        "template_facts": facts,
        "note": NOTE,
    }
    draft, call = llm.chat_json(
        s,
        "insight_card",
        SYSTEM_CRL if crl_card else SYSTEM_RECALL,
        payload,
        CrlDraft if crl_card else cards.CardDraft,
        max_tokens=3000,
    )
    if draft is None:
        return {"status": "failed", "body": {}, "check": {"error": call.get("error")}, "materials": mats}
    happened = [cards.Line(**f) for f in facts]
    if crl_card:
        _append_crl_reasons(happened, draft, letter, rule, program)
    draft = draft.model_copy(update={"happened": happened, "logic": []})
    try:
        body, result = cards.check(s, draft, mats, program)
    except cards.services.ServiceError as exc:
        return {
            "status": "failed",
            "body": draft.model_dump(),
            "check": {"error": exc.args[0] if exc.args else str(exc)},
            "materials": mats,
        }
    body.pop("reasons", None)
    body["why"] = why_lines
    body["gaps"] = [*body["gaps"][: cards.MAX_MODEL_GAPS], *fixed_gaps(signal)]
    rejected = not {f["id"] for f in facts} <= {x["id"] for x in body["happened"]}
    if rejected:
        result["template_fact_rejected"] = True
    out = {
        "status": "withheld" if rejected else "ready",
        "body": body,
        "check": result,
        "materials": mats,
        "model": call.get("model"),
    }
    if crl_card:
        out["parse_gate_held"], out["parse_gate"] = False, gate_info
    return out


def write_card(
    s, signal: dict, current: dict, *, fabric=None, parse_gate_passed: bool | None = None
) -> dict:
    """One FDA card: {status, body, check, materials, model}. `current` is the record's Fabric version."""
    rule = s2.rules()
    crl_card = signal["list"] == s2_fda.CRL
    event = next((e for e in signal.get("events") or [] if e.get("class") == "upgrade"), None)
    if event is None:
        return {"status": "failed", "body": {}, "check": {"error": "not an FDA card event"}, "materials": []}
    gate_passed, gate_info = (
        _resolve_crl_parse_gate(s, signal, current, fabric=fabric, parse_gate_passed=parse_gate_passed)
        if crl_card
        else (True, None)
    )
    err, mats, sentences, m1, letter = _prepare_materials(
        signal, current, rule, crl_card=crl_card, gate_passed=gate_passed
    )
    if err is not None:
        return err
    facts, pairs, program = _build_template_facts(sentences, m1)
    why_lines = why(signal)
    lost = cards.missing_values(pairs, m1)
    if lost:  # a value of the sentence is not in the material: the card is held, the model is not asked
        gaps = (
            [parse_gate.CRL_HELD_NOTE, *fixed_gaps(signal)]
            if crl_card and not gate_passed
            else fixed_gaps(signal)
        )
        body = {
            "happened": facts, "logic": [], "counter": [], "gaps": gaps, "direction": "", "why": why_lines
        }
        why_not = {"template_fact_rejected": True, "missing_value": lost[0], "missing_values": lost}
        return {"status": "withheld", "body": body, "check": why_not, "materials": mats}
    if crl_card and not gate_passed:
        return _held_crl_card(signal, current, mats, facts, program, why_lines, gate_info)
    return _finish_model_card(
        s,
        signal,
        crl_card=crl_card,
        mats=mats,
        facts=facts,
        letter=letter,
        rule=rule,
        program=program,
        why_lines=why_lines,
        gate_info=gate_info,
    )
