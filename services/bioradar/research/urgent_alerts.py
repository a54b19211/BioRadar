"""当天急事（阶段 2 波次 1 · A3）：首批三类单源先行，其余缺稳定来源类显标「等来源」。

首批三类单源规则从 research/rules/urgent_alerts.json 读取（绝不在模块顶层维护多源字面量）：
  1. trial_suspended_or_terminated（临床试验暂停/终止）：仅标该试验本身受影响，绝不推机制失败；
  2. fda_crl（FDA 完整回应函）：100% 遵守 PDF 解析门，未过门仅用 m1 结构化元数据＋原件路径，
     0 读正文、0 次 LLM；
  3. fda_recall（FDA 药品召回）：复用 s2_fda 规则与折叠逻辑，台湾单列不出急事，同厂其他批文仅作线索。

两大风控门禁：
  - 按北京时间（UTC+8）披露日严分「当天新急事（urgent_new）」与「旧事补入（backfill_old）」，
    不读系统时钟以支持确定性历史回放；
  - 仅对已核企业出急事，未核/模型待核或个人申办方硬拦截为 held_unverified_org。

    python -m bioradar.research.urgent_alerts --dry-run --coverage
    python -m bioradar.research.urgent_alerts --dry-run --trial NCT05009290 --as-of 2026-04-03
    python -m bioradar.research.urgent_alerts --dry-run --crl 219846 --date 2025-10-23 --as-of 2025-10-23
    python -m bioradar.research.urgent_alerts --dry-run --recall D-0453-2025 --as-of 2025-06-04
"""

import argparse
import hashlib
import json
import sys
from datetime import UTC, date, datetime

from bioradar.inventory.privacy import strip_contacts
from bioradar.research import detectors, parse_gate, ripple_facts, s2, s2_fda
from bioradar.research.ontology_envelope import (
    BEIJING,
    CARD_DISCLAIMER,
    NATURE_FACT,
    NATURE_LEAD,
    PENETRATION_DISCLAIMER,
    today_beijing,
)
from bioradar.vocab import zh

RULES_FILE = detectors.RULES_DIR / "urgent_alerts.json"
TYPE_TRIAL = "trial_suspended_or_terminated"
TYPE_CRL = "fda_crl"
TYPE_RECALL = "fda_recall"
DELIVERY_NEW = "urgent_new"
DELIVERY_BACKFILL = "backfill_old"
DELIVERY_FUTURE = "future_excluded"
GATE_PASSED = "passed"
GATE_UNVERIFIED_ORG = "held_unverified_org"
GATE_TAIWAN = "taiwan_separate"
GATE_BELOW_LEVEL = "below_urgent_level"
GATE_FUTURE = "future_excluded"

STATUS_STOP_MAP = {
    "TERMINATED": "TERMINATED",
    "SUSPENDED": "SUSPENDED",
    "终止": "TERMINATED",
    "已终止": "TERMINATED",
    "暂停": "SUSPENDED",
    "已暂停": "SUSPENDED",
}
STOP_ZH = {"TERMINATED": "终止", "SUSPENDED": "暂停"}


def rules() -> dict:
    """读取当天急事规则文件（research/rules/urgent_alerts.json）。"""
    return json.loads(RULES_FILE.read_text(encoding="utf-8"))


def beijing_date(raw) -> date | None:
    """将 ISO 时间戳或 YYYY-MM-DD 转为北京时间日期；无法解析返回 None。"""
    if raw is None:
        return None
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo else raw.replace(tzinfo=UTC)
        return dt.astimezone(BEIJING).date()
    text = str(raw).strip()
    if not text:
        return None
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(BEIJING).date()


def classify_delivery(
    disclosed_date_cst: date | None,
    as_of_cst: date,
    *,
    collected_at: str | None = None,
    fresh_window_days: int = 1,
) -> dict:
    """门禁一：按北京时间披露日严分当天新急事（urgent_new）与旧事补入（backfill_old）。"""
    if disclosed_date_cst is None:
        arrived = beijing_date(collected_at) or as_of_cst
        return {
            "delivery_kind": DELIVERY_BACKFILL,
            "disclosed_date_cst": None,
            "lag_days": None,
            "late_arrival_note": f"{arrived.isoformat()} 补到（披露日缺失，按旧事补入处理）",
        }
    lag = (as_of_cst - disclosed_date_cst).days
    if lag < 0:
        return {
            "delivery_kind": DELIVERY_FUTURE,
            "disclosed_date_cst": disclosed_date_cst.isoformat(),
            "lag_days": lag,
            "late_arrival_note": (
                f"披露日 {disclosed_date_cst.isoformat()} 晚于观察基准日 {as_of_cst.isoformat()}"
            ),
        }
    if lag <= fresh_window_days:
        return {
            "delivery_kind": DELIVERY_NEW,
            "disclosed_date_cst": disclosed_date_cst.isoformat(),
            "lag_days": lag,
            "late_arrival_note": None,
        }
    arrived = beijing_date(collected_at) or as_of_cst
    return {
        "delivery_kind": DELIVERY_BACKFILL,
        "disclosed_date_cst": disclosed_date_cst.isoformat(),
        "lag_days": lag,
        "late_arrival_note": f"{arrived.isoformat()} 补到",
    }


