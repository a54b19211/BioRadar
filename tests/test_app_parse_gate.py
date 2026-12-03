"""Unit tests for BioRadar app.py PDF parse quality gate egress redaction.

Covers:
  1. 27-type analyses (draft/claims cite unpassed fda_crl): redact() withholds report & shows
     Chinese notice + original_path, redact_summaries() batches without N+1, /export returns 403,
     followup does not inherit parent, topic summary is withheld, child analysis inherits hold.
  2. 146-type analyses (evidence holds unpassed fda_crl, draft/claims uncited) + 173-type /evidence/{ref}:
     /evidence/{crl_ref} redacts local text & keeps original_path/url, same-analysis non-PDF evidence
     stays readable, non-PDF draft stays readable & exportable with fda_crl material masked.
  3. Auto-recovery when fda_crl version passes parse-gate (status == "过门"), plus TTL cache behavior.
  4. Fail-closed + exception redaction on parse-gate HTTP 503 / ConnectError (never cached), with
     zero interference to pure non-PDF analyses.
  5. Public 9997 allowlist & public endpoints remain unaffected; PDF attachments (#attachment=*.pdf)
     are gated consistently.
"""

import json
import logging
from pathlib import Path

import httpx
import pytest
from fabric_receipts import sources_receipt
from sqlalchemy import select
from test_access import admin_client

from bioradar import app as api_module
from bioradar import db
from bioradar.adapters.fabric import Fabric
from bioradar.config import settings
from bioradar.research import analyses, parse_gate

VID_CRL = "46c22766a3a83de3d8be94f14ab430a0a18205fa19ac0f9fb6fd5647f80ba724"
VID_CRL_2 = "6c5e023047cef93b017a0681a41d90bda82d471acf1669d2ad1175e752355826"
VID_EPMC = "1111111111111111111111111111111111111111111111111111111111111111"
VID_ATT = "2222222222222222222222222222222222222222222222222222222222222222"
CRL_URL = "https://www.accessdata.fda.gov/letters/CRL_TEST.pdf"
ORIG_PATH = parse_gate.original_path(VID_CRL)


@pytest.fixture()
def gate_env(monkeypatch):
    """Patch app.Fabric with a controllable in-memory sources + parse-gate mock."""
    state = {
        "readable": ["europe_pmc", "clinicaltrials", "fda_crl", "hkex"],
        "versions": {
            VID_CRL: {"status": "暂缓", "doc_kind": "FDA完整回应函"},
            VID_CRL_2: {"status": "暂缓", "doc_kind": "FDA完整回应函"},
            VID_ATT: {"status": "暂缓", "doc_kind": "港交所公告"},
        },
        "error": None,
        "gate_calls": [],
    }

    def handler(request: httpx.Request):
        if request.url.path == "/api/fabric/sources":
            return httpx.Response(200, json=sources_receipt(state["readable"]))
        if request.url.path == "/api/fabric/parse-gate":
            vids = request.url.params.get_list("version_ids")
            state["gate_calls"].append(vids)
            if state["error"] == "http_503":
                return httpx.Response(
                    503,
                    text="upstream fail Bearer dummy_secret_placeholder postgresql://u:dummy@h/db",
                )
            if state["error"] == "connect":
                raise httpx.ConnectError("cannot reach http://u:dummy_secret_placeholder@127.0.0.1:18511")
            versions = {v: state["versions"][v] for v in vids if v in state["versions"]}
            return httpx.Response(200, json={"rules": "pdfgate.v3-20261203", "versions": versions})
        return httpx.Response(404)

    class MockFabric(Fabric):
        def __init__(self, s=None):
            cfg = (s or settings()).model_copy(
                update={
                    "fabric_url": "http://fabric.invalid",
                    "fabric_read_token": "dummy_secret_placeholder",
                }
            )
            client = httpx.Client(base_url="http://fabric.invalid", transport=httpx.MockTransport(handler))
            super().__init__(cfg, client=client)

    monkeypatch.setattr(api_module, "Fabric", MockFabric)
    monkeypatch.setattr(api_module, "_readable", {"at": None, "sources": None, "caps": None})
    monkeypatch.setattr(api_module, "_parse_gate_cache", {})
    return state


