"""阶段 2 重点对象监测名单管理、43 家三层分级、反推底座人核队列与三步断采红标（A1）。

设计约束：
  - 不自建第二套消歧：Atlas 尚未建立已核正式中文对象（`org:cn_name:*`）时，显标
    `verification_status="pending_review"`（「待人核（暂不自动归动态）」），并输出结构化
    反推底座人核队首清单供 2 号线 `T2-01` 消费。
  - 每家显式配置 `scope_mode`：`legal_entity_only`（仅盯本法人）或
    `include_subsidiaries`（连同子公司，按集团展开，保留实际发生动态的法人）。
  - 六类覆盖透明防假零：研发/注册首批已覆盖，交易合作待公告过门后接入，融资/准入/产能
    明写「这一类还没有来源」。
  - 异常脱敏：对接 Atlas/Fabric 捕获异常仅记录错误类型或错误码，绝不暴露凭据与连接串。
"""

from __future__ import annotations

import csv
import json
import time
import unicodedata
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from bioradar import db
from bioradar.config import settings

RULES_PATH = Path(__file__).resolve().parent / "rules" / "monitor_topics.json"
DEFAULT_BENCHMARK_CSV = Path("/data/docs/开发线-1号/阶段2-43家重点企业基准名单.csv")

VALID_TIERS = ("龙头企业", "专精特新", "重点企业", "专题")
TIER_PRIORITY = {"龙头企业": 1, "重点企业": 2, "专精特新": 3, "专题": 4}
SCOPE_ENTITY = "legal_entity_only"
SCOPE_SUBSIDIARIES = "include_subsidiaries"
VALID_SCOPES = (SCOPE_ENTITY, SCOPE_SUBSIDIARIES)

VERIFY_VERIFIED = "verified"
VERIFY_PENDING = "pending_review"
PENDING_LABEL = "待人核（暂不自动归动态）"


def load_monitor_rules(path: Path | None = None) -> dict:
    """加载外置 JSON 规则（避免代码硬编码多源集合，符合单源真值原则）。"""
    return json.loads((path or RULES_PATH).read_text(encoding="utf-8"))


def normalize_company_name(name: str) -> str:
    """NFKC 归一企业名（统一全/半角括号与空白），用于去重与比对提示。"""
    text = unicodedata.normalize("NFKC", str(name or "")).strip()
    return " ".join(text.split())


def has_bracket_variant(name: str) -> bool:
    """企业名是否含括号（库内常见全角（）与半角()混用，需提醒底座 NFKC 归一）。"""
    raw = str(name or "")
    return any(ch in raw for ch in ("(", ")", "（", "）"))


def default_scope_for_company(name: str, tier: str) -> str:
    """默认口径：龙头企业或集团名默认连同子公司，其余默认仅盯本法人（均可逐家切换）。"""
    if tier == "龙头企业" or str(name or "").strip().endswith("集团"):
        return SCOPE_SUBSIDIARIES
    return SCOPE_ENTITY


def _split_alias_col(raw: str | None) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    parts = [p.strip() for p in text.replace("；", ";").replace("、", ";").split(";")]
    return [p for p in parts if p]


def load_benchmark_csv(csv_path: Path | str | None = None) -> list[dict]:
    """读取 43 家重点企业基准名单 CSV（utf-8-sig），保留层级、序号与 NFKC 归一名。"""
    target = Path(csv_path) if csv_path else DEFAULT_BENCHMARK_CSV
    rows: list[dict] = []
    with target.open("r", encoding="utf-8-sig", newline="") as fh:
        for rec in csv.DictReader(fh):
            name = (rec.get("企业名称") or "").strip()
            if not name:
                continue
            tier = (rec.get("层级") or "重点企业").strip()
            if tier not in VALID_TIERS:
                tier = "重点企业"
            seq_raw = (rec.get("序号") or "").strip()
            rows.append(
                {
                    "seq_no": int(seq_raw) if seq_raw.isdigit() else None,
                    "entity_name": name,
                    "entity_name_nfkc": normalize_company_name(name),
                    "short_names": _split_alias_col(rec.get("简称")),
                    "former_names": _split_alias_col(rec.get("曾用名")),
                    "english_names": _split_alias_col(rec.get("英文名")),
                    "stock_or_credit_code": (rec.get("代码") or "").strip() or None,
                    "key_subsidiaries": _split_alias_col(rec.get("主要子公司")),
                    "tier": tier,
                    "object_layer": "org",
                    "object_id": None,
                    "scope_mode": default_scope_for_company(name, tier),
                    "verification_status": VERIFY_PENDING,
                    "review_hints": {"has_bracket": has_bracket_variant(name)},
                }
            )
    return rows


