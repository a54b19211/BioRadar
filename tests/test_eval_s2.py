"""Unit tests for M33 S2 replay runner (M21 CDE + M23 FDA), A1 read-only Atlas guard, and Stage 1 dry-run."""

import json
from datetime import datetime

import pytest

from bioradar import db
from bioradar.adapters.atlas import AtlasError
from bioradar.research import detectors, evaluate, evaluate_s2


def s2_case(
    cid, *, strong_ids, day="2026-11-12", date_kind="cde_publish_date", basis=None, expect=True, **kw
):
    base = {
        "id": cid,
        "signal": "S2",
        "event": "made up s2",
        "strong_ids": strong_ids,
        "event_date": day,
        "date_kind": date_kind,
        "expect_card": expect,
        "why": "",
        "rule_basis": ["M21"] if basis is None else basis,
        "source_url": [],
        "source_level": "first_hand",
        "pending": None,
        "replay": "now",
        "labeled_by": "t",
        "labeled_at": "2026-12-02",
        "frozen_after": None,
    }
    return {**base, **kw}


def cde_gs_ver(
    vid, rec_id, *, category, drug, applicant, accept_no, notice_date=None, stage="已纳入",
    first_seen="2026-11-28T12:00:00Z", approval_date=None,
):
    fields = {"药品名称": drug}
    if category == "药品试验数据保护":
        fields["上市许可持有人"] = applicant
        if accept_no:
            fields["受理号"] = accept_no
        if approval_date:
            fields["批准日期"] = approval_date
    else:
        fields["注册申请人"] = applicant
        if accept_no:
            fields["受理号"] = accept_no
        if stage is not None:
            fields["公示阶段"] = stage
        if notice_date:
            fields["公示日期"] = notice_date
    return {
        "source_id": "cde_gs",
        "source_record_id": rec_id,
        "version_id": vid,
        "first_seen_at": first_seen,
        "title": drug,
        "facts": {
            "structured": {
                "category": category,
                "publish_date": notice_date or approval_date,
                "fields": fields,
            }
        },
    }


def cde_ftjpz_ver(vid, rec_id, *, drug, holder, indications, first_seen="2026-11-28T12:12:00Z"):
    fields = {"药品名称": drug, "上市许可持有人": holder}
    for idx, (text, day, state) in enumerate(indications, 1):
        fields[f"适应症{idx}"] = f"{text}（批准日期 {day}，状态 {state}）"
    return {
        "source_id": "cde_ftjpz",
        "source_record_id": rec_id,
        "version_id": vid,
        "first_seen_at": first_seen,
        "title": drug,
        "facts": {
            "structured": {
                "category": "附条件批准上市品种",
                "publish_date": indications[0][1] if indications else None,
                "fields": fields,
            }
        },
    }


def fda_crl_ver(
    vid, rec_id, *, company, apps, letter_date, letter_type="COMPLETE RESPONSE",
    first_seen="2026-11-27T14:16:00Z", text="",
):
    return {
        "source_id": "fda_crl",
        "source_record_id": rec_id,
        "version_id": vid,
        "first_seen_at": first_seen,
        "source_published_at": {"value": letter_date},
        "title": rec_id,
        "facts": {
            "company_name": company,
            "application_numbers": apps,
            "letter_date": letter_date,
            "letter_type": letter_type,
            "file_name": f"{rec_id}.pdf",
            "text": text,
        },
    }


def fda_recall_ver(
    vid, rec_id, *, rnum, firm, country, city, cls, publish_date, event_id="E1",
    first_seen="2026-11-27T14:16:00Z",
):
    return {
        "source_id": "fda_api_enforcement",
        "source_record_id": rec_id,
        "version_id": vid,
        "first_seen_at": first_seen,
        "title": rnum,
        "facts": {
            "structured": {"publish_date": publish_date, "manufacturer": firm, "title": "Drug X"},
            "extra": {
                "recalling_firm": firm,
                "country": country,
                "city": city,
                "state": "",
                "recall_class": cls,
                "reason_for_recall": "CGMP",
                "product_description": "Drug X",
                "event_id": event_id,
                "recall_number": rnum,
                "status": "Ongoing",
            },
        },
    }


