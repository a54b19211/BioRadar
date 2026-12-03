"""阶段 2 药学专题复用接入（A2：质量 #34、临床药学 #36、中药保护 #38、征求意见 #25）。

设计硬线：
  - 路由与分类规则全部从 `research/rules/monitor_topics.json` 读取，代码中不写静态多源集合。
  - 严格遵循 PDF 四红线：对 `metadata_only_pdf_guard` 路由或含未过门 PDF 附件的记录，
    绝不读取 `clean_text` 或 `facts.text`，仅用结构化元信息（标题/日期/文号/截止日/状态）
    ＋原件直达路径（`/api/fabric/versions/{vid}/original` 与 `source_url`）并标 `parse_gate_held=True`。
  - 个人申办方/联系人强制脱敏：复用 `ripple_facts.sanitize_sponsor_name`，并清洗邮箱/手机号。
  - FDA 召回仅将原件明确覆盖的 L3 产品标为 `result_nature="fact"`，同厂其他批文列为
    `related_clues`（「可能相关，待核对」线索，绝不计入受影响数）。
"""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime, timedelta, timezone

from bioradar.research import parse_gate, ripple_facts
from bioradar.research.watchlist import load_monitor_rules

BEIJING = timezone(timedelta(hours=8))
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<!\d)(?:1[3-9]\d{9}|0\d{2,3}-?\d{7,8})(?!\d)")
US_PHONE_RE = re.compile(r"\(\d{3}\)\s*\d{3}-\d{4}")
DEADLINE_RE = re.compile(
    r"(?:截止(?:日期|时间)?|截至|反馈至)\s*[：:]?\s*(\d{4}[-年/]\d{1,2}[-月/]\d{1,2}日?)"
)
INSPECTED_FIRM_RE = re.compile(r"^对(.+?(?:有限公司|股份有限公司|药业|制药|医药|医院|公司))飞行检查")
DOC_NO_RE = re.compile(r"[（(]([^（）()]{3,32}第\d+号|[^（）()]{2,20}〔\d{4}〕\d+号)[）)]")


def sanitize_public_text(text: str | None) -> str:
    """脱敏邮箱与电话号码，防止个人联系方式进入动态摘要。"""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    cleaned = EMAIL_RE.sub("[邮箱已脱敏]", cleaned)
    cleaned = PHONE_RE.sub("[电话已脱敏]", cleaned)
    return US_PHONE_RE.sub("[电话已脱敏]", cleaned)


def sanitize_actor_name(raw_name: str | None) -> str:
    """脱敏参与方名称：个人姓名替换为「个人研究者（已脱敏）」，并清洗邮箱电话。"""
    text = sanitize_public_text(raw_name)
    if not text:
        return "未知主体"
    return ripple_facts.sanitize_sponsor_name(text)


def extract_disclosed_date(record: dict) -> tuple[str, str | None]:
    """返回 (北京时间披露日 YYYY-MM-DD, 原始披露时间串)；月精度不虚造日份到摘要。"""
    pub = record.get("source_published_at")
    raw = pub.get("value") if isinstance(pub, dict) else pub
    if not raw:
        st = (record.get("facts") or {}).get("structured") or {}
        raw = st.get("publish_date") or record.get("first_seen_at")
    raw_str = str(raw or "").strip() or None
    day_cst = _to_beijing_day(raw_str) or _to_beijing_day(record.get("first_seen_at"))
    return day_cst or datetime.now(BEIJING).date().isoformat(), raw_str


def _to_beijing_day(raw: str | None) -> str | None:
    if not raw:
        return None
    text = str(raw).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    if re.fullmatch(r"\d{4}-\d{2}", text):
        return f"{text}-01"
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(BEIJING).date().isoformat()


def parse_collected_at(record: dict) -> datetime:
    raw = record.get("first_seen_at") or record.get("received_at")
    if raw:
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            pass
    return datetime.now(UTC)


def compute_late_arrival_note(disclosed_date_cst: str, collected_at: datetime) -> str | None:
    """若北京时间采集日跨过披露日，按《02》标「YYYY-MM-DD 补到」。"""
    col_cst = collected_at.astimezone(BEIJING).date().isoformat()
    if disclosed_date_cst and col_cst > disclosed_date_cst:
        return f"{col_cst} 补到"
    return None


def _matches_any(texts: tuple[str, ...], needles: list[str]) -> bool:
    for needle in needles:
        if any(needle in t for t in texts):
            return True
    return False


def _route_matches(record: dict, route: dict) -> bool:
    if str(record.get("source_id") or "") != route.get("source"):
        return False
    url_subs = route.get("url_substrings") or []
    kws = route.get("title_keywords") or []
    all_kws = route.get("title_all_keywords") or []
    if not (url_subs or kws or all_kws):
        return True
    rid = str(record.get("source_record_id") or "")
    url = str(record.get("source_url") or "")
    title = str(record.get("title") or "")
    if _matches_any((rid, url), url_subs):
        return True
    if all_kws and all(kw in title for kw in all_kws):
        return True
    return _matches_any((title,), kws)