def probe_atlas_identity(atlas, entity_name: str) -> dict:
    """只读探测企业在 Atlas 中的对象状态：仅 `org:cn_name:*` 视为已核正式中文对象。"""
    hints: dict = {
        "has_bracket": has_bracket_variant(entity_name),
        "nfkc_name": normalize_company_name(entity_name),
        "virtual_name_ref": None,
        "registry_org_ref": None,
        "claim_count": 0,
        "atlas_status": "unchecked",
    }
    if atlas is None or not hasattr(atlas, "search_objects"):
        return {"verification_status": VERIFY_PENDING, "object_id": None, "review_hints": hints}
    resp = None
    for attempt in range(2):
        try:
            resp = atlas.search_objects(entity_name) or {}
            break
        except Exception as exc:  # 异常脱敏：只记错误码或类型
            code = getattr(exc, "code", type(exc).__name__)
            if attempt == 0 and str(code) == "http_503":
                time.sleep(0.2)
                continue
            hints["atlas_status"] = f"error:{code}"
            return {"verification_status": VERIFY_PENDING, "object_id": None, "review_hints": hints}

    hints["atlas_status"] = str(resp.get("status") or "unknown")
    candidates = resp.get("candidates") or []
    exact_ref = (resp.get("exact") or {}).get("ref") if isinstance(resp.get("exact"), dict) else None
    verified_ref = _pick_verified_cn_ref(exact_ref, candidates)
    _collect_atlas_hints(hints, exact_ref, candidates)
    if verified_ref:
        return {"verification_status": VERIFY_VERIFIED, "object_id": verified_ref, "review_hints": hints}
    return {"verification_status": VERIFY_PENDING, "object_id": None, "review_hints": hints}


def _pick_verified_cn_ref(exact_ref: str | None, candidates: list[dict]) -> str | None:
    if exact_ref and str(exact_ref).startswith("org:cn_name:"):
        return str(exact_ref)
    for cand in candidates:
        ref = str((cand or {}).get("ref") or "")
        if ref.startswith("org:cn_name:"):
            return ref
    return None


def _collect_atlas_hints(hints: dict, exact_ref: str | None, candidates: list[dict]) -> None:
    if exact_ref and str(exact_ref).startswith("org:registry_name:"):
        hints["registry_org_ref"] = str(exact_ref)
    for cand in candidates:
        if not isinstance(cand, dict):
            continue
        ref = str(cand.get("ref") or "")
        if ref.startswith("name-org:") and hints["virtual_name_ref"] is None:
            hints["virtual_name_ref"] = ref
            hints["claim_count"] = int(cand.get("claim_count") or 0)
        elif ref.startswith("org:registry_name:") and hints["registry_org_ref"] is None:
            hints["registry_org_ref"] = ref


def _country_clue_for_name(name: str, countries_by_norm: dict[str, dict]) -> dict | None:
    norm = normalize_company_name(name).lower()
    row = countries_by_norm.get(norm)
    if not row:
        return None
    if row.get("review_state") != "confirmed" and row.get("country") not in (None, "CN", "HK", "MO"):
        return {
            "country": row.get("country"),
            "method": row.get("method"),
            "review_state": row.get("review_state"),
            "note": "模型初判非中国，待人核确认",
        }
    return None


