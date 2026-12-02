"""链二（T1-09）：《09》标准只读函数「事件.可能相关」与跨领域穿透卡只读装配。

严格只读（零写库），遵循《09-本体函数》与《01-推-发现与出卡》：
  - 组合链：试验.版本差异（Fabric）→ 监管关联与原件（Atlas + Fabric）→ 事件.可能相关（Atlas 图查询）
    → 公司.时间线（Atlas 只读背景）→ 出处汇总 → BioCheck 逐句核验 → 今日动态流条目；
  - 穿透四铁律与结构硬隔离：facts 与 affected_count 绝不混入任何 lead 行；
  - 异常脱敏铁律：调用外部服务捕获异常仅输出错误类型与简要 HTTP 状态码，严禁透出凭据/URL/连接串。

CLI（严格只读，零写库）：
  python -m bioradar.research.ripple --trial NCT01803451 --dry-run [--biocheck]
"""

import argparse
import json
import re
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path

import httpx

from bioradar import guard
from bioradar.adapters.atlas import Atlas, AtlasAmbiguousError, AtlasError
from bioradar.adapters.fabric import CURRENT, Fabric, FabricError
from bioradar.config import Settings, settings
from bioradar.inventory.privacy import strip_contacts
from bioradar.research import detectors
from bioradar.research.ontology_envelope import (
    CARD_DISCLAIMER,
    DEFAULT_SKELETON_DATE,
    DEFAULT_SKELETON_NAME,
    DRUG_IDENTITY_DISCLOSURE,
    HISTORY_CLOSED_MESSAGE,
    NATURE_FACT,
    NATURE_LEAD,
    PENETRATION_DISCLAIMER,
    SKELETON_SOURCE_TIER,
    STATUS_AMBIGUOUS_CANDIDATES,
    STATUS_HISTORY_CLOSED,
    STATUS_INCOMPLETE_COVERAGE,
    STATUS_OK,
    STATUS_UNRESOLVED_OBJECT,
    TRIAL_COUNT_SCOPE_DISCLOSURE,
    UNRESOLVED_DRUG_IDENTITY_DISCLOSURE,
    build_envelope,
    format_skeleton_citation,
    normalize_params,
    today_beijing,
    validate_temporal_params,
)
from bioradar.research.ripple_facts import (
    build_regulatory_fact_sentences,
    build_trial_diff_material,
    build_trial_fact_sentences,
    compare_action_direction,
    extract_trial_changes,
    format_drug_title_label,
    format_skeleton_common_name,
    format_skeleton_indications,
    sanitize_sponsor_list,
    sanitize_sponsor_name,
    to_feed_item,
)
from bioradar.vocab import phase_zh, zh

FUNCTION_ID = "radar.event.possibly_related"
FUNCTION_VERSION = "1.0"
CARD_RULES_VERSION = "chain2.ripple.v1"

DISPLAY_COLUMNS = {
    "recognized_trial_count": "本库已认试验数（仅计本库已认上试验，非全球全量数）",
    "recognized_max_phase_zh": "本库已认最高分期（仅计本库已认上试验，非全球全量数）",
}


