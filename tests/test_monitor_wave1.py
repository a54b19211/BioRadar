"""Stage 2 Wave 1 (T2-03 A1 + A2) unit tests.

Covers:
  1. Alembic 0035 migration syntax/chain & isolated SQLite schema for all 5 monitoring tables.
  2. 43-company 3-tier benchmark CSV import, NFKC normalization, legal-entity vs subsidiary scope,
     Atlas identity probe (only org:cn_name:* verified), and reverse-push human-review queue.
  3. Interface b monitor_events idempotent upsert, Beijing UTC+8 disclosure date, late-arrival
     annotation, single-version marker, and personal sponsor/email/phone redaction.
  4. Light grouping (same hard_id + same event_kind merges preserving all source versions) AND
     anti-false-merge counterexample (same trial delay -> terminated NEVER merges).
  5. Personal read/handled state, weekly report exclusions (preserved in excluded_appendix),
     and read_weekly_handoff_b() + 6-category coverage transparency (no fake zeros).
  6. 3-step collection health red-flag (fetch / parse / ingest) + exception redaction.
  7. 《09》radar.watchlist.activity v1.0 historical date hard-rejection, verified_only isolation,
     subsidiary scope expansion, and four-state honesty.
  8. A2 4 pharma topics (#34 quality, #36 clinical pharmacy, #38 TCM protection, #25 consultation)
     with strict PDF 4 red lines (0 unpassed PDF body access) and FDA recall same-firm clues.
"""

from __future__ import annotations

import importlib.util
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from bioradar.research import monitor_events, pharma_topics, urgent_alerts, watchlist
from bioradar.research import ontology_envelope as oe


class _PoisonBodyDict(dict):
    """Dict subclass that fails immediately if raw PDF text keys are accessed."""

    def get(self, key, default=None):
        if key in ("clean_text", "text"):
            raise AssertionError(f"PDF body key {key!r} must NEVER be read when parse_gate_held=True")
        return super().get(key, default)

    def __getitem__(self, key):
        if key in ("clean_text", "text"):
            raise AssertionError(f"PDF body key {key!r} must NEVER be read when parse_gate_held=True")
        return super().__getitem__(key)


# ---- 1. Migration 0035 chain & schema check (no production DB touched) ----


def test_migration_0035_chain_and_upgrade_downgrade_callable():
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "db"
        / "migrations"
        / "versions"
        / "0035_monitor_watchlists_and_events.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0035", mig_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "0035_monitor_watchlists_and_events"
    assert mod.down_revision == "0034_review_groups"
    assert callable(mod.upgrade) and callable(mod.downgrade)


# ---- 2. 43-company CSV, 3-tier watchlist, scope switch, Atlas probe & review queue ----


def test_watchlist_csv_import_nfkc_scope_switch_and_review_queue(tmp_path):
    csv_file = tmp_path / "bench.csv"
    csv_file.write_text(
        "序号,企业名称,层级\n"
        "1,江苏恒瑞医药股份有限公司,龙头企业\n"
        "12,仁景(苏州)生物科技有限公司,专精特新\n"
        "32,苏州盛迪亚生物医药有限公司,专精特新\n"
        "39,信达生物制药集团,重点企业\n",
        encoding="utf-8-sig",
    )
    rows = watchlist.load_benchmark_csv(csv_file)
    assert len(rows) == 4
    assert rows[0]["tier"] == "龙头企业" and rows[0]["scope_mode"] == watchlist.SCOPE_SUBSIDIARIES
    assert rows[1]["review_hints"]["has_bracket"] is True
    assert rows[2]["entity_name"] == "苏州盛迪亚生物医药有限公司"
    assert rows[3]["scope_mode"] == watchlist.SCOPE_SUBSIDIARIES

    wl = watchlist.create_watchlist("江苏43家基准名单", owner_type="team", owner_id="line1")
    first = watchlist.upsert_watchlist_items(wl["id"], rows)
    second = watchlist.upsert_watchlist_items(wl["id"], rows)
    assert first == {"inserted": 4, "updated": 0, "total": 4}
    assert second == {"inserted": 0, "updated": 4, "total": 4}

    # Toggle scope_mode using full-width brackets -> NFKC matches half-width entry
    updated = watchlist.set_item_scope(wl["id"], "仁景（苏州）生物科技有限公司", watchlist.SCOPE_SUBSIDIARIES)
    assert updated["scope_mode"] == watchlist.SCOPE_SUBSIDIARIES

    # Atlas probe: only org:cn_name:* becomes verified; name-org / registry_name stay pending_review
    class FakeAtlas:
        def search_objects(self, q):
            if "恒瑞" in q:
                return {
                    "status": "found",
                    "exact": {"ref": "org:cn_name:hengrui-verified"},
                    "candidates": [{"ref": "org:cn_name:hengrui-verified"}],
                }
            if "盛迪亚" in q:
                return {
                    "status": "not_confirmed",
                    "exact": None,
                    "candidates": [{"ref": "name-org:苏州盛迪亚生物医药有限公司", "claim_count": 392}],
                }
            return {"status": "not_found", "exact": None, "candidates": []}

    queue = watchlist.build_review_push_queue(
        rows,
        atlas=FakeAtlas(),
        company_countries=[
            {
                "name_norm": "仁景(苏州)生物科技有限公司",
                "country": "US",
                "method": "model",
                "review_state": "pending",
            }
        ],
    )
    # Verified Hengrui excluded from pending review queue; remaining 3 prioritized 重点企业 > 专精特新
    assert [q["entity_name"] for q in queue] == [
        "信达生物制药集团",
        "仁景(苏州)生物科技有限公司",
        "苏州盛迪亚生物医药有限公司",
    ]
    assert all(q["status_label"] == watchlist.PENDING_LABEL for q in queue)
    rj = next(q for q in queue if "仁景" in q["entity_name"])
    assert any("NFKC" in r for r in rj["reasons"]) and any("非中国" in r for r in rj["reasons"])
    sdy = next(q for q in queue if "盛迪亚" in q["entity_name"])
    assert sdy["atlas_hints"]["virtual_name_ref"] == "name-org:苏州盛迪亚生物医药有限公司"
    assert sdy["atlas_hints"]["claim_count"] == 392