def _seed_analysis(
    *,
    question: str,
    draft: str,
    evidences: list[dict],
    claims: list[dict] | None = None,
    judgments: list[dict] | None = None,
    facts: list[dict] | None = None,
    parent_id: str | None = None,
    with_topic: bool = False,
) -> tuple[str, str | None]:
    row = analyses.create(question=question, direction="pipeline", is_demo=False, enqueue=False)
    topic_id = None
    with db.session() as s:
        a = s.get(db.Analysis, row.id)
        a.state = "completed"
        a.parent_id = parent_id
        a.progress = {
            "actions": [],
            "facts": facts or [],
            "checks": [],
            "queries": [],
            "notes": [{"code": "n1", "stage": "read", "detail": "未过门敏感备注"}],
        }
        a.result = {
            "report_status": "REVIEW",
            "publishable": False,
            "hold": "biocheck_review",
            "hold_reason": "biocheck_review",
            "draft": draft,
            "review": {"claims": claims or []},
            "assessment": {
                "alert": "important",
                "judgments": judgments
                or [
                    {
                        "question": "核心判断",
                        "conclusion": "结论含敏感正文",
                        "confidence": "possible",
                        "credibility": "medium",
                        "consequence": "medium",
                        "priority": "medium",
                        "grounds": ["E1"],
                        "unproven": "待核",
                    }
                ],
            },
            "checks": [],
            "computations": [],
            "mechanism": {"status": "completed", "overall": "机制评价正文"},
            "notes": [{"code": "n2", "stage": "write", "detail": "结果备注"}],
            "usage": {"llm_calls": 1, "requests": 1, "tokens": 100},
        }
        for ev in evidences:
            s.add(
                db.Evidence(
                    analysis_id=row.id,
                    ref=ev["ref"],
                    source=ev["source"],
                    record_id=ev["record_id"],
                    version_id=ev["version_id"],
                    title=ev["title"],
                    text=ev["text"],
                    published_at="2026-11-20",
                    available_at="2026-11-27T14:16:00Z",
                    material_kind="document",
                    verified=True,
                    meta={"url": ev.get("url")},
                )
            )
        if with_topic:
            now = db.now()
            t = db.Topic(
                workspace_id=settings().workspace_id,
                title="专题标题",
                direction="pipeline",
                is_demo=False,
                first_seen_at=now,
                last_activity_at=now,
                last_analysis_id=row.id,
                summary="包含未过门CRL内容的专题摘要",
            )
            s.add(t)
            s.flush()
            topic_id = t.id
    return row.id, topic_id


def _epmc_ev(ref="E1"):
    return {
        "ref": ref,
        "source": "europe_pmc",
        "record_id": "PMC123456",
        "version_id": VID_EPMC,
        "title": "Europe PMC 公开论文标题",
        "text": "Europe PMC 论文正文内容",
        "url": "https://europepmc.org/article/PMC/PMC123456",
    }


def _crl_ev(ref="E2", vid=VID_CRL, url=CRL_URL):
    return {
        "ref": ref,
        "source": "fda_crl",
        "record_id": "018680-s074_OtherActionLtrs.pdf#0c18c6fdad0e1b0852591e80",
        "version_id": vid,
        "title": "FDA CRL 标题不应裸露",
        "text": "UNPASSED_FDA_CRL_SECRET_BODY_TEXT",
        "url": url,
    }


# ---- 1. 27-type: draft/claims cite unpassed fda_crl ----