def _verified_org_hit(org_name: str, norm: str, verified_orgs: dict | None) -> dict | None:
    if not isinstance(verified_orgs, dict):
        return None
    return verified_orgs.get(norm) or verified_orgs.get(org_name)


def check_org_verification(
    org_name: str | None,
    country_row: dict | None = None,
    *,
    verified_orgs: dict | None = None,
) -> dict:
    """门禁二：仅对已核企业出急事；个人申办方强制脱敏并拦截，模型待核或未认准一律拦截。"""
    sanitized = ripple_facts.sanitize_sponsor_name(org_name)
    if not sanitized or sanitized == ripple_facts.PERSONAL_SPONSOR_LABEL:
        return {
            "verified": False,
            "org_name": sanitized or "未知企业",
            "org_id": None,
            "country": None,
            "is_taiwan": False,
            "method": "personal_redacted" if sanitized else "missing",
            "gate_status": GATE_UNVERIFIED_ORG,
            "reason": "个人申办方或企业缺失，非已核企业，暂不发当天急事",
        }
    norm = s2_fda.norm_org(sanitized)
    explicit = _verified_org_hit(sanitized, norm, verified_orgs)
    if explicit is not None:
        is_ok = bool(explicit.get("verified"))
        cty = explicit.get("country")
        return {
            "verified": is_ok,
            "org_name": sanitized,
            "org_id": explicit.get("object_id") or f"org:registry_name:{norm}",
            "country": cty,
            "is_taiwan": cty == "TW",
            "method": explicit.get("method") or "official_org_object",
            "gate_status": GATE_PASSED if is_ok else GATE_UNVERIFIED_ORG,
            "reason": "" if is_ok else (explicit.get("reason") or "企业身份/国别待人核，暂不发当天急事"),
        }
    if isinstance(country_row, dict):
        state = country_row.get("review_state")
        method = country_row.get("method") or ""
        country = country_row.get("country")
        if country == "TW":
            return {
                "verified": False,
                "org_name": sanitized,
                "org_id": f"org:registry_name:{norm}",
                "country": "TW",
                "is_taiwan": True,
                "method": method,
                "gate_status": GATE_TAIWAN,
                "reason": "台湾地区企业单列，暂不发当天急事",
            }
        is_confirmed = state != "rejected" and (state == "confirmed" or method == "reviewed")
        return {
            "verified": is_confirmed,
            "org_name": sanitized,
            "org_id": f"org:registry_name:{norm}",
            "country": country,
            "is_taiwan": False,
            "method": method,
            "gate_status": GATE_PASSED if is_confirmed else GATE_UNVERIFIED_ORG,
            "reason": "" if is_confirmed else "企业身份/国别待人核，暂不发当天急事",
        }
    return {
        "verified": False,
        "org_name": sanitized,
        "org_id": f"org:registry_name:{norm}" if norm else None,
        "country": None,
        "is_taiwan": False,
        "method": "unmatched",
        "gate_status": GATE_UNVERIFIED_ORG,
        "reason": "企业身份/国别待人核，暂不发当天急事",
    }


def _norm_stop_status(raw: str | None) -> str | None:
    key = str(raw or "").strip().upper()
    return STATUS_STOP_MAP.get(key) or STATUS_STOP_MAP.get(str(raw or "").strip())


def _diff_side(side) -> str | None:
    if isinstance(side, dict):
        return side.get("value") if side.get("present") else None
    return side


def _extract_trial_stop(version: dict, diff: dict | None) -> tuple[str | None, str | None, str, list[dict]]:
    """返回 (new_stop, old_status, observation_mode, date_notes)。两版状态未变更返回 None。"""
    facts = version.get("facts") or {}
    from_vid = (diff or {}).get("from_version_id")
    changes = (diff or {}).get("changes") or []
    date_notes = []
    for ch in changes:
        if ch.get("field") == "primary_completion_date" and ch.get("material"):
            old_d, new_d = _diff_side(ch.get("old_value")), _diff_side(ch.get("new_value"))
            if old_d or new_d:
                date_notes.append(ripple_facts.describe_date_change("主要完成日期", old_d, new_d))
    if from_vid:
        st_ch = next((c for c in changes if c.get("field") == "status"), None)
        if st_ch is None:
            return None, None, "two_version_diff", date_notes
        old_val = _diff_side(st_ch.get("old_value"))
        new_val = _diff_side(st_ch.get("new_value"))
        new_stop = _norm_stop_status(new_val)
        if new_stop is None or _norm_stop_status(old_val) == new_stop:
            return None, None, "two_version_diff", date_notes
        return new_stop, str(old_val or "未知"), "two_version_diff", date_notes
    cur_stop = _norm_stop_status(facts.get("status"))
    if cur_stop is None:
        return None, None, "first_observation", date_notes
    return cur_stop, None, "first_observation", date_notes