# ---- 3 & 4. Interface b idempotent upsert, UTC+8 late-arrival, redaction & light grouping ----


def test_events_idempotency_beijing_late_arrival_redaction_and_anti_false_merge():
    # 2026-12-01T18:30:00Z is 2026-12-02 02:30 CST; collected on 2026-12-04 UTC -> 2026-12-04 补到
    ev_delay_ct = monitor_events.build_enterprise_event(
        object_id="trial:NCT09998888",
        object_layer="L2_trial_app",
        object_name="John Smith, M.D.",
        actor_role="申办方",
        event_kind="trial_delay",
        category_tags=["研发"],
        source="clinicaltrials",
        source_record_id="NCT09998888",
        version_id="v_delay_ct",
        disclosed_at_raw="2026-12-01T18:30:00Z",
        collected_at=datetime(2026, 12, 4, 2, 0, tzinfo=UTC),
        headline="主要完成日期延后，联系 demo@example.com 或 13800138000",
        hard_id="NCT09998888",
    )
    assert ev_delay_ct["disclosed_date_cst"] == "2026-12-02"
    assert ev_delay_ct["late_arrival_note"] == "2026-12-04 补到"
    assert "首次观测" in ev_delay_ct["summary_zh"] and "2026-12-04 补到" in ev_delay_ct["summary_zh"]
    assert "个人研究者（已脱敏）" in ev_delay_ct["summary_zh"]
    assert "John Smith" not in ev_delay_ct["summary_zh"]
    assert (
        "demo@example.com" not in ev_delay_ct["summary_zh"] and "13800138000" not in ev_delay_ct["summary_zh"]
    )

    # Same trial + SAME event_kind from a second source -> merges into one group preserving both versions
    ev_delay_ctr = monitor_events.build_enterprise_event(
        object_id="trial:NCT09998888",
        object_layer="L2_trial_app",
        object_name="测试医药有限公司",
        actor_role="申办方",
        event_kind="trial_delay",
        category_tags=["研发"],
        source="cde_ctr",
        source_record_id="CTR20260001",
        version_id="v_delay_ctr",
        disclosed_at_raw="2026-12-02",
        collected_at=datetime(2026, 12, 2, 4, 0, tzinfo=UTC),
        headline="登记延期更新",
        hard_id="NCT09998888",
    )
    # Anti-false-merge counterexample: SAME trial (NCT09998888) transitioning from delay -> terminated
    ev_terminated = monitor_events.build_enterprise_event(
        object_id="trial:NCT09998888",
        object_layer="L2_trial_app",
        object_name="测试医药有限公司",
        actor_role="申办方",
        event_kind="trial_terminated",
        category_tags=["研发"],
        source="clinicaltrials",
        source_record_id="NCT09998888",
        version_id="v_term_ct",
        disclosed_at_raw="2026-12-03",
        collected_at=datetime(2026, 12, 3, 4, 0, tzinfo=UTC),
        headline="试验终止",
        hard_id="NCT09998888",
    )
    assert monitor_events.can_merge_events(ev_delay_ct, ev_delay_ctr) is True
    assert monitor_events.can_merge_events(ev_delay_ct, ev_terminated) is False

    grouped = monitor_events.assign_light_groups([ev_delay_ct, ev_delay_ctr, ev_terminated])
    assert grouped[0]["group_id"] == grouped[1]["group_id"] and grouped[0]["group_id"] is not None
    assert grouped[2]["group_id"] is None

    collapsed = monitor_events.collapse_grouped_events(grouped)
    assert len(collapsed) == 2
    # Sorted by latest disclosed date descending: 12-03 terminated first, 12-02 grouped delay second
    assert collapsed[0]["event_kind"] == "trial_terminated" and collapsed[0]["source_count"] == 1
    assert collapsed[1]["source_count"] == 2 and len(collapsed[1]["group_members"]) == 2

    # Rerun idempotency in SQLite DB
    r1 = monitor_events.upsert_events([ev_delay_ct, ev_delay_ctr, ev_terminated])
    r2 = monitor_events.upsert_events([ev_delay_ct, ev_delay_ctr, ev_terminated])
    assert r1 == {"inserted": 3, "updated": 0, "total": 3}
    assert r2 == {"inserted": 0, "updated": 3, "total": 3}


# ---- 5. Personal read/handled, weekly exclusions & Interface b handoff reader ----