def classify_pharma_record(record: dict, rules: dict | None = None) -> dict | None:
    """按外置 JSON 路由规则将单条 Fabric 记录归类至 4 类药学专题。"""
    facts = record.get("facts") or {}
    if facts.get("role") == "attachment" and not parse_gate.is_pdf_text_source(record.get("source_id")):
        return None
    cfg = rules or load_monitor_rules()
    for topic in cfg.get("pharma_topics") or []:
        for route in topic.get("routes") or []:
            if _route_matches(record, route):
                return {
                    "topic_code": topic["topic_code"],
                    "topic_name": topic["topic_name"],
                    "category_tag": topic["category_tag"],
                    "primary_category": topic.get("primary_category", "注册进展"),
                    **route,
                }
    return None


def _has_pdf_attachments(record: dict) -> bool:
    facts = record.get("facts") or {}
    atts = facts.get("attachment_record_ids") or []
    if any(str(a).lower().endswith(".pdf") for a in atts):
        return True
    if facts.get("file_ext") == ".pdf":
        return True
    return str(record.get("source_record_id") or "").lower().endswith(".pdf")


def _resolve_pdf_held(record: dict, route: dict, fabric=None) -> bool:
    """严格 PDF 四红线：受控路由或含未过门 PDF 时返回 True（fail-closed，绝不读正文）。"""
    marked = parse_gate.version_has_passed_mark(record)
    if marked is False:
        return True
    if marked is True:
        return False
    source = str(record.get("source_id") or "")
    vid = str(record.get("version_id") or "")
    if route.get("pdf_guard") or _has_pdf_attachments(record) or parse_gate.is_pdf_text_source(source):
        if fabric is not None and hasattr(fabric, "parse_gate_passed") and vid:
            passed, _ = fabric.parse_gate_passed(vid, source, record_id=record.get("source_record_id"))
            if not passed:
                return True
        if route.get("mode") == "metadata_only_pdf_guard" or _has_pdf_attachments(record):
            return True
    return False


def _extract_doc_number(record: dict) -> str | None:
    extra = (record.get("facts") or {}).get("extra") or {}
    if isinstance(extra, dict) and extra.get("doc_number"):
        return str(extra["doc_number"]).strip()
    m = DOC_NO_RE.search(str(record.get("title") or ""))
    return m.group(1) if m else None


def _extract_deadline(record: dict, *, allow_body: bool) -> str | None:
    title = str(record.get("title") or "")
    m = DEADLINE_RE.search(title)
    if m:
        return m.group(1)
    extra = (record.get("facts") or {}).get("extra") or {}
    if isinstance(extra, dict):
        for key in ("deadline", "end_date", "feedback_deadline"):
            if extra.get(key):
                return str(extra[key]).strip()
    if allow_body:
        m2 = DEADLINE_RE.search(str(record.get("clean_text") or "")[:600])
        if m2:
            return m2.group(1)
    return None


def _build_same_firm_clues(approvals: list[dict] | None, current_approval: str) -> list[dict]:
    clues: list[dict] = []
    for item in approvals or []:
        if not isinstance(item, dict):
            continue
        appr = str(item.get("approval_no") or "")
        if appr == current_approval:
            continue
        clues.append(
            {
                "object_id": str(item.get("object_id") or appr),
                "object_name": sanitize_public_text(item.get("product_name") or appr),
                "relation": "同厂其他批文",
                "result_nature": "lead",
                "label": "可能相关，待核对",
                "counted_in_affected": False,
            }
        )
    return clues


def _build_fda_recall_fields(record: dict, same_firm_approvals: list[dict] | None) -> dict:
    facts = record.get("facts") or {}
    extra, st = facts.get("extra") or {}, facts.get("structured") or {}
    firm = sanitize_actor_name(extra.get("recalling_firm") or st.get("manufacturer"))
    recall_no = str(extra.get("recall_number") or "").strip()
    event_no = str(extra.get("event_id") or "").strip()
    approval_no = str(extra.get("approval_number") or "").strip()
    raw_prod = extra.get("product_description") or st.get("title") or record.get("title")
    product = sanitize_public_text(raw_prod)[:120]
    cls = str(extra.get("recall_class") or "未分级").strip()
    reason = sanitize_public_text(extra.get("reason_for_recall"))[:120] or "见原件"
    key = approval_no or recall_no or record.get("source_record_id")
    no_part = f"（召回编号 {recall_no}）" if recall_no else ""
    summary = f"FDA 召回（{cls}）：召回企业 {firm}，明确覆盖产品「{product}」{no_part}；原因：{reason}。"
    return {
        "object_id": f"product:fda_recall:{key}",
        "object_name": product or firm,
        "actor_role": "召回企业",
        "hard_id": event_no or recall_no or approval_no or None,
        "summary_base": summary,
        "related_clues": _build_same_firm_clues(same_firm_approvals, approval_no),
    }