def _trial_sponsor_name(version: dict, trial: dict | None) -> str:
    facts = version.get("facts") or {}
    lead = facts.get("lead_sponsor")
    raw = lead.get("name") if isinstance(lead, dict) else (lead or "")
    if not raw and isinstance(trial, dict):
        raw = (trial.get("sponsor") or {}).get("name") or ""
    return str(raw or "")


def _make_event_id(alert_type: str, source_id: str, record_id: str, version_id: str) -> str:
    raw = f"{alert_type}|{source_id}|{record_id}|{version_id}"
    return "urgent:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _provenance(source_id: str, record_id: str, version_id: str, *, from_vid=None, url=None) -> dict:
    return {
        "source_id": source_id,
        "source_record_id": record_id,
        "version_id": version_id,
        "from_version_id": from_vid,
        "source_url": url,
        "original_path": parse_gate.original_path(version_id) if version_id else None,
    }


def _final_gate(org_check: dict, delivery: dict) -> tuple[bool, str, str]:
    if delivery["delivery_kind"] == DELIVERY_FUTURE:
        return False, GATE_FUTURE, delivery["late_arrival_note"] or "未来日期排除"
    if not org_check["verified"]:
        return False, org_check["gate_status"], org_check["reason"]
    return True, GATE_PASSED, ""


def _trial_fact_text(nct: str, org_name: str, stop_zh: str, obs_mode: str, old_status, date_notes) -> str:
    if obs_mode == "two_version_diff":
        old_zh = zh("status", old_status) if old_status else "原状态"
        fact = f"试验 {nct}（申办方：{org_name}）状态由「{old_zh}」变为「{stop_zh}」（原件两版比对）。"
    else:
        fact = f"试验 {nct}（申办方：{org_name}）首次观测状态为「{stop_zh}」（单版观测）。"
    if date_notes:
        fact += " " + "；".join(d["text"] for d in date_notes) + "。"
    return strip_contacts(fact)


def detect_trial_urgent(
    version: dict,
    *,
    diff: dict | None = None,
    trial: dict | None = None,
    country_row: dict | None = None,
    as_of_cst: date,
    verified_orgs: dict | None = None,
    rule: dict | None = None,
) -> dict | None:
    """类型 1：临床试验暂停/终止急事检测（严守穿透四铁律、日期精度与个人申办方脱敏）。"""
    rule = rule or rules()
    cfg = rule["active_types"][TYPE_TRIAL]
    new_stop, old_status, obs_mode, date_notes = _extract_trial_stop(version, diff)
    if new_stop is None:
        return None
    nct = str(version.get("source_record_id") or "").strip().upper()
    vid = str(version.get("version_id") or "")
    from_vid = (diff or {}).get("from_version_id")
    src_id = str(version.get("source_id") or cfg["source_id"])
    org = check_org_verification(
        _trial_sponsor_name(version, trial), country_row, verified_orgs=verified_orgs
    )
    upd = version.get("source_updated_at")
    disclosed = beijing_date(upd.get("value") if isinstance(upd, dict) else upd)
    delivery = classify_delivery(
        disclosed, as_of_cst, collected_at=version.get("first_seen_at"),
        fresh_window_days=rule["fresh_window_days"],
    )
    emitted, gate_status, gate_reason = _final_gate(org, delivery)
    stop_zh = STOP_ZH[new_stop]
    affected = [
        {"object_id": f"trial:nct:{nct}", "object_layer": "trial", "label": nct, "result_nature": NATURE_FACT}
    ]
    return {
        "alert_type": TYPE_TRIAL, "alert_label": cfg["label"], "rules_version": rule["version"],
        "emitted": emitted, "gate_status": gate_status, "gate_reason": gate_reason,
        "delivery_kind": delivery["delivery_kind"], "disclosed_date_cst": delivery["disclosed_date_cst"],
        "collected_at": version.get("first_seen_at"), "late_arrival_note": delivery["late_arrival_note"],
        "observation_mode": obs_mode, "status_change": {"from": old_status, "to": new_stop},
        "date_notes": date_notes, "object_id": f"trial:nct:{nct}", "object_layer": "trial",
        "actor_role": "sponsor", "org_name": org["org_name"], "org_verification": org,
        "source": src_id, "source_record_id": nct, "version_id": vid, "from_version_id": from_vid,
        "original_path": parse_gate.original_path(vid) if vid else None,
        "provenance": _provenance(src_id, nct, vid, from_vid=from_vid, url=version.get("source_url")),
        "parse_gate_held": False, "parse_gate_note": None,
        "title": strip_contacts(f"【试验{stop_zh}】{nct}（{org['org_name']}）"),
        "fact_sentence": _trial_fact_text(nct, org["org_name"], stop_zh, obs_mode, old_status, date_notes),
        "affected_count": len(affected), "affected_objects": affected, "related_leads": [],
        "result_nature": NATURE_FACT, "card_disclaimer": CARD_DISCLAIMER,
        "disclaimer": PENETRATION_DISCLAIMER,
    }


