"""Unit tests for Line-1 PDF parse quality gate ingress guard.

Covers:
  1. Fabric.parse_gate() batching (<=100), caching, deduplication, fail-closed, and error redaction.
  2. Fabric.attach_clean_text() & attach_attachment_text() blocking projection-text fallback on held PDFs,
     while keeping non-PDF sources untouched.
  3. Fabric.part_texts() & reread() blocking unpassed PDF parts (both clean_text and projection_text).
  4. s2_fda_cards.write_card() freezing m2/LLM/f2-f4 for unpassed fda_crl (keeping m1 + original path)
     and resuming automatically when a version passes the gate.
  5. s2_fda.header_of() & crl_signal() safely skipping facts.text[:600] when unpassed.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
from fabric_receipts import capabilities_of
from test_insight_s2 import Conf, model, remember  # noqa: F401
from test_insight_s2_fda import (
    BOOK,
    LETTER_TEXT,
    REASON_1,
    REASON_2,
    crl,
    recall,
    stored_fda,
    with_reasons,
)

from bioradar.adapters.fabric import UNCLEANED, Fabric, FabricError, document
from bioradar.config import settings
from bioradar.material import Material, MaterialError, reread
from bioradar.research import cards, parse_gate, s2, s2_fda, s2_fda_cards

RULE = s2.rules()


def _mock_fabric(handler, *, token="dummy-read-token-placeholder"):
    cfg = settings().model_copy(update={"fabric_url": "http://fabric.invalid", "fabric_read_token": token})
    client = httpx.Client(base_url="http://fabric.invalid", transport=httpx.MockTransport(handler))
    return Fabric(cfg, client=client)


def _fda_crl_record(vid="a" * 64, *, text="RAW UNVERIFIED OCR LETTER BODY"):
    return {
        "source_id": "fda_crl",
        "source_record_id": "018680-s074_OtherActionLtrs.pdf#deadbeef",
        "version_id": vid,
        "raw_sha256": "r" * 64,
        "is_demo": False,
        "first_seen_at": "2026-12-02T01:00:00+00:00",
        "record_kind": "document",
        "title": "Demo CRL",
        "clean_text": text,
        "parser_version": "openfda_crl.v1",
        "facts": {"company_name": "Demo Pharma", "text": text},
    }


def _trial_record(vid="b" * 64, *, text="Clinical trial projection summary."):
    return {
        "source_id": "clinicaltrials",
        "source_record_id": "NCT09999999",
        "version_id": vid,
        "raw_sha256": "r" * 64,
        "is_demo": False,
        "first_seen_at": "2026-12-02T01:00:00+00:00",
        "record_kind": "trial",
        "title": "Demo Trial",
        "clean_text": text,
        "parser_version": "ctgov.v1",
        "facts": {"status": "RECRUITING"},
    }


# ---- 1. Fabric.parse_gate(): batching, cache, dedup, fail-closed, error redaction ----


def test_parse_gate_summary_and_batched_cached_queries():
    calls = []

    def handler(request: httpx.Request):
        assert request.url.path == "/api/fabric/parse-gate"
        vids = request.url.params.get_list("version_ids")
        calls.append(vids)
        if not vids:
            return httpx.Response(
                200, json={"rules": "pdfgate.v3-20261203", "cells": [{"doc_kind": "FDA完整回应函"}]}
            )
        versions = {
            vid: {"status": "过门" if vid.endswith("0") else "暂缓", "doc_kind": "FDA完整回应函"}
            for vid in vids
            if not vid.startswith("nonpdf")
        }
        return httpx.Response(200, json={"rules": "pdfgate.v3-20261203", "versions": versions})

    fabric = _mock_fabric(handler)
    summary = fabric.parse_gate()
    assert summary["rules"] == "pdfgate.v3-20261203" and calls == [[]]

    ids = [f"v{i:03d}" for i in range(230)] + ["v001", "", "nonpdf_1"]
    resp = fabric.parse_gate(ids)
    assert [len(batch) for batch in calls[1:]] == [100, 100, 31]
    assert resp["rules"] == "pdfgate.v3-20261203"
    assert resp["versions"]["v000"]["status"] == "过门"
    assert resp["versions"]["v001"]["status"] == "暂缓"
    assert "nonpdf_1" not in resp["versions"]

    # Cached hits send zero additional HTTP requests
    before = len(calls)
    again = fabric.parse_gate(["v000", "v001", "nonpdf_1"])
    assert len(calls) == before
    assert again["versions"]["v000"]["status"] == "过门" and "nonpdf_1" not in again["versions"]

    # use_cache=False forces a fresh query
    fabric.parse_gate(["v000"], use_cache=False)
    assert len(calls) == before + 1


def test_parse_gate_redacts_errors_and_fails_closed():
    secret_token = "dummy_secret_placeholder_xyz987"

    def err_http(_request):
        return httpx.Response(502, text=f"upstream failed with Bearer {secret_token} at postgresql://u:dummy@h/db")

    fabric_http = _mock_fabric(err_http, token=secret_token)
    with pytest.raises(FabricError) as exc_info:
        fabric_http.parse_gate(["v1"])
    assert exc_info.value.code == "fabric_http_502"
    assert secret_token not in str(exc_info.value) and "postgresql://" not in str(exc_info.value)

    passed, gate = fabric_http.parse_gate_passed("v1", "fda_crl")
    assert passed is False and gate["status"] == "暂缓"
    assert secret_token not in str(gate)

    def err_connect(_request):
        raise httpx.ConnectError(f"cannot reach http://u:{secret_token}@internal:18511")

    fabric_conn = _mock_fabric(err_connect, token=secret_token)
    with pytest.raises(FabricError) as conn_exc:
        fabric_conn.parse_gate(["v1"])
    assert conn_exc.value.code == "parse_gate_ConnectError"
    assert secret_token not in str(conn_exc.value) and "internal:18511" not in str(conn_exc.value)

    passed2, gate2 = fabric_conn.parse_gate_passed("v1", "fda_crl")
    assert passed2 is False and gate2["status"] == "暂缓"
    assert secret_token not in str(gate2) and "internal:18511" not in str(gate2)

    # Invalid JSON also redacts and fails closed
    fabric_bad_json = _mock_fabric(lambda _req: httpx.Response(200, text=f"not-json-{secret_token}"))
    with pytest.raises(FabricError) as json_exc:
        fabric_bad_json.parse_gate(["v1"])
    assert json_exc.value.code == "parse_gate_invalid_json" and secret_token not in str(json_exc.value)
    passed3, gate3 = fabric_bad_json.parse_gate_passed("v1", "fda_crl")
    assert passed3 is False and secret_token not in str(gate3)

    # Non-PDF sources never call /parse-gate and always pass
    calls = []
    fabric_nonpdf = _mock_fabric(lambda req: calls.append(req) or httpx.Response(500))
    assert fabric_nonpdf.parse_gate_passed("v1", "clinicaltrials") == (True, None)
    assert fabric_nonpdf.parse_gate_passed("v1", "cde_gs") == (True, None)
    assert calls == []


# ---- 2. attach_clean_text() & attach_attachment_text() projection-text isolation ----


def test_attach_clean_text_clears_projection_text_when_held_by_parse_gate():
    vid_held, vid_quality, vid_unavail, vid_ok = "a" * 64, "b" * 64, "c" * 64, "d" * 64

    def handler(request: httpx.Request):
        assert request.url.path == "/api/fabric/clean-text"
        vids = request.url.params.get_list("version_ids")
        versions = {}
        for vid in vids:
            if vid == vid_held:
                versions[vid] = {
                    "state": "held_by_parse_gate",
                    "parse_gate": {"status": "暂缓", "reason": "openfda未核"},
                    "clean": {"processor_version": "p1", "status": "parsed"},
                }
            elif vid == vid_quality:
                versions[vid] = {
                    "state": "processed",
                    "quality": {"level": "隔离", "basis": "parse_gate"},
                    "clean": {"processor_version": "p1", "status": "parsed", "text": "MUST NOT PASS"},
                }
            elif vid == vid_ok:
                versions[vid] = {
                    "state": "processed",
                    "parse_gate": {"status": "过门"},
                    "clean": {"processor_version": "p1", "status": "parsed", "text": "Passed CRL clean body"},
                }
        return httpx.Response(200, json={"versions": versions})

    fabric = _mock_fabric(handler)
    docs = [
        document(_fda_crl_record(vid_held, text="LEAK_HELD")),
        document(_fda_crl_record(vid_quality, text="LEAK_QUALITY")),
        document(_fda_crl_record(vid_unavail, text="LEAK_UNAVAILABLE")),
        document(_fda_crl_record(vid_ok, text="RAW_PROJECTION")),
    ]
    fabric.attach_clean_text(docs, is_demo=False, mode="current", cutoff=datetime.now(UTC).isoformat())

    for d, marker in zip(docs[:3], ("LEAK_HELD", "LEAK_QUALITY", "LEAK_UNAVAILABLE"), strict=True):
        assert d["text"] == "" and d["material"].text == ""
        assert marker not in d["text"] and "MUST NOT PASS" not in d["text"]
        assert d["parse_gate_held"] is True
        assert d["clean_text_state"] == parse_gate.HELD_STATE
        assert d["text_level"] == parse_gate.HELD_STATE

    assert docs[3]["parse_gate_held"] is False
    assert docs[3]["clean_text_state"] == "processed"
    assert docs[3]["text"] == "Passed CRL clean body"


def test_attach_clean_text_keeps_non_pdf_fallback_unchanged():
    def handler(_request):
        return httpx.Response(200, json={"versions": {}})

    fabric = _mock_fabric(handler)
    doc = document(_trial_record())
    fabric.attach_clean_text([doc], is_demo=False, mode="current", cutoff=datetime.now(UTC).isoformat())
    assert doc["parse_gate_held"] is False
    assert doc["text_level"] == "uncleaned_projection"
    assert doc["text"].startswith(UNCLEANED.format(state="unavailable"))
    assert doc["text"].endswith("Clinical trial projection summary.")


def test_attach_attachment_text_clears_held_pdf_attachment():
    vid = "e" * 64

    def handler(request: httpx.Request):
        if request.url.path == "/api/fabric/derived-text":
            return httpx.Response(
                200,
                json={
                    "processor_version": "datafabric.attachment_parse.v1",
                    "versions": {
                        vid: {
                            "state": "held_by_parse_gate",
                            "status": "parsed",
                            "text": "SHOULD BE STRIPPED",
                            "parse_gate": {"status": "暂缓", "reason": "table_unverified"},
                        }
                    },
                },
            )
        return httpx.Response(404)

    fabric = _mock_fabric(handler)
    fabric.caps = capabilities_of("hkex")
    doc = document(
        {
            "source_id": "hkex",
            "source_record_id": "P1#attachment=report.pdf",
            "version_id": vid,
            "raw_sha256": "r" * 64,
            "is_demo": False,
            "first_seen_at": "2026-12-02T01:00:00+00:00",
            "title": "Annual Report",
            "clean_text": "RAW ATTACHMENT PROJECTION",
            "facts": {"role": "attachment", "parent_record_id": "P1"},
        }
    )
    fabric.attach_attachment_text([doc], is_demo=False, mode="current", cutoff=datetime.now(UTC).isoformat())
    assert doc["parse_gate_held"] is True
    assert doc["text"] == "" and doc["material"].text == ""
    assert "SHOULD BE STRIPPED" not in doc["text"] and "RAW ATTACHMENT PROJECTION" not in doc["text"]


# ---- 3. part_texts() & reread() sealing projection_text and clean_text bypasses ----


def test_part_texts_blocks_unpassed_pdf_projection_and_clean_text_and_allows_passed_and_nonpdf():
    v_held, v_passed, v_trial = "1" * 64, "2" * 64, "3" * 64
    requested_paths = []

    def handler(request: httpx.Request):
        requested_paths.append(request.url.path)
        if request.url.path == "/api/fabric/parse-gate":
            return httpx.Response(
                200,
                json={
                    "rules": "pdfgate.v3-20261203",
                    "versions": {
                        v_held: {"status": "暂缓", "doc_kind": "FDA完整回应函"},
                        v_passed: {"status": "过门", "doc_kind": "FDA完整回应函"},
                    },
                },
            )
        if request.url.path == f"/api/fabric/versions/{v_held}":
            raise AssertionError("held PDF version must never be fetched via /versions/{id}")
        if request.url.path == f"/api/fabric/versions/{v_passed}":
            return httpx.Response(
                200, json={"parser_version": "openfda_crl.v1", "clean_text": "Passed CRL text"}
            )
        if request.url.path == f"/api/fabric/versions/{v_trial}":
            return httpx.Response(200, json={"parser_version": "ctgov.v1", "clean_text": "Trial text"})
        if request.url.path == "/api/fabric/clean-text":
            return httpx.Response(
                200,
                json={
                    "versions": {
                        v_passed: {
                            "state": "processed",
                            "clean": {"processor_version": "p1", "text": "Passed clean"},
                        },
                    }
                },
            )
        return httpx.Response(404)

    fabric = _mock_fabric(handler)

    # Non-PDF source makes zero /parse-gate calls
    trial_doc = document(_trial_record(v_trial, text="Trial text"))
    assert reread(trial_doc["material"].binding(), fabric.part_texts) == "Trial text"
    assert "/api/fabric/parse-gate" not in requested_paths

    # Unpassed fda_crl projection_text is blocked before hitting /versions/{id}
    held_doc = document(_fda_crl_record(v_held, text="HELD SECRET"))
    with pytest.raises(MaterialError) as err:
        reread(held_doc["material"].binding(), fabric.part_texts)
    assert err.value.code == "part_unreadable"
    assert v_held in fabric.held_part_versions
    assert f"/api/fabric/versions/{v_held}" not in requested_paths

    # Unpassed fda_crl clean_text is also blocked
    held_clean = Material.part(
        "HELD CLEAN",
        {
            "kind": "clean_text",
            "source": "fda_crl",
            "record_id": "r1",
            "version_id": v_held,
            "is_demo": False,
            "processor_version": "p1",
        },
    )
    with pytest.raises(MaterialError) as err2:
        reread(held_clean.binding(), fabric.part_texts)
    assert err2.value.code == "part_unreadable"

    # Passed fda_crl projection_text & clean_text read back normally
    passed_doc = document(_fda_crl_record(v_passed, text="Passed CRL text"))
    assert reread(passed_doc["material"].binding(), fabric.part_texts) == "Passed CRL text"
    passed_clean = Material.part(
        "Passed clean",
        {
            "kind": "clean_text",
            "source": "fda_crl",
            "record_id": "r2",
            "version_id": v_passed,
            "is_demo": False,
            "processor_version": "p1",
        },
    )
    assert reread(passed_clean.binding(), fabric.part_texts) == "Passed clean"


def test_part_texts_fails_closed_when_parse_gate_errors_or_omits_fda_crl():
    v1 = "9" * 64
    doc = document(_fda_crl_record(v1, text="DO NOT READ"))

    # Case A: /parse-gate returns 500
    fabric_500 = _mock_fabric(lambda req: httpx.Response(500, text="server error"))
    assert fabric_500.part_texts(doc["material"].parts()) == {}
    assert v1 in fabric_500.held_part_versions

    # Case B: /parse-gate returns 200 but omits fda_crl version (strict PDF source -> fail-closed)
    fabric_empty = _mock_fabric(lambda req: httpx.Response(200, json={"rules": "v3", "versions": {}}))
    assert fabric_empty.part_texts(doc["material"].parts()) == {}
    assert v1 in fabric_empty.held_part_versions


def test_part_texts_batches_over_100_and_distinguishes_hkex_pdf_vs_html():
    gate_batches = []

    def handler(request: httpx.Request):
        if request.url.path == "/api/fabric/parse-gate":
            vids = request.url.params.get_list("version_ids")
            gate_batches.append(len(vids))
            versions = {}
            for vid in vids:
                if vid.startswith("crl_"):
                    versions[vid] = {"status": "暂缓", "doc_kind": "FDA完整回应函"}
                elif vid == "hkex_pdf":
                    versions[vid] = {"status": "暂缓", "doc_kind": "港交所公告"}
                # hkex_html intentionally omitted (non-PDF HTML page)
            return httpx.Response(200, json={"rules": "pdfgate.v3-20261203", "versions": versions})
        if request.url.path == "/api/fabric/versions/hkex_html":
            return httpx.Response(200, json={"parser_version": "p1", "clean_text": "HKEX HTML notice"})
        raise AssertionError(f"unexpected request: {request.url.path}")

    fabric = _mock_fabric(handler)
    fabric.caps = capabilities_of("hkex")
    crl_parts = [
        {
            "kind": "projection_text",
            "source": "fda_crl",
            "record_id": f"r{i}",
            "version_id": f"crl_{i}",
            "is_demo": False,
            "parser_version": "openfda_crl.v1",
        }
        for i in range(125)
    ]
    assert fabric.part_texts(crl_parts) == {}
    assert gate_batches == [100, 25]

    hkex_parts = [
        {
            "kind": "projection_text",
            "source": "hkex",
            "record_id": "p_pdf",
            "version_id": "hkex_pdf",
            "is_demo": False,
            "parser_version": "p1",
        },
        {
            "kind": "projection_text",
            "source": "hkex",
            "record_id": "p_html",
            "version_id": "hkex_html",
            "is_demo": False,
            "parser_version": "p1",
        },
    ]
    out = fabric.part_texts(hkex_parts)
    assert len(out) == 1 and list(out.values()) == ["HKEX HTML notice"]
    assert "hkex_pdf" in fabric.held_part_versions

    # Even when fabric.caps is None, an explicit #attachment=*.pdf part is gated (fail-closed)
    nocaps = _mock_fabric(lambda req: httpx.Response(200, json={"rules": "v3", "versions": {}}))
    att_part = {
        "kind": "projection_text",
        "source": "nmpa",
        "record_id": "P1#attachment=report.pdf",
        "version_id": "nmpa_pdf_1",
        "is_demo": False,
        "parser_version": "p1",
    }
    assert nocaps.part_texts([att_part]) == {}
    assert "nmpa_pdf_1" in nocaps.held_part_versions


# ---- 4. s2_fda_cards.write_card(): freeze m2/LLM when held, auto-resume when passed ----


class _PoisonTextFacts(dict):
    """Dict subclass that fails immediately if `text` is ever read."""

    def get(self, key, default=None):
        if key == "text":
            raise AssertionError("facts.text must NEVER be accessed when PDF parse gate is not passed")
        return super().get(key, default)

    def __getitem__(self, key):
        if key == "text":
            raise AssertionError("facts.text must NEVER be accessed when PDF parse gate is not passed")
        return super().__getitem__(key)


def test_crl_card_freezes_m2_and_llm_when_unpassed_and_keeps_m1_with_original_path(model, monkeypatch):  # noqa: F811
    v = crl(vid="vid-held-001")
    v["source_url"] = "https://www.accessdata.fda.gov/letters/CRL_BLA761308.pdf"
    remember(v)
    (sig,) = stored_fda(v)

    # Guard against ANY access to facts["text"] and ANY LLM call
    guarded = {**v, "facts": _PoisonTextFacts(v["facts"])}
    llm_calls = []
    monkeypatch.setattr(
        cards.llm,
        "chat_json",
        lambda *a, **kw: llm_calls.append(a) or (_ for _ in ()).throw(AssertionError("LLM must not run")),
    )

    fabric_held = _mock_fabric(
        lambda req: httpx.Response(
            200,
            json={
                "rules": "pdfgate.v3-20261203",
                "versions": {"vid-held-001": {"status": "暂缓", "doc_kind": "FDA完整回应函"}},
            },
        )
    )
    card = s2_fda_cards.write_card(Conf, sig, guarded, fabric=fabric_held)

    assert llm_calls == []
    assert card["status"] == "ready"
    assert card["model"] is None
    assert card["parse_gate_held"] is True
    assert card["body"]["parse_gate_held"] is True
    assert card["body"]["parse_gate_note"] == parse_gate.CRL_HELD_NOTE
    assert card["body"]["original_path"] == "/api/fabric/versions/vid-held-001/original"
    assert card["body"]["original_url"] == "https://www.accessdata.fda.gov/letters/CRL_BLA761308.pdf"
    assert parse_gate.CRL_HELD_NOTE in card["body"]["gaps"]
    assert card["body"]["gaps"][-1] == s2_fda_cards.GAP_CRL

    # Only m1 metadata material, NO m2 letter body, NO f2-f4 PROGRAM_OK reason sentences
    assert [m["id"] for m in card["materials"]] == ["m1"]
    assert card["materials"][0]["original_path"] == "/api/fabric/versions/vid-held-001/original"
    assert card["materials"][0]["url"] == "https://www.accessdata.fda.gov/letters/CRL_BLA761308.pdf"
    assert parse_gate.CRL_HELD_NOTE in card["materials"][0]["text"]
    assert [f["id"] for f in card["body"]["happened"]] == ["f1"]
    assert [s["id"] for s in card["check"]["sentences"]] == ["f1"]
    assert REASON_1 not in str(card) and REASON_2 not in str(card)


def test_crl_card_fails_closed_when_parse_gate_service_errors(model, monkeypatch):  # noqa: F811
    (v,) = remember(crl(vid="vid-err-001"))
    (sig,) = stored_fda(v)
    monkeypatch.setattr(
        cards.llm,
        "chat_json",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("LLM must not run on gate error")),
    )
    fabric_err = _mock_fabric(lambda req: httpx.Response(503, text="down"))
    card = s2_fda_cards.write_card(Conf, sig, v, fabric=fabric_err)
    assert card["status"] == "ready" and card["parse_gate_held"] is True
    assert [m["id"] for m in card["materials"]] == ["m1"]


def test_crl_card_automatically_resumes_m2_when_version_passes_gate(model, monkeypatch):  # noqa: F811
    (v,) = remember(crl(vid="vid-pass-001"))
    (sig,) = stored_fda(v)
    with_reasons(monkeypatch, [REASON_1, REASON_2])

    fabric_pass = _mock_fabric(
        lambda req: httpx.Response(
            200,
            json={
                "rules": "pdfgate.v3-20261203",
                "versions": {"vid-pass-001": {"status": "过门", "doc_kind": "FDA完整回应函"}},
            },
        )
    )
    card = s2_fda_cards.write_card(Conf, sig, v, fabric=fabric_pass)
    assert card["status"] == "ready" and card["parse_gate_held"] is False
    assert [m["id"] for m in card["materials"]] == ["m1", "m2"]
    assert card["materials"][1]["text"] == LETTER_TEXT
    assert [f["id"] for f in card["body"]["happened"]] == ["f1", "f2", "f3"]


def test_recall_card_does_not_hit_pdf_parse_gate(model, monkeypatch):  # noqa: F811
    (v,) = remember(recall(cls="Class I", vid="vid-rec-1"))
    (sig,) = stored_fda(v)
    with_reasons(monkeypatch, [])
    calls = []
    fabric = _mock_fabric(lambda req: calls.append(req) or httpx.Response(500))
    card = s2_fda_cards.write_card(Conf, sig, v, fabric=fabric)
    assert card["status"] == "ready" and calls == []


# ---- 5. s2_fda.header_of() & crl_signal(): safe skip of facts.text[:600] ----


def test_s2_fda_header_of_skips_unpassed_text_without_breaking_crl_signal():
    head = LETTER_TEXT.replace("c/o Hengrui U.S.A., Inc.", "Lianyungang, Jiangsu, China")

    # Unmarked (default fail-closed) and explicitly held versions skip facts.text[:600]
    unmarked = crl("Zhejiang Novus Pharma Co., Ltd.", text=head, rid="u#1", vid="u1")
    held = {**unmarked, "parse_gate_held": True}
    deferred = {**unmarked, "parse_gate": {"status": "暂缓"}}
    for v in (unmarked, held, deferred):
        assert s2_fda.header_of(v) == ""
        sig = s2_fda.crl_signal(v, {}, RULE, BOOK)
        assert sig is not None
        assert sig["disposition"] == "card"
        assert sig["crl"]["country_verdict"] == "china"
        assert sig["jiangsu"] is None and "jiangsu_applicant" not in sig["tags"]

    # Structured company name Jiangsu matching still works without reading facts.text
    company_js = crl("Jiangsu Hengrui Pharmaceuticals Co., Ltd.", text="NO_BODY_NEEDED", rid="j#1", vid="j1")
    guarded_js = {**company_js, "facts": _PoisonTextFacts(company_js["facts"])}
    sig_js = s2_fda.crl_signal(guarded_js, {}, RULE, BOOK)
    assert sig_js["jiangsu"]["basis"] == "jiangsu" and "jiangsu_applicant" in sig_js["tags"]

    # When explicitly passed, header_of reads facts.text[:600] and picks up Jiangsu address
    passed = {**unmarked, "parse_gate": {"status": "过门"}}
    assert "Lianyungang, Jiangsu, China" in s2_fda.header_of(passed)
    sig_passed = s2_fda.crl_signal(passed, {}, RULE, BOOK)
    assert sig_passed["jiangsu"]["basis"] == "jiangsu" and "jiangsu_applicant" in sig_passed["tags"]

    # Also verify SimpleNamespace settings without fabric creds fail-closed cleanly
    bare_cfg = SimpleNamespace(
        biocheck_url="http://biocheck.invalid", biocheck_token="", service_timeout_seconds=1
    )
    passed_flag, info = s2_fda_cards._resolve_crl_parse_gate(bare_cfg, {"version_id": "v1"}, unmarked)
    assert passed_flag is False and info["reason"] == "parse_gate_unverified"