def _norm_token(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _skeleton_date_of(peers_resp: dict) -> str:
    for tgt in peers_resp.get("own_targets") or []:
        for st in tgt.get("steps") or []:
            if st.get("date"):
                return str(st["date"])
    for peer in peers_resp.get("peers") or []:
        for st in peer.get("target_steps") or []:
            if st.get("date"):
                return str(st["date"])
    return DEFAULT_SKELETON_DATE


def _format_target_step(step: dict, skeleton_name: str, skeleton_date: str) -> dict:
    return {
        "edge_ref": step.get("ref") or "",
        "rel": step.get("rel") or "TARGETS",
        "source_name": step.get("source_name") or skeleton_name,
        "source_date": step.get("date") or skeleton_date,
        "tier": step.get("tier") or SKELETON_SOURCE_TIER,
        "source_kind": step.get("source_kind") or "public_db",
        "source_dbs": list(step.get("source_dbs") or []),
        "relation": step.get("relation") or step.get("action_type") or "",
        "version_id": step.get("version_id"),
        "version_label": step.get("version_label") or "版本未知",
    }


def _format_trial_row(trial: dict) -> dict:
    phases = list(trial.get("phases") or [])
    status = trial.get("status") or ""
    steps = [
        {
            "rel": s.get("rel"),
            "ref": s.get("ref"),
            "tier": s.get("tier"),
            "source_kind": s.get("source_kind"),
            "date": s.get("date"),
            "version_id": s.get("version_id"),
            "version_label": s.get("version_label") or "版本未知",
        }
        for s in trial.get("steps") or []
    ]
    return {
        "nct": trial.get("nct"),
        "phases": phases,
        "phases_zh": phase_zh(phases) if phases else "未登记",
        "status": status,
        "status_zh": zh("status", status) if status else "未登记",
        "first_posted": trial.get("first_posted"),
        "sponsor": sanitize_sponsor_name(trial.get("sponsor")),
        "steps": steps,
    }


def _format_peer_lead(row: dict, skeleton_name: str, skeleton_date: str) -> dict:
    """将 Atlas 同靶点返回行包装为严格标 `lead` 的波及线索行（带底图边与脱敏申办方）。"""
    target_steps = [
        _format_target_step(s, skeleton_name, skeleton_date) for s in row.get("target_steps") or []
    ]
    own_steps = [
        _format_target_step(s, skeleton_name, skeleton_date) for s in row.get("own_target_steps") or []
    ]
    max_phase = row.get("max_phase") or ""
    return {
        "result_nature": NATURE_LEAD,
        "nature_label": "线索（可能相关、值得接着看）",
        "gene": row.get("gene") or "",
        "gene_keys": list(row.get("gene_keys") or []),
        "peer": row.get("peer") or "",
        "peer_keys": list(row.get("peer_keys") or []),
        "origin": row.get("origin") or "skeleton",
        "recognized_trial_count": int(row.get("trial_count") or 0),
        "recognized_max_phase": max_phase,
        "recognized_max_phase_zh": phase_zh(max_phase) if max_phase else "本库无已认试验",
        "sponsors": sanitize_sponsor_list(row.get("sponsors")),
        "best_source": row.get("best_source") or "public_db",
        "target_model_only": bool(row.get("target_model_only")),
        "action_direction": compare_action_direction(row.get("own_target_steps"), row.get("target_steps")),
        "skeleton_edge_refs": [s["edge_ref"] for s in target_steps if s["edge_ref"]],
        "target_provenance": target_steps,
        "own_target_provenance": own_steps,
        "trials": [_format_trial_row(t) for t in row.get("trials") or []],
    }


def _missing_source_names(not_connected: list[dict]) -> list[str]:
    return [n["name"] for n in not_connected if isinstance(n, dict) and n.get("name")]


def _scope_text(
    *,
    ref_day: date,
    org_scope: str,
    verified_only: bool,
    include_judgments: bool,
    skeleton_name: str,
    skeleton_date: str,
    skeleton_license: str | None = None,
    build_id: int | None,
    not_connected: list[dict],
    target_resolved: bool = True,
    extra_notes: list[str] | None = None,
) -> str:
    org_label = "按法人" if org_scope != "group" else "按集团（当前集团关系未接入时退回单法人）"
    ver_label = "仅核过/带出处非模型靶点线" if verified_only else "含模型候选（单列不混）"
    judg_label = (
        "阶段 1 机构内部研判层尚未接入，未带出机构研判" if include_judgments else "不含机构内部研判层"
    )
    identity_note = DRUG_IDENTITY_DISCLOSURE if target_resolved else UNRESOLVED_DRUG_IDENTITY_DISCLOSURE
    citation = format_skeleton_citation(skeleton_name, skeleton_date, skeleton_license)
    build_txt = f"（图构建 #{build_id}）" if build_id is not None else ""
    parts = [
        f"按今天（{ref_day.isoformat()}）归属与所知算（历史业务日与历史所知日口径尚未开放）",
        f"口径：{org_label}、{ver_label}、{judg_label}",
        identity_note,
        f"底图来源：{citation}{build_txt}，来路为{SKELETON_SOURCE_TIER}",
        TRIAL_COUNT_SCOPE_DISCLOSURE,
    ]
    missing = _missing_source_names(not_connected)
    if missing:
        parts.append(f"尚未接入来源：{'、'.join(missing)}")
    if extra_notes:
        parts.extend(extra_notes)
    return "；".join(parts) + "。"


def _inspect_missing_drug(
    atlas: Atlas,
    drug_ref: str,
    drug_name: str | None,
) -> tuple[str, list[dict], list[str]]:
    """图里未命中该药（404）时，只读查对象页与搜索精准判 unresolved_object / ambiguous_candidates。"""
    query = drug_name or drug_ref
    try:
        search_resp = atlas.search_objects(query)
    except AtlasError:
        search_resp = None
    cands = (search_resp or {}).get("candidates") or []
    exact = (search_resp or {}).get("exact")
    if not exact and len(cands) > 1:
        return STATUS_AMBIGUOUS_CANDIDATES, cands, ["药名命中多个候选对象，请先确认对象"]
    notes = [
        "成分待核、靶点覆盖不全：该药未过认药门或不在公开底图骨架中，"
        "无法展开同靶点线索（绝不作零相关结论）"
    ]
    if cands and cands[0].get("note"):
        notes.append(f"对象册提示：{cands[0]['note']}")
    return STATUS_UNRESOLVED_OBJECT, cands, notes


def _fallback_envelope(
    *,
    status: str,
    ref_day: date,
    params: dict,
    not_connected: list[dict],
    target_resolved: bool = True,
    extra_notes: list[str] | None = None,
    extra: dict | None = None,
) -> dict:
    missing = _missing_source_names(not_connected)
    scope = _scope_text(
        ref_day=ref_day,
        org_scope=params["org_scope"],
        verified_only=params["verified_only"],
        include_judgments=params["include_judgments"],
        skeleton_name=DEFAULT_SKELETON_NAME,
        skeleton_date=DEFAULT_SKELETON_DATE,
        build_id=None,
        not_connected=not_connected,
        target_resolved=target_resolved,
        extra_notes=extra_notes,
    )
    return build_envelope(
        function_id=FUNCTION_ID,
        function_version=FUNCTION_VERSION,
        status=status,
        items=[],
        total_count=0,
        scope_statement=scope,
        params=params,
        extra={"missing_sources": missing, "display_columns": DISPLAY_COLUMNS, **(extra or {})},
    )


def _partition_leads(
    peers_resp: dict,
    *,
    skel_name: str,
    skel_date: str,
    verified_only: bool,
) -> tuple[list[dict], list[dict]]:
    all_leads = [_format_peer_lead(r, skel_name, skel_date) for r in peers_resp.get("peers") or []]
    if not verified_only:
        return all_leads, []
    kept = [x for x in all_leads if not x["target_model_only"]]
    unverified = [x for x in all_leads if x["target_model_only"]]
    return kept, unverified


def _pack_peers_result(
    peers_resp: dict,
    *,
    ref_day: date,
    params: dict,
    limit: int,
    offset: int,
) -> dict:
    graph_meta = peers_resp.get("graph") or {}
    skel_name = graph_meta.get("skeleton") or DEFAULT_SKELETON_NAME
    skel_date = _skeleton_date_of(peers_resp)
    skel_license = graph_meta.get("skeleton_license")
    not_conn = list(peers_resp.get("not_connected") or [])
    missing_sources = _missing_source_names(not_conn)
    kept, unverified = _partition_leads(
        peers_resp, skel_name=skel_name, skel_date=skel_date, verified_only=params["verified_only"]
    )
    total_count = len(kept)
    with_trials = sum(1 for x in kept if x["recognized_trial_count"] > 0)
    start = max(offset, 0)
    page = kept[start : start + max(limit, 0)]
    raw_targets = peers_resp.get("own_targets") or []
    target_status = peers_resp.get("target_status") or ("known" if raw_targets else "unknown")
    status = STATUS_INCOMPLETE_COVERAGE if (target_status != "known" or missing_sources) else STATUS_OK
    own_targets = [
        {
            "gene": t.get("gene"),
            "steps": [_format_target_step(s, skel_name, skel_date) for s in t.get("steps") or []],
        }
        for t in raw_targets
    ]
    note = [peers_resp["note"]] if peers_resp.get("note") else None
    scope = _scope_text(
        ref_day=ref_day,
        org_scope=params["org_scope"],
        verified_only=params["verified_only"],
        include_judgments=params["include_judgments"],
        skeleton_name=skel_name,
        skeleton_date=skel_date,
        skeleton_license=skel_license,
        build_id=graph_meta.get("build_id"),
        not_connected=not_conn,
        target_resolved=True,
        extra_notes=note,
    )
    return build_envelope(
        function_id=FUNCTION_ID,
        function_version=FUNCTION_VERSION,
        status=status,
        items=page,
        total_count=total_count,
        scope_statement=scope,
        params=params,
        extra={
            "drug": peers_resp.get("drug") or [],
            "graph": {
                **graph_meta,
                "skeleton_date": skel_date,
                "skeleton_citation": format_skeleton_citation(skel_name, skel_date, skel_license),
                "source_tier": SKELETON_SOURCE_TIER,
            },
            "own_targets": own_targets,
            "target_status": target_status,
            "recognized_with_trials_count": with_trials,
            "skeleton_only_count": total_count - with_trials,
            "not_connected": not_conn,
            "missing_sources": missing_sources,
            "unverified_leads": unverified,
            "display_columns": DISPLAY_COLUMNS,
        },
    )


def event_possibly_related(
    drug_ref: str,
    *,
    atlas: Atlas,
    drug_name: str | None = None,
    business_date: str | date | None = None,
    known_as_of: str | date | None = None,
    window: str | None = None,
    org_scope: str = "entity",
    verified_only: bool = True,
    include_judgments: bool = False,
    limit: int = 200,
    offset: int = 0,
    trial_limit: int = 20,
    today: date | None = None,
) -> dict:
    """《09》标准只读函数 `事件.可能相关`（radar.event.possibly_related v1.0）。"""
    ref_day = today or today_beijing()
    params = normalize_params(
        business_date=business_date,
        known_as_of=known_as_of,
        window=window,
        org_scope=org_scope,
        verified_only=verified_only,
        include_judgments=include_judgments,
    )
    ok_time, err_time = validate_temporal_params(business_date, known_as_of, today=ref_day)
    if not ok_time:
        return build_envelope(
            function_id=FUNCTION_ID,
            function_version=FUNCTION_VERSION,
            status=STATUS_HISTORY_CLOSED,
            items=[],
            total_count=0,
            scope_statement=err_time or HISTORY_CLOSED_MESSAGE,
            params=params,
            extra={"rejected_reason": HISTORY_CLOSED_MESSAGE, "display_columns": DISPLAY_COLUMNS},
        )
    try:
        peers_resp = atlas.drug_peers(drug_ref, limit=1000, trial_limit=trial_limit)
    except AtlasAmbiguousError as exc:
        return _fallback_envelope(
            status=STATUS_AMBIGUOUS_CANDIDATES,
            ref_day=ref_day,
            params=params,
            not_connected=[],
            target_resolved=False,
            extra_notes=["命中多个同名候选药，须先人工选定对象"],
            extra={"candidates": exc.candidates},
        )
    except AtlasError as exc:
        return _fallback_envelope(
            status=STATUS_INCOMPLETE_COVERAGE,
            ref_day=ref_day,
            params=params,
            not_connected=[{"name": f"图谱服务暂不可用（{exc.code}）"}],
            target_resolved=False,
            extra={"error_code": exc.code},
        )
    if peers_resp is None:
        st, cands, notes = _inspect_missing_drug(atlas, drug_ref, drug_name)
        gaps = ["成分待核（未过认药门或不在骨架）", "骨架外药的靶点线（drug.target.*）尚未接入"]
        return _fallback_envelope(
            status=st,
            ref_day=ref_day,
            params=params,
            not_connected=[{"name": "骨架外药的靶点线（drug.target.*）"}],
            target_resolved=False,
            extra_notes=notes,
            extra={"candidates": cands, "coverage_gaps": gaps},
        )
    return _pack_peers_result(peers_resp, ref_day=ref_day, params=params, limit=limit, offset=offset)


def _biocheck_payload(facts: list[dict], materials: list[dict]) -> dict:
    return {
        "sentences": [
            {
                "id": f["id"],
                "kind": f.get("kind") or "fact",
                "text": f["text"],
                "cites": list(f.get("cites") or []),
                "uses": list(f.get("uses") or []),
            }
            for f in facts
        ],
        "materials": [
            {"id": m["id"], "version_id": m.get("version_id") or "", "text": m["text"]} for m in materials
        ],
    }


def _biocheck_result(
    payload: dict,
    *,
    ran: bool,
    status_code: int | None,
    error_type: str | None,
    elapsed: float,
    response: dict | None = None,
) -> dict:
    return {
        "ran": ran,
        "endpoint": "/v4/card",
        "status_code": status_code,
        "error_type": error_type,
        "elapsed_seconds": elapsed,
        "request": payload,
        "response": response,
    }


def verify_facts_with_biocheck(
    s: Settings,
    facts: list[dict],
    materials: list[dict],
    *,
    client: httpx.Client | None = None,
) -> dict:
    """无状态只读调用 BioCheck POST /v4/card 逐句核验事实句；异常严格脱敏仅报类型与状态码。"""
    payload = _biocheck_payload(facts, materials)
    if not s.biocheck_url or not s.biocheck_token:
        return _biocheck_result(payload, ran=False, status_code=None, error_type="NotConfigured", elapsed=0.0)
    guard.check()
    started = time.monotonic()
    target = s.biocheck_url.rstrip("/") + "/v4/card"
    headers = {"Authorization": f"Bearer {s.biocheck_token}"}
    poster = client.post if client is not None else httpx.post
    try:
        resp = poster(target, json=payload, headers=headers, timeout=s.service_timeout_seconds)
    except httpx.HTTPError as exc:
        elapsed = round(time.monotonic() - started, 3)
        return _biocheck_result(
            payload, ran=False, status_code=None, error_type=type(exc).__name__, elapsed=elapsed
        )
    elapsed = round(time.monotonic() - started, 3)
    if resp.status_code >= 400:
        return _biocheck_result(
            payload,
            ran=False,
            status_code=resp.status_code,
            error_type=f"HTTPStatusError_{resp.status_code}",
            elapsed=elapsed,
        )
    try:
        body = resp.json()
    except ValueError:
        return _biocheck_result(
            payload, ran=False, status_code=resp.status_code, error_type="JSONDecodeError", elapsed=elapsed
        )
    return _biocheck_result(
        payload, ran=True, status_code=resp.status_code, error_type=None, elapsed=elapsed, response=body
    )


def _fetch_trial_bundle(
    fabric: Fabric,
    nct: str,
    version_id: str | None,
    now_iso: str,
) -> tuple[dict, dict | None, dict]:
    if version_id:
        current = detectors.fetch_version(fabric, nct, version_id, now_iso)
    else:
        page = fabric._get(
            "/api/fabric/records",
            {
                "source_id": "clinicaltrials",
                "is_demo": "false",
                "mode": CURRENT,
                "cutoff": now_iso,
                "limit": 1,
                "source_record_ids": [nct],
            },
        )
        items = [i for i in page.get("items") or [] if i.get("source_record_id") == nct]
        if not items:
            raise LookupError(f"trial_not_found:{nct}")
        current = items[0]
    vid = current["version_id"]
    diff = (
        fabric.registry_changes("clinicaltrials", [vid], is_demo=False, mode=CURRENT, cutoff=now_iso).get(vid)
        or {}
    )
    prev_vid = diff.get("from_version_id")
    previous = detectors.fetch_version(fabric, nct, prev_vid, now_iso) if prev_vid else None
    return current, previous, diff


def _title_matching_drugs(drugs: list[dict], title: str) -> list[dict]:
    title_norm = _norm_token(title)
    out = []
    for d in drugs:
        tok = _norm_token(d.get("name"))
        if tok and tok in title_norm:
            out.append(d)
    return out


def _pick_primary_drug(
    atlas_trial: dict | None,
    trial_record: dict,
    explicit_drug_ref: str | None,
) -> tuple[dict | None, list[dict]]:
    """通用主研药识别：显式指定优先；单药直取；联合试验优先标题中出现的受试药。"""
    source = atlas_trial or {}
    drugs = list(source.get("test_drugs") or source.get("drugs") or [])
    if explicit_drug_ref:
        chosen = next((d for d in drugs if d.get("object_id") == explicit_drug_ref), None)
        chosen = chosen or {"object_id": explicit_drug_ref, "name": explicit_drug_ref}
        return chosen, [d for d in drugs if d.get("object_id") != chosen["object_id"]]
    if not drugs:
        return None, []
    if len(drugs) == 1:
        return drugs[0], []
    in_title = _title_matching_drugs(drugs, trial_record.get("title") or "")
    if len(in_title) == 1:
        chosen = in_title[0]
    else:
        dev = next((d for d in drugs if str(d.get("object_id") or "").startswith("drug:dev_code:")), None)
        chosen = dev or drugs[0]
    return chosen, [d for d in drugs if d.get("object_id") != chosen.get("object_id")]


def _read_regulatory_doc(fabric: Fabric, item: dict, now_dt: datetime) -> tuple[str, str]:
    source_id = item.get("source_id") or ""
    rec_id = item.get("source_record_id") or ""
    vid = item.get("version_id") or ""
    if source_id and rec_id and vid:
        try:
            docs, _miss = fabric.read_versions(source_id, [(rec_id, vid)], is_demo=False, now=now_dt)
            if docs:
                return strip_contacts(docs[0].get("text") or ""), str(docs[0].get("url") or "")
        except (FabricError, httpx.HTTPError):
            pass
    dates = item.get("dates") or {}
    fallback_lines = [
        f"受理号：{item.get('accept_no') or ''}",
        f"药品名称：{item.get('drug_name') or ''}",
        f"注册申请人：{item.get('applicant') or ''}",
        f"公示日期：{dates.get('公示日期') or item.get('source_date') or ''}",
        f"公示阶段：{item.get('stage') or ''}",
    ]
    return "\n".join(fallback_lines), ""


def _build_reg_records(item: dict, mat_id: str, text: str, url: str) -> tuple[dict, dict]:
    vid = str(item.get("version_id") or "")
    vlabel = item.get("version_label") or (vid[:12] if vid else "版本未知")
    source_id = str(item.get("source_id") or "cde_gs")
    rec_id = str(item.get("source_record_id") or item.get("object_id") or "")
    list_zh = zh("reg_list", item.get("list"))
    material = {
        "id": mat_id,
        "source_id": source_id,
        "source_record_id": rec_id,
        "version_id": vid,
        "version_label": vlabel,
        "url": url,
        "label": f"官方监管原件（{list_zh}）",
        "text": text,
    }
    evidence = {
        "object_id": item.get("object_id"),
        "list": item.get("list"),
        "list_zh": list_zh,
        "stage": item.get("stage"),
        "accept_no": item.get("accept_no"),
        "drug_name": item.get("drug_name"),
        "applicant": item.get("applicant"),
        "source_date": item.get("source_date"),
        "source_id": source_id,
        "source_record_id": rec_id,
        "version_id": vid,
        "version_label": vlabel,
        "material_id": mat_id,
    }
    return material, evidence


def _fetch_regulatory_bundle(
    atlas: Atlas,
    fabric: Fabric,
    primary_drug: dict | None,
    now_dt: datetime,
    start_material_idx: int,
    start_fact_idx: int,
) -> tuple[list[dict], list[dict], list[dict]]:
    """只读读取主研药的 CDE 监管名单（含 Atlas version_id）并从 Fabric 拉取原件全文与事实句。"""
    drug_id = (primary_drug or {}).get("object_id")
    if not drug_id:
        return [], [], []
    try:
        reg_resp = atlas.drug_regulatory(drug_id) or {}
    except AtlasError:
        return [], [], []
    materials, facts, evidence = [], [], []
    mat_idx, fact_idx = start_material_idx, start_fact_idx
    for item in reg_resp.get("regulatory") or []:
        mat_id = f"m{mat_idx}"
        mat_idx += 1
        text, url = _read_regulatory_doc(fabric, item, now_dt)
        mat, ev = _build_reg_records(item, mat_id, text, url)
        materials.append(mat)
        evidence.append(ev)
        new_facts = build_regulatory_fact_sentences(item, mat_id, start_index=fact_idx)
        fact_idx += len(new_facts)
        facts.extend(new_facts)
    return materials, facts, evidence


def _enrich_primary_drug(primary_drug: dict | None, possibly_related: dict) -> dict | None:
    """用骨架常用名补全主研药展示名（未认上骨架时保持原件名）。"""
    if not primary_drug:
        return None
    skel_drugs = possibly_related.get("drug") or []
    orig_name = primary_drug.get("name") or primary_drug.get("object_id") or ""
    display = format_drug_title_label(orig_name, skel_drugs)
    common_raw = next(
        (d.get("name") for d in skel_drugs if isinstance(d, dict) and d.get("name")), None
    )
    out = dict(primary_drug)
    if common_raw:
        out["skeleton_name"] = format_skeleton_common_name(common_raw)
    if display and display != orig_name:
        out["display_name"] = display
    return out


def _build_chips_and_affected(
    nct: str,
    primary_drug: dict | None,
    atlas_trial: dict | None,
    reg_evidence: list[dict],
) -> tuple[list[dict], list[dict]]:
    """构造可点击对象芯片与受影响对象（仅原件直接覆盖对象，严禁混入同靶点 lead）。"""
    chips = [{"ref": f"trial:nct:{nct}", "kind": "trial", "label": nct}]
    affected = [{"ref": f"trial:nct:{nct}", "kind": "trial", "label": nct, "basis": "原件直接覆盖试验"}]
    if primary_drug and primary_drug.get("object_id"):
        label = primary_drug.get("display_name") or primary_drug.get("name") or primary_drug["object_id"]
        chips.append({"ref": primary_drug["object_id"], "kind": "drug", "label": label})
        affected.append(
            {"ref": primary_drug["object_id"], "kind": "drug", "label": label, "basis": "本试验登记受试药物"}
        )
    sponsor = (atlas_trial or {}).get("sponsor") or {}
    if sponsor.get("object_id"):
        chips.append(
            {"ref": sponsor["object_id"], "kind": "org", "label": sanitize_sponsor_name(sponsor.get("name"))}
        )
    for reg in reg_evidence:
        acc = reg.get("accept_no")
        if acc:
            ref = f"application:cde_accept:{acc}"
            chips.append({"ref": ref, "kind": "application", "label": acc})
            affected.append(
                {"ref": ref, "kind": "application", "label": acc, "basis": "关联监管原件直接点名受理号"}
            )
    return chips, affected


def _make_title_zh(nct: str, primary_drug: dict | None, changes: list[dict], reg_evidence: list[dict]) -> str:
    drug_label = (primary_drug or {}).get("display_name") or (primary_drug or {}).get("name") or nct
    head = f"{drug_label} · {nct} " if "（" in drug_label else f"{drug_label}（{nct}）"
    change_tag = "试验登记更新"
    if any(c.get("field") in ("primary_completion_date", "completion_date") for c in changes):
        change_tag = "试验完成日期调整"
    elif any(c.get("field") == "status" for c in changes):
        change_tag = "试验状态变动"
    elif any(c.get("field") == "has_results" for c in changes):
        change_tag = "试验首次公布结果"
    if reg_evidence:
        reg_tag = reg_evidence[0].get("list_zh") or "监管认定"
        return f"{head}{change_tag}，并关联{reg_tag}"
    return f"{head}{change_tag}与同靶点线索"


def _sponsor_activity_bg(atlas: Atlas, atlas_trial: dict | None) -> dict | None:
    sponsor = (atlas_trial or {}).get("sponsor") or {}
    org_id = sponsor.get("object_id")
    if not org_id:
        return None
    try:
        act = atlas.org_activity(org_id, limit=5)
    except AtlasError:
        return None
    if not act:
        return None
    return {
        "result_nature": NATURE_LEAD,
        "org_ref": org_id,
        "org_name": sanitize_sponsor_name(sponsor.get("name")),
        "group_note": act.get("group"),
        "recognized_trial_count": int(act.get("trial_count") or 0),
        "trial_count_scope_note": TRIAL_COUNT_SCOPE_DISCLOSURE,
        "not_connected": act.get("not_connected") or [],
    }


def _skeleton_indications_for(atlas: Atlas, target_drug_ref: str) -> dict | None:
    if not target_drug_ref:
        return None
    try:
        detail = atlas.object_detail(target_drug_ref)
    except AtlasError:
        return None
    diseases = ((detail or {}).get("graph") or {}).get("diseases") or []
    return format_skeleton_indications(diseases) if diseases else None


def _summarize_biocheck(biocheck_result: dict) -> dict:
    verdicts = (biocheck_result.get("response") or {}).get("sentences") or []
    return {
        "ran": biocheck_result["ran"],
        "status_code": biocheck_result["status_code"],
        "error_type": biocheck_result["error_type"],
        "elapsed_seconds": biocheck_result["elapsed_seconds"],
        "total": len(verdicts),
        "supported": sum(1 for v in verdicts if v.get("verdict") == "supported"),
        "contradicted": sum(1 for v in verdicts if v.get("verdict") == "contradicted"),
        "insufficient": sum(1 for v in verdicts if v.get("verdict") == "insufficient"),
    }


def _event_day_of(trial_record: dict) -> str:
    upd_raw = trial_record.get("source_updated_at")
    return (upd_raw.get("value") if isinstance(upd_raw, dict) else str(upd_raw or ""))[:10]


def assemble_ripple_card(
    trial_nct: str,
    *,
    fabric: Fabric,
    atlas: Atlas,
    cfg: Settings | None = None,
    drug_ref: str | None = None,
    version_id: str | None = None,
    business_date: str | date | None = None,
    known_as_of: str | date | None = None,
    window: str | None = None,
    org_scope: str = "entity",
    verified_only: bool = True,
    include_judgments: bool = False,
    limit: int = 200,
    trial_limit: int = 20,
    run_biocheck: bool = False,
    biocheck_client: httpx.Client | None = None,
    now: datetime | None = None,
) -> dict:
    """全链路只读装配链二「波及到谁」跨领域穿透卡（零写库）。"""
    now_dt = now or datetime.now(UTC)
    ref_day = today_beijing(now_dt)
    nct = trial_nct.strip().upper()
    trial_record, prev_record, diff = _fetch_trial_bundle(fabric, nct, version_id, now_dt.isoformat())
    atlas_trial = atlas.trial(nct)
    primary_drug, combo_drugs = _pick_primary_drug(atlas_trial, trial_record, drug_ref)
    m1 = build_trial_diff_material(trial_record, prev_record, diff, atlas_trial, material_id="m1")
    trial_facts = build_trial_fact_sentences(trial_record, prev_record, diff, atlas_trial, material_id="m1")
    reg_mats, reg_facts, reg_evidence = _fetch_regulatory_bundle(
        atlas, fabric, primary_drug, now_dt, start_material_idx=2, start_fact_idx=len(trial_facts) + 1
    )
    materials, facts = [m1, *reg_mats], [*trial_facts, *reg_facts]
    target_drug_ref = (primary_drug or {}).get("object_id") or drug_ref or ""
    possibly_related = event_possibly_related(
        target_drug_ref,
        atlas=atlas,
        drug_name=(primary_drug or {}).get("name"),
        business_date=business_date,
        known_as_of=known_as_of,
        window=window,
        org_scope=org_scope,
        verified_only=verified_only,
        include_judgments=include_judgments,
        limit=limit,
        trial_limit=trial_limit,
        today=ref_day,
    )
    primary_drug = _enrich_primary_drug(primary_drug, possibly_related)
    biocheck_result = (
        verify_facts_with_biocheck(cfg or settings(), facts, materials, client=biocheck_client)
        if run_biocheck
        else None
    )
    changes = extract_trial_changes(trial_record, prev_record, diff)
    chips, affected = _build_chips_and_affected(nct, primary_drug, atlas_trial, reg_evidence)
    card = {
        "card_kind": "chain2_ripple", "rules_version": CARD_RULES_VERSION,
        "disclaimer": CARD_DISCLAIMER, "penetration_disclaimer": PENETRATION_DISCLAIMER,
        "day": ref_day.isoformat(), "event_date": _event_day_of(trial_record), "nct": nct,
        "title_zh": _make_title_zh(nct, primary_drug, changes, reg_evidence),
        "primary_drug": primary_drug, "combination_drugs": combo_drugs,
        "trial_changes": changes, "facts": facts,
        "affected_objects": affected, "affected_count": len(affected),
        "regulatory_evidence": reg_evidence,
        "skeleton_indications": _skeleton_indications_for(atlas, target_drug_ref),
        "sponsor_background": _sponsor_activity_bg(atlas, atlas_trial),
        "possibly_related": possibly_related, "materials": materials, "object_chips": chips,
        "biocheck": biocheck_result,
        "biocheck_summary": _summarize_biocheck(biocheck_result) if biocheck_result else None,
    }
    card["feed_item"] = to_feed_item(card)
    assert all(f.get("result_nature") == NATURE_FACT for f in card["facts"])
    assert all(it.get("result_nature") == NATURE_LEAD for it in card["possibly_related"].get("items") or [])
    return card


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="链二（T1-09）严格只读实跑入口（零写库）")
    p.add_argument("--trial", required=True, help="ClinicalTrials 试验登记号，如 NCT01803451")
    p.add_argument("--drug-ref", default=None, help="可选：显式指定主研药对象号，如 drug:dev_code:D3S001")
    p.add_argument("--version-id", default=None, help="可选：指定 Fabric 试验版本号")
    p.add_argument("--business-date", default=None, help="《09》业务日 YYYY-MM-DD（阶段 1 历史日期拒绝）")
    p.add_argument("--known-as-of", default=None, help="《09》所知日 YYYY-MM-DD（阶段 1 历史日期拒绝）")
    p.add_argument("--window", default=None, help="《09》时间窗")
    p.add_argument("--org-scope", default="entity", choices=("entity", "group"), help="《09》机构口径")
    p.add_argument("--limit", type=int, default=200, help="同靶点返回条数上限")
    p.add_argument("--trial-limit", type=int, default=20, help="每个同行返回试验数上限")
    p.add_argument("--biocheck", action="store_true", help="调用 BioCheck /v4/card 逐句核验（无状态只读）")
    p.add_argument("--dry-run", action="store_true", default=True, help="仅只读输出，不写任何库（默认开启）")
    p.add_argument("--out", default=None, help="可选：将结果 JSON 写入指定本地文件")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        cfg = settings()
        card = assemble_ripple_card(
            args.trial,
            fabric=Fabric(cfg),
            atlas=Atlas(cfg),
            cfg=cfg,
            drug_ref=args.drug_ref,
            version_id=args.version_id,
            business_date=args.business_date,
            known_as_of=args.known_as_of,
            window=args.window,
            org_scope=args.org_scope,
            limit=args.limit,
            trial_limit=args.trial_limit,
            run_biocheck=args.biocheck,
        )
    except Exception as exc:  # 异常脱敏铁律：严禁透出连接串、Token、口令或环境变量
        status = getattr(exc, "code", None)
        print(
            json.dumps(
                {"ok": False, "error_type": type(exc).__name__, "status_code": status},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 1
    rendered = json.dumps(card, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(rendered, encoding="utf-8")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    sys.exit(main())