def test_personal_reads_weekly_exclusions_and_interface_b_handoff():
    wl = watchlist.create_watchlist("周报测试名单")
    ev1 = monitor_events.build_enterprise_event(
        object_id="org:cn_name:demo1",
        object_layer="org",
        object_name="测试药企甲有限公司",
        actor_role="申请人",
        event_kind="reg_acceptance",
        category_tags=["注册"],
        source="cde_xxgk",
        source_record_id="CXSL2600001",
        version_id="v1",
        disclosed_at_raw="2026-12-01",
        collected_at=datetime(2026, 12, 1, 5, 0, tzinfo=UTC),
        headline="新药 IND 获受理",
    )
    ev2 = monitor_events.build_enterprise_event(
        object_id="org:cn_name:demo2",
        object_layer="org",
        object_name="测试药企乙有限公司",
        actor_role="持有人",
        event_kind="reg_approval",
        category_tags=["注册"],
        source="cde_hymlj",
        source_record_id="H20260001",
        version_id="v2",
        disclosed_at_raw="2026-12-02",
        collected_at=datetime(2026, 12, 2, 5, 0, tzinfo=UTC),
        headline="纳入化学药品目录集",
    )
    monitor_events.upsert_events([ev1, ev2])
    monitor_events.mark_event_read(ev1["event_id"], "u_analyst", "read")
    monitor_events.mark_event_read(ev1["event_id"], "u_analyst", "handled")
    monitor_events.exclude_from_weekly(
        wl["id"], "2026-11-30", ev2["event_id"], reason="本期周报聚焦研发，暂放附表", excluded_by="u_analyst"
    )

    handoff = monitor_events.read_weekly_handoff_b(wl["id"], "2026-11-30", user_id="u_analyst")
    assert handoff["handoff_version"] == monitor_events.HANDOFF_B_VERSION
    assert handoff["counts"]["included_events"] == 1
    assert handoff["counts"]["excluded_events"] == 1
    assert handoff["included_events"][0]["read_state"] == "handled"
    assert handoff["excluded_appendix"][0]["event_id"] == ev2["event_id"]
    assert handoff["excluded_appendix"][0]["excluded_reason"] == "本期周报聚焦研发，暂放附表"

    cov = handoff["enterprise_coverage"]
    assert cov["研发进展"]["status"] == "ok" and cov["注册进展"]["status"] == "ok"
    assert cov["交易与合作"]["status"] == "incomplete_coverage" and "待公告过门" in cov["交易与合作"]["label"]
    for key in ("融资", "准入", "产能"):
        assert cov[key]["status"] == "no_source" and cov[key]["label"] == "这一类还没有来源"


# ---- 6. 3-step collection health red-flag & error redaction ----


def test_collection_health_three_step_red_flag_and_error_redaction():
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

    class OkFabric:
        def parse_gate(self):
            return {"cells": [{"doc_kind": "测试", "过门": 10, "暂缓": 0, "失败": 0}]}

        def source_health(self, src):
            return {
                "collection": {
                    "state": "success",
                    "last_recorded_success_at": (now - timedelta(hours=2)).isoformat(),
                },
                "watches": [],
            }

        def head(self, src, *, is_demo):
            return 100

    ok_res = watchlist.evaluate_collection_health(OkFabric(), sources=["nmpa"], now=now)
    assert ok_res["red_flag"] is False and ok_res["broken_steps"] == []

    class BrokenFabric:
        def parse_gate(self):
            return {"cells": [{"doc_kind": "指导原则", "过门": 0, "暂缓": 511, "失败": 0}]}

        def source_health(self, src):
            return {
                "collection": {
                    "state": "success",
                    "last_recorded_success_at": (now - timedelta(hours=100)).isoformat(),
                },
                "watches": [],
            }

        def head(self, src, *, is_demo):
            raise RuntimeError("secret_token_placeholder postgresql://u:dummy@h/db")

    bad_res = watchlist.evaluate_collection_health(BrokenFabric(), sources=["nmpa"], now=now)
    assert bad_res["red_flag"] is True
    assert set(bad_res["broken_steps"]) == {"fetch", "parse", "ingest"}
    assert "secret_token_placeholder" not in str(bad_res) and "postgresql://" not in str(bad_res)


# ---- 7. 《09》radar.watchlist.activity v1.0 ----