class FakeS2Src:
    """In-memory Fabric + Atlas stub for S2 replay tests (enforces cutoff on first_seen_at)."""

    def __init__(self, records=None, diffs=None, countries=None, cutoff="2026-12-02T12:00:00+00:00"):
        self.records = records or {}  # source_id -> list[version]
        self.diffs = diffs or {}  # version_id -> diff dict
        self.countries = countries or []
        self.cutoff = cutoff
        self.fabric = None

    def s2_records(self, source_id, terms, cutoff):
        cut = evaluate_s2._parse_ts(cutoff)
        out = []
        for v in self.records.get(source_id, []):
            seen = evaluate_s2._parse_ts(v.get("first_seen_at"))
            if cut is None or seen is None or seen <= cut:
                out.append(v)
        return out

    def s2_diffs(self, source_id, version_ids, cutoff):
        return {vid: self.diffs.get(vid, {"from_version_id": None}) for vid in version_ids}

    def company_countries(self, names):
        return list(self.countries)


# ---------------------------------------------------------------- MODULE_PROBES


def test_module_probes_include_m21_and_m23_and_flag_missing_modules():
    assert evaluate.MODULE_PROBES["M21"](detectors.rules) is True
    assert evaluate.MODULE_PROBES["M23"](detectors.rules) is True
    c1 = s2_case("C1", strong_ids={"fda_application": ["BLA 761308"]}, basis=["M23"])
    h6 = s2_case("H6", strong_ids={"cde_acceptance": ["CXHS1"]}, basis=["M45"])
    h7 = s2_case("H7", strong_ids={"nmpa_url": ["https://example"]}, basis=["待定:药监局公告"])
    assert evaluate.modules_missing(c1) == []
    assert evaluate.modules_missing(h6) == ["M45"]
    assert evaluate.modules_missing(h7) == ["待定:药监局公告"]


# ---------------------------------------------------------------- M21 CDE


def test_s2_cde_btd_pushed_and_records_native_window_block_on_old_event():
    v_old = cde_gs_ver(
        "v1", "r1", category="突破性治疗品种", drug="注射用YL201", applicant="苏州宜联生物医药有限公司",
        accept_no="CXSL2200217", notice_date="2024-10-24", first_seen="2026-11-28T12:00:00Z",
    )
    v_other = cde_gs_ver(
        "v2", "r2", category="突破性治疗品种", drug="注射用YL201", applicant="苏州宜联生物医药有限公司",
        accept_no="CXSL2200217", notice_date="2026-05-28", first_seen="2026-11-28T12:00:00Z",
    )
    src = FakeS2Src(records={"cde_gs": [v_old, v_other]})
    c = s2_case(
        "H1", strong_ids={"cde_acceptance": ["CXSL2200217"]}, day="2024-10-24",
        date_kind="cde_publish_date", basis=["M21"], expect=True,
    )
    rec = evaluate.judge(c, src)
    assert rec["verdict"] == "pushed"
    assert rec["via"] == "fabric_current_substitute"
    assert rec["events"] == ["list_new:btd"]
    assert rec["s2_source"] == "cde_gs" and rec["s2_list"] == "btd"
    assert rec["native_blocked"] == "new_window"
    assert rec["used_model_country"] is False


