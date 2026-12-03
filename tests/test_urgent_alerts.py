"""Unit tests for Stage 2 Wave 1 A3: urgent alerts (3 single-source types, 2 gates, PDF gate, redaction)."""

import json
import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

from bioradar.research import parse_gate, urgent_alerts


def _trial_ver(
    nct="NCT06394492",
    *,
    vid="v2",
    status="TERMINATED",
    sponsor="Suzhou Suncadia Biopharmaceuticals Co., Ltd.",
    updated="2026-12-01",
    seen="2026-12-01T14:55:27Z",
):
    return {
        "source_id": "clinicaltrials",
        "source_record_id": nct,
        "version_id": vid,
        "source_updated_at": {"value": updated},
        "first_seen_at": seen,
        "source_url": f"https://clinicaltrials.gov/study/{nct}",
        "facts": {
            "status": status,
            "phase": ["PHASE3"],
            "lead_sponsor": {"name": sponsor, "class": "INDUSTRY"},
        },
    }


def _crl_ver(
    rec_id="CRL_NDA219846_20251023.pdf#1",
    *,
    vid="vid_crl_1",
    company="Shanghai Auzone Biological Technology Co., Ltd.",
    apps=None,
    letter_date="2025-10-23",
    seen="2026-11-27T14:16:09Z",
    text="SECRET UNVERIFIED PDF OCR BODY SHOULD NEVER BE READ",
    gate=None,
):
    out = {
        "source_id": "fda_crl",
        "source_record_id": rec_id,
        "version_id": vid,
        "first_seen_at": seen,
        "source_published_at": {"value": letter_date},
        "source_url": "https://open.fda.gov/crl/219846",
        "facts": {
            "company_name": company,
            "application_numbers": apps or ["NDA 219846"],
            "letter_date": letter_date,
            "letter_type": "COMPLETE RESPONSE",
            "file_name": "CRL_NDA219846_20251023.pdf",
            "text": text,
        },
    }
    if gate is not None:
        out["parse_gate"] = gate
    return out


def _recall_ver(
    rnum="D-0453-2025",
    *,
    vid="vid_rec_1",
    rec_id="rec_1",
    firm="Verified Pharma Co., Ltd.",
    country="China",
    city="Shanghai",
    cls="Class I",
    publish_date="2025-06-04",
    seen="2026-11-27T14:16:31Z",
    product="Drug A Injection 10mg",
):
    return {
        "source_id": "fda_api_enforcement",
        "source_record_id": rec_id,
        "version_id": vid,
        "first_seen_at": seen,
        "facts": {
            "structured": {"publish_date": publish_date, "manufacturer": firm, "title": product},
            "extra": {
                "recalling_firm": firm,
                "country": country,
                "city": city,
                "state": "",
                "recall_class": cls,
                "reason_for_recall": "Lack of Assurance of Sterility",
                "product_description": product,
                "event_id": "EV999",
                "recall_number": rnum,
                "status": "Ongoing",
            },
        },
    }


def _cc(country="CN", method="sponsor_table", state="confirmed"):
    return {"country": country, "method": method, "review_state": state}


# ---------------------------------------------------------------- Type 1: Trial suspended / terminated