def _resolve_crl_parse_gate(
    version: dict, source_id: str, *, fabric=None, parse_gate_passed: bool | None = None
) -> tuple[bool, dict | None]:
    """严守 PDF 四红线：显式值 > 版本标记 > Fabric /parse-gate，缺凭据/异常一律 fail-closed。"""
    if parse_gate_passed is not None:
        return bool(parse_gate_passed), {"status": parse_gate.PASSED_STATUS if parse_gate_passed else "暂缓"}
    marked = parse_gate.version_has_passed_mark(version)
    if marked is not None:
        return marked, version.get("parse_gate") or {"status": parse_gate.PASSED_STATUS if marked else "暂缓"}
    vid = str(version.get("version_id") or "")
    return parse_gate.check_version_passed(fabric, vid, source_id, record_id=version.get("source_record_id"))


def _crl_fact_sentence(crl: dict, org_name: str, *, gate_held: bool) -> str:
    nums = "、".join(crl["application_numbers"]) or "无"
    base = (
        f"美国药监局（FDA）于 {crl['letter_date'] or '未知日期'} 向 {org_name} "
        f"出具完整回应函（申请号：{nums}，文件名：{crl['file_name'] or '无'}）。"
    )
    if gate_held:
        base += f" {parse_gate.CRL_HELD_NOTE}。"
    return strip_contacts(base)


def _is_foreign_crl_country(country_row: dict | None) -> bool:
    if not isinstance(country_row, dict):
        return False
    cty, state = country_row.get("country"), country_row.get("review_state")
    if state == "rejected":
        return True
    return bool(cty and cty not in s2_fda.CN_CODES and cty not in ("TW", "unknown"))


def detect_fda_crl_urgent(
    version: dict,
    *,
    diff: dict | None = None,
    country_row: dict | None = None,
    as_of_cst: date,
    fabric=None,
    parse_gate_passed: bool | None = None,
    verified_orgs: dict | None = None,
    rule: dict | None = None,
) -> dict | None:
    """类型 2：FDA 完整回应函急事检测（100% 遵守 PDF 门：未过门 0 读 facts.text、0 次 LLM）。"""
    rule = rule or rules()
    cfg = rule["active_types"][TYPE_CRL]
    if (diff or {}).get("from_version_id"):
        return None
    crl = s2_fda.crl_of(version)
    if crl["letter_type"] != cfg["letter_type"] or not crl["company"] or _is_foreign_crl_country(country_row):
        return None
    org = check_org_verification(crl["company"], country_row, verified_orgs=verified_orgs)
    delivery = classify_delivery(
        beijing_date(crl["letter_date"]), as_of_cst, collected_at=version.get("first_seen_at"),
        fresh_window_days=rule["fresh_window_days"],
    )
    src_id = str(version.get("source_id") or cfg["source_id"])
    vid, rec_id = str(version.get("version_id") or ""), str(version.get("source_record_id") or "")
    gate_passed, gate_info = _resolve_crl_parse_gate(
        version, src_id, fabric=fabric, parse_gate_passed=parse_gate_passed
    )
    gate_held = not gate_passed
    emitted, gate_status, gate_reason = _final_gate(org, delivery)
    apps = crl["application_numbers"] or [rec_id]
    affected = [
        {
            "object_id": f"application:fda:{a}",
            "object_layer": "application",
            "label": a,
            "result_nature": NATURE_FACT,
        }
        for a in apps
    ]
    m1_meta = {
        "company_name": org["org_name"], "application_numbers": crl["application_numbers"],
        "letter_date": crl["letter_date"], "letter_type": crl["letter_type"],
        "file_name": crl["file_name"], "version_id": vid,
    }
    return {
        "alert_type": TYPE_CRL, "alert_label": cfg["label"], "rules_version": rule["version"],
        "emitted": emitted, "gate_status": gate_status, "gate_reason": gate_reason,
        "delivery_kind": delivery["delivery_kind"], "disclosed_date_cst": delivery["disclosed_date_cst"],
        "collected_at": version.get("first_seen_at"), "late_arrival_note": delivery["late_arrival_note"],
        "object_id": affected[0]["object_id"], "object_layer": "application", "actor_role": "applicant",
        "org_name": org["org_name"], "org_verification": org, "source": src_id, "source_record_id": rec_id,
        "version_id": vid, "from_version_id": None,
        "original_path": parse_gate.original_path(vid) if vid else None,
        "provenance": _provenance(src_id, rec_id, vid, url=version.get("source_url")),
        "parse_gate_held": gate_held, "parse_gate_note": parse_gate.CRL_HELD_NOTE if gate_held else None,
        "parse_gate": gate_info, "body_extraction_eligible": gate_passed,
        "m1_metadata": m1_meta, "llm_calls": 0,
        "title": strip_contacts(f"【FDA 完整回应函】{org['org_name']}（{'、'.join(apps)}）"),
        "fact_sentence": _crl_fact_sentence(crl, org["org_name"], gate_held=gate_held),
        "affected_count": len(affected), "affected_objects": affected, "related_leads": [],
        "result_nature": NATURE_FACT, "card_disclaimer": CARD_DISCLAIMER,
        "disclaimer": PENETRATION_DISCLAIMER,
    }