def test_s2_cde_data_protection_and_conditional_new_indication_are_not_pushed():
    v_dp = cde_gs_ver(
        "vdp", "rdp", category="药品试验数据保护", drug="纳基奥仑赛注射液", applicant="合源生物",
        accept_no="CXSS2600081", approval_date="2026-11-25", first_seen="2026-11-28T12:10:00Z",
    )
    v_cond = cde_ftjpz_ver(
        "vcond", "rcond", drug="塞伐艾替尼片", holder="Bayer",
        indications=[
            ("新适应症", "2026-11-03", "所附条件研究进行中"),
            ("旧适应症", "2026-04-14", "所附条件研究进行中"),
        ],
    )
    src = FakeS2Src(records={"cde_gs": [v_dp], "cde_ftjpz": [v_cond]})
    c_dp = s2_case(
        "H9", strong_ids={"cde_acceptance": ["CXSS2600081"]}, day="2026-11-25",
        date_kind="cde_approval_date", basis=["M21"], expect=False,
    )
    r_dp = evaluate.judge(c_dp, src)
    assert r_dp["verdict"] == "not_pushed" and r_dp["via"] == "fabric"
    assert r_dp["events"] == ["list_new:data_protection"] and r_dp["s2_disposition"] == "ledger"

    c_add = s2_case(
        "H11", strong_ids={"cde_acceptance": [], "drug_name": ["塞伐艾替尼片"]}, day="2026-11-03",
        date_kind="cde_approval_date", basis=["M21"], expect=False,
    )
    r_add = evaluate.judge(c_add, src)
    assert r_add["verdict"] == "not_pushed" and r_add["events"] == ["conditional_new_indication"]
    assert r_add["s2_disposition"] == "listed"

    # Earlier indication on the same conditional record trims future 2026-11-03 indication as of 2026-04-20
    c_first = s2_case(
        "X1a", strong_ids={"cde_acceptance": [], "drug_name": ["塞伐艾替尼片"]}, day="2026-04-14",
        date_kind="cde_approval_date", basis=["M21"], expect="disputed",
    )
    r_first = evaluate.judge(c_first, src)
    assert r_first["verdict"] == "pushed" and r_first["events"] == ["list_new:conditional"]


def test_s2_cde_cutoff_reads_as_of_version_not_future_version():
    v1 = cde_gs_ver(
        "v1", "r10", category="突破性治疗品种", drug="注射用YL202", applicant="苏州宜联",
        accept_no="CXSL2200455", notice_date="2026-11-23", stage="拟纳入（公示中）",
        first_seen="2026-11-28T12:02:00Z",
    )
    v2 = cde_gs_ver(
        "v2", "r10", category="突破性治疗品种", drug="注射用YL202", applicant="苏州宜联",
        accept_no="CXSL2200455", notice_date="2026-11-23", stage="已纳入",
        first_seen="2026-12-02T01:29:00Z",
    )
    src = FakeS2Src(records={"cde_gs": [v1, v2]}, diffs={"v2": {"from_version_id": "v1"}})
    c = s2_case(
        "H10", strong_ids={"cde_acceptance": ["CXSL2200455"]}, day="2026-11-23",
        date_kind="cde_publish_date", basis=["M21"], expect="disputed",
    )
    rec = evaluate.judge(c, src)
    assert rec["via"] == "fabric"  # v1 was already collected before as_of=2026-11-30
    assert rec["verdict"] == "pushed" and rec["events"] == ["list_new:btd"]


# ---------------------------------------------------------------- M23 FDA CRL & Recall


def test_s2_fda_crl_distinguishes_confirmed_china_pending_model_and_foreign():
    v_c1 = fda_crl_ver(
        "vc1", "CRL_BLA761308_20260709", company="Jiangsu Hengrui Pharmaceuticals Co., Ltd.",
        apps=["BLA 761308"], letter_date="2026-07-09",
    )
    v_c2 = fda_crl_ver(
        "vc2", "CRL_NDA219846_20251023", company="Shanghai Auzone Biological Technology Co., Ltd.",
        apps=["NDA 219846"], letter_date="2025-10-23",
    )
    v_d3 = fda_crl_ver(
        "vd3", "CRL_BLA125745_20250115", company="Atara Biotherapeutics, Inc.",
        apps=["BL 125745"], letter_date="2025-01-15",
    )
    countries = [
        {
            "name_norm": "jiangsu hengrui pharmaceuticals",
            "country": "CN",
            "method": "model",
            "review_state": "pending",
        },
        {
            "name_norm": "shanghai auzone biological technology",
            "country": "CN",
            "method": "sponsor_table",
            "review_state": "confirmed",
        },
        {"name_norm": "atara biotherapeutics", "country": "US", "method": "model", "review_state": None},
    ]
    src = FakeS2Src(records={"fda_crl": [v_c1, v_c2, v_d3]}, countries=countries)

    r_c1 = evaluate.judge(
        s2_case("C1", strong_ids={"fda_application": ["BLA 761308"]}, day="2026-07-09",
                date_kind="fda_letter_date", basis=["M23"], expect=True),
        src,
    )
    assert r_c1["verdict"] == "not_pushed" and r_c1["miss_reason"] == "gate"
    assert r_c1["used_model_country"] is True and r_c1["native_blocked"] == "first_load_until"
    assert r_c1["gate_gaps"] == ["country_unverified:模型判为中国"]

    r_c2 = evaluate.judge(
        s2_case("C2", strong_ids={"fda_application": ["NDA 219846"]}, day="2025-10-23",
                date_kind="fda_letter_date", basis=["M23"], expect=True),
        src,
    )
    assert r_c2["verdict"] == "pushed" and r_c2["events"] == ["fda_crl"]
    assert r_c2["used_model_country"] is False

    # BL 125745 matches BLA 125745 via ident_key digits normalization
    r_d3 = evaluate.judge(
        s2_case("D3", strong_ids={"fda_application": ["BLA 125745"]}, day="2025-01-15",
                date_kind="fda_letter_date", basis=["M23"], expect=False),
        src,
    )
    assert r_d3["verdict"] == "not_pushed" and r_d3["not_pushed_because"] == "out_of_scope"
    assert r_d3["used_model_country"] is True