def test_watchlist_activity_history_date_rejection_and_scope_isolation():
    today = date(2026, 12, 3)
    for kw in ({"business_date": "2026-01-10"}, {"known_as_of": "2026-11-01"}):
        rejected = monitor_events.watchlist_activity("wl-1", today=today, **kw)
        assert rejected["function_id"] == "radar.watchlist.activity"
        assert rejected["function_version"] == "1.0"
        assert rejected["status"] == oe.STATUS_HISTORY_CLOSED
        assert rejected["can_claim_zero"] is False
        assert oe.HISTORY_CLOSED_MESSAGE in rejected["scope_statement"]

    wl_items = [
        {
            "entity_name": "测试母集团",
            "tier": "龙头企业",
            "object_id": "org:cn_name:parent1",
            "scope_mode": watchlist.SCOPE_SUBSIDIARIES,
            "verification_status": watchlist.VERIFY_VERIFIED,
            "enabled": True,
        },
        {
            "entity_name": "待人核企业",
            "tier": "专精特新",
            "object_id": None,
            "scope_mode": watchlist.SCOPE_ENTITY,
            "verification_status": watchlist.VERIFY_PENDING,
            "enabled": True,
        },
    ]
    sub_ev = monitor_events.build_enterprise_event(
        object_id="org:cn_name:sub1",
        object_layer="org",
        object_name="测试子公司有限公司",
        actor_role="申请人",
        event_kind="reg_acceptance",
        category_tags=["注册"],
        source="cde_xxgk",
        source_record_id="CXHL2600011",
        version_id="v_sub",
        disclosed_at_raw="2026-12-02",
        collected_at=datetime(2026, 12, 2, 4, 0, tzinfo=UTC),
        headline="子公司提交临床申请",
        actual_actor_name="测试子公司有限公司",
        parent_group_id="org:cn_name:parent1",
    )
    out = monitor_events.watchlist_activity(
        "wl-1",
        window="7d",
        org_scope="entity",
        verified_only=True,
        watchlist_items=wl_items,
        events=[sub_ev],
        today=today,
    )
    assert out["status"] == oe.STATUS_INCOMPLETE_COVERAGE
    assert out["can_claim_zero"] is False
    assert out["total_count"] == 1 and len(out["items"]) == 1
    assert out["items"][0]["provenance"]["actual_actor_name"] == "测试子公司有限公司"
    assert out["pending_review_count"] == 1


# ---- 8. A2 4 Pharma Topics + Strict PDF 4 Red Lines + FDA Recall Clues ----


def test_pharma_four_topics_and_strict_pdf_red_lines():
    # #34 Quality: pure HTML NMPA flight inspection (not held)
    rec_fx = {
        "source_id": "nmpa",
        "source_record_id": "https://www.nmpa.gov.cn/xxgk/fxjzh/ypfxjch/20261201.html",
        "version_id": "vid_fx",
        "title": "对某测试药业有限公司飞行检查通报",
        "source_url": "https://www.nmpa.gov.cn/xxgk/fxjzh/ypfxjch/20261201.html",
        "source_published_at": {"value": "2026-12-01"},
        "first_seen_at": "2026-12-01T10:00:00Z",
        "facts": {"role": "web_capture", "attachment_record_ids": []},
    }
    ev_fx = pharma_topics.build_pharma_event(rec_fx)
    assert ev_fx["topic_code"] == "quality_34" and ev_fx["parse_gate_held"] is False
    assert ev_fx["actor_role"] == "被检企业" and ev_fx["object_name"] == "某测试药业有限公司"

    # #34 Quality: cde_zdyz with PDF attachment -> poison body proves 0 PDF text read!
    rec_zdyz = _PoisonBodyDict(
        {
            "source_id": "cde_zdyz",
            "source_record_id": "https://www.cde.org.cn/zdyz/domesticinfopage?zdyzIdCODE=abc",
            "version_id": "vid_zdyz",
            "title": "某药物临床试验技术指导原则（试行）",
            "source_url": "https://www.cde.org.cn/zdyz/domesticinfopage?zdyzIdCODE=abc",
            "source_published_at": {"value": "2026-11-28"},
            "first_seen_at": "2026-12-01T08:00:00Z",
            "facts": _PoisonBodyDict(
                {
                    "role": "web_capture",
                    "extra": {"scope": "化药", "status": "发布"},
                    "attachment_record_ids": ["https://www.cde.org.cn/zdyz/att.pdf"],
                }
            ),
        }
    )
    ev_zdyz = pharma_topics.build_pharma_event(rec_zdyz)
    assert ev_zdyz["topic_code"] == "quality_34" and ev_zdyz["parse_gate_held"] is True
    assert ev_zdyz["provenance"]["pdf_body_extracted"] is False
    assert ev_zdyz["provenance"]["original_path"] == "/api/fabric/versions/vid_zdyz/original"

    # #36 Clinical pharmacy: FDA recall keeps L3 affected as fact, same-firm approvals as lead clues
    rec_recall = {
        "source_id": "fda_api_enforcement",
        "source_record_id": "rec-001",
        "version_id": "vid_recall",
        "title": "Product A Injection",
        "source_published_at": {"value": "2026-12-01"},
        "first_seen_at": "2026-12-01T12:00:00Z",
        "facts": {
            "role": "site_record",
            "extra": {
                "recalling_firm": "Demo Pharma Ltd.",
                "recall_class": "Class II",
                "recall_number": "D-0100-2027",
                "event_id": "99001",
                "approval_number": "ANDA 123456",
                "product_description": "Product A Injection 10mg",
                "reason_for_recall": "Subpotent Drug",
            },
            "structured": {"publish_date": "2026-12-01"},
        },
    }
    ev_rec = pharma_topics.build_pharma_event(
        rec_recall,
        same_firm_approvals=[
            {"approval_no": "ANDA 123456", "product_name": "Product A Injection"},
            {"approval_no": "ANDA 999999", "product_name": "Product B Tablet"},
        ],
    )
    assert ev_rec["topic_code"] == "clinical_pharmacy_36" and ev_rec["object_layer"] == "L3_product"
    assert ev_rec["result_nature"] == "fact" and ev_rec["parse_gate_held"] is False
    assert len(ev_rec["related_clues"]) == 1
    assert ev_rec["related_clues"][0]["result_nature"] == "lead"
    assert ev_rec["related_clues"][0]["counted_in_affected"] is False

    # #38 TCM protection: pure HTML /zypzbhslgs/
    rec_tcm = {
        "source_id": "nmpa",
        "source_record_id": "https://www.nmpa.gov.cn/zwfw/zwfwgggs/zypzbhslgs/20261201.html",
        "version_id": "vid_tcm",
        "title": "2026年12月01日中药品种保护受理公示",
        "source_url": "https://www.nmpa.gov.cn/zwfw/zwfwgggs/zypzbhslgs/20261201.html",
        "source_published_at": {"value": "2026-12-01"},
        "first_seen_at": "2026-12-01T09:00:00Z",
        "facts": {"role": "web_capture", "attachment_record_ids": []},
    }
    ev_tcm = pharma_topics.build_pharma_event(rec_tcm)
    assert ev_tcm["topic_code"] == "tcm_protection_38" and ev_tcm["parse_gate_held"] is False

    # #25 Consultation: NMPA /zhqyj/ metadata-only with deadline & PDF guard
    rec_con = _PoisonBodyDict(
        {
            "source_id": "nmpa",
            "source_record_id": "https://www.nmpa.gov.cn/xxgk/zhqyj/20261201.html",
            "version_id": "vid_con",
            "title": "关于公开征求某办法意见的通知（2026年第12号，截止2026-12-31）",
            "source_url": "https://www.nmpa.gov.cn/xxgk/zhqyj/20261201.html",
            "source_published_at": {"value": "2026-12-01"},
            "first_seen_at": "2026-12-01T09:00:00Z",
            "facts": _PoisonBodyDict(
                {
                    "role": "web_capture",
                    "extra": {"doc_number": "国药监〔2026〕12号"},
                    "attachment_record_ids": ["https://www.nmpa.gov.cn/att.pdf"],
                }
            ),
        }
    )
    ev_con = pharma_topics.build_pharma_event(rec_con)
    assert ev_con["topic_code"] == "public_consultation_25" and ev_con["parse_gate_held"] is True
    assert ev_con["provenance"]["deadline"] == "2026-12-31"
    assert ev_con["provenance"]["doc_number"] == "国药监〔2026〕12号"