def build_review_push_queue(
    items: list[dict],
    *,
    atlas=None,
    company_countries: list[dict] | None = None,
) -> list[dict]:
    """生成反推底座人核队首清单（仅纳入未建立正式对象或含国别/集团/括号待核项）。"""
    countries_by_norm = {
        str(r.get("name_norm") or "").lower(): r for r in (company_countries or []) if isinstance(r, dict)
    }
    queue: list[dict] = []
    for item in items:
        probed = (
            probe_atlas_identity(atlas, item["entity_name"])
            if atlas is not None and not item.get("object_id")
            else {
                "verification_status": item.get("verification_status", VERIFY_PENDING),
                "object_id": item.get("object_id"),
                "review_hints": dict(item.get("review_hints") or {}),
            }
        )
        if probed["verification_status"] == VERIFY_VERIFIED:
            continue
        hints = probed["review_hints"]
        reasons: list[str] = ["缺正式中文公司对象（org:cn_name）"]
        if hints.get("has_bracket"):
            reasons.append("含括号写法，建对象须做 NFKC 全/半角归一")
        if not hints.get("virtual_name_ref"):
            reasons.append("基准全称未命中虚拟名页，请核对集团名/运营法人映射")
        if item.get("scope_mode") == SCOPE_SUBSIDIARIES:
            reasons.append("需补齐母子/集团关系（org.member_of）与生效起止")
        c_clue = _country_clue_for_name(item["entity_name"], countries_by_norm)
        if c_clue:
            reasons.append(c_clue["note"])
            hints["country_clue"] = c_clue
        queue.append(
            {
                "priority_rank": TIER_PRIORITY.get(item.get("tier") or "", 9),
                "seq_no": item.get("seq_no"),
                "tier": item.get("tier"),
                "entity_name": item["entity_name"],
                "entity_name_nfkc": item.get("entity_name_nfkc")
                or normalize_company_name(item["entity_name"]),
                "scope_mode": item.get("scope_mode", SCOPE_ENTITY),
                "verification_status": VERIFY_PENDING,
                "status_label": PENDING_LABEL,
                "reasons": reasons,
                "atlas_hints": hints,
            }
        )
    queue.sort(key=lambda r: (r["priority_rank"], r["seq_no"] or 9999, r["entity_name"]))
    return queue


def enterprise_six_category_coverage(rules: dict | None = None) -> dict[str, dict]:
    """企业监测六类覆盖透明表（研发/注册已覆盖；交易合作待公告过门；融资/准入/产能无来源）。"""
    cfg = rules or load_monitor_rules()
    return {k: dict(v) for k, v in (cfg.get("enterprise_coverage") or {}).items()}


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _check_fetch_step(fabric, src: str, ref_now: datetime, stale_hours: int) -> dict:
    try:
        health = fabric.source_health(src) or {}
    except Exception as exc:
        code = getattr(exc, "code", type(exc).__name__)
        return {"step": "fetch", "ok": False, "reason": f"fetch_health_error:{code}"}
    col = health.get("collection") or {}
    watches = health.get("watches") or []
    failed_watches = [
        w.get("watch_id") for w in watches if isinstance(w, dict) and w.get("state") == "failed"
    ]
    if col.get("state") == "failed" or failed_watches:
        return {"step": "fetch", "ok": False, "reason": "fetch_failed", "failed_watches": failed_watches}
    last_ok = _parse_iso_utc(col.get("last_recorded_success_at"))
    if last_ok is not None and ref_now - last_ok > timedelta(hours=stale_hours):
        return {"step": "fetch", "ok": False, "reason": "fetch_stale", "last_success_at": last_ok.isoformat()}
    return {
        "step": "fetch",
        "ok": True,
        "reason": "ok",
        "last_success_at": last_ok.isoformat() if last_ok else None,
    }