def test_s2_fda_recall_handles_taiwan_class_ii_class_i_and_jiangsu_and_dedupes():
    rows = [
        fda_recall_ver("vr1", "r1", rnum="D-0743-2026", firm="Sunny Pharmtech", country="Taiwan",
                       city="Taoyuan", cls="Class I", publish_date="2026-08-12", event_id="EV_TW"),
        fda_recall_ver("vr2", "r2", rnum="D-0744-2026", firm="Sunny Pharmtech", country="Taiwan",
                       city="Taoyuan", cls="Class I", publish_date="2026-08-12", event_id="EV_TW"),
        fda_recall_ver("vr3", "r3", rnum="D-0379-2026", firm="Harbin Biotech", country="China",
                       city="Haerbin", cls="Class II", publish_date="2026-03-11", event_id="EV_HB"),
        fda_recall_ver("vr4", "r4", rnum="D-0453-2025", firm="Enshi Trading", country="China",
                       city="Unknown", cls="Class I", publish_date="2025-06-04", event_id="EV_ES"),
        fda_recall_ver("vr5", "r5", rnum="D-0247-2025", firm="Wuxi Factory", country="China",
                       city="Wuxi", cls="Class II", publish_date="2025-03-05", event_id="EV_WX"),
    ]
    src = FakeS2Src(records={"fda_api_enforcement": rows})

    r_tw = evaluate.judge(
        s2_case("D4", strong_ids={"recall_number": ["D-0743-2026", "D-0744-2026"]}, day="2026-08-12",
                date_kind="fda_recall_publish_date", basis=["M23"], expect=False),
        src,
    )
    assert r_tw["verdict"] == "not_pushed" and r_tw["not_pushed_because"] == "out_of_scope"
    assert r_tw["events"] == ["fda_recall_taiwan"]

    r_c2 = evaluate.judge(
        s2_case("D5", strong_ids={"recall_number": ["D-0379-2026"]}, day="2026-03-11",
                date_kind="fda_recall_publish_date", basis=["M23"], expect=False),
        src,
    )
    assert r_c2["verdict"] == "not_pushed" and r_c2["not_pushed_because"] == "gate"

    r_c1 = evaluate.judge(
        s2_case("X3", strong_ids={"recall_number": ["D-0453-2025"]}, day="2025-06-04",
                date_kind="fda_recall_publish_date", basis=["M23"], expect="disputed"),
        src,
    )
    assert r_c1["verdict"] == "pushed" and r_c1["events"] == ["fda_recall"]

    r_js = evaluate.judge(
        s2_case("C3", strong_ids={"recall_number": ["D-0247-2025"]}, day="2025-03-05",
                date_kind="fda_recall_publish_date", basis=["M23"], expect="disputed"),
        src,
    )
    assert r_js["verdict"] == "pushed" and r_js["events"] == ["fda_recall"]