def test_trial_two_version_stop_splits_urgent_new_vs_backfill_old_and_keeps_month_precision():
    ver = _trial_ver()
    diff = {
        "from_version_id": "v1",
        "changes": [
            {
                "field": "status",
                "material": True,
                "old_value": {"present": True, "value": "RECRUITING"},
                "new_value": {"present": True, "value": "TERMINATED"},
            },
            {
                "field": "primary_completion_date",
                "material": True,
                "old_value": {"present": True, "value": "2026-08"},
                "new_value": {"present": True, "value": "2028-08-15"},
            },
        ],
    }
    a_new = urgent_alerts.detect_trial_urgent(ver, diff=diff, country_row=_cc(), as_of_cst=date(2026, 12, 1))
    assert a_new["emitted"] is True and a_new["delivery_kind"] == "urgent_new"
    assert a_new["observation_mode"] == "two_version_diff" and a_new["from_version_id"] == "v1"
    assert a_new["affected_count"] == 1
    assert a_new["affected_objects"][0]["object_id"] == "trial:nct:NCT06394492"
    assert "旧版只精确到月" in a_new["fact_sentence"] and "天" not in a_new["fact_sentence"]
    assert "不等于机制失败" in a_new["disclaimer"]

    a_old = urgent_alerts.detect_trial_urgent(
        ver, diff=diff, country_row=_cc(), as_of_cst=date(2026, 12, 3)
    )
    assert a_old["emitted"] is True and a_old["delivery_kind"] == "backfill_old"
    assert "补到" in a_old["late_arrival_note"]

    # Unchanged status in a two-version diff produces no urgent alert
    same_diff = {
        "from_version_id": "v1",
        "changes": [
            {
                "field": "status",
                "material": True,
                "old_value": {"present": True, "value": "TERMINATED"},
                "new_value": {"present": True, "value": "TERMINATED"},
            }
        ],
    }
    assert (
        urgent_alerts.detect_trial_urgent(ver, diff=same_diff, country_row=_cc(), as_of_cst=date(2026, 12, 1))
        is None
    )


def test_trial_first_observation_zh_status_and_personal_sponsor_redaction():
    ver = _trial_ver(
        nct="NCT09999999",
        status="暂停",
        sponsor="Dr. John Smith, john.smith@example.com 13800138000",
        updated="2026-12-03",
    )
    alert = urgent_alerts.detect_trial_urgent(ver, diff={}, country_row=None, as_of_cst=date(2026, 12, 3))
    assert alert["observation_mode"] == "first_observation"
    assert alert["emitted"] is False and alert["gate_status"] == "held_unverified_org"
    assert alert["org_name"] == "个人研究者（已脱敏）"
    blob = json.dumps(alert, ensure_ascii=False)
    assert "John Smith" not in blob and "john.smith@" not in blob and "13800138000" not in blob


# ---------------------------------------------------------------- Type 2: FDA CRL + PDF gate + org gate


def test_fda_crl_enforces_pdf_parse_gate_and_org_verification():
    ver_c2 = _crl_ver(gate={"status": "暂缓", "reason": "正文没过门"})
    # Verified China org (C2 Shanghai Auzone) -> emitted, parse_gate_held=True, 0 text read, 0 LLM calls
    a_ok = urgent_alerts.detect_fda_crl_urgent(
        ver_c2, country_row=_cc(), as_of_cst=date(2025, 10, 23)
    )
    assert a_ok["emitted"] is True and a_ok["delivery_kind"] == "urgent_new"
    assert a_ok["parse_gate_held"] is True and a_ok["llm_calls"] == 0
    assert a_ok["parse_gate_note"] == parse_gate.CRL_HELD_NOTE
    assert a_ok["original_path"] == "/api/fabric/versions/vid_crl_1/original"
    assert "SECRET UNVERIFIED PDF OCR BODY" not in json.dumps(a_ok, ensure_ascii=False)
    assert a_ok["m1_metadata"]["application_numbers"] == ["NDA 219846"]

    # When parse_gate passes in future, body_extraction_eligible unlocks while still 0 LLM in alert layer
    a_pass = urgent_alerts.detect_fda_crl_urgent(
        _crl_ver(gate={"status": "过门"}), country_row=_cc(), as_of_cst=date(2025, 10, 23)
    )
    assert a_pass["parse_gate_held"] is False and a_pass["body_extraction_eligible"] is True

    # Unverified model/pending org (C1 Hengrui) -> hard blocked by held_unverified_org
    ver_c1 = _crl_ver(
        rec_id="CRL_BLA761308_20260709",
        vid="vid_c1",
        company="Jiangsu Hengrui Pharmaceuticals Co., Ltd.",
        apps=["BLA 761308"],
        letter_date="2026-07-09",
        gate={"status": "暂缓"},
    )
    a_held = urgent_alerts.detect_fda_crl_urgent(
        ver_c1, country_row=_cc(country="CN", method="model", state="pending"), as_of_cst=date(2026, 7, 9)
    )
    assert a_held["emitted"] is False and a_held["gate_status"] == "held_unverified_org"
    assert "待人核" in a_held["gate_reason"]

    # Foreign org (US/SE) is out of scope -> None
    assert urgent_alerts.detect_fda_crl_urgent(
        ver_c1, country_row=_cc(country="US", method="model", state=None), as_of_cst=date(2026, 7, 9)
    ) is None