def _check_parse_step(parse_cells: list[dict] | None, parse_err: str | None) -> dict:
    if parse_err:
        return {"step": "parse", "ok": False, "reason": f"parse_gate_error:{parse_err}"}
    held_kinds = [
        str(c.get("doc_kind") or "")
        for c in (parse_cells or [])
        if isinstance(c, dict)
        and int(c.get("过门") or 0) == 0
        and (int(c.get("暂缓") or 0) + int(c.get("失败") or 0)) > 0
    ]
    if held_kinds:
        return {
            "step": "parse",
            "ok": False,
            "reason": "parse_gate_blocked",
            "held_doc_kinds": sorted(dict.fromkeys(held_kinds)),
        }
    return {"step": "parse", "ok": True, "reason": "ok", "held_doc_kinds": []}


def _check_ingest_step(fabric, src: str) -> dict:
    if not hasattr(fabric, "head"):
        return {"step": "ingest", "ok": True, "reason": "unchecked", "head_seq": None}
    try:
        head_seq = fabric.head(src, is_demo=False)
    except Exception as exc:
        code = getattr(exc, "code", type(exc).__name__)
        return {"step": "ingest", "ok": False, "reason": f"ingest_error:{code}", "head_seq": None}
    if head_seq is None or int(head_seq) < 0:
        return {"step": "ingest", "ok": False, "reason": "ingest_stalled", "head_seq": head_seq}
    return {"step": "ingest", "ok": True, "reason": "ok", "head_seq": int(head_seq)}


def evaluate_collection_health(
    fabric,
    sources: list[str] | None = None,
    *,
    now: datetime | None = None,
    stale_hours: int | None = None,
) -> dict:
    """采集→解析→入表三步断采红标判定（纯只读，异常脱敏）。"""
    rules = load_monitor_rules()
    target_sources = list(sources) if sources is not None else list(rules.get("health_sources") or [])
    ref_now = now or datetime.now(UTC)
    max_stale = stale_hours if stale_hours is not None else int(rules.get("stale_hours") or 72)

    parse_cells, parse_err = None, None
    if fabric is None:
        return {
            "red_flag": True,
            "broken_steps": ["fetch", "parse", "ingest"],
            "reasons": ["fabric_unavailable"],
            "parse_step": {"step": "parse", "ok": False, "reason": "fabric_unavailable"},
            "sources": [],
            "checked_at": ref_now.isoformat(),
        }
    try:
        pg = fabric.parse_gate() if hasattr(fabric, "parse_gate") else {}
        parse_cells = (pg or {}).get("cells") or []
    except Exception as exc:
        parse_err = getattr(exc, "code", type(exc).__name__)
    parse_step = _check_parse_step(parse_cells, parse_err)

    source_reports: list[dict] = []
    broken_steps: list[str] = []
    reasons: list[str] = []
    if not parse_step["ok"]:
        broken_steps.append("parse")
        reasons.append(parse_step["reason"])
    for src in target_sources:
        fetch_step = _check_fetch_step(fabric, src, ref_now, max_stale)
        ingest_step = _check_ingest_step(fabric, src)
        src_red = (not fetch_step["ok"]) or (not ingest_step["ok"])
        if not fetch_step["ok"] and "fetch" not in broken_steps:
            broken_steps.append("fetch")
            reasons.append(f"{src}:{fetch_step['reason']}")
        if not ingest_step["ok"] and "ingest" not in broken_steps:
            broken_steps.append("ingest")
            reasons.append(f"{src}:{ingest_step['reason']}")
        source_reports.append(
            {"source": src, "red_flag": src_red, "fetch": fetch_step, "ingest": ingest_step}
        )
    return {
        "red_flag": bool(broken_steps),
        "broken_steps": broken_steps,
        "reasons": reasons,
        "parse_step": parse_step,
        "sources": source_reports,
        "checked_at": ref_now.isoformat(),
    }


# ---- Watchlist persistence helpers (SQLite / isolated test DB; never write production DB in dry-run) ----