def test_s2_quota_limits_to_three_cards_per_week_and_never_reads_clock(monkeypatch):
    versions = [
        cde_gs_ver(f"v{i}", f"r{i}", category="突破性治疗品种", drug=f"药{i}", applicant="某公司",
                   accept_no=f"CXSL260000{i}", notice_date="2026-11-12")
        for i in range(1, 5)
    ]
    cases = [
        s2_case(f"Q{i}", strong_ids={"cde_acceptance": [f"CXSL260000{i}"]}, day="2026-11-12")
        for i in range(1, 5)
    ]
    src = FakeS2Src(records={"cde_gs": versions})

    class NoClock(datetime):
        @classmethod
        def now(cls, tz=None):
            raise AssertionError("verdict read the clock")

    monkeypatch.setattr(evaluate_s2, "datetime", NoClock)
    records = [evaluate.judge(c, src) for c in cases]
    evaluate.apply_quota(records, 3, signal="S2")
    assert [r["verdict"] for r in records] == ["pushed", "pushed", "pushed", "not_pushed"]
    assert records[3]["miss_reason"] == "over_quota"


# ---------------------------------------------------------------- A1 ReadOnlyAtlas & first_done


def test_readonly_atlas_reads_cached_first_phase3_claim_and_blocks_uncached_write():
    class StrictAtlas:
        def __init__(self, trials):
            self._trials = trials
            self.fp3_called = False

        def trial(self, nct):
            return self._trials.get(nct)

        def drug_regulatory(self, oid):
            return {"regulatory": []}

        def first_phase3(self, nct):
            self.fp3_called = True
            raise AssertionError("must not call live first-phase3 endpoint in read-only mode")

    cached_claim = {
        "claim_id": 100,
        "predicate": "trial.first_phase3",
        "value": {"applicable": True, "suspected_first": True, "first_posted": "2026-07-07", "checks": []},
    }
    raw = StrictAtlas({
        "NCT07687459": {
            "phase": ["PHASE3"],
            "sponsor": {"country": "HK", "country_method": "model", "china": True},
            "claims": [cached_claim],
        },
        "NCT00000001": {
            "phase": ["PHASE3"],
            "sponsor": {"country": "CN", "country_method": "model", "china": True},
            "claims": [],
        },
    })
    ro = evaluate_s2.ReadOnlyAtlas(raw)
    ans_hit = ro.first_phase3("NCT07687459")
    assert ans_hit["cached"] is True and ans_hit["suspected_first"] is True
    with pytest.raises(AtlasError) as exc_info:
        ro.first_phase3("NCT00000001")
    assert exc_info.value.code == "http_503"
    assert ro.had_first_phase3_miss("NCT00000001") is True
    assert raw.fp3_called is False

    # Sources defaults to read_only_atlas=True in Stage 1; explicit False preserves raw Atlas for Stage 2
    s_default = evaluate.Sources(None, raw, "2026-12-02T00:00:00Z")
    assert isinstance(s_default.atlas, evaluate_s2.ReadOnlyAtlas)
    s_opt_out = evaluate.Sources(None, raw, "2026-12-02T00:00:00Z", read_only_atlas=False)
    assert s_opt_out.atlas is raw


def test_atlas_503_readonly_response_marks_first_phase3_uncached_without_crashing():
    class Atlas503:
        def trial(self, nct):
            return {
                "phase": ["PHASE3"],
                "sponsor": {"country": "HK", "country_method": "model", "china": True},
                "claims": [],
            }

        def drug_regulatory(self, oid):
            return {"regulatory": []}

        def first_phase3(self, nct):
            raise AtlasError("http_503", '{"status": "覆盖不全"}')

    class FakeSrc:
        def __init__(self, atlas_obj):
            self.atlas = atlas_obj

        def version(self, nct):
            return {
                "version_id": "v",
                "source_record_id": nct,
                "source_updated_at": {"value": "2026-10-13"},
                "facts": {
                    "status": "RECRUITING", "enrollment": 320, "phase": ["PHASE3"],
                    "interventions": [{"type": "DRUG", "name": "INS018_055"}],
                    "lead_sponsor": {"name": "InSilico", "class": "INDUSTRY"},
                    "design_info": {"allocation": "RANDOMIZED"}, "locations": [],
                },
            }

        def diff(self, version):
            return {}

        def first_posted(self, version):
            return "2026-07-07"

        def trial(self, nct):
            return self.atlas.trial(nct)

    a1 = {
        "id": "A1", "signal": "S1", "event": "a1", "strong_ids": {"nct": ["NCT07687459"]},
        "event_date": "2026-07-07", "date_kind": "ct_first_post", "expect_card": True,
        "why": "", "rule_basis": ["M11", "M12"], "source_url": [], "source_level": "first_hand",
        "pending": None, "replay": "now", "labeled_by": "t", "labeled_at": "2026-12-02", "frozen_after": None,
    }
    # Both live Atlas 503 and ReadOnlyAtlas cache miss produce identical safe uncached diagnostics
    for atl in (Atlas503(), evaluate_s2.ReadOnlyAtlas(Atlas503())):
        rec = evaluate.judge(a1, FakeSrc(atl))
        assert rec["verdict"] == "not_pushed" and rec["events"] == ["new_registration"]
        assert rec["first_phase3_uncached"] is True