def test_fda_crl_parse_gate_error_is_fail_closed_and_redacted():
    class BrokenFabric:
        def parse_gate(self, vids):
            raise RuntimeError("postgresql://u:placeholder_pw@127.0.0.1:5432/db bearer fake_tok_xyz")

    ver = _crl_ver()  # no embedded parse_gate mark -> queries fabric and fails closed
    alert = urgent_alerts.detect_fda_crl_urgent(
        ver, country_row=_cc(), as_of_cst=date(2025, 10, 23), fabric=BrokenFabric()
    )
    assert alert["parse_gate_held"] is True
    blob = json.dumps(alert, ensure_ascii=False)
    assert "placeholder_pw" not in blob and "fake_tok_xyz" not in blob and "RuntimeError" in blob


# ---------------------------------------------------------------- Type 3: FDA Recall + Taiwan + leads


def test_fda_recall_folds_rows_isolates_same_factory_leads_and_separates_taiwan():
    rows = [
        _recall_ver("D-0244-2023", vid="v1", rec_id="r1", product="Lot A"),
        _recall_ver("D-0245-2023", vid="v2", rec_id="r2", product="Lot B"),
    ]
    leads = [{"object_id": "product:cn:H999", "label": "同厂其他品种片剂"}]
    a_ok = urgent_alerts.detect_fda_recall_urgent(
        rows, country_row=_cc(), as_of_cst=date(2025, 6, 4), same_factory_leads=leads
    )
    assert a_ok["emitted"] is True and a_ok["folded_count"] == 2
    assert a_ok["affected_count"] == 2  # same-factory lead MUST NOT inflate affected_count
    assert len(a_ok["related_leads"]) == 1 and a_ok["related_leads"][0]["result_nature"] == "lead"
    assert "同厂其他品种片剂" not in a_ok["fact_sentence"]

    # Unverified firm (model/pending) -> held_unverified_org
    a_unv = urgent_alerts.detect_fda_recall_urgent(
        rows, country_row=_cc(method="model", state="pending"), as_of_cst=date(2025, 6, 4)
    )
    assert a_unv["emitted"] is False and a_unv["gate_status"] == "held_unverified_org"

    # Taiwan Class I recall -> separate, never emitted as urgent
    tw_rows = [
        _recall_ver("D-0743-2026", vid="vtw1", rec_id="rtw1", firm="Sunny Pharmtech Inc.", country="Taiwan",
                    city="Taoyuan City", publish_date="2026-08-12"),
        _recall_ver("D-0744-2026", vid="vtw2", rec_id="rtw2", firm="Sunny Pharmtech Inc.", country="Taiwan",
                    city="Taoyuan City", publish_date="2026-08-12"),
    ]
    a_tw = urgent_alerts.detect_fda_recall_urgent(tw_rows, as_of_cst=date(2026, 8, 12))
    assert a_tw["emitted"] is False and a_tw["gate_status"] == "taiwan_separate" and a_tw["folded_count"] == 2

    # China non-Jiangsu Class II -> below urgent level
    c2_non_js = [
        _recall_ver("D-0379-2026", vid="v2c", rec_id="r2c", firm="Harbin Biotech Co., Ltd.", country="China",
                    city="Haerbin", cls="Class II", publish_date="2026-03-11")
    ]
    a_low = urgent_alerts.detect_fda_recall_urgent(
        c2_non_js, country_row=_cc(), as_of_cst=date(2026, 3, 11)
    )
    assert a_low["emitted"] is False and a_low["gate_status"] == "below_urgent_level"

    # China Jiangsu Class II (Wuxi) with verified org -> urgent emitted
    c2_js = [
        _recall_ver("D-0247-2025", vid="vjs", rec_id="rjs", firm="Wuxi Pharma Co., Ltd.", country="China",
                    city="Wuxi", cls="Class II", publish_date="2025-03-05")
    ]
    a_js = urgent_alerts.detect_fda_recall_urgent(
        c2_js, country_row=_cc(), as_of_cst=date(2025, 3, 5)
    )
    assert a_js["emitted"] is True and a_js["delivery_kind"] == "urgent_new"