def test_cited_unpassed_crl_is_withheld_in_detail_list_topic_and_blocked_from_export(gate_env, monkeypatch):
    monkeypatch.setattr(analyses, "dispatch", lambda analysis_id: None)
    admin = admin_client()
    aid, topic_id = _seed_analysis(
        question="某药物审评进展分析",
        draft="论文显示有效 [E1]，但完整回应函提到生产缺陷 UNPASSED_DRAFT_TEXT [E2]。",
        evidences=[_epmc_ev("E1"), _crl_ev("E2")],
        claims=[{"index": 1, "text": "完整回应函指出缺陷", "citations": ["E2"], "verdict": "insufficient"}],
        judgments=[
            {
                "question": "生产问题",
                "conclusion": "CRL 缺陷结论",
                "confidence": "possible",
                "credibility": "medium",
                "consequence": "high",
                "priority": "high",
                "grounds": ["E2"],
                "unproven": "待核",
            }
        ],
        facts=[
            {
                "id": "F1",
                "ref": "E1",
                "text": "公开论文事实",
                "quote": "公开引文",
                "stance": "supports",
                "checks": [],
            },
            {
                "id": "F2",
                "ref": "E2",
                "text": "未过门CRL摘录事实",
                "quote": "UNPASSED_QUOTE",
                "stance": "limits",
                "checks": [],
            },
        ],
        with_topic=True,
    )
    # Add a review note referencing this analysis
    with db.session() as s:
        uid = s.scalar(select(db.User.id).where(db.User.name == "admin"))
        s.add(db.Review(user_id=uid, action="reject", analysis_id=aid, sentence=1, note="审阅笔记含CRL原文"))

    # Detail: full report withhold + original_path + non-PDF evidence intact
    detail = admin.get(f"/api/analyses/{aid}").json()
    res = detail["result"]
    assert res["draft"] == ""
    assert res["parse_gate_held"] is True
    assert api_module.PDF_GATE_REASON in res["withheld"]
    assert ORIG_PATH in res["withheld"]
    assert res["parse_gate_originals"][0]["original_path"] == ORIG_PATH
    assert res["parse_gate_originals"][0]["url"] == CRL_URL
    assert res["assessment"]["judgments"][0]["conclusion"] == ""
    assert detail["reviews"][0]["note"] == ""

    evs = {e["ref"]: e for e in detail["evidence"]}
    assert evs["E1"]["title"] == "Europe PMC 公开论文标题" and "withheld" not in evs["E1"]
    assert evs["E2"]["title"] == "" and evs["E2"]["parse_gate_held"] is True
    assert api_module.PDF_GATE_REASON in evs["E2"]["withheld"]
    assert evs["E2"]["original_path"] == ORIG_PATH and evs["E2"]["url"] == CRL_URL

    facts = {f["ref"]: f for f in detail["progress"]["facts"]}
    assert facts["E1"]["quote"] == "公开引文"
    assert (
        facts["E2"]["text"] == ""
        and facts["E2"]["quote"] == ""
        and facts["E2"]["withheld"] == api_module.PDF_GATE_REASON
    )

    # /export: hard-blocked HTTP 403
    exp = admin.get(f"/api/analyses/{aid}/export")
    assert exp.status_code == 403
    assert api_module.PDF_GATE_REASON in exp.json()["detail"]
    assert ORIG_PATH in exp.json()["detail"]

    # List (/api/analyses): withheld + parse_gate_held, no leak
    listing = admin.get("/api/analyses").json()
    row_sum = next(x for x in listing if x["id"] == aid)
    assert row_sum["result"]["parse_gate_held"] is True
    assert api_module.PDF_GATE_REASON in row_sum["result"]["withheld"]
    assert row_sum["result"]["assessment"]["judgments"][0]["conclusion"] == ""

    # Reviews list: note cleared
    reviews = admin.get(f"/api/reviews?analysis_id={aid}").json()
    assert reviews[0]["note"] == "" and api_module.PDF_GATE_REASON in reviews[0]["withheld"]

    # Topic summary: withheld when last_analysis_id cites unpassed CRL
    topic = admin.get(f"/api/topics/{topic_id}").json()
    assert topic["summary"] == "" and topic["parse_gate_held"] is True
    assert api_module.PDF_GATE_REASON in topic["withheld"]

    # Followup: must not inherit held parent report; child analysis with parent_id also withheld
    child_resp = admin.post(f"/api/analyses/{aid}/followup", json={"question": "请继续补充分析该适应症"})
    assert child_resp.status_code == 200
    child_id, _ = _seed_analysis(
        question="子轮次继承测试",
        draft="基于上轮草稿继续总结 [E1]。",
        evidences=[_epmc_ev("E1")],
        parent_id=aid,
    )
    child_detail = admin.get(f"/api/analyses/{child_id}").json()
    assert child_detail["result"]["draft"] == "" and child_detail["result"]["parse_gate_held"] is True
    assert admin.get(f"/api/analyses/{child_id}/export").status_code == 403

    # Zero leakage of unpassed CRL text across all exits
    blob = json.dumps([detail, listing, reviews, topic, child_detail], ensure_ascii=False)
    for secret in (
        "UNPASSED_FDA_CRL_SECRET_BODY_TEXT",
        "UNPASSED_DRAFT_TEXT",
        "UNPASSED_QUOTE",
        "FDA CRL 标题不应裸露",
    ):
        assert secret not in blob


# ---- 2. 146-type (uncited fda_crl in evidence) & 173-type /evidence/{ref} ----