def test_a1_first_done_prevents_duplicate_first_phase3_upgrade():
    class FakeSrc:
        def __init__(self, atlas_obj, first_done=None):
            self.atlas = atlas_obj
            self.first_done = first_done

        def version(self, nct):
            return {
                "version_id": "v",
                "source_record_id": nct,
                "source_updated_at": {"value": "2026-10-13"},
                "facts": {
                    "status": "RECRUITING", "enrollment": 320, "phase": ["PHASE3"],
                    "interventions": [{"type": "DRUG", "name": "INS018_055"}],
                    "lead_sponsor": {"name": "InSilico", "class": "INDUSTRY"},
                    "design_info": {"allocation": "RANDOMIZED"}, "locations": [],
                },
            }

        def diff(self, version):
            return {}

        def first_posted(self, version):
            return "2026-07-07"

        def trial(self, nct):
            return self.atlas.trial(nct)

    class CachedAtlas:
        def trial(self, nct):
            return {
                "phase": ["PHASE3"],
                "sponsor": {"country": "HK", "country_method": "model", "china": True},
                "claims": [{
                    "claim_id": 1,
                    "predicate": "trial.first_phase3",
                    "value": {
                        "applicable": True,
                        "suspected_first": True,
                        "first_posted": "2026-07-07",
                        "checks": [],
                    },
                }],
            }

        def drug_regulatory(self, oid):
            return {"regulatory": []}

        def first_phase3(self, nct):
            raise AssertionError("ReadOnlyAtlas should not call live first_phase3")

    a1 = {
        "id": "A1", "signal": "S1", "event": "a1", "strong_ids": {"nct": ["NCT07687459"]},
        "event_date": "2026-07-07", "date_kind": "ct_first_post", "expect_card": True,
        "why": "", "rule_basis": ["M11", "M12"], "source_url": [], "source_level": "first_hand",
        "pending": None, "replay": "now", "labeled_by": "t", "labeled_at": "2026-12-02", "frozen_after": None,
    }
    ro = evaluate_s2.ReadOnlyAtlas(CachedAtlas())
    pushed = evaluate.judge(a1, FakeSrc(ro))
    assert pushed["verdict"] == "pushed" and "first_phase3" in pushed["events"]

    skipped = evaluate.judge(a1, FakeSrc(ro, first_done=lambda _nct: True))
    assert skipped["verdict"] == "not_pushed" and skipped["events"] == ["new_registration"]


# ---------------------------------------------------------------- Stage 1 dry-run & zero-DB-write