def _build_generic_pharma_fields(record: dict, route: dict, *, pdf_held: bool) -> dict:
    title = sanitize_public_text(record.get("title") or "未命名公告")
    rid = str(record.get("source_record_id") or "")
    doc_no = _extract_doc_number(record)
    extra = (record.get("facts") or {}).get("extra") or {}
    object_name = title[:120]
    if route["route_id"] == "nmpa_fxjzh":
        m = INSPECTED_FIRM_RE.search(title)
        if m:
            object_name = sanitize_actor_name(m.group(1))
    obj_hash = hashlib.sha1(f"{route['route_id']}|{doc_no or rid}".encode()).hexdigest()[:16]
    obj_id = f"topic:{route['route_id']}:{obj_hash}"
    bits = [f"{route['topic_name']}·{route['sub_tag']}：{title}"]
    if doc_no:
        bits.append(f"文号 {doc_no}")
    if route["route_id"] == "cde_zdyz" and isinstance(extra, dict):
        if extra.get("scope"):
            sc = extra["scope"]
            sc_str = "、".join(str(x) for x in sc) if isinstance(sc, list) else str(sc)
            bits.append(f"适用范围 {sc_str}")
        if extra.get("status"):
            bits.append(f"状态 {extra['status']}")
    deadline = _extract_deadline(record, allow_body=not pdf_held)
    if deadline:
        bits.append(f"截止 {deadline}")
    return {
        "object_id": obj_id,
        "object_name": object_name,
        "actor_role": route["actor_role"],
        "hard_id": doc_no,
        "summary_base": "；".join(bits) + "。",
        "related_clues": [],
        "doc_number": doc_no,
        "deadline": deadline,
    }


def _format_pharma_summary(base: str, observed_versions: int, late_note: str | None, pdf_held: bool) -> str:
    parts = [
        *(["首次观测"] if observed_versions <= 1 else []),
        *([late_note] if late_note else []),
        *(["PDF 未过解析门，仅展示元信息，请回看原件"] if pdf_held else []),
    ]
    return base + (f"（{'；'.join(parts)}）" if parts else "")


def _build_pharma_provenance(
    source: str, rid: str, vid: str, source_url: str | None, core: dict, pdf_held: bool
) -> dict:
    return {
        "source": source,
        "record_id": rid,
        "version_id": vid,
        "original_path": parse_gate.original_path(vid) if vid else None,
        "source_url": source_url,
        "doc_number": core.get("doc_number"),
        "deadline": core.get("deadline"),
        "hard_id": core.get("hard_id"),
        "pdf_body_extracted": not pdf_held,
    }


def build_pharma_event(
    record: dict,
    *,
    route: dict | None = None,
    rules: dict | None = None,
    fabric=None,
    same_firm_approvals: list[dict] | None = None,
    observed_versions: int = 1,
) -> dict | None:
    """将单条 Fabric 记录转为交接面 b 标准监测动态字典（100% 守 PDF 四红线）。"""
    matched = route or classify_pharma_record(record, rules=rules)
    if matched is None:
        return None
    source = str(record.get("source_id") or "")
    rid = str(record.get("source_record_id") or "")
    vid = str(record.get("version_id") or "")
    pdf_held = _resolve_pdf_held(record, matched, fabric=fabric)
    disclosed_cst, disclosed_raw = extract_disclosed_date(record)
    collected_at = parse_collected_at(record)
    late_note = compute_late_arrival_note(disclosed_cst, collected_at)

    if matched["route_id"] == "fda_recall":
        core = _build_fda_recall_fields(record, same_firm_approvals)
    else:
        core = _build_generic_pharma_fields(record, matched, pdf_held=pdf_held)

    summary_zh = _format_pharma_summary(core["summary_base"], observed_versions, late_note, pdf_held)
    event_kind = matched["event_kind"]
    event_id = hashlib.sha256(f"{source}|{rid}|{vid}|{event_kind}|{core['object_id']}".encode()).hexdigest()
    provenance = _build_pharma_provenance(source, rid, vid, record.get("source_url"), core, pdf_held)
    orig_path = parse_gate.original_path(vid) if vid else None
    primary_cat = matched.get("primary_category") or "注册进展"
    return {
        "event_id": event_id,
        "object_id": core["object_id"],
        "object_layer": matched["object_layer"],
        "object_name": core["object_name"],
        "drug_name": core["object_name"] if matched["object_layer"] != "org" else None,
        "actor_role": core["actor_role"],
        "event_kind": event_kind,
        "source_tier": matched.get("source_tier") or "official_structured",
        "primary_category": primary_cat,
        "category_override": None,
        "category_override_by": None,
        "category_override_at": None,
        "effective_category": primary_cat,
        "topic_code": matched["topic_code"],
        "category_tags": [matched["category_tag"], matched["sub_tag"]],
        "source": source,
        "source_record_id": rid,
        "version_id": vid,
        "original_url": record.get("source_url"),
        "original_path": orig_path,
        "provenance": provenance,
        "disclosed_date_cst": disclosed_cst,
        "disclosed_at_raw": disclosed_raw,
        "collected_at": collected_at.isoformat(),
        "late_arrival_note": late_note,
        "summary_zh": summary_zh,
        "ai_condensed_title": None,
        "ai_condensed_points": [],
        "ai_condensed_verified": False,
        "group_id": None,
        "parse_gate_held": pdf_held,
        "result_nature": "fact",
        "related_clues": core["related_clues"],
    }