def _recall_level_check(rec: dict, s2_rule: dict, cfg: dict) -> tuple[bool, str, dict | None, str | None]:
    """返回 (meets_urgent, gate_status_if_not, jiangsu_info, city_note)。"""
    country = rec["country"]
    if country in cfg["separate_countries"]:
        return False, GATE_TAIWAN, None, None
    if country not in cfg["allowed_countries"]:
        return False, "out_of_scope", None, None
    texts = [rec["firm"], rec["state"]]
    jiang = s2_fda.jiangsu_of(texts, rec["city"], s2_rule)
    note = s2_fda.NOTE_TAIZHOU if s2_fda.taizhou(texts, rec["city"]) else None
    is_urgent = (rec["classification"] in cfg["urgent_classes"]) or bool(
        cfg.get("jiangsu_class_ii_urgent") and jiang
    )
    return is_urgent, (GATE_PASSED if is_urgent else GATE_BELOW_LEVEL), jiang, note


def _format_factory_leads(same_factory_leads: list[dict] | None) -> list[dict]:
    out = []
    for item in same_factory_leads or []:
        if not isinstance(item, dict):
            continue
        out.append(
            {
                "object_id": item.get("object_id"),
                "object_layer": item.get("object_layer") or "product",
                "label": strip_contacts(str(item.get("label") or item.get("drug_name") or "")),
                "result_nature": NATURE_LEAD,
                "relation_note": "可能相关、待核对（同厂其他批文，未计入受影响数）",
            }
        )
    return out


def _fold_recall_versions(versions: list[dict], diffs: dict | None) -> list[tuple[dict, dict]]:
    diffs = diffs or {}
    fresh = []
    for v in versions:
        if (diffs.get(v.get("version_id")) or {}).get("from_version_id"):
            continue
        rec = s2_fda.recall_of(v)
        if rec["firm"]:
            fresh.append((v, rec))
    fresh.sort(key=lambda pair: (pair[1].get("recall_number") or "", pair[0].get("source_record_id") or ""))
    return fresh


def _recall_gate_outcome(level_status: str, meets_level: bool, org: dict, delivery: dict):
    if level_status == GATE_TAIWAN:
        return False, GATE_TAIWAN, "台湾地区企业单列，不出当天急事"
    if not meets_level:
        return False, GATE_BELOW_LEVEL, "非一级召回且非江苏地区，只进周表不出急事"
    return _final_gate(org, delivery)