def test_dry_run_never_touches_db_or_disk_and_marks_stage1_preview(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(evaluate, "OUT_DIR", str(tmp_path))

    def forbid_db():
        raise AssertionError("dry-run must not open or write to the database")

    monkeypatch.setattr(db, "session", forbid_db)
    v = cde_gs_ver(
        "v1", "r1", category="突破性治疗品种", drug="药1", applicant="公司",
        accept_no="CXHL2401266", notice_date="2026-11-12",
    )
    cases = [
        s2_case("H2", strong_ids={"cde_acceptance": ["CXHL2401266"]}, day="2026-11-12"),
        s2_case("H6", strong_ids={"cde_acceptance": ["CXHS2600146"]}, day="2026-11-03", basis=["M45"]),
        s2_case("C4", strong_ids={"drug_name": ["替恩戈替尼片"]}, day="2026-08-04", replay="needs_cde"),
    ]
    bank = tmp_path / "bank.json"
    bank.write_text(json.dumps({"bank_version": "test", "cases": cases}), encoding="utf-8")
    src = FakeS2Src(records={"cde_gs": [v]})

    rc = evaluate.main(["--all", "--dry-run", "--bank", str(bank)], src=src)
    assert rc == 0
    assert list(tmp_path.glob("eval-*.json")) == []
    lines = capsys.readouterr().out.strip().splitlines()
    assert "阶段 1 预演" in lines[0]
    assert "不作正式可判题数和正式分数" in lines[0]
    summary = json.loads(lines[-1])
    assert summary["preview"] is True and summary["official"] is False
    assert summary["official_tally_disabled"] is True
    assert "buckets" not in summary and "missed" not in summary and "miss_reasons" not in summary
    assert "stage1_dry_run_only" in summary["not_official_because"]
    assert summary["has_score_key"] is False
    assert summary["stage1_diagnostics"]["by_verdict"]["pushed"] == 1
    assert summary["stage1_diagnostics"]["by_verdict"]["rule_missing"] == 1
    assert summary["stage1_diagnostics"]["by_verdict"]["unjudged"] == 1
    assert summary["stage1_diagnostics"]["by_signal_pipeline"]["S2"] == {
        "cases": 3, "pipeline_ran": 1, "rule_missing": 1, "unjudged": 1,
    }
    # Direct run_all(..., dry_run=True) also disables official tally fields in result
    res = evaluate.run_all(cases, src, mode="all", bank_sha="s", bank_version="t", dry_run=True)
    assert res["official_tally_disabled"] is True
    assert res["tally"]["disabled_in_preview"] is True
    assert "by_signal" not in res["tally"] and "misses" not in res["tally"]
    assert not evaluate._has_key(res)


def test_s2_card_lists_gate_and_old_crl_gate(monkeypatch):
    v_pri = cde_gs_ver(
        "vp", "rp", category="优先审评品种", drug="新药P", applicant="成都某公司",
        accept_no="CXSS2600168", notice_date="2026-09-28",
    )
    rule_no_pri = {**evaluate_s2.s2.rules(), "card_lists": ["btd", "conditional"]}
    monkeypatch.setattr(evaluate_s2.s2, "rules", lambda: rule_no_pri)
    r_pri = evaluate.judge(
        s2_case("H4", strong_ids={"cde_acceptance": ["CXSS2600168"]}, day="2026-09-28"),
        FakeS2Src(records={"cde_gs": [v_pri]}),
    )
    assert r_pri["verdict"] == "not_pushed" and r_pri["miss_reason"] == "no_event"

    # Old CRL (>2 years before first_seen_at when already visible before as_of)
    v_old = fda_crl_ver(
        "vo", "CRL_OLD", company="Shanghai Auzone Biological Technology Co., Ltd.",
        apps=["NDA 219846"], letter_date="2023-01-10", first_seen="2026-12-01T00:00:00Z",
    )
    countries = [{
        "name_norm": "shanghai auzone biological technology",
        "country": "CN",
        "method": "sponsor_table",
        "review_state": "confirmed",
    }]
    # Directly verify _fda_crl_verdict on an fda_crl_old signal
    out = evaluate_s2._fda_crl_verdict(
        s2_case("OLD", strong_ids={"fda_application": ["NDA 219846"]}, day="2023-01-10",
                date_kind="fda_letter_date", basis=["M23"]),
        {
            "events": [{"kind": "fda_crl_old", "class": "normal"}],
            "event_date": "2023-01-10",
            "list": "fda_crl",
            "disposition": "listed",
            "order_key": [0],
            "gate": {"pass": True, "weights": []},
        },
        {"verdict": "china", "why": ""},
        {"via": "fabric", "used_model_country": False, "s2_source": "fda_crl"},
    )
    assert out["pushed"] is False and out["miss"] == "gate"
    assert out["gate_gaps"] == ["crl_older_than_2_years"]
    assert v_old["facts"]["letter_date"] == "2023-01-10" and countries[0]["country"] == "CN"