# ---- 9. Leadership specs: 3-tier sources, override, independent 4-state, dynamic WL, filters ----


def test_source_tiers_category_override_and_ai_condensation_guard():
    # Official structured rejects AI condensation
    ev_off = monitor_events.build_enterprise_event(
        object_id="org:cn_name:demo_off",
        object_layer="org",
        object_name="测试创新药企有限公司",
        drug_name="SHR-1234",
        actor_role="申请人",
        event_kind="reg_acceptance",
        primary_category="注册进展",
        source="cde_xxgk",
        source_record_id="CXSL2600099",
        version_id="v_off_1",
        disclosed_at_raw="2026-12-03",
        collected_at=datetime(2026, 12, 3, 2, 0, tzinfo=UTC),
        headline="新药上市申请获受理",
        source_tier=monitor_events.TIER_OFFICIAL,
        source_url="https://www.cde.org.cn/example",
        ai_condensed_title="官方源不允许AI浓缩",
        ai_condensed_points=["不应保留"],
        ai_condensed_verified=True,
    )
    assert ev_off["ai_condensed_title"] is None and ev_off["ai_condensed_points"] == []
    assert ev_off["ai_condensed_verified"] is False
    assert ev_off["original_url"] == "https://www.cde.org.cn/example"
    assert ev_off["original_path"] == "/api/fabric/versions/v_off_1/original"

    # Filing title meta flows with title/date/url even when PDF body is parse-gate held
    ev_filing = monitor_events.build_enterprise_event(
        object_id="org:cn_name:demo_off",
        object_layer="org",
        object_name="测试创新药企有限公司",
        drug_name="SHR-1234",
        actor_role="许可方",
        event_kind="license_deal",
        primary_category="交易与合作",
        source="hkex",
        source_record_id="HKEX-2026-001",
        version_id="v_hkex_1",
        disclosed_at_raw="2026-12-03",
        collected_at=datetime(2026, 12, 3, 3, 0, tzinfo=UTC),
        headline="订立海外独家许可协议公告",
        source_tier=monitor_events.TIER_FILING_META,
        source_url="https://www.hkexnews.hk/example.pdf",
        parse_gate_held=True,
        ai_condensed_title="测试创新药企就 SHR-1234 订立海外许可协议",
        ai_condensed_points=["2026-12-03 披露海外独家许可协议"],
        ai_condensed_verified=True,
    )
    assert ev_filing["parse_gate_held"] is True
    assert ev_filing["ai_condensed_verified"] is True
    assert ev_filing["original_url"] == "https://www.hkexnews.hk/example.pdf"

    # Media/press clue is forced to result_nature="lead" and forbidden from Atlas/Neo4j writeback
    ev_media = monitor_events.build_enterprise_event(
        object_id="org:cn_name:demo_off",
        object_layer="org",
        object_name="测试创新药企有限公司",
        drug_name="SHR-1234",
        actor_role="申办方",
        event_kind="license_deal",
        primary_category="交易与合作",
        source="company_news",
        source_record_id="NEWS-2026-001",
        version_id="v_news_1",
        disclosed_at_raw="2026-12-03",
        collected_at=datetime(2026, 12, 3, 4, 0, tzinfo=UTC),
        headline="官网发布合作快讯",
        source_tier=monitor_events.TIER_MEDIA_CLUE,
        source_url="https://example.com/news/1",
        result_nature="fact",  # must be overridden to lead!
    )
    assert ev_media["result_nature"] == oe.NATURE_LEAD
    assert ev_media["provenance"]["graph_write_forbidden"] is True

    # Manual category override persists across reruns and stores account ID only
    monitor_events.upsert_events([ev_off])
    overridden = monitor_events.override_event_category(
        ev_off["event_id"], "交易与合作", operator_id="u_lead_01"
    )
    assert overridden["effective_category"] == "交易与合作"
    assert overridden["category_override_by"] == "u_lead_01"
    assert overridden["category_override_at"] is not None
    # Rerun upsert must NOT wipe manual override
    monitor_events.upsert_events([ev_off])
    handoff = monitor_events.read_weekly_handoff_b("wl-any", "2026-12-01", week_end="2026-12-07")
    assert handoff["included_events"][0]["effective_category"] == "交易与合作"