def detect_fda_recall_urgent(
    versions: list[dict],
    *,
    diffs: dict | None = None,
    country_row: dict | None = None,
    as_of_cst: date,
    same_factory_leads: list[dict] | None = None,
    verified_orgs: dict | None = None,
    rule: dict | None = None,
) -> dict | None:
    """类型 3：FDA 药品召回急事检测（同事件折叠、台湾单列不出急事、仅原件覆盖产品标受影响）。"""
    rule = rule or rules()
    cfg = rule["active_types"][TYPE_RECALL]
    rows = _fold_recall_versions(versions, diffs)
    if not rows:
        return None
    primary_v, r0 = rows[0]
    meets_level, level_status, jiang, city_note = _recall_level_check(r0, s2.rules(), cfg)
    if level_status == "out_of_scope":
        return None
    org = check_org_verification(r0["firm"], country_row, verified_orgs=verified_orgs)
    delivery = classify_delivery(
        beijing_date(r0["publish_date"]), as_of_cst, collected_at=primary_v.get("first_seen_at"),
        fresh_window_days=rule["fresh_window_days"],
    )
    emitted, gate_status, gate_reason = _recall_gate_outcome(level_status, meets_level, org, delivery)
    src_id = str(primary_v.get("source_id") or cfg["source_id"])
    vid, rec_id = str(primary_v.get("version_id") or ""), str(primary_v.get("source_record_id") or "")
    affected = [
        {
            "object_id": f"recall:fda:{r['recall_number'] or v['source_record_id']}",
            "object_layer": "product",
            "recall_number": r["recall_number"],
            "label": strip_contacts(r["product"][:200]),
            "result_nature": NATURE_FACT,
        }
        for v, r in rows
    ]
    cls_zh = s2_fda.RECALL_WORD.get(r0["classification"], r0["classification"] or "未分级")
    rnums = "、".join(r["recall_number"] for _, r in rows if r["recall_number"]) or rec_id
    fact = strip_contacts(
        f"美国药监局（FDA）于 {r0['publish_date'] or '未知日期'} 公布召回："
        f"{org['org_name']}（{r0['city'] or '城市不详'}，{r0['country']}），"
        f"{cls_zh}，覆盖 {len(affected)} 项原件记录（编号：{rnums}）；原因：{r0['reason'] or '无'}。"
    )
    return {
        "alert_type": TYPE_RECALL, "alert_label": cfg["label"], "rules_version": rule["version"],
        "emitted": emitted, "gate_status": gate_status, "gate_reason": gate_reason,
        "delivery_kind": delivery["delivery_kind"], "disclosed_date_cst": delivery["disclosed_date_cst"],
        "collected_at": primary_v.get("first_seen_at"), "late_arrival_note": delivery["late_arrival_note"],
        "object_id": affected[0]["object_id"], "object_layer": "product", "actor_role": "recalling_firm",
        "org_name": org["org_name"], "org_verification": org, "source": src_id, "source_record_id": rec_id,
        "version_id": vid, "from_version_id": None, "folded_count": len(rows),
        "folded_recall_numbers": [r["recall_number"] for _, r in rows if r["recall_number"]],
        "classification": r0["classification"], "jiangsu": jiang, "city_note": city_note,
        "original_path": parse_gate.original_path(vid) if vid else None,
        "provenance": _provenance(src_id, rec_id, vid, url=None),
        "parse_gate_held": False, "parse_gate_note": None,
        "title": strip_contacts(f"【FDA {cls_zh}】{org['org_name']}（{len(affected)} 项原件记录）"),
        "fact_sentence": fact, "affected_count": len(affected), "affected_objects": affected,
        "related_leads": _format_factory_leads(same_factory_leads), "result_nature": NATURE_FACT,
        "card_disclaimer": CARD_DISCLAIMER, "disclaimer": PENETRATION_DISCLAIMER,
    }


ALERT_PRIMARY_CATEGORY = {
    TYPE_TRIAL: "研发进展",
    TYPE_CRL: "注册进展",
    TYPE_RECALL: "注册进展",
}
ALERT_OBJECT_LAYER_MAP = {
    "trial": "L2_trial_app",
    "application": "L2_trial_app",
    "product": "L3_product",
    "org": "org",
}
ALERT_ACTOR_ROLE_MAP = {
    "sponsor": "申办方",
    "applicant": "申请人",
    "recalling_firm": "召回企业",
}
TIER_OFFICIAL_STRUCTURED = "official_structured"


def _safe_disclosed_cst(alert: dict) -> str:
    if alert.get("disclosed_date_cst"):
        return str(alert["disclosed_date_cst"])
    fallback = beijing_date(alert.get("collected_at"))
    return fallback.isoformat() if fallback else "1970-01-01"


def to_monitor_event(alert: dict) -> dict:
    """将急事结果序列化为交接面 b（interface_b.v1.1）标准动态事件字典（幂等键＋出处＋事实/线索分离）。"""
    event_id = _make_event_id(
        alert["alert_type"], alert["source"], alert["source_record_id"], alert["version_id"]
    )
    tags = ["urgent_alert", alert["alert_type"], alert["delivery_kind"]]
    held = bool(alert.get("parse_gate_held"))
    if held:
        tags.append("parse_gate_held")
    primary_cat = ALERT_PRIMARY_CATEGORY.get(alert["alert_type"], "注册进展")
    obj_layer = ALERT_OBJECT_LAYER_MAP.get(alert["object_layer"], alert["object_layer"])
    actor_role = ALERT_ACTOR_ROLE_MAP.get(alert["actor_role"], alert["actor_role"])
    prov = dict(alert.get("provenance") or {})
    org_id = (alert.get("org_verification") or {}).get("org_id")
    if org_id:
        prov.setdefault("org_id", org_id)
    prov.setdefault("delivery_kind", alert["delivery_kind"])
    prov.setdefault("gate_status", alert["gate_status"])
    prov.setdefault("emitted", bool(alert["emitted"]))
    prov.setdefault("pdf_body_extracted", not held)
    orig_url = alert.get("original_url") or prov.get("source_url") or alert.get("original_path")
    leads = list(alert.get("related_leads") or [])
    return {
        "event_id": event_id,
        "alert_type": alert["alert_type"],
        "event_kind": alert["alert_type"],
        "object_id": alert["object_id"],
        "object_layer": obj_layer,
        "object_name": alert["org_name"],
        "drug_name": alert.get("drug_name"),
        "actor_role": actor_role,
        "org_name": alert["org_name"],
        "source_tier": TIER_OFFICIAL_STRUCTURED,
        "primary_category": primary_cat,
        "category_override": None,
        "category_override_by": None,
        "category_override_at": None,
        "effective_category": primary_cat,
        "topic_code": None,
        "category_tags": tags,
        "source": alert["source"],
        "source_record_id": alert["source_record_id"],
        "version_id": alert["version_id"],
        "original_url": orig_url,
        "original_path": alert["original_path"],
        "provenance": prov,
        "disclosed_date_cst": _safe_disclosed_cst(alert),
        "disclosed_at_raw": alert.get("disclosed_date_cst"),
        "collected_at": alert["collected_at"],
        "late_arrival_note": alert["late_arrival_note"],
        "summary_zh": alert["fact_sentence"],
        "ai_condensed_title": None,
        "ai_condensed_points": [],
        "ai_condensed_verified": False,
        "group_id": None,
        "parse_gate_held": held,
        "result_nature": NATURE_FACT,
        "emitted": bool(alert["emitted"]),
        "gate_status": alert["gate_status"],
        "gate_reason": alert["gate_reason"],
        "delivery_kind": alert["delivery_kind"],
        "title": alert["title"],
        "fact_sentence": alert["fact_sentence"],
        "affected_count": alert["affected_count"],
        "affected_objects": alert["affected_objects"],
        "related_leads": leads,
        "related_clues": leads,
        "disclaimer": alert["disclaimer"],
    }