def create_watchlist(
    name: str,
    *,
    owner_type: str = "team",
    owner_id: str = "default",
    description: str = "",
    workspace_id: str | None = None,
) -> dict:
    ws = workspace_id or settings().workspace_id
    with db.session() as s:
        row = db.MonitorWatchlist(
            workspace_id=ws,
            name=name,
            owner_type=owner_type,
            owner_id=owner_id,
            description=description,
        )
        s.add(row)
        s.flush()
        return {
            "id": row.id,
            "workspace_id": row.workspace_id,
            "name": row.name,
            "owner_type": row.owner_type,
            "owner_id": row.owner_id,
            "description": row.description,
        }


def _new_watchlist_item_row(watchlist_id: str, nfkc: str, scope_mode: str, item: dict):
    return db.MonitorWatchlistItem(
        watchlist_id=watchlist_id,
        seq_no=item.get("seq_no"),
        entity_name=item["entity_name"],
        entity_name_nfkc=nfkc,
        short_names=list(item.get("short_names") or []),
        former_names=list(item.get("former_names") or []),
        english_names=list(item.get("english_names") or []),
        stock_or_credit_code=item.get("stock_or_credit_code"),
        key_subsidiaries=list(item.get("key_subsidiaries") or []),
        tier=item.get("tier") or "重点企业",
        object_layer=item.get("object_layer") or "org",
        object_id=item.get("object_id"),
        scope_mode=scope_mode,
        verification_status=item.get("verification_status") or VERIFY_PENDING,
        review_hints=dict(item.get("review_hints") or {}),
        enabled=bool(item.get("enabled", True)),
    )


def _update_watchlist_item_row(row: db.MonitorWatchlistItem, scope_mode: str, item: dict) -> None:
    row.entity_name = item["entity_name"]
    row.seq_no = item.get("seq_no", row.seq_no)
    for col in ("short_names", "former_names", "english_names", "key_subsidiaries"):
        if col in item:
            setattr(row, col, list(item.get(col) or []))
    if "stock_or_credit_code" in item:
        row.stock_or_credit_code = item.get("stock_or_credit_code")
    row.tier = item.get("tier", row.tier)
    row.object_id = item.get("object_id", row.object_id)
    row.scope_mode = scope_mode
    row.verification_status = item.get("verification_status", row.verification_status)
    row.review_hints = dict(item.get("review_hints") or row.review_hints or {})
    row.enabled = bool(item.get("enabled", row.enabled))


def upsert_watchlist_items(watchlist_id: str, items: list[dict]) -> dict:
    """按 (watchlist_id, entity_name_nfkc) 幂等写入或更新名单条目。"""
    inserted, updated = 0, 0
    with db.session() as s:
        existing = {
            r.entity_name_nfkc: r
            for r in s.scalars(
                select(db.MonitorWatchlistItem).where(db.MonitorWatchlistItem.watchlist_id == watchlist_id)
            )
        }
        for item in items:
            nfkc = item.get("entity_name_nfkc") or normalize_company_name(item["entity_name"])
            scope_mode = item.get("scope_mode") or SCOPE_ENTITY
            if scope_mode not in VALID_SCOPES:
                raise ValueError(f"invalid scope_mode: {scope_mode}")
            row = existing.get(nfkc)
            if row is None:
                row = _new_watchlist_item_row(watchlist_id, nfkc, scope_mode, item)
                s.add(row)
                existing[nfkc] = row
                inserted += 1
            else:
                _update_watchlist_item_row(row, scope_mode, item)
                updated += 1
    return {"inserted": inserted, "updated": updated, "total": inserted + updated}


