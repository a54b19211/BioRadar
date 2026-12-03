"""阶段 2 监测动态表（交接面 b）、信源三层、六类改类、跨源折叠、独立四态与《09》`名单.动态`。

核心契约：
  - 交接面 b 幂等主键：`event_id = sha256(source|source_record_id|version_id|event_kind|object_id)`。
  - 信源三层防污染：`official_structured`（官方结构化）/ `filing_title_meta`（公告标题+日期+原链，
    元数据可先跑动态流，正文仍受 PDF 门管控）/ `media_or_press_clue`（官网/媒体线索，强制
    `result_nature="lead"` 且禁回写 Atlas/Neo4j）。
  - 六分类单一主类（研发进展/注册进展/交易与合作/融资/准入/产能）＋ 人工改类留痕（仅记账号编号）。
  - 跨源同事件折叠（共同硬编号或法人/母子＋药名＋同一变化），按组内最新时间排序；
    同试验「先延期后终止」绝不合并；账号四态（unread/read/handled/blocked）严格按单条
    `event_id` 独立存储，绝不整组联动。
  - 《09》标准只读函数 `radar.watchlist.activity` v1.0：支持顶部 3 实时数、6 维筛选＋关键词、
    历史日期硬拒绝回「该历史口径尚未开放」及四态防假零。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select

from bioradar import db
from bioradar.config import settings
from bioradar.research import ontology_envelope as oe
from bioradar.research import parse_gate, pharma_topics, watchlist

HANDOFF_B_VERSION = "interface_b.v1.1"
FUNC_WATCHLIST_ACTIVITY = "radar.watchlist.activity"
FUNC_WATCHLIST_ACTIVITY_VER = "1.0"

VALID_OBJECT_LAYERS = ("L1_ingredient", "L2_trial_app", "L3_product", "org")
VALID_ACTOR_ROLES = ("申办方", "申请人", "持有人", "生产企业", "许可方", "监管机构", "召回企业", "被检企业")
TIER_OFFICIAL = "official_structured"
TIER_FILING_META = "filing_title_meta"
TIER_MEDIA_CLUE = "media_or_press_clue"
VALID_SOURCE_TIERS = (TIER_OFFICIAL, TIER_FILING_META, TIER_MEDIA_CLUE)

PRIMARY_CATEGORIES = ("研发进展", "注册进展", "交易与合作", "融资", "准入", "产能")
STATE_UNREAD = "unread"
STATE_READ = "read"
STATE_HANDLED = "handled"
STATE_BLOCKED = "blocked"
VALID_READ_STATES = (STATE_UNREAD, STATE_READ, STATE_HANDLED, STATE_BLOCKED)


def make_event_id(
    source: str,
    source_record_id: str,
    version_id: str,
    event_kind: str,
    object_id: str,
) -> str:
    """确定性 SHA-256 动态 ID，保证重跑 100% 幂等。"""
    raw = f"{source}|{source_record_id}|{version_id}|{event_kind}|{object_id}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _format_enterprise_summary(
    name: str,
    role: str,
    headline: str,
    observed_versions: int,
    late_note: str | None,
    parse_gate_held: bool,
    source_tier: str,
) -> str:
    suffix: list[str] = []
    if observed_versions <= 1:
        suffix.append("首次观测")
    if late_note:
        suffix.append(late_note)
    if source_tier == TIER_FILING_META and parse_gate_held:
        suffix.append("公告标题与日期元数据先行，PDF 正文未过解析门请回看原件")
    elif parse_gate_held:
        suffix.append("PDF 未过解析门，仅展示元信息，请回看原件")
    if source_tier == TIER_MEDIA_CLUE:
        suffix.append("公开媒体线索，仅作监测参考不入图谱")
    tail = f"（{'；'.join(suffix)}）" if suffix else ""
    return f"{name}（{role}）：{headline}{tail}"


def _sanitize_ai_condensation(
    source_tier: str,
    ai_title: str | None,
    ai_points: list[str] | None,
    ai_verified: bool,
) -> tuple[str | None, list[str], bool]:
    """AI 浓缩槽位护栏：官方结构化源禁用 AI 浓缩；仅公告/媒体层可用且须带原样核对标识。"""
    if source_tier == TIER_OFFICIAL:
        return None, [], False
    clean_title = pharma_topics.sanitize_public_text(ai_title) or None
    clean_points = [txt for raw in (ai_points or []) if (txt := pharma_topics.sanitize_public_text(raw))]
    return clean_title, clean_points, bool(ai_verified and (clean_title or clean_points))


def _validate_event_enums(
    object_layer: str, actor_role: str, source_tier: str, primary_category: str
) -> None:
    if object_layer not in VALID_OBJECT_LAYERS:
        raise ValueError(f"invalid object_layer: {object_layer}")
    if actor_role not in VALID_ACTOR_ROLES:
        raise ValueError(f"invalid actor_role: {actor_role}")
    if source_tier not in VALID_SOURCE_TIERS:
        raise ValueError(f"invalid source_tier: {source_tier}")
    if primary_category not in PRIMARY_CATEGORIES:
        raise ValueError(f"invalid primary_category: {primary_category}")


def _build_enterprise_provenance(
    source: str,
    source_tier: str,
    record_id: str,
    version_id: str,
    source_url: str | None,
    hard_id: str | None,
    actual_actor_name: str | None,
    safe_name: str,
    parent_group_id: str | None,
) -> tuple[str | None, dict]:
    orig_path = parse_gate.original_path(version_id) if version_id else None
    actual = pharma_topics.sanitize_actor_name(actual_actor_name) if actual_actor_name else safe_name
    return orig_path, {
        "source": source,
        "source_tier": source_tier,
        "record_id": record_id,
        "version_id": version_id,
        "original_path": orig_path,
        "original_url": source_url,
        "source_url": source_url,
        "hard_id": hard_id,
        "actual_actor_name": actual,
        "parent_group_id": parent_group_id,
        "graph_write_forbidden": source_tier == TIER_MEDIA_CLUE,
    }


def _assemble_enterprise_event(**k) -> dict:
    cat = k["primary_category"]
    return {
        "event_id": k["eid"],
        "object_id": k["object_id"],
        "object_layer": k["object_layer"],
        "object_name": k["safe_name"],
        "drug_name": k["safe_drug"],
        "actor_role": k["actor_role"],
        "event_kind": k["event_kind"],
        "source_tier": k["source_tier"],
        "primary_category": cat,
        "category_override": None,
        "category_override_by": None,
        "category_override_at": None,
        "effective_category": cat,
        "topic_code": "enterprise",
        "category_tags": list(k["category_tags"] or [cat]),
        "source": k["source"],
        "source_record_id": k["source_record_id"],
        "version_id": k["version_id"],
        "original_url": k["source_url"],
        "original_path": k["orig_path"],
        "provenance": k["provenance"],
        "disclosed_date_cst": k["disclosed_cst"],
        "disclosed_at_raw": k["raw_str"],
        "collected_at": k["collected_at"].isoformat(),
        "late_arrival_note": k["late_note"],
        "summary_zh": k["summary_zh"],
        "ai_condensed_title": k["ai_title"],
        "ai_condensed_points": k["ai_pts"],
        "ai_condensed_verified": k["ai_ok"],
        "group_id": None,
        "parse_gate_held": bool(k["parse_gate_held"]),
        "result_nature": k["enforced_nature"],
        "related_clues": list(k["related_clues"] or []),
    }


def build_enterprise_event(
    *,
    object_id: str,
    object_layer: str,
    object_name: str,
    actor_role: str,
    event_kind: str,
    primary_category: str = "研发进展",
    category_tags: list[str] | None = None,
    source: str,
    source_record_id: str,
    version_id: str,
    disclosed_at_raw: str | None,
    collected_at: datetime,
    headline: str,
    source_tier: str = TIER_OFFICIAL,
    drug_name: str | None = None,
    source_url: str | None = None,
    hard_id: str | None = None,
    actual_actor_name: str | None = None,
    parent_group_id: str | None = None,
    parse_gate_held: bool = False,
    result_nature: str = oe.NATURE_FACT,
    related_clues: list[dict] | None = None,
    observed_versions: int = 1,
    ai_condensed_title: str | None = None,
    ai_condensed_points: list[str] | None = None,
    ai_condensed_verified: bool = False,
) -> dict:
    """构造监测动态（三层信源防污染、六类主类、原文直达链、个人脱敏、AI 浓缩护栏）。"""
    _validate_event_enums(object_layer, actor_role, source_tier, primary_category)

    safe_name = pharma_topics.sanitize_actor_name(object_name)
    safe_headline = pharma_topics.sanitize_public_text(headline)
    safe_drug = pharma_topics.sanitize_public_text(drug_name) or None
    disclosed_cst, raw_str = pharma_topics.extract_disclosed_date(
        {"source_published_at": disclosed_at_raw, "first_seen_at": collected_at.isoformat()}
    )
    late_note = pharma_topics.compute_late_arrival_note(disclosed_cst, collected_at)
    # 媒体快讯强制线索且禁止回写图谱
    enforced_nature = oe.NATURE_LEAD if source_tier == TIER_MEDIA_CLUE else result_nature
    ai_title, ai_pts, ai_ok = _sanitize_ai_condensation(
        source_tier, ai_condensed_title, ai_condensed_points, ai_condensed_verified
    )
    summary_zh = _format_enterprise_summary(
        safe_name, actor_role, safe_headline, observed_versions, late_note, parse_gate_held, source_tier
    )
    eid = make_event_id(source, source_record_id, version_id, event_kind, object_id)
    orig_path, provenance = _build_enterprise_provenance(
        source,
        source_tier,
        source_record_id,
        version_id,
        source_url,
        hard_id,
        actual_actor_name,
        safe_name,
        parent_group_id,
    )
    return _assemble_enterprise_event(**locals())


def _non_mergeable_pairs(rules: dict | None = None) -> set[tuple[str, str]]:
    cfg = rules or watchlist.load_monitor_rules()
    pairs: set[tuple[str, str]] = set()
    for pair in cfg.get("non_mergeable_transitions") or []:
        if isinstance(pair, list) and len(pair) == 2:
            a, b = str(pair[0]), str(pair[1])
            pairs.add((a, b))
            pairs.add((b, a))
    return pairs


def _group_identity_key(ev: dict) -> tuple[str, str] | None:
    """提取轻并组键：优先共同硬编号；其次跨源（法人/母子＋药名＋同一变化）。"""
    kind = str(ev.get("event_kind") or "")
    if not kind:
        return None
    prov = ev.get("provenance") or {}
    hard_id = str(prov.get("hard_id") or "").strip()
    if hard_id:
        return (f"hard:{hard_id}", kind)
    drug = watchlist.normalize_company_name(ev.get("drug_name") or "").lower()
    org_key = str(prov.get("parent_group_id") or ev.get("object_id") or "").strip().lower()
    if drug and org_key:
        return (f"orgdrug:{org_key}|{drug}", kind)
    return None


def can_merge_events(a: dict, b: dict, *, forbidden_pairs: set[tuple[str, str]] | None = None) -> bool:
    """轻并组判定：须同键且属同一次变化（同一 event_kind 且非禁并转移）；延期与终止绝不合并。"""
    key_a, key_b = _group_identity_key(a), _group_identity_key(b)
    if key_a is None or key_a != key_b:
        return False
    kind_a, kind_b = str(a.get("event_kind") or ""), str(b.get("event_kind") or "")
    forbidden = forbidden_pairs if forbidden_pairs is not None else _non_mergeable_pairs()
    return (kind_a, kind_b) not in forbidden and kind_a == kind_b


def assign_light_groups(events: list[dict], *, rules: dict | None = None) -> list[dict]:
    """为同一硬编号或跨源同（法人/母子＋药名＋同变化）分配 group_id；不同阶段转移绝不合并。"""
    forbidden = _non_mergeable_pairs(rules)
    buckets: dict[tuple[str, str], list[dict]] = {}
    out = [dict(ev) for ev in events]
    for ev in out:
        key = _group_identity_key(ev)
        if key is not None:
            buckets.setdefault(key, []).append(ev)
    for (ident, kind), members in buckets.items():
        if len(members) < 2:
            continue
        if all(can_merge_events(members[0], m, forbidden_pairs=forbidden) for m in members[1:]):
            gid = "grp:" + hashlib.sha1(f"{ident}|{kind}".encode("utf-8")).hexdigest()[:16]
            for m in members:
                m["group_id"] = gid
    return out


def _event_sort_key(ev: dict) -> tuple[str, str]:
    return (str(ev.get("disclosed_date_cst") or ""), str(ev.get("collected_at") or ""))


def collapse_grouped_events(events: list[dict]) -> list[dict]:
    """跨源折叠展示，按组内最新时间倒序排列，展开保留每条独立 event_id 与独立四态。"""
    grouped: dict[str, list[dict]] = {}
    singles: list[dict] = []
    for ev in events:
        gid = ev.get("group_id")
        if gid:
            grouped.setdefault(gid, []).append(ev)
        else:
            singles.append(ev)

    rows: list[tuple[tuple[str, str], dict]] = []
    for ev in singles:
        rows.append(
            (
                _event_sort_key(ev),
                {**ev, "source_count": 1, "collapsed_label": None, "group_members": [_member_brief(ev)]},
            )
        )
    for members in grouped.values():
        ordered = sorted(members, key=_event_sort_key, reverse=True)
        lead = ordered[0]
        label = f"折叠（{len(ordered)} 条相同资讯）" if len(ordered) >= 2 else None
        rows.append(
            (
                _event_sort_key(lead),
                {
                    **lead,
                    "source_count": len(ordered),
                    "collapsed_label": label,
                    "group_members": [_member_brief(m) for m in ordered],
                },
            )
        )
    rows.sort(key=lambda pair: pair[0], reverse=True)
    return [row for _, row in rows]


def _member_brief(ev: dict) -> dict:
    prov = ev.get("provenance") or {}
    return {
        "event_id": ev["event_id"],
        "source": ev["source"],
        "source_tier": ev.get("source_tier", TIER_OFFICIAL),
        "source_record_id": ev["source_record_id"],
        "version_id": ev["version_id"],
        "original_path": ev.get("original_path") or prov.get("original_path"),
        "original_url": ev.get("original_url") or prov.get("source_url"),
        "disclosed_date_cst": ev["disclosed_date_cst"],
        "read_state": ev.get("read_state", STATE_UNREAD),
    }


# ---- Interface b Persistence, Category Override, Independent 4-State & Weekly/Daily Handoff ----


def _parse_collected_dt(raw) -> datetime:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=UTC)
    dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _new_event_row(ev: dict, ws: str, collected_dt: datetime) -> db.MonitorEvent:
    prov = dict(ev.get("provenance") or {})
    return db.MonitorEvent(
        event_id=ev["event_id"],
        workspace_id=ws,
        object_id=ev["object_id"],
        object_layer=ev["object_layer"],
        object_name=ev["object_name"],
        drug_name=ev.get("drug_name"),
        actor_role=ev["actor_role"],
        event_kind=ev["event_kind"],
        source_tier=ev.get("source_tier") or TIER_OFFICIAL,
        primary_category=ev.get("primary_category") or "研发进展",
        category_override=ev.get("category_override"),
        category_override_by=ev.get("category_override_by"),
        category_override_at=ev.get("category_override_at"),
        topic_code=ev.get("topic_code"),
        category_tags=list(ev.get("category_tags") or []),
        source=ev["source"],
        source_record_id=ev["source_record_id"],
        version_id=ev["version_id"],
        original_url=ev.get("original_url") or prov.get("source_url"),
        original_path=ev.get("original_path") or prov.get("original_path"),
        provenance=prov,
        disclosed_date_cst=ev["disclosed_date_cst"],
        disclosed_at_raw=ev.get("disclosed_at_raw"),
        collected_at=collected_dt,
        late_arrival_note=ev.get("late_arrival_note"),
        summary_zh=ev["summary_zh"],
        ai_condensed_title=ev.get("ai_condensed_title"),
        ai_condensed_points=list(ev.get("ai_condensed_points") or []),
        ai_condensed_verified=bool(ev.get("ai_condensed_verified", False)),
        group_id=ev.get("group_id"),
        parse_gate_held=bool(ev.get("parse_gate_held", False)),
        result_nature=ev.get("result_nature") or oe.NATURE_FACT,
        related_clues=list(ev.get("related_clues") or []),
    )


def upsert_events(events: list[dict], *, workspace_id: str | None = None) -> dict:
    """幂等写入监测动态表（按 event_id 去重；保留人工改类不被重跑覆盖）。"""
    ws = workspace_id or settings().workspace_id
    grouped = assign_light_groups(events)
    inserted, updated = 0, 0
    with db.session() as s:
        for ev in grouped:
            row = s.get(db.MonitorEvent, ev["event_id"])
            collected_dt = _parse_collected_dt(ev["collected_at"])
            if row is None:
                s.add(_new_event_row(ev, ws, collected_dt))
                inserted += 1
            else:
                row.group_id = ev.get("group_id") or row.group_id
                row.summary_zh = ev["summary_zh"]
                row.parse_gate_held = bool(ev.get("parse_gate_held", False))
                row.related_clues = list(ev.get("related_clues") or [])
                updated += 1
    return {"inserted": inserted, "updated": updated, "total": inserted + updated}


def _event_row_to_dict(r: db.MonitorEvent) -> dict:
    effective_cat = r.category_override or r.primary_category
    return {
        "event_id": r.event_id,
        "object_id": r.object_id,
        "object_layer": r.object_layer,
        "object_name": r.object_name,
        "drug_name": r.drug_name,
        "actor_role": r.actor_role,
        "event_kind": r.event_kind,
        "source_tier": r.source_tier,
        "primary_category": r.primary_category,
        "category_override": r.category_override,
        "category_override_by": r.category_override_by,
        "category_override_at": r.category_override_at.isoformat() if r.category_override_at else None,
        "effective_category": effective_cat,
        "topic_code": r.topic_code,
        "category_tags": list(r.category_tags or []),
        "source": r.source,
        "source_record_id": r.source_record_id,
        "version_id": r.version_id,
        "original_url": r.original_url,
        "original_path": r.original_path,
        "provenance": dict(r.provenance or {}),
        "disclosed_date_cst": r.disclosed_date_cst,
        "disclosed_at_raw": r.disclosed_at_raw,
        "collected_at": r.collected_at.isoformat() if r.collected_at else None,
        "late_arrival_note": r.late_arrival_note,
        "summary_zh": r.summary_zh,
        "ai_condensed_title": r.ai_condensed_title,
        "ai_condensed_points": list(r.ai_condensed_points or []),
        "ai_condensed_verified": bool(r.ai_condensed_verified),
        "group_id": r.group_id,
        "parse_gate_held": bool(r.parse_gate_held),
        "result_nature": r.result_nature,
        "related_clues": list(r.related_clues or []),
    }


def override_event_category(event_id: str, new_category: str, *, operator_id: str) -> dict:
    """人工一键改类（仅记操作人账号编号，不存人名，重跑不覆盖）。"""
    if new_category not in PRIMARY_CATEGORIES:
        raise ValueError(f"invalid primary_category: {new_category}")
    with db.session() as s:
        row = s.get(db.MonitorEvent, event_id)
        if row is None:
            raise KeyError(event_id)
        row.category_override = new_category
        row.category_override_by = str(operator_id)
        row.category_override_at = db.now()
        s.flush()
        return _event_row_to_dict(row)


def set_event_state(event_id: str, user_id: str, state: str) -> dict:
    """按单条 event_id 独立记录账号四态（unread/read/handled/blocked），绝不整组联动。"""
    if state not in VALID_READ_STATES:
        raise ValueError(f"invalid read state: {state}")
    with db.session() as s:
        row = s.scalar(
            select(db.MonitorEventRead).where(
                db.MonitorEventRead.event_id == event_id, db.MonitorEventRead.user_id == user_id
            )
        )
        if row is None:
            row = db.MonitorEventRead(event_id=event_id, user_id=user_id, state=state)
            s.add(row)
        else:
            row.state = state
            row.updated_at = db.now()
        s.flush()
        return {
            "event_id": event_id,
            "user_id": user_id,
            "state": row.state,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }


def mark_event_read(event_id: str, user_id: str, state: str = STATE_READ) -> dict:
    """兼容别名：调用单条独立四态接口。"""
    return set_event_state(event_id, user_id, state)


def get_user_read_states(user_id: str, event_ids: list[str]) -> dict[str, str]:
    if not user_id or not event_ids:
        return {}
    with db.session() as s:
        rows = s.scalars(
            select(db.MonitorEventRead).where(
                db.MonitorEventRead.user_id == user_id, db.MonitorEventRead.event_id.in_(event_ids)
            )
        )
        return {r.event_id: r.state for r in rows}


def exclude_from_weekly(
    watchlist_id: str,
    week_start: str,
    event_id: str,
    *,
    reason: str = "",
    excluded_by: str = "u_analyst",
) -> dict:
    """标记周报剔除项（保留进入 05-写 附表，绝不静默丢弃）。"""
    with db.session() as s:
        row = s.scalar(
            select(db.MonitorWeeklyExclusion).where(
                db.MonitorWeeklyExclusion.watchlist_id == watchlist_id,
                db.MonitorWeeklyExclusion.week_start == week_start,
                db.MonitorWeeklyExclusion.event_id == event_id,
            )
        )
        if row is None:
            row = db.MonitorWeeklyExclusion(
                watchlist_id=watchlist_id,
                week_start=week_start,
                event_id=event_id,
                reason=reason,
                excluded_by=excluded_by,
            )
            s.add(row)
        else:
            row.reason = reason
            row.excluded_by = excluded_by
        s.flush()
        return {
            "watchlist_id": watchlist_id,
            "week_start": week_start,
            "event_id": event_id,
            "reason": row.reason,
            "excluded_by": row.excluded_by,
        }


def build_weekly_handoff_payload(
    watchlist_id: str,
    date_from: str,
    date_to: str,
    events: list[dict],
    exclusions: dict[str, dict],
    *,
    read_states: dict[str, str] | None = None,
    event_ids: list[str] | None = None,
    health: dict | None = None,
) -> dict:
    """组装交接面 b 日报/周报及勾选导出载荷（含 included_events 与 excluded_appendix）。"""
    selected = set(event_ids) if event_ids is not None else None
    included_raw: list[dict] = []
    excluded_appendix: list[dict] = []
    reads = read_states or {}
    for ev in events:
        if selected is not None and ev["event_id"] not in selected:
            continue
        state = reads.get(ev["event_id"], STATE_UNREAD)
        if state == STATE_BLOCKED and selected is None:
            continue
        item = {
            **ev,
            "effective_category": ev.get("category_override") or ev.get("primary_category"),
            "read_state": state,
        }
        excl = exclusions.get(ev["event_id"])
        if excl is not None:
            excluded_appendix.append(
                {
                    **item,
                    "excluded_reason": excl.get("reason", ""),
                    "excluded_by": excl.get("excluded_by", ""),
                    "excluded_at": excl.get("created_at"),
                }
            )
        else:
            included_raw.append(item)
    included = collapse_grouped_events(assign_light_groups(included_raw))
    return {
        "handoff_version": HANDOFF_B_VERSION,
        "watchlist_id": watchlist_id,
        "week_start": date_from,
        "week_end": date_to,
        "date_from": date_from,
        "date_to": date_to,
        "included_events": included,
        "excluded_appendix": excluded_appendix,
        "counts": {
            "included_events": len(included),
            "included_raw_events": len(included_raw),
            "included_objects": len({ev["object_id"] for ev in included}),
            "excluded_events": len(excluded_appendix),
            "pdf_held_events": sum(1 for ev in included_raw if ev.get("parse_gate_held")),
        },
        "enterprise_coverage": watchlist.enterprise_six_category_coverage(),
        "health": health,
    }


def read_weekly_handoff_b(
    watchlist_id: str,
    week_start: str,
    *,
    week_end: str | None = None,
    user_id: str | None = None,
    topic_codes: list[str] | None = None,
    event_ids: list[str] | None = None,
    health: dict | None = None,
) -> dict:
    """交接面 b 标准读取接口（支持日报/周报任意日期范围及勾选 event_ids 导出 Word/Excel）。"""
    start_day = date.fromisoformat(week_start)
    end_str = week_end or (start_day + timedelta(days=6)).isoformat()
    with db.session() as s:
        q = (
            select(db.MonitorEvent)
            .where(
                db.MonitorEvent.disclosed_date_cst >= week_start,
                db.MonitorEvent.disclosed_date_cst <= end_str,
            )
            .order_by(db.MonitorEvent.disclosed_date_cst.desc(), db.MonitorEvent.event_id.asc())
        )
        if topic_codes:
            q = q.where(db.MonitorEvent.topic_code.in_(list(topic_codes)))
        if event_ids is not None:
            q = q.where(db.MonitorEvent.event_id.in_(list(event_ids)))
        ev_rows = [_event_row_to_dict(r) for r in s.scalars(q)]
        excl_rows = list(
            s.scalars(
                select(db.MonitorWeeklyExclusion).where(
                    db.MonitorWeeklyExclusion.watchlist_id == watchlist_id,
                    db.MonitorWeeklyExclusion.week_start == week_start,
                )
            )
        )
        exclusions = {
            r.event_id: {
                "reason": r.reason,
                "excluded_by": r.excluded_by,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in excl_rows
        }
    read_states = get_user_read_states(user_id, [ev["event_id"] for ev in ev_rows]) if user_id else {}
    return build_weekly_handoff_payload(
        watchlist_id,
        week_start,
        end_str,
        ev_rows,
        exclusions,
        read_states=read_states,
        event_ids=event_ids,
        health=health,
    )


# ---- 《09-本体函数》名单.动态（radar.watchlist.activity v1.0）----


def _window_start_day(window: str | None, ref_day: date) -> str:
    raw = str(window or "7d").strip().lower()
    if raw.endswith("d") and raw[:-1].isdigit():
        days = max(1, int(raw[:-1]))
        return (ref_day - timedelta(days=days - 1)).isoformat()
    return (ref_day - timedelta(days=6)).isoformat()


def _match_event_to_watchlist(ev: dict, wl_items: list[dict], *, org_scope: str) -> dict | None:
    prov = ev.get("provenance") or {}
    ev_oid = str(ev.get("object_id") or "")
    ev_org_id = str(prov.get("org_id") or "")
    ev_parent = str(prov.get("parent_group_id") or "")
    for item in wl_items:
        if not item.get("enabled", True) or item.get("verification_status") != watchlist.VERIFY_VERIFIED:
            continue
        item_oid = str(item.get("object_id") or "")
        if not item_oid:
            continue
        if ev_oid == item_oid or (ev_org_id and ev_org_id == item_oid):
            return item
        scope = org_scope if org_scope in ("group", watchlist.SCOPE_SUBSIDIARIES) else item.get("scope_mode")
        if scope in ("group", watchlist.SCOPE_SUBSIDIARIES) and ev_parent == item_oid:
            return item
    return None


def _matches_date_and_org(ev: dict, filters: dict) -> bool:
    day = str(ev.get("disclosed_date_cst") or "")
    if filters["date_from"] and day < filters["date_from"]:
        return False
    if filters["date_to"] and day > filters["date_to"]:
        return False
    if filters["org_filter"]:
        actual = (ev.get("provenance") or {}).get("actual_actor_name", "")
        hay = f"{ev.get('object_name', '')} {ev.get('matched_watchlist_entity', '')} {actual}".lower()
        if filters["org_filter"].lower() not in hay:
            return False
    return True


def _matches_cat_drug_src(ev: dict, filters: dict) -> bool:
    if filters["category_filter"]:
        eff = ev.get("category_override") or ev.get("primary_category") or ""
        if filters["category_filter"] != eff and filters["category_filter"] not in (
            ev.get("category_tags") or []
        ):
            return False
    if (
        filters["drug_filter"]
        and filters["drug_filter"].lower() not in str(ev.get("drug_name") or "").lower()
    ):
        return False
    if filters["source_filter"] and str(ev.get("source") or "") != filters["source_filter"]:
        return False
    return not (filters["source_tier"] and str(ev.get("source_tier") or "") != filters["source_tier"])


def _matches_six_filters(ev: dict, filters: dict) -> bool:
    """应用 6 维筛选（时间/企业/事件类型/药品/来源或信源层/四态）＋关键词。"""
    return (
        _matches_date_and_org(ev, filters)
        and _matches_cat_drug_src(ev, filters)
        and _matches_state_and_keyword(ev, filters["read_state"], filters["keyword"])
    )


def _matches_state_and_keyword(ev: dict, want_state: str | None, keyword: str | None) -> bool:
    state = ev.get("read_state", STATE_UNREAD)
    if want_state:
        if state != want_state:
            return False
    elif state == STATE_BLOCKED:
        return False
    if keyword:
        kw = keyword.lower()
        parts = (
            ev.get("summary_zh", ""),
            ev.get("object_name", ""),
            ev.get("drug_name") or "",
            ev.get("ai_condensed_title") or "",
        )
        hay = " ".join(str(p) for p in parts).lower()
        if kw not in hay:
            return False
    return True


def _compute_realtime_counts(events: list[dict], today_iso: str) -> dict:
    """顶部 3 实时数：今日新增、未读、未处理（排除拉黑条目）。"""
    active = [ev for ev in events if ev.get("read_state", STATE_UNREAD) != STATE_BLOCKED]
    return {
        "today_new_count": sum(1 for ev in active if ev.get("disclosed_date_cst") == today_iso),
        "unread_count": sum(1 for ev in active if ev.get("read_state", STATE_UNREAD) == STATE_UNREAD),
        "unhandled_count": sum(
            1 for ev in active if ev.get("read_state", STATE_UNREAD) in (STATE_UNREAD, STATE_READ)
        ),
    }


def _filter_activity_events(
    events: list[dict],
    wl_items: list[dict],
    *,
    start_day: str,
    org_scope: str,
    verified_only: bool,
    read_states: dict[str, str],
) -> list[dict]:
    matched: list[dict] = []
    for ev in events:
        if str(ev.get("disclosed_date_cst") or "") < start_day:
            continue
        enriched = {
            **ev,
            "effective_category": ev.get("category_override") or ev.get("primary_category"),
            "read_state": read_states.get(ev["event_id"], ev.get("read_state", STATE_UNREAD)),
        }
        if ev.get("topic_code") and ev.get("topic_code") != "enterprise":
            matched.append(enriched)
            continue
        owner = _match_event_to_watchlist(ev, wl_items, org_scope=org_scope)
        if owner is not None:
            matched.append(
                {
                    **enriched,
                    "matched_watchlist_entity": owner["entity_name"],
                    "matched_scope_mode": owner.get("scope_mode", watchlist.SCOPE_ENTITY),
                }
            )
        elif not verified_only:
            matched.append({**enriched, "result_nature": oe.NATURE_LEAD})
    return matched


def _load_events_since(start_day: str, events: list[dict] | None) -> list[dict]:
    if events is not None:
        return list(events)
    with db.session() as s:
        rows = s.scalars(
            select(db.MonitorEvent)
            .where(db.MonitorEvent.disclosed_date_cst >= start_day)
            .order_by(db.MonitorEvent.disclosed_date_cst.desc())
        )
        return [_event_row_to_dict(r) for r in rows]


def _activity_scope_statement(
    ref_day: date,
    start_day: str,
    org_scope: str,
    verified_only: bool,
    total_wl: int,
    pending_n: int,
    health: dict | None,
) -> str:
    parts = [
        f"按今日（{ref_day.isoformat()}）归属与所知计算，时间窗 {start_day} 至 {ref_day.isoformat()}",
        f"口径={org_scope}，仅算已核对象={'是' if verified_only else '否'}",
        f"名单共 {total_wl} 项（其中待人核 {pending_n} 项暂不自动归动态）",
        "研发进展/注册进展首批已覆盖；交易与合作待公告过门后接入（标题元数据可先行）；融资/准入/产能这一类还没有来源",
    ]
    if (health or {}).get("red_flag"):
        steps = ",".join((health or {}).get("broken_steps") or [])
        parts.append(f"存在采集/解析/入表红标：{steps}")
    return "；".join(parts) + "。"


def _history_closed_activity(watchlist_id: str, reject_msg: str | None, params: dict) -> dict:
    return oe.build_envelope(
        function_id=FUNC_WATCHLIST_ACTIVITY,
        function_version=FUNC_WATCHLIST_ACTIVITY_VER,
        status=oe.STATUS_HISTORY_CLOSED,
        items=[],
        total_count=0,
        scope_statement=reject_msg or oe.HISTORY_CLOSED_MESSAGE,
        params=params,
        extra={
            "watchlist_id": watchlist_id,
            "realtime_counts": {"today_new_count": 0, "unread_count": 0, "unhandled_count": 0},
            "enterprise_coverage": watchlist.enterprise_six_category_coverage(),
        },
    )


def _build_activity_envelope(
    watchlist_id: str,
    ref_day: date,
    start_day: str,
    org_scope: str,
    verified_only: bool,
    wl_items: list[dict],
    pending_items: list[dict],
    filtered: list[dict],
    realtime_counts: dict,
    params: dict,
    filters: dict,
    health: dict | None,
) -> dict:
    items = collapse_grouped_events(assign_light_groups(filtered))
    coverage = watchlist.enterprise_six_category_coverage()
    incomplete = (
        bool(pending_items)
        or bool((health or {}).get("red_flag"))
        or any(v.get("status") != oe.STATUS_OK for v in coverage.values())
    )
    status = oe.STATUS_INCOMPLETE_COVERAGE if incomplete else oe.STATUS_OK
    scope = _activity_scope_statement(
        ref_day, start_day, org_scope, verified_only, len(wl_items), len(pending_items), health
    )
    pending_brief = [
        {"entity_name": it["entity_name"], "tier": it.get("tier"), "status_label": watchlist.PENDING_LABEL}
        for it in pending_items
    ]
    return oe.build_envelope(
        function_id=FUNC_WATCHLIST_ACTIVITY,
        function_version=FUNC_WATCHLIST_ACTIVITY_VER,
        status=status,
        items=items,
        total_count=len({ev["object_id"] for ev in items}),
        scope_statement=scope,
        params={**params, "filters": filters},
        extra={
            "watchlist_id": watchlist_id,
            "realtime_counts": realtime_counts,
            "pending_review_count": len(pending_items),
            "pending_review_items": pending_brief,
            "enterprise_coverage": coverage,
            "health": health,
            "judgments_attached": False,
        },
    )


def _resolve_states(
    read_states: dict[str, str] | None, user_id: str | None, raw_events: list[dict]
) -> dict[str, str]:
    if read_states is not None:
        return dict(read_states)
    return get_user_read_states(user_id, [e["event_id"] for e in raw_events]) if user_id else {}


_FILTER_KEYS = (
    "date_from",
    "date_to",
    "org_filter",
    "category_filter",
    "drug_filter",
    "source_filter",
    "source_tier",
    "read_state",
    "keyword",
)


def watchlist_activity(
    watchlist_id: str,
    *,
    business_date: str | date | None = None,
    known_as_of: str | date | None = None,
    window: str = "7d",
    org_scope: str = "entity",
    verified_only: bool = True,
    include_judgments: bool = False,
    date_from: str | None = None,
    date_to: str | None = None,
    org_filter: str | None = None,
    category_filter: str | None = None,
    drug_filter: str | None = None,
    source_filter: str | None = None,
    source_tier: str | None = None,
    read_state: str | None = None,
    keyword: str | None = None,
    user_id: str | None = None,
    events: list[dict] | None = None,
    watchlist_items: list[dict] | None = None,
    read_states: dict[str, str] | None = None,
    health: dict | None = None,
    today: date | None = None,
) -> dict:
    """《09》标准只读函数：名单.动态（radar.watchlist.activity v1.0），含 3 实时数＋6 维筛选。"""
    ref_day = today or oe.today_beijing()
    params = oe.normalize_params(
        business_date=business_date,
        known_as_of=known_as_of,
        window=window,
        org_scope=org_scope,
        verified_only=verified_only,
        include_judgments=include_judgments,
    )
    temporal_ok, reject_msg = oe.validate_temporal_params(business_date, known_as_of, today=ref_day)
    if not temporal_ok:
        return _history_closed_activity(watchlist_id, reject_msg, params)

    wl_items = (
        list(watchlist_items) if watchlist_items is not None else watchlist.list_watchlist_items(watchlist_id)
    )
    pending_items = [it for it in wl_items if it.get("verification_status") != watchlist.VERIFY_VERIFIED]
    start_day = date_from or _window_start_day(window, ref_day)
    raw_events = _load_events_since(start_day, events)
    states = _resolve_states(read_states, user_id, raw_events)
    scoped = _filter_activity_events(
        raw_events,
        wl_items,
        start_day=start_day,
        org_scope=org_scope,
        verified_only=verified_only,
        read_states=states,
    )
    realtime_counts = _compute_realtime_counts(scoped, ref_day.isoformat())
    filters = {k: locals()[k] for k in _FILTER_KEYS}
    filtered = [ev for ev in scoped if _matches_six_filters(ev, filters)]
    return _build_activity_envelope(
        watchlist_id,
        ref_day,
        start_day,
        org_scope,
        verified_only,
        wl_items,
        pending_items,
        filtered,
        realtime_counts,
        params,
        filters,
        health,
    )


# ---- Pure Read-Only Dry-Run CLI (Zero DB Writes) ----


def _fetch_live_pharma_samples(fabric, rules: dict) -> dict[str, list[dict]]:
    """从线上 Fabric 只读抽取 4 类药学专题真实记录，转为交接面 b 动态样例。"""
    now_iso = datetime.now(UTC).isoformat()
    samples: dict[str, list[dict]] = {t["topic_code"]: [] for t in rules.get("pharma_topics") or []}

    head = fabric.head("nmpa", is_demo=False)
    for after in (0, 200, 500, 1200, max(0, head - 100)):
        recs, _ = fabric.changes_raw("nmpa", is_demo=False, after=after, limit=100)
        for rec in recs:
            ev = pharma_topics.build_pharma_event(rec, rules=rules, fabric=fabric)
            if ev and len(samples[ev["topic_code"]]) < 2:
                samples[ev["topic_code"]].append(ev)

    seen_sources: list[str] = []
    for topic in rules.get("pharma_topics") or []:
        for rt in topic.get("routes") or []:
            src = rt.get("source")
            if src and src != "nmpa" and src not in seen_sources:
                seen_sources.append(src)
    for src in seen_sources:
        params = {"source_id": src, "is_demo": "false", "mode": "current", "cutoff": now_iso, "limit": 5}
        if src == "cde":
            params["terms"] = ["征求意见"]
        data = fabric._get("/api/fabric/records", params)
        for rec in data.get("items") or []:
            ev = pharma_topics.build_pharma_event(rec, rules=rules, fabric=fabric)
            if ev and len(samples[ev["topic_code"]]) < 3:
                samples[ev["topic_code"]].append(ev)
    return samples


def run_dry_run(*, csv_path: str | None = None, probe_atlas_limit: int = 43) -> dict:
    """阶段 2 波次 1 纯只读真源干跑（零写正式库，严格异常脱敏）。"""
    from bioradar.adapters.atlas import Atlas
    from bioradar.adapters.fabric import Fabric

    cfg = settings()
    fabric = Fabric(cfg)
    atlas = Atlas(cfg)
    rules = watchlist.load_monitor_rules()

    bench = watchlist.load_benchmark_csv(csv_path)
    probed_slice = bench[:probe_atlas_limit]
    queue = watchlist.build_review_push_queue(probed_slice, atlas=atlas)
    virtual_hits = sum(1 for r in queue if (r.get("atlas_hints") or {}).get("virtual_name_ref"))
    bracket_count = sum(1 for r in queue if (r.get("atlas_hints") or {}).get("has_bracket"))

    health = watchlist.evaluate_collection_health(fabric, sources=rules.get("health_sources") or [])
    pharma_samples = _fetch_live_pharma_samples(fabric, rules)
    flat_events = [ev for evs in pharma_samples.values() for ev in evs]

    hist_reject = watchlist_activity(
        "dry-run-43",
        business_date="2026-01-15",
        watchlist_items=bench,
        events=flat_events,
        health=health,
    )
    today_str = oe.today_beijing().isoformat()
    sample_excl = (
        {flat_events[0]["event_id"]: {"reason": "干跑示例：编辑手动剔除入附表", "excluded_by": "u_dryrun"}}
        if flat_events
        else {}
    )
    handoff_sample = build_weekly_handoff_payload(
        "dry-run-43", today_str, today_str, flat_events, sample_excl, health=health
    )
    return {
        "dry_run": True,
        "benchmark_total": len(bench),
        "probed_count": len(probed_slice),
        "review_queue_count": len(queue),
        "atlas_virtual_name_hits": virtual_hits,
        "nfkc_bracket_companies": bracket_count,
        "enterprise_coverage": watchlist.enterprise_six_category_coverage(rules),
        "health_red_flag": health["red_flag"],
        "health_broken_steps": health["broken_steps"],
        "health_parse_step": health["parse_step"],
        "pharma_topic_counts": {k: len(v) for k, v in pharma_samples.items()},
        "pharma_samples": pharma_samples,
        "history_date_check": {
            "status": hist_reject["status"],
            "can_claim_zero": hist_reject["can_claim_zero"],
            "scope_statement": hist_reject["scope_statement"],
        },
        "handoff_b_sample_counts": handoff_sample["counts"],
        "review_queue_top5": queue[:5],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="BioRadar Stage 2 Monitor Events (Interface b) CLI")
    ap.add_argument("--dry-run", action="store_true", help="纯只读真源干跑（零写库）")
    ap.add_argument("--csv", default=None, help="43 家重点企业基准名单 CSV 路径")
    ap.add_argument("--probe-limit", type=int, default=43, help="只读探测 Atlas 的企业数上限")
    args = ap.parse_args(argv)
    if not args.dry_run:
        ap.print_usage()
        return 2
    result = run_dry_run(csv_path=args.csv, probe_atlas_limit=args.probe_limit)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # 异常脱敏：只输出错误类型与简要状态码
        print(json.dumps({"error": type(exc).__name__, "code": getattr(exc, "code", None)}))
        sys.exit(1)