def test_cross_source_fold_and_independent_four_state_no_group_cascade():
    # Two cross-source items sharing (parent_group_id + drug_name + event_kind) collapse into 1 group
    ev1 = monitor_events.build_enterprise_event(
        object_id="org:cn_name:sub_a",
        object_layer="org",
        object_name="测试子公司甲",
        drug_name="ABC-001",
        actor_role="许可方",
        event_kind="license_deal",
        primary_category="交易与合作",
        source="hkex",
        source_record_id="HK-1",
        version_id="v_fold_1",
        disclosed_at_raw="2026-12-02",
        collected_at=datetime(2026, 12, 2, 5, 0, tzinfo=UTC),
        headline="公告披露 ABC-001 许可合作",
        source_tier=monitor_events.TIER_FILING_META,
        parent_group_id="org:cn_name:parent_grp",
    )
    ev2 = monitor_events.build_enterprise_event(
        object_id="org:cn_name:parent_grp",
        object_layer="org",
        object_name="测试母集团",
        drug_name="ABC-001",
        actor_role="许可方",
        event_kind="license_deal",
        primary_category="交易与合作",
        source="bydrug_news",
        source_record_id="BD-1",
        version_id="v_fold_2",
        disclosed_at_raw="2026-12-03",
        collected_at=datetime(2026, 12, 3, 6, 0, tzinfo=UTC),
        headline="快讯报道 ABC-001 许可合作",
        source_tier=monitor_events.TIER_MEDIA_CLUE,
        parent_group_id="org:cn_name:parent_grp",
    )
    monitor_events.upsert_events([ev1, ev2])

    # Mark ev1 as "read" for u_01 -> ev2 in the SAME group MUST stay "unread" (NO group cascade!)
    monitor_events.set_event_state(ev1["event_id"], "u_01", monitor_events.STATE_READ)
    states = monitor_events.get_user_read_states("u_01", [ev1["event_id"], ev2["event_id"]])
    assert states.get(ev1["event_id"]) == "read"
    assert states.get(ev2["event_id"], "unread") == "unread"

    wl_items = [
        {
            "entity_name": "测试母集团",
            "tier": "龙头企业",
            "object_id": "org:cn_name:parent_grp",
            "scope_mode": watchlist.SCOPE_SUBSIDIARIES,
            "verification_status": watchlist.VERIFY_VERIFIED,
            "enabled": True,
        }
    ]
    res = monitor_events.watchlist_activity(
        "wl-fold",
        window="7d",
        user_id="u_01",
        watchlist_items=wl_items,
        today=date(2026, 12, 3),
    )
    assert len(res["items"]) == 1
    grp = res["items"][0]
    assert grp["source_count"] == 2 and grp["collapsed_label"] == "折叠（2 条相同资讯）"
    assert grp["disclosed_date_cst"] == "2026-12-03"  # sorted by latest in group
    member_states = {m["event_id"]: m["read_state"] for m in grp["group_members"]}
    assert member_states == {ev1["event_id"]: "read", ev2["event_id"]: "unread"}

    # Top 3 real-time counts: today_new=1 (ev2 on 12-03), unread=1 (ev2), unhandled=2 (ev1 read + ev2 unread)
    assert res["realtime_counts"] == {"today_new_count": 1, "unread_count": 1, "unhandled_count": 2}

    # Block ev1 -> hidden from default view, retrievable via read_state="blocked", restorable to "unread"
    monitor_events.set_event_state(ev1["event_id"], "u_01", monitor_events.STATE_BLOCKED)
    blocked_view = monitor_events.watchlist_activity(
        "wl-fold",
        window="7d",
        user_id="u_01",
        read_state="blocked",
        watchlist_items=wl_items,
        today=date(2026, 12, 3),
    )
    assert [m["event_id"] for m in blocked_view["items"]] == [ev1["event_id"]]
    monitor_events.set_event_state(ev1["event_id"], "u_01", monitor_events.STATE_UNREAD)
    restored = monitor_events.get_user_read_states("u_01", [ev1["event_id"]])
    assert restored[ev1["event_id"]] == "unread"