def coverage_panel(rule: dict | None = None) -> list[dict]:
    """返回急事覆盖状态面板：3 类单源 active ＋ 其余缺来源显标 no_source（等来源），绝不报假零。"""
    rule = rule or rules()
    out = [
        {
            "alert_type": key,
            "label": cfg["label"],
            "source_id": cfg["source_id"],
            "status": "active",
            "status_label": "已接通（单源先行）",
            "can_claim_zero": True,
        }
        for key, cfg in rule["active_types"].items()
    ]
    for item in rule.get("pending_source_types") or []:
        out.append(
            {
                "alert_type": item["alert_type"],
                "label": item["label"],
                "source_id": None,
                "status": item.get("status") or "no_source",
                "status_label": "等来源",
                "reason": item.get("reason") or "等来源",
                "can_claim_zero": False,
            }
        )
    return out


def evaluate_batch(alerts: list[dict], *, as_of_cst: date, rule: dict | None = None) -> dict:
    """将一批急事结果按新急事 / 旧事补入 / 未核拦截 / 台湾单列分流，附完整覆盖面板。"""
    rule = rule or rules()
    events = [to_monitor_event(a) for a in alerts if a is not None]
    urgent_new = [e for e in events if e["emitted"] and e["delivery_kind"] == DELIVERY_NEW]
    backfill_old = [e for e in events if e["emitted"] and e["delivery_kind"] == DELIVERY_BACKFILL]
    held_unverified = [e for e in events if e["gate_status"] == GATE_UNVERIFIED_ORG]
    taiwan_sep = [e for e in events if e["gate_status"] == GATE_TAIWAN]
    other_held = [
        e for e in events if not e["emitted"] and e["gate_status"] not in (GATE_UNVERIFIED_ORG, GATE_TAIWAN)
    ]
    limit = int(rule.get("max_urgent_per_day") or 2)
    return {
        "as_of_cst": as_of_cst.isoformat(),
        "rules_version": rule["version"],
        "max_urgent_per_day": limit,
        "urgent_new": urgent_new[:limit],
        "urgent_new_over_quota": urgent_new[limit:],
        "backfill_old": backfill_old,
        "held_unverified_org": held_unverified,
        "taiwan_separate": taiwan_sep,
        "other_held": other_held,
        "coverage": coverage_panel(rule),
    }


def _cli_dry_run_trial(fabric, atlas, nct: str, as_of: date, rule: dict) -> dict | None:
    src_id = rule["active_types"][TYPE_TRIAL]["source_id"]
    now_iso = datetime.now(UTC).isoformat()
    data = fabric._get(
        "/api/fabric/records",
        {
            "source_id": src_id,
            "is_demo": "false",
            "mode": "current",
            "cutoff": now_iso,
            "source_record_ids": nct.upper(),
            "limit": 1,
        },
    )
    version = (data.get("items") or [None])[0]
    if version is None:
        return None
    diffs = fabric.registry_changes(
        src_id, [version["version_id"]], is_demo=False, mode="current", cutoff=now_iso
    )
    trial = atlas.trial(nct.upper())
    sp = _trial_sponsor_name(version, trial)
    cc_rows = atlas.company_countries([sp]) if sp else []
    cc = next((r for r in cc_rows if r.get("name_norm") == s2_fda.norm_org(sp)), None)
    return detect_trial_urgent(
        version,
        diff=diffs.get(version["version_id"]),
        trial=trial,
        country_row=cc,
        as_of_cst=as_of,
        rule=rule,
    )