# ---------------------------------------------------------------- Handoff b, coverage panel, clock, CLI


def test_monitor_event_batch_split_coverage_panel_and_no_clock(monkeypatch):
    class NoClock(datetime):
        @classmethod
        def now(cls, tz=None):
            raise AssertionError("detectors must not read wall clock")

    monkeypatch.setattr(urgent_alerts, "datetime", NoClock)
    a_new = urgent_alerts.detect_trial_urgent(_trial_ver(), country_row=_cc(), as_of_cst=date(2026, 12, 1))
    a_old = urgent_alerts.detect_fda_crl_urgent(
        _crl_ver(gate={"status": "暂缓"}), country_row=_cc(), as_of_cst=date(2026, 12, 1)
    )
    a_unv = urgent_alerts.detect_fda_crl_urgent(
        _crl_ver(vid="v_u", gate={"status": "暂缓"}),
        country_row=_cc(method="model", state="pending"),
        as_of_cst=date(2026, 12, 1),
    )

    ev = urgent_alerts.to_monitor_event(a_new)
    required = {
        "event_id", "object_id", "object_layer", "actor_role", "category_tags", "source",
        "source_record_id", "version_id", "disclosed_date_cst", "collected_at", "late_arrival_note",
        "provenance", "original_path", "parse_gate_held", "result_nature",
    }
    assert required <= set(ev.keys()) and ev["result_nature"] == "fact"
    assert ev["event_id"] == urgent_alerts.to_monitor_event(a_new)["event_id"]  # idempotent

    batch = urgent_alerts.evaluate_batch([a_new, a_old, a_unv], as_of_cst=date(2026, 12, 1))
    assert len(batch["urgent_new"]) == 1 and len(batch["backfill_old"]) == 1
    assert len(batch["held_unverified_org"]) == 1
    no_src = [c for c in batch["coverage"] if c["status"] == "no_source"]
    assert len(no_src) >= 3
    assert all(c["status_label"] == "等来源" and c["can_claim_zero"] is False for c in no_src)


def test_cli_coverage_and_dry_run_guard_and_redacted_error(capsys):
    assert urgent_alerts.main(["--coverage"]) == 0
    cov = json.loads(capsys.readouterr().out)
    assert cov["dry_run"] is True and len(cov["coverage"]) == 6

    assert urgent_alerts.main(["--trial", "NCT06394492"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "dry_run_required"

    # Rejected review_state must NEVER pass org verification even if method=="reviewed"
    rej = urgent_alerts.check_org_verification(
        "Demo Pharma Co., Ltd.", country_row=_cc(method="reviewed", state="rejected")
    )
    assert rej["verified"] is False and rej["gate_status"] == urgent_alerts.GATE_UNVERIFIED_ORG

    # Subprocess smoke test: explicit repo-local PYTHONPATH ensures isolated clone tests its own code
    sub_env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "services")}
    proc = subprocess.run(
        [sys.executable, "-m", "bioradar.research.urgent_alerts", "--coverage"],
        capture_output=True,
        text=True,
        check=False,
        env=sub_env,
    )
    assert proc.returncode == 0 and "no_source" in proc.stdout