def set_item_scope(watchlist_id: str, entity_name: str, scope_mode: str) -> dict:
    """切换单家企业的「仅本法人 / 连同子公司」开关。"""
    if scope_mode not in VALID_SCOPES:
        raise ValueError(f"invalid scope_mode: {scope_mode}")
    nfkc = normalize_company_name(entity_name)
    with db.session() as s:
        row = s.scalar(
            select(db.MonitorWatchlistItem).where(
                db.MonitorWatchlistItem.watchlist_id == watchlist_id,
                db.MonitorWatchlistItem.entity_name_nfkc == nfkc,
            )
        )
        if row is None:
            raise KeyError(entity_name)
        row.scope_mode = scope_mode
        return _item_view(row)


def list_watchlist_items(watchlist_id: str) -> list[dict]:
    with db.session() as s:
        rows = list(
            s.scalars(
                select(db.MonitorWatchlistItem)
                .where(db.MonitorWatchlistItem.watchlist_id == watchlist_id)
                .order_by(db.MonitorWatchlistItem.seq_no.asc(), db.MonitorWatchlistItem.entity_name.asc())
            )
        )
    return [_item_view(r) for r in rows]


def add_watchlist_item(
    watchlist_id: str,
    entity_name: str,
    *,
    tier: str = "重点企业",
    scope_mode: str | None = None,
    short_names: list[str] | None = None,
    former_names: list[str] | None = None,
    english_names: list[str] | None = None,
    stock_or_credit_code: str | None = None,
    key_subsidiaries: list[str] | None = None,
    object_id: str | None = None,
    verification_status: str | None = None,
) -> dict:
    """动态新增单家监测企业（不硬编码 43 家，支持页面一键增删与别名扩展）。"""
    mode = scope_mode or default_scope_for_company(entity_name, tier)
    status = verification_status or (VERIFY_VERIFIED if object_id else VERIFY_PENDING)
    upsert_watchlist_items(
        watchlist_id,
        [
            {
                "entity_name": entity_name,
                "tier": tier,
                "scope_mode": mode,
                "short_names": list(short_names or []),
                "former_names": list(former_names or []),
                "english_names": list(english_names or []),
                "stock_or_credit_code": stock_or_credit_code,
                "key_subsidiaries": list(key_subsidiaries or []),
                "object_id": object_id,
                "verification_status": status,
                "review_hints": {"has_bracket": has_bracket_variant(entity_name)},
                "enabled": True,
            }
        ],
    )
    nfkc = normalize_company_name(entity_name)
    with db.session() as s:
        row = s.scalar(
            select(db.MonitorWatchlistItem).where(
                db.MonitorWatchlistItem.watchlist_id == watchlist_id,
                db.MonitorWatchlistItem.entity_name_nfkc == nfkc,
            )
        )
        return _item_view(row)


def remove_watchlist_item(watchlist_id: str, entity_name: str) -> bool:
    """动态移除名单内单家企业（按 NFKC 名匹配），返回是否实际删除。"""
    nfkc = normalize_company_name(entity_name)
    with db.session() as s:
        row = s.scalar(
            select(db.MonitorWatchlistItem).where(
                db.MonitorWatchlistItem.watchlist_id == watchlist_id,
                db.MonitorWatchlistItem.entity_name_nfkc == nfkc,
            )
        )
        if row is None:
            return False
        s.delete(row)
        return True


def _item_view(r: db.MonitorWatchlistItem) -> dict:
    return {
        "id": r.id,
        "watchlist_id": r.watchlist_id,
        "seq_no": r.seq_no,
        "entity_name": r.entity_name,
        "entity_name_nfkc": r.entity_name_nfkc,
        "short_names": list(r.short_names or []),
        "former_names": list(r.former_names or []),
        "english_names": list(r.english_names or []),
        "stock_or_credit_code": r.stock_or_credit_code,
        "key_subsidiaries": list(r.key_subsidiaries or []),
        "tier": r.tier,
        "object_layer": r.object_layer,
        "object_id": r.object_id,
        "scope_mode": r.scope_mode,
        "verification_status": r.verification_status,
        "status_label": PENDING_LABEL if r.verification_status != VERIFY_VERIFIED else "已核对象",
        "review_hints": r.review_hints or {},
        "enabled": r.enabled,
    }