def test_uncited_crl_masks_evidence_and_facts_without_breaking_nonpdf_draft_or_export(gate_env):
    admin = admin_client()
    aid, _ = _seed_analysis(
        question="非PDF论文主导的分析",
        draft="仅基于公开论文的结论：方案显著延长生存期 [E1]。",
        evidences=[_epmc_ev("E1"), _crl_ev("E2")],
        claims=[{"index": 1, "text": "方案显著延长生存期", "citations": ["E1"], "verdict": "supported"}],
        facts=[
            {
                "id": "F1",
                "ref": "E1",
                "text": "公开论文事实",
                "quote": "公开引文",
                "stance": "supports",
                "checks": [],
            },
            {
                "id": "F2",
                "ref": "E2",
                "text": "未引用但被摘录的CRL事实",
                "quote": "UNPASSED_FACT_QUOTE",
                "stance": "context",
                "checks": [],
            },
        ],
    )

    # /evidence/E2 (fda_crl): hard-masked text, preserves original_path and url
    ev_crl = admin.get(f"/api/analyses/{aid}/evidence/E2").json()
    assert ev_crl["text"] == "" and ev_crl["title"] == ""
    assert ev_crl["parse_gate_held"] is True
    assert ev_crl["original_path"] == ORIG_PATH and ev_crl["url"] == CRL_URL
    assert api_module.PDF_GATE_REASON in ev_crl["withheld"] and ORIG_PATH in ev_crl["withheld"]

    # /evidence/E1 (same analysis, europe_pmc): fully readable
    ev_epmc = admin.get(f"/api/analyses/{aid}/evidence/E1").json()
    assert ev_epmc["text"] == "Europe PMC 论文正文内容" and "withheld" not in ev_epmc

    # Detail: non-PDF draft remains readable, while E2 evidence & E2 fact are redacted
    detail = admin.get(f"/api/analyses/{aid}").json()
    assert "方案显著延长生存期 [E1]" in detail["result"]["draft"]
    assert "withheld" not in detail["result"]
    evs = {e["ref"]: e for e in detail["evidence"]}
    assert (
        evs["E2"]["title"] == ""
        and evs["E2"]["parse_gate_held"] is True
        and evs["E2"]["original_path"] == ORIG_PATH
    )
    facts = {f["ref"]: f for f in detail["progress"]["facts"]}
    assert facts["E2"]["text"] == "" and facts["E2"]["quote"] == ""
    assert "UNPASSED_FACT_QUOTE" not in json.dumps(detail, ensure_ascii=False)

    # /export: HTTP 200 for uncited non-PDF draft, with E2 masked in Materials section
    exp = admin.get(f"/api/analyses/{aid}/export")
    assert exp.status_code == 200
    assert "方案显著延长生存期 [E1]" in exp.text
    assert api_module.PDF_GATE_REASON in exp.text and ORIG_PATH in exp.text
    assert "FDA CRL 标题不应裸露" not in exp.text and "UNPASSED_FDA_CRL_SECRET_BODY_TEXT" not in exp.text


# ---- 3. Auto-recovery when passed + TTL cache & batching (no N+1) ----


def test_passed_crl_recovers_read_and_export_and_batch_caches_without_n_plus_1(gate_env):
    admin = admin_client()
    a1, _ = _seed_analysis(
        question="列表批量测试一", draft="引用 [E2]。", evidences=[_epmc_ev("E1"), _crl_ev("E2", vid=VID_CRL)]
    )
    a2, _ = _seed_analysis(
        question="列表批量测试二",
        draft="引用 [E2]。",
        evidences=[_epmc_ev("E1"), _crl_ev("E2", vid=VID_CRL_2)],
    )

    # Listing two analyses triggers at most ONE batched /parse-gate call (not 2)
    gate_env["gate_calls"].clear()
    listing = admin.get("/api/analyses").json()
    assert len(gate_env["gate_calls"]) == 1
    assert set(gate_env["gate_calls"][0]) == {VID_CRL, VID_CRL_2}
    assert all(x["result"].get("parse_gate_held") is True for x in listing if x["id"] in {a1, a2})

    # Second call within TTL hits cache -> 0 new /parse-gate requests
    admin.get(f"/api/analyses/{a1}")
    admin.get(f"/api/analyses/{a1}/evidence/E2")
    assert len(gate_env["gate_calls"]) == 1

    # Flip VID_CRL to "过门" and expire TTL -> automatic full recovery
    gate_env["versions"][VID_CRL] = {"status": "过门", "doc_kind": "FDA完整回应函"}
    for vid, (ts, val) in list(api_module._parse_gate_cache.items()):
        api_module._parse_gate_cache[vid] = (ts - api_module.PARSE_GATE_SECONDS - 1, val)

    detail = admin.get(f"/api/analyses/{a1}").json()
    assert "withheld" not in detail["result"] and detail["result"]["draft"] == "引用 [E2]。"
    ev = admin.get(f"/api/analyses/{a1}/evidence/E2").json()
    assert ev["text"] == "UNPASSED_FDA_CRL_SECRET_BODY_TEXT" and "withheld" not in ev
    exp = admin.get(f"/api/analyses/{a1}/export")
    assert exp.status_code == 200 and "引用 [E2]。" in exp.text