def test_dynamic_watchlist_add_remove_six_dim_filters_and_selected_export():
    wl = watchlist.create_watchlist("动态可增删名单", owner_type="personal", owner_id="u_lead")
    added = watchlist.add_watchlist_item(
        wl["id"],
        "江苏动态药业有限公司",
        tier="专精特新",
        short_names=["动态药业"],
        former_names=["江苏旧名药业有限公司"],
        english_names=["Jiangsu Dynamic Pharma"],
        stock_or_credit_code="91320000DEMO0001",
        key_subsidiaries=["上海动态生物有限公司"],
        object_id="org:cn_name:dyn1",
    )
    assert added["short_names"] == ["动态药业"] and added["stock_or_credit_code"] == "91320000DEMO0001"
    assert added["verification_status"] == watchlist.VERIFY_VERIFIED

    ev_a = monitor_events.build_enterprise_event(
        object_id="org:cn_name:dyn1",
        object_layer="org",
        object_name="江苏动态药业有限公司",
        drug_name="DYN-777",
        actor_role="申办方",
        event_kind="trial_phase3",
        primary_category="研发进展",
        source="cde_ctr",
        source_record_id="CTR20267777",
        version_id="v_dyn_1",
        disclosed_at_raw="2026-12-03",
        collected_at=datetime(2026, 12, 3, 2, 0, tzinfo=UTC),
        headline="DYN-777 启动 III 期临床试验",
        source_tier=monitor_events.TIER_OFFICIAL,
    )
    ev_b = monitor_events.build_enterprise_event(
        object_id="org:cn_name:dyn1",
        object_layer="org",
        object_name="江苏动态药业有限公司",
        drug_name="DYN-888",
        actor_role="申请人",
        event_kind="reg_acceptance",
        primary_category="注册进展",
        source="cde_xxgk",
        source_record_id="CXSL2600888",
        version_id="v_dyn_2",
        disclosed_at_raw="2026-12-02",
        collected_at=datetime(2026, 12, 2, 2, 0, tzinfo=UTC),
        headline="DYN-888 上市申请受理",
        source_tier=monitor_events.TIER_OFFICIAL,
    )
    monitor_events.upsert_events([ev_a, ev_b])

    # 6-dim filter + keyword test
    filtered = monitor_events.watchlist_activity(
        wl["id"],
        date_from="2026-12-03",
        date_to="2026-12-03",
        org_filter="动态药业",
        category_filter="研发进展",
        drug_filter="DYN-777",
        source_filter="cde_ctr",
        source_tier=monitor_events.TIER_OFFICIAL,
        read_state="unread",
        keyword="III 期",
        user_id="u_lead",
        today=date(2026, 12, 3),
    )
    assert len(filtered["items"]) == 1 and filtered["items"][0]["event_id"] == ev_a["event_id"]

    # Checkbox-selected event_ids handoff for daily/weekly Word/Excel export
    selected = monitor_events.read_weekly_handoff_b(
        wl["id"], "2026-12-02", week_end="2026-12-03", event_ids=[ev_b["event_id"]]
    )
    assert [e["event_id"] for e in selected["included_events"]] == [ev_b["event_id"]]

    # Remove enterprise dynamically from watchlist
    assert watchlist.remove_watchlist_item(wl["id"], "江苏动态药业有限公司") is True
    assert watchlist.list_watchlist_items(wl["id"]) == []