def _cli_dry_run_crl(
    fabric, atlas, app_term: str, target_date: str | None, as_of: date, rule: dict
) -> dict | None:
    src_id = rule["active_types"][TYPE_CRL]["source_id"]
    now_iso = datetime.now(UTC).isoformat()
    data = fabric._get(
        "/api/fabric/records",
        {
            "source_id": src_id,
            "is_demo": "false",
            "mode": "current",
            "cutoff": now_iso,
            "terms": [app_term],
            "limit": 50,
        },
    )
    items = data.get("items") or []
    version = next(
        (v for v in items if not target_date or s2_fda.crl_of(v).get("letter_date") == target_date),
        items[0] if items else None,
    )
    if version is None:
        return None
    crl = s2_fda.crl_of(version)
    cc_rows = atlas.company_countries([crl["company"]]) if crl["company"] else []
    cc = next((r for r in cc_rows if r.get("name_norm") == s2_fda.norm_org(crl["company"])), None)
    return detect_fda_crl_urgent(version, country_row=cc, as_of_cst=as_of, fabric=fabric, rule=rule)


def _cli_dry_run_recall(fabric, atlas, rnums: list[str], as_of: date, rule: dict) -> dict | None:
    src_id = rule["active_types"][TYPE_RECALL]["source_id"]
    now_iso = datetime.now(UTC).isoformat()
    wanted = {r.strip().upper() for r in rnums if r.strip()}
    matched, cursor = [], None
    for _ in range(250):
        params = {"source_id": src_id, "is_demo": "false", "mode": "current", "cutoff": now_iso, "limit": 100}
        if cursor:
            params["cursor"] = cursor
        data = fabric._get("/api/fabric/records", params)
        batch = data.get("items") or []
        for v in batch:
            if s2_fda.recall_of(v).get("recall_number", "").upper() in wanted:
                matched.append(v)
        cursor = data.get("next_cursor")
        if not cursor or not batch:
            break
    if not matched:
        return None
    firm = s2_fda.recall_of(matched[0])["firm"]
    cc_rows = atlas.company_countries([firm]) if firm else []
    cc = next((r for r in cc_rows if r.get("name_norm") == s2_fda.norm_org(firm)), None)
    return detect_fda_recall_urgent(matched, country_row=cc, as_of_cst=as_of, rule=rule)


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="当天急事首批三类单源（只读预演 CLI）")
    ap.add_argument("--dry-run", action="store_true", help="只读预演模式（零写正式库）")
    ap.add_argument("--coverage", action="store_true", help="打印急事覆盖状态面板（含等来源类）")
    ap.add_argument("--trial", help="按 NCT 编号只读回放试验暂停/终止急事")
    ap.add_argument("--crl", help="按 FDA 申请号数字只读回放完整回应函急事")
    ap.add_argument("--date", help="搭配 --crl 指定信函日期 YYYY-MM-DD")
    ap.add_argument("--recall", help="按 FDA 召回编号（逗号分隔）只读回放召回急事")
    ap.add_argument("--as-of", help="观察基准日（北京时间 YYYY-MM-DD）")
    return ap


def main(argv=None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)
    rule = rules()
    if args.coverage:
        print(json.dumps({"dry_run": True, "coverage": coverage_panel(rule)}, ensure_ascii=False))
        return 0
    if not args.dry_run:
        msg = {"error": "dry_run_required", "message": "阶段 2 波次 1 仅开放 --dry-run 只读模式"}
        print(json.dumps(msg, ensure_ascii=False))
        return 2
    as_of = beijing_date(args.as_of) or today_beijing()
    from bioradar.adapters.atlas import Atlas
    from bioradar.adapters.fabric import Fabric
    from bioradar.config import settings

    cfg = settings()
    fabric, atlas = Fabric(cfg), Atlas(cfg)
    alert = None
    if args.trial:
        alert = _cli_dry_run_trial(fabric, atlas, args.trial, as_of, rule)
    elif args.crl:
        alert = _cli_dry_run_crl(fabric, atlas, args.crl, args.date, as_of, rule)
    elif args.recall:
        alert = _cli_dry_run_recall(fabric, atlas, args.recall.split(","), as_of, rule)
    else:
        ap.print_usage()
        return 2
    out = {
        "dry_run": True,
        "as_of_cst": as_of.isoformat(),
        "alert": alert,
        "monitor_event": to_monitor_event(alert) if alert else None,
    }
    print(json.dumps(out, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # 异常脱敏铁律：绝不打印连接串、Token、口令或环境变量
        code = getattr(exc, "code", None)
        payload = {"error": type(exc).__name__, **({"code": str(code)[:40]} if code else {})}
        print(json.dumps(payload, ensure_ascii=False))
        sys.exit(1)