# ---- 4. Fail-closed + exception redaction + zero impact on non-PDF analyses ----


@pytest.mark.parametrize("err_kind", ["http_503", "connect"])
def test_parse_gate_failure_fails_closed_redacts_secrets_and_spares_nonpdf(gate_env, err_kind, caplog):
    admin = admin_client()
    crl_id, _ = _seed_analysis(
        question="故障降级CRL测试", draft="引用 [E2]。", evidences=[_epmc_ev("E1"), _crl_ev("E2")]
    )
    nonpdf_id, _ = _seed_analysis(
        question="纯非PDF正常分析", draft="论文结论正常 [E1]。", evidences=[_epmc_ev("E1")]
    )

    gate_env["error"] = err_kind
    gate_env["gate_calls"].clear()

    # Pure non-PDF analysis makes ZERO /parse-gate calls and works 100% normally
    nonpdf_detail = admin.get(f"/api/analyses/{nonpdf_id}").json()
    assert (
        nonpdf_detail["result"]["draft"] == "论文结论正常 [E1]。"
        and "withheld" not in nonpdf_detail["result"]
    )
    assert admin.get(f"/api/analyses/{nonpdf_id}/evidence/E1").json()["text"] == "Europe PMC 论文正文内容"
    assert admin.get(f"/api/analyses/{nonpdf_id}/export").status_code == 200
    assert gate_env["gate_calls"] == []

    # PDF analysis fails closed & redacts all credentials/DSNs from response & logs
    with caplog.at_level(logging.WARNING, logger="bioradar"):
        crl_detail = admin.get(f"/api/analyses/{crl_id}").json()
        crl_ev = admin.get(f"/api/analyses/{crl_id}/evidence/E2").json()
        crl_exp = admin.get(f"/api/analyses/{crl_id}/export")

    assert crl_detail["result"]["draft"] == "" and crl_detail["result"]["parse_gate_held"] is True
    assert crl_ev["text"] == "" and crl_ev["parse_gate_held"] is True
    assert crl_exp.status_code == 403

    combined = json.dumps([crl_detail, crl_ev, crl_exp.json()], ensure_ascii=False) + "\n" + caplog.text
    for forbidden in ("dummy_secret_placeholder", "postgresql://", "Bearer "):
        assert forbidden not in combined

    # Failure was NOT cached: once service recovers with "过门", immediate next call succeeds
    gate_env["error"] = None
    gate_env["versions"][VID_CRL] = {"status": "过门", "doc_kind": "FDA完整回应函"}
    assert (
        admin.get(f"/api/analyses/{crl_id}/evidence/E2").json()["text"] == "UNPASSED_FDA_CRL_SECRET_BODY_TEXT"
    )


# ---- 5. PDF attachment gating & public 9997 allowlist isolation ----


def test_pdf_attachment_is_gated_and_public_endpoints_stay_untouched(gate_env):
    admin = admin_client()
    att_ev = {
        "ref": "E2",
        "source": "hkex",
        "record_id": "P1#attachment=annual_report.pdf",
        "version_id": VID_ATT,
        "title": "港交所PDF附件标题",
        "text": "UNPASSED_HKEX_PDF_BODY",
        "url": None,
    }
    aid, _ = _seed_analysis(
        question="港交所附件测试", draft="公告披露 [E2]。", evidences=[_epmc_ev("E1"), att_ev]
    )

    assert admin.get(f"/api/analyses/{aid}/evidence/E2").json()["text"] == ""
    assert admin.get(f"/api/analyses/{aid}/export").status_code == 403

    # Public routes & allowlist remain unaffected
    assert admin.get("/health").status_code == 200
    assert admin.get("/api/vocab").status_code == 200
    allowlist = json.loads(
        (Path(__file__).resolve().parents[1] / "ops" / "public9997" / "allowlist.json").read_text("utf-8")
    )
    allow_paths = [e["path"] for e in allowlist if isinstance(e, dict) and "path" in e]
    assert not any(p.startswith("/api/analyses") for p in allow_paths)