def test_a3_urgent_alerts_end_to_end_handoff_b_and_watchlist_activity():
    """波次 1 联合集成：A3 急事 -> to_monitor_event -> upsert_events -> 名单.动态与交接面 b 周报。"""
    wl = watchlist.create_watchlist("波次1联合监测", owner_type="personal", owner_id="u_a3_joint")
    org_id = "org:cn_name:suncadia_demo"
    watchlist.add_watchlist_item(
        wl["id"],
        "苏州盛迪亚生物医药有限公司",
        tier="重点企业",
        scope_mode=watchlist.SCOPE_ENTITY,
        object_id=org_id,
        verification_status=watchlist.VERIFY_VERIFIED,
    )
    verified_map = {
        "Suzhou Suncadia Biopharmaceuticals Co., Ltd.": {
            "object_id": org_id,
            "verified": True,
            "country": "CN",
            "method": "official_org_object",
        }
    }

    # 1) A3 试验终止急事（正式过门，primary_category=研发进展）
    trial_ver = {
        "source_id": "clinicaltrials",
        "source_record_id": "NCT06394492",
        "version_id": "07f5a4e15c9e88a3705b78c698a0b29ae56b65924438a9feebbc5f3de648f67a",
        "source_updated_at": {"value": "2026-12-01"},
        "source_url": "https://clinicaltrials.gov/study/NCT06394492",
        "first_seen_at": "2026-12-01T14:55:27+00:00",
        "facts": {
            "status": "TERMINATED",
            "phase": ["PHASE3"],
            "lead_sponsor": {
                "name": "Suzhou Suncadia Biopharmaceuticals Co., Ltd.",
                "class": "INDUSTRY",
            },
        },
    }
    trial_diff = {
        "from_version_id": "b12b4493f6a104707f6dd7df2767e4ce14fa0bf2d1ccd143881a1fd551d7ab52",
        "changes": [
            {
                "field": "status",
                "material": True,
                "old_value": {"present": True, "value": "RECRUITING"},
                "new_value": {"present": True, "value": "TERMINATED"},
            }
        ],
    }
    alert_trial = urgent_alerts.detect_trial_urgent(
        trial_ver, diff=trial_diff, verified_orgs=verified_map, as_of_cst=date(2026, 12, 1)
    )
    assert alert_trial is not None and alert_trial["emitted"] is True

    # 2) A3 FDA CRL 急事（PDF 解析门暂缓 -> parse_gate_held=True，primary_category=注册进展）
    crl_ver = {
        "source_id": "fda_crl",
        "source_record_id": "CRL_NDA219846_20251023.pdf#demo",
        "version_id": "676e3d9d78b95ce1c021c5e2b9267710ee647a1bf84196c511777dd7ddf39de9",
        "source_published_at": {"value": "2026-12-01"},
        "source_url": "https://www.fda.gov/media/crl-demo",
        "first_seen_at": "2026-12-01T08:00:00+00:00",
        "parse_gate": {"status": "暂缓", "reason": "解析未过门"},
        "facts": _PoisonBodyDict(
            {
                "application_numbers": ["NDA 219846"],
                "company_name": "Suzhou Suncadia Biopharmaceuticals Co., Ltd.",
                "letter_date": "2026-12-01",
                "letter_type": "COMPLETE RESPONSE",
                "file_name": "CRL_NDA219846.pdf",
            }
        ),
    }
    alert_crl = urgent_alerts.detect_fda_crl_urgent(
        crl_ver,
        verified_orgs=verified_map,
        as_of_cst=date(2026, 12, 1),
    )
    assert alert_crl is not None and alert_crl["emitted"] is True and alert_crl["parse_gate_held"] is True

    ev_trial = urgent_alerts.to_monitor_event(alert_trial)
    ev_crl = urgent_alerts.to_monitor_event(alert_crl)
    for ev, want_cat, want_held in ((ev_trial, "研发进展", False), (ev_crl, "注册进展", True)):
        assert ev["source_tier"] == monitor_events.TIER_OFFICIAL
        assert ev["primary_category"] == want_cat
        assert ev["parse_gate_held"] is want_held
        assert ev["result_nature"] == oe.NATURE_FACT
        assert ev["ai_condensed_title"] is None
        assert ev["original_url"] and ev["original_path"]

    # 幂等写入 A1 monitor_events，并验证单条独立四态（绝不互相影响）
    up = monitor_events.upsert_events([ev_trial, ev_crl])
    assert up["inserted"] == 2
    monitor_events.set_event_state(ev_trial["event_id"], "u_a3_joint", monitor_events.STATE_HANDLED)

    # 通过《09》名单.动态 读取已核企业的 A3 急事
    act = monitor_events.watchlist_activity(
        wl["id"], window="7d", user_id="u_a3_joint", today=date(2026, 12, 3)
    )
    by_id = {it["event_id"]: it for it in act["items"]}
    assert set(by_id) == {ev_trial["event_id"], ev_crl["event_id"]}
    assert by_id[ev_trial["event_id"]]["read_state"] == monitor_events.STATE_HANDLED
    assert by_id[ev_crl["event_id"]]["read_state"] == monitor_events.STATE_UNREAD
    assert by_id[ev_crl["event_id"]]["parse_gate_held"] is True
    assert act["realtime_counts"]["unread_count"] == 1
    assert act["realtime_counts"]["unhandled_count"] == 1

    # 通过交接面 b 周报接口导出，验证 pdf_held_events=1 与来源/分类字段完整
    hb = monitor_events.read_weekly_handoff_b(
        wl["id"], "2026-12-01", week_end="2026-12-03", user_id="u_a3_joint"
    )
    assert hb["counts"]["included_events"] == 2
    assert hb["counts"]["pdf_held_events"] == 1
    hb_by_id = {it["event_id"]: it for it in hb["included_events"]}
    assert hb_by_id[ev_trial["event_id"]]["effective_category"] == "研发进展"
    assert hb_by_id[ev_trial["event_id"]]["object_layer"] == "L2_trial_app"
    assert hb_by_id[ev_trial["event_id"]]["actor_role"] == "申办方"
    assert hb_by_id[ev_crl["event_id"]]["effective_category"] == "注册进展"
    assert hb_by_id[ev_crl["event_id"]]["object_layer"] == "L2_trial_app"
    assert hb_by_id[ev_crl["event_id"]]["actor_role"] == "申请人"
    assert hb_by_id[ev_crl["event_id"]]["source_tier"] == monitor_events.TIER_OFFICIAL

    # 缺失披露日安全回退采集日北京日期（防 NOT NULL 冲突），且 fail-closed PDF 门无 fabric 时仍拦截
    no_day_alert = {**alert_trial, "disclosed_date_cst": None}
    no_day_ev = urgent_alerts.to_monitor_event(no_day_alert)
    assert no_day_ev["disclosed_date_cst"] == "2026-12-01" and no_day_ev["disclosed_at_raw"] is None
    assert pharma_topics._resolve_pdf_held(
        {"source_id": "cde", "version_id": "v1"}, {"pdf_guard": True}, None
    )
