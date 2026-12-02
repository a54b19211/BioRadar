"""链二（T1-09）单元测试：覆盖《09》规则层、穿透四铁律、写卡铁律、动态流与异常脱敏。"""

import json
from datetime import UTC, date, datetime

import httpx
import pytest

from bioradar.adapters.atlas import Atlas, AtlasAmbiguousError, AtlasError
from bioradar.config import Settings
from bioradar.research import cards, detectors, ripple
from bioradar.research.ontology_envelope import (
    DRUG_IDENTITY_DISCLOSURE,
    HISTORY_CLOSED_MESSAGE,
    NATURE_FACT,
    NATURE_LEAD,
    SKELETON_SOURCE_TIER,
    STATUS_AMBIGUOUS_CANDIDATES,
    STATUS_HISTORY_CLOSED,
    STATUS_INCOMPLETE_COVERAGE,
    STATUS_OK,
    STATUS_UNRESOLVED_OBJECT,
    TRIAL_COUNT_SCOPE_DISCLOSURE,
    UNRESOLVED_DRUG_IDENTITY_DISCLOSURE,
)
from bioradar.research.ripple_facts import (
    PERSONAL_SPONSOR_LABEL,
    compare_action_direction,
    describe_date_change,
    format_drug_title_label,
    format_skeleton_indications,
    sanitize_sponsor_list,
    sanitize_sponsor_name,
    to_feed_item,
)


def _sample_peers_payload(
    *,
    peers: list[dict] | None = None,
    not_connected: list[dict] | None = None,
    target_status: str = "known",
    own_targets: list[dict] | None = None,
) -> dict:
    own = (
        own_targets
        if own_targets is not None
        else [
            {
                "gene": "GLP1R",
                "steps": [
                    {
                        "rel": "TARGETS",
                        "date": "2026-09-09",
                        "ref": "skel:1:22781",
                        "source_dbs": ["OPEN_TARGETS"],
                        "tier": SKELETON_SOURCE_TIER,
                        "source_kind": "public_db",
                        "source_name": "OptimusKG 3.2",
                        "relation": "ANTAGONIST",
                    }
                ],
            }
        ]
    )
    default_peers = [
        {
            "nature": "线索",
            "gene": "GLP1R",
            "gene_keys": ["ENSG00000112164"],
            "peer": "PEER_A",
            "peer_keys": ["CHEMBL1001"],
            "origin": "skeleton",
            "max_phase": "PHASE3",
            "phase_rank": 4,
            "trial_count": 5,
            "sponsors": ["GlaxoSmithKline", "Jane Doe"],
            "best_source": "public_db",
            "target_model_only": False,
            "target_steps": [
                {
                    "rel": "TARGETS",
                    "date": "2026-09-09",
                    "ref": "skel:1:13451",
                    "source_dbs": ["OPEN_TARGETS"],
                    "tier": SKELETON_SOURCE_TIER,
                    "source_kind": "public_db",
                    "source_name": "OptimusKG 3.2",
                    "relation": "AGONIST",
                },
                {
                    "rel": "TARGETS",
                    "date": "2026-09-09",
                    "ref": "skel:1:35031",
                    "source_dbs": ["DRUG_BANK"],
                    "tier": SKELETON_SOURCE_TIER,
                    "source_kind": "public_db",
                    "source_name": "OptimusKG 3.2",
                    "relation": "TARGET",
                },
            ],
            "own_target_steps": own[0]["steps"] if own else [],
            "trials": [
                {
                    "nct": "NCT99990001",
                    "phases": ["PHASE3"],
                    "status": "RECRUITING",
                    "first_posted": "2025-01-01",
                    "sponsor": "John A. Smith, MD",
                    "steps": [
                        {
                            "rel": "TESTS",
                            "ref": "claim:1001",
                            "tier": "官方栏目原样",
                            "source_kind": "registry",
                            "version_id": "a" * 64,
                            "version_label": "a" * 12,
                        }
                    ],
                }
            ],
        },
        {
            "nature": "线索",
            "gene": "GLP1R",
            "gene_keys": ["ENSG00000112164"],
            "peer": "PEER_B_GENERIC",
            "peer_keys": ["CHEMBL1002"],
            "origin": "skeleton",
            "max_phase": "PHASE2",
            "phase_rank": 3,
            "trial_count": 2,
            "sponsors": ["Steno Diabetes Center Copenhagen"],
            "best_source": "public_db",
            "target_model_only": False,
            "target_steps": [
                {
                    "rel": "TARGETS",
                    "date": "2026-09-09",
                    "ref": "skel:1:31830",
                    "source_dbs": ["DRUG_BANK"],
                    "tier": SKELETON_SOURCE_TIER,
                    "source_kind": "public_db",
                    "source_name": "OptimusKG 3.2",
                    "relation": "TARGET",
                }
            ],
            "own_target_steps": own[0]["steps"] if own else [],
            "trials": [],
        },
        {
            "nature": "线索",
            "gene": "GLP1R",
            "gene_keys": ["ENSG00000112164"],
            "peer": "PEER_C_SKELETON_ONLY",
            "peer_keys": ["CHEMBL1003"],
            "origin": "skeleton",
            "max_phase": "",
            "phase_rank": 0,
            "trial_count": 0,
            "sponsors": [],
            "best_source": "public_db",
            "target_model_only": False,
            "target_steps": [
                {
                    "rel": "TARGETS",
                    "date": "2026-09-09",
                    "ref": "skel:1:23728",
                    "source_dbs": ["OPEN_TARGETS"],
                    "tier": SKELETON_SOURCE_TIER,
                    "source_kind": "public_db",
                    "source_name": "OptimusKG 3.2",
                    "relation": "AGONIST",
                }
            ],
            "own_target_steps": own[0]["steps"] if own else [],
            "trials": [],
        },
    ]
    return {
        "graph": {
            "build_id": 3,
            "built_at": "2026-12-02T15:23:53+00:00",
            "skeleton": "OptimusKG 3.2",
            "skeleton_license": "CC BY-NC-SA 4.0",
        },
        "not_connected": (
            not_connected
            if not_connected is not None
            else [{"name": "骨架外药的靶点线（drug.target.*）", "owner": "M24"}]
        ),
        "drug": [{"key": "CHEMBL4297949", "name": "SAMPLE_DRUG"}],
        "peer_count": len(default_peers if peers is None else peers),
        "peers": default_peers if peers is None else peers,
        "own_targets": own,
        "target_status": target_status,
    }


class FakeAtlas:
    def __init__(
        self,
        *,
        trial_data: dict | None = None,
        peers_data: dict | None = None,
        peers_exc: Exception | None = None,
        search_data: dict | None = None,
        detail_data: dict | None = None,
        reg_data: dict | None = None,
        org_data: dict | None = None,
    ):
        self.trial_data = trial_data
        self.peers_data = peers_data
        self.peers_exc = peers_exc
        self.search_data = search_data
        self.detail_data = detail_data
        self.reg_data = reg_data
        self.org_data = org_data
        self.calls: list[tuple[str, str]] = []

    def trial(self, nct: str):
        self.calls.append(("trial", nct))
        return self.trial_data

    def drug_peers(self, ref: str, *, limit: int = 200, trial_limit: int = 20):
        self.calls.append(("drug_peers", ref))
        if self.peers_exc is not None:
            raise self.peers_exc
        return self.peers_data

    def search_objects(self, q: str, **kwargs):
        self.calls.append(("search_objects", q))
        return self.search_data

    def object_detail(self, ref: str, **kwargs):
        self.calls.append(("object_detail", ref))
        return self.detail_data

    def drug_regulatory(self, object_id: str):
        self.calls.append(("drug_regulatory", object_id))
        return self.reg_data

    def org_activity(self, ref: str, *, limit: int = 200):
        self.calls.append(("org_activity", ref))
        return self.org_data


class FakeFabric:
    def __init__(self, records: dict, diffs: dict, reg_docs: dict | None = None):
        self.records = records
        self.diffs = diffs
        self.reg_docs = reg_docs or {}

    def _get(self, path, params):
        if path == "/api/fabric/records":
            nct = params["source_record_ids"][0]
            return {"items": [self.records[nct]]}
        if path.startswith("/api/fabric/versions/"):
            vid = path.rsplit("/", 1)[-1]
            return self.records[vid]
        raise AssertionError(f"unexpected path: {path}")

    def registry_changes(self, source, version_ids, *, is_demo, mode, cutoff):
        return {vid: self.diffs[vid] for vid in version_ids if vid in self.diffs}

    def read_versions(self, source, refs, *, is_demo, cutoff=None, now=None, **kwargs):
        out = []
        for rec_id, vid in refs:
            if (source, rec_id, vid) in self.reg_docs:
                out.append(self.reg_docs[(source, rec_id, vid)])
        return out, []


# ── 1. 日期精度不虚标 ─────────────────────────────────────────────────
def test_month_precision_date_never_invents_day_shift():
    month_to_day = describe_date_change("主完成日期", "2026-08", "2028-08-15", "ESTIMATED", "ESTIMATED")
    assert month_to_day["text"] == "主完成日期从 2026 年 8 月改为 2028 年 8 月 15 日（旧版只精确到月）"
    assert month_to_day["days_diff"] is None and month_to_day["exact_day_shift"] is False
    assert "745" not in month_to_day["text"] and "天" not in month_to_day["text"]

    month_to_day_2 = describe_date_change("主完成日期", "2027-04", "2028-12-01")
    assert month_to_day_2["text"] == "主完成日期从 2027 年 4 月改为 2028 年 12 月 1 日（旧版只精确到月）"
    assert "610" not in month_to_day_2["text"] and "天" not in month_to_day_2["text"]

    day_to_month = describe_date_change("主完成日期", "2026-08-15", "2028-08")
    assert day_to_month["text"] == "主完成日期从 2026 年 8 月 15 日改为 2028 年 8 月（新版只精确到月）"
    assert day_to_month["days_diff"] is None

    both_month = describe_date_change("主完成日期", "2026-08", "2028-08")
    assert both_month["text"] == "主完成日期从 2026 年 8 月改为 2028 年 8 月（两版均只精确到月）"
    assert both_month["days_diff"] is None

    both_day = describe_date_change("主完成日期", "2027-04-01", "2028-12-01")
    assert both_day["days_diff"] == 610 and both_day["exact_day_shift"] is True
    assert both_day["text"] == "主完成日期从 2027 年 4 月 1 日改为 2028 年 12 月 1 日（推迟 610 天）"

    earlier = describe_date_change("主完成日期", "2028-05-10", "2028-04-10")
    assert earlier["days_diff"] == -30 and "提前 30 天" in earlier["text"]


# ── 2. 作用方向护栏 ───────────────────────────────────────────────────
def test_action_direction_guardrail_only_reports_when_explicit_and_different():
    own_ant = [{"relation": "ANTAGONIST", "ref": "skel:1:22781"}]
    peer_ago = [{"relation": "AGONIST", "ref": "skel:1:13451"}, {"relation": "TARGET", "ref": "skel:1:35031"}]
    res_diff = compare_action_direction(own_ant, peer_ago)
    assert res_diff["direction_differs"] is True
    assert res_diff["note"] is not None and "作用方向不同" in res_diff["note"]

    peer_generic = [{"relation": "TARGET", "ref": "skel:1:31830"}]
    res_gen = compare_action_direction(own_ant, peer_generic)
    assert res_gen["direction_differs"] is False and res_gen["note"] is None

    res_empty = compare_action_direction(own_ant, [{"ref": "skel:1:99"}])
    assert res_empty["direction_differs"] is False and res_empty["note"] is None

    res_same = compare_action_direction([{"action_type": "AGONIST"}], peer_ago)
    assert res_same["direction_differs"] is False and res_same["note"] is None


# ── 3. 个人申办方强制脱敏 ─────────────────────────────────────────────
def test_personal_sponsor_names_are_redacted_while_institutions_stay():
    institutions = [
        "GlaxoSmithKline",
        "AstraZeneca",
        "Hoffmann-La Roche",
        "The University of Texas Health Science Center at San Antonio",
        "Seoul National University Hospital",
        "Steno Diabetes Center Copenhagen",
        "Profil Institut für Stoffwechselforschung GmbH",
        "Amsterdam UMC, location VUmc",
        "GynOncTrials",
        "D3 Bio (Wuxi) Co., Ltd",
        "德昇济医药（无锡）有限公司",
    ]
    for inst in institutions:
        assert sanitize_sponsor_name(inst) == inst

    persons = [
        "Jane Doe",
        "John A. Smith, MD",
        "Dr. Alice Wong",
        "Prof. Robert Brown, PhD",
        "张三",
        "个人申办（姓名不显示）",
    ]
    for person in persons:
        assert sanitize_sponsor_name(person) == PERSONAL_SPONSOR_LABEL

    deduped = sanitize_sponsor_list(["AstraZeneca", "Jane Doe", "John Smith, MD", "AstraZeneca"])
    assert deduped == ["AstraZeneca", PERSONAL_SPONSOR_LABEL]


# ── 4. 阶段 1 历史日期硬拒绝 ──────────────────────────────────────────
def test_historical_business_or_known_date_is_explicitly_rejected_without_calling_atlas():
    atlas = FakeAtlas(peers_data=_sample_peers_payload())
    today = date(2026, 12, 2)

    r1 = ripple.event_possibly_related(
        "drug:name:sample", atlas=atlas, business_date="2026-01-01", today=today
    )
    assert r1["status"] == STATUS_HISTORY_CLOSED
    assert HISTORY_CLOSED_MESSAGE in r1["scope_statement"]
    assert r1["rejected_reason"] == HISTORY_CLOSED_MESSAGE
    assert r1["can_claim_zero"] is False and r1["items"] == []

    r2 = ripple.event_possibly_related("drug:name:sample", atlas=atlas, known_as_of="2026-10-01", today=today)
    assert r2["status"] == STATUS_HISTORY_CLOSED
    assert HISTORY_CLOSED_MESSAGE in r2["scope_statement"]
    assert atlas.calls == []  # 绝不悄悄调用 Atlas 返回今日数据


# ── 5. 四态枚举不报假零 + 翻页合计数不变 + 认药/底图/试验数口径声明 ───
def test_four_states_pagination_and_scope_disclosures():
    today = date(2026, 12, 2)

    # 存在 missing_sources（如骨架外靶点线未接入）时，即使有同行线索也必须返回 incomplete_coverage
    atlas_partial = FakeAtlas(peers_data=_sample_peers_payload())
    res_partial = ripple.event_possibly_related(
        "drug:name:sample", atlas=atlas_partial, limit=2, offset=0, today=today
    )
    assert res_partial["function_id"] == "radar.event.possibly_related"
    assert res_partial["function_version"] == "1.0"
    assert res_partial["status"] == STATUS_INCOMPLETE_COVERAGE
    assert res_partial["status_label"] == "覆盖不全"
    assert res_partial["can_claim_zero"] is False
    assert res_partial["missing_sources"] == ["骨架外药的靶点线（drug.target.*）"]
    assert res_partial["total_count"] == 3 and len(res_partial["items"]) == 2
    assert res_partial["recognized_with_trials_count"] == 2
    assert all(it["result_nature"] == NATURE_LEAD for it in res_partial["items"])
    assert DRUG_IDENTITY_DISCLOSURE in res_partial["scope_statement"]
    assert UNRESOLVED_DRUG_IDENTITY_DISCLOSURE not in res_partial["scope_statement"]
    assert TRIAL_COUNT_SCOPE_DISCLOSURE in res_partial["scope_statement"]
    assert "OptimusKG 3.2（2026-09-09，CC BY-NC-SA 非商用）" in res_partial["scope_statement"]
    assert SKELETON_SOURCE_TIER in res_partial["scope_statement"]
    assert "本库已认试验数" in res_partial["display_columns"]["recognized_trial_count"]
    assert "本库已认最高分期" in res_partial["display_columns"]["recognized_max_phase_zh"]
    # 个人申办方已脱敏
    assert "Jane Doe" not in json.dumps(res_partial, ensure_ascii=False)
    assert "John A. Smith" not in json.dumps(res_partial, ensure_ascii=False)
    assert PERSONAL_SPONSOR_LABEL in res_partial["items"][0]["sponsors"]
    assert res_partial["items"][0]["trials"][0]["sponsor"] == PERSONAL_SPONSOR_LABEL
    # 作用方向护栏：第 1 行明写 AGONIST -> 输出不同；第 2 行仅 TARGET -> 不输出
    assert res_partial["items"][0]["action_direction"]["direction_differs"] is True
    assert res_partial["items"][1]["action_direction"]["direction_differs"] is False
    assert res_partial["items"][1]["action_direction"]["note"] is None

    # 无 missing_sources 且靶点已知 → ok（翻页 total_count 不变）
    atlas_ok = FakeAtlas(peers_data=_sample_peers_payload(not_connected=[]))
    res_ok = ripple.event_possibly_related("drug:name:sample", atlas=atlas_ok, limit=2, offset=1, today=today)
    assert res_ok["status"] == STATUS_OK and res_ok["total_count"] == 3 and len(res_ok["items"]) == 2

    # unresolved_object（未认准药，绝不报假零，且口径声明防自相矛盾）
    atlas_unres = FakeAtlas(
        peers_data=None,
        search_data={
            "exact": {"ref": "drug:dev_code:D3S001"},
            "candidates": [{"ref": "drug:dev_code:D3S001", "note": "这个药是哪个药还没认准（待人核）"}],
        },
    )
    res_unres = ripple.event_possibly_related(
        "drug:dev_code:D3S001", atlas=atlas_unres, drug_name="D3S-001", today=today
    )
    assert res_unres["status"] == STATUS_UNRESOLVED_OBJECT
    assert res_unres["can_claim_zero"] is False
    assert UNRESOLVED_DRUG_IDENTITY_DISCLOSURE in res_unres["scope_statement"]
    assert DRUG_IDENTITY_DISCLOSURE not in res_unres["scope_statement"]
    assert "OptimusKG 3.2（2026-09-09，CC BY-NC-SA 非商用）" in res_unres["scope_statement"]
    assert "成分待核、靶点覆盖不全" in res_unres["scope_statement"]

    # incomplete_coverage：空清单但存在 not_connected 绝不报假零
    atlas_inc = FakeAtlas(peers_data=_sample_peers_payload(peers=[], not_connected=[{"name": "M24 未接入"}]))
    res_inc = ripple.event_possibly_related("drug:name:x", atlas=atlas_inc, today=today)
    assert res_inc["status"] == STATUS_INCOMPLETE_COVERAGE and res_inc["can_claim_zero"] is False

    # 仅 ok 且无未接入来源的空清单才允许声明真零
    atlas_true_zero = FakeAtlas(peers_data=_sample_peers_payload(peers=[], not_connected=[]))
    res_zero = ripple.event_possibly_related("drug:name:x", atlas=atlas_true_zero, today=today)
    assert res_zero["status"] == STATUS_OK and res_zero["total_count"] == 0
    assert res_zero["can_claim_zero"] is True

    # ambiguous_candidates（Atlas 409）
    cands = [{"key": "K1", "name": "A"}, {"key": "K2", "name": "B"}]
    atlas_amb = FakeAtlas(peers_exc=AtlasAmbiguousError(cands))
    res_amb = ripple.event_possibly_related("ambig", atlas=atlas_amb, today=today)
    assert res_amb["status"] == STATUS_AMBIGUOUS_CANDIDATES
    assert len(res_amb["candidates"]) == 2 and res_amb["can_claim_zero"] is False


# ── 6. 底图适应症授权与禁写“已获批” + 标题骨架常用名与原件名比对 ───────
def test_skeleton_indications_never_claim_approved():
    block = format_skeleton_indications(["obesity", "type 2 diabetes mellitus"])
    text = json.dumps(block, ensure_ascii=False)
    assert SKELETON_SOURCE_TIER in text
    assert "OptimusKG 3.2（2026-09-09，CC BY-NC-SA 非商用）" in text
    assert "已获批" not in text


def test_title_drug_label_shows_skeleton_common_name_and_original_name():
    # 骨架常用名与原件名不同 -> 显出「常用名（原件名 xxx）」
    diff_label = format_drug_title_label("exendin-(9-39)", [{"key": "CHEMBL4297949", "name": "AVEXITIDE"}])
    assert diff_label == "Avexitide（原件名 exendin-(9-39)）"

    # 骨架名与原件名归一相同 -> 直接显示原件名不重复
    same_label = format_drug_title_label("Rilzabrutinib", [{"key": "CHEMBL3702854", "name": "RILZABRUTINIB"}])
    assert same_label == "Rilzabrutinib"

    # 未认上骨架 -> 直接显示原件名
    unres_label = format_drug_title_label("D3S-001", [])
    assert unres_label == "D3S-001"


# ── 7. 完整链二穿透卡装配、穿透四铁律隔离、动态流序列化与监管 version_id ──
def test_assemble_ripple_card_hard_isolation_and_feed_item():
    vid_old, vid_new, vid_reg = "1" * 64, "2" * 64, "3" * 64
    nct = "NCT00001234"
    trial_new = {
        "source_record_id": nct,
        "version_id": vid_new,
        "title": "Study of SampleDrug in Patients",
        "source_url": f"https://clinicaltrials.gov/study/{nct}",
        "source_updated_at": {"value": "2026-11-30", "precision": "day"},
        "facts": {
            "phase": ["PHASE2"],
            "status": "RECRUITING",
            "primary_completion_date": "2028-08-15",
            "primary_completion_date_type": "ESTIMATED",
            "lead_sponsor": {"name": "Sample Pharma Inc."},
            "interventions": [{"name": "SampleDrug"}],
        },
    }
    trial_old = {
        "source_record_id": nct,
        "version_id": vid_old,
        "source_updated_at": {"value": "2025-09-09", "precision": "day"},
        "facts": {"primary_completion_date": "2026-08", "primary_completion_date_type": "ESTIMATED"},
    }
    diff = {
        "state": "processed",
        "from_version_id": vid_old,
        "changes": [
            {
                "field": "primary_completion_date",
                "json_pointer": "/protocolSection/statusModule/primaryCompletionDateStruct/date",
                "old_value": {"value": "2026-08", "present": True},
                "new_value": {"value": "2028-08-15", "present": True},
                "material": True,
            }
        ],
    }
    reg_doc_text = (
        "# 突破性治疗品种：SampleDrug胶囊（CXHL2600001）\n\n"
        "受理号：CXHL2600001\n药品名称：SampleDrug胶囊\n注册申请人：示例医药有限公司\n"
        "公示日期：2026-05-13\n公示阶段：已纳入\n"
    )
    fabric = FakeFabric(
        records={nct: trial_new, vid_old: trial_old},
        diffs={vid_new: diff},
        reg_docs={("cde_gs", "rec-btd-1", vid_reg): {"text": reg_doc_text, "url": "https://cde.example/btd"}},
    )
    atlas = FakeAtlas(
        trial_data={
            "nct": nct,
            "phase": ["PHASE2"],
            "status": "RECRUITING",
            "sponsor": {"object_id": "org:registry_name:sample pharma", "name": "Sample Pharma Inc."},
            "test_drugs": [{"object_id": "drug:dev_code:SMP001", "name": "SampleDrug"}],
        },
        peers_data={**_sample_peers_payload(), "drug": [{"key": "CHEMBL4297949", "name": "COMMONNAME"}]},
        detail_data={"graph": {"diseases": ["obesity"]}},
        reg_data={
            "regulatory": [
                {
                    "object_id": "regulatory:cde_list:btd:rec-btd-1",
                    "list": "btd",
                    "stage": "已纳入",
                    "accept_no": "CXHL2600001",
                    "drug_name": "SampleDrug胶囊",
                    "applicant": "示例医药有限公司",
                    "source_date": "2026-05-13",
                    "dates": {"公示日期": "2026-05-13"},
                    "source_id": "cde_gs",
                    "source_record_id": "rec-btd-1",
                    "version_id": vid_reg,
                    "version_label": vid_reg[:12],
                }
            ]
        },
        org_data={"trial_count": 4, "group": "集团：未接入", "not_connected": []},
    )
    card = ripple.assemble_ripple_card(
        nct, fabric=fabric, atlas=atlas, now=datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    )
    # 穿透四铁律硬隔离：正文 facts 只有原件直接事实（1 条试验 + 2 条监管），零 lead 混入
    assert len(card["facts"]) == 3
    assert all(f["result_nature"] == NATURE_FACT for f in card["facts"])
    facts_text = "\n".join(f["text"] for f in card["facts"])
    assert "PEER_A" not in facts_text and "745" not in facts_text
    assert "主完成日期从 2026 年 8 月改为 2028 年 8 月 15 日（旧版只精确到月）" in facts_text
    assert "试验变更（推迟/终止/调整）不等于机制失败" in card["penetration_disclaimer"]
    # affected_count 只算本试验 + 本药 + 受理号 = 3，绝不把 3 个同靶点同行算进去
    assert card["affected_count"] == 3
    assert card["possibly_related"]["total_count"] == 3
    assert all(it["result_nature"] == NATURE_LEAD for it in card["possibly_related"]["items"])
    # 今日动态流条目：无黑盒分、有对象芯片与原件版本直达标识
    feed = card["feed_item"]
    assert feed == to_feed_item(card)
    assert "score" not in feed and "ai_score" not in feed
    assert feed["affected_count"] == 3
    assert feed["possibly_related_summary"]["result_nature"] == NATURE_LEAD
    assert feed["possibly_related_summary"]["status"] == STATUS_INCOMPLETE_COVERAGE
    assert feed["possibly_related_summary"]["can_claim_zero"] is False
    assert "覆盖不全" in feed["ripple_hint"] and "3 项" in feed["ripple_hint"]
    assert "Commonname（原件名 SampleDrug）" in card["title_zh"]
    assert "Commonname（原件名 SampleDrug）" in feed["title_zh"]
    assert any(sv["version_id"] == vid_reg for sv in feed["source_versions"])
    assert any(c["kind"] == "application" for c in feed["object_chips"])


# ── 8. S1 监管材料 version_id 透传兼容 ───────────────────────────────
def test_s1_regulatory_material_preserves_atlas_version_id():
    vid = "d19781d7761e4949c3253e950bca315af3210c369ed202724affa707eaa36b8d"
    cfg = detectors.rules("s1")["object_gate"]["weights"]["regulatory_designation"]
    drug = {"name": "D3S-001", "object_id": "drug:dev_code:D3S001"}
    atlas = FakeAtlas(
        reg_data={
            "regulatory": [
                {
                    "object_id": "regulatory:cde_list:btd:r1",
                    "list": "btd",
                    "stage": "已纳入",
                    "source_date": "2026-05-13",
                    "version_id": vid,
                }
            ]
        }
    )
    rows, check = detectors.regulatory_designations({"test_drugs": [drug]}, "2026-11-30", cfg, atlas)
    assert check is None and rows[0]["version_id"] == vid
    (m3,) = cards._regulatory_material({"gate": {"regulatory": rows}})
    assert m3["version_id"] == vid


# ── 9. Atlas 新图方法 & BioCheck 适配 & 异常严格脱敏 ─────────────────
def test_atlas_graph_methods_and_error_redaction():
    seen_raw: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_raw.append(request.url.raw_path)
        if "exendin" in request.url.path:
            return httpx.Response(200, json={"peer_count": 15, "peers": []})
        if "/timeline" in request.url.path:
            return httpx.Response(200, json={"event_count": 2, "events": []})
        if "/activity" in request.url.path:
            return httpx.Response(200, json={"trial_count": 6, "trials": []})
        if "/object-page/search" in request.url.path:
            return httpx.Response(200, json={"status": "found", "candidates": []})
        if "missing" in request.url.path:
            return httpx.Response(404, json={"detail": "not found"})
        if "ambig" in request.url.path:
            return httpx.Response(409, json={"detail": {"candidates": [{"key": "C1"}, {"key": "C2"}]}})
        if "broken" in request.url.path:
            return httpx.Response(503, text="internal dsn postgres://user:dummy_cred@db/atlas")
        raise httpx.ConnectError("connect failed to http://user:dummy_cred@127.0.0.1:8100")

    client = httpx.Client(base_url="http://atlas.invalid", transport=httpx.MockTransport(handler))
    atlas = Atlas(Settings(atlas_url="http://atlas.invalid"), client=client)

    assert atlas.drug_peers("drug:name:exendin 9 39")["peer_count"] == 15
    assert seen_raw[0].startswith(b"/api/graph/drugs/drug:name:exendin%209%2039/peers")
    assert atlas.drug_timeline("drug:name:avexitide")["event_count"] == 2
    assert atlas.org_activity("org:registry_name:d3 bio wuxi")["trial_count"] == 6
    assert atlas.search_objects("D3S-001", business_date="2026-01-01")["status"] == "found"
    assert atlas.drug_peers("drug:dev_code:missing") is None
    with pytest.raises(AtlasAmbiguousError) as amb:
        atlas.drug_peers("ambig")
    assert len(amb.value.candidates) == 2

    with pytest.raises(AtlasError) as http_err:
        atlas.drug_peers("broken")
    assert http_err.value.code == "http_503"
    assert "dummy_cred" not in str(http_err.value) and "postgres" not in str(http_err.value)

    with pytest.raises(AtlasError) as net_err:
        atlas.drug_peers("neterr")
    assert net_err.value.code == "unreachable"
    assert "ConnectError" in str(net_err.value) and "dummy_cred" not in str(net_err.value)


def test_cli_exception_redaction(monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise AtlasError("http_503", "sensitive-dummy-placeholder-value")

    monkeypatch.setattr(ripple, "assemble_ripple_card", boom)
    code = ripple.main(["--trial", "NCT01803451", "--dry-run"])
    err_out = capsys.readouterr().err
    assert code == 1
    parsed = json.loads(err_out)
    assert parsed == {"ok": False, "error_type": "AtlasError", "status_code": "http_503"}
    assert "sensitive-dummy-placeholder-value" not in err_out


def test_biocheck_adapter_strict_contract_and_error_redaction():
    captured = {}

    def ok_handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={"sentences": [{"id": "f1", "verdict": "supported", "reason": "ok", "quote": "q1"}]},
        )

    fake_token = "placeholder-biocheck-bearer-value"
    cfg = Settings(biocheck_url="http://biocheck.invalid", biocheck_token=fake_token)
    facts = [{"id": "f1", "kind": "fact", "text": "事实句", "cites": ["m1"], "uses": [], "extra_ignored": 1}]
    mats = [{"id": "m1", "version_id": "v1", "text": "原件", "url": "https://example.com", "label": "lbl"}]

    ok_client = httpx.Client(transport=httpx.MockTransport(ok_handler))
    res = ripple.verify_facts_with_biocheck(cfg, facts, mats, client=ok_client)
    assert res["ran"] is True and res["status_code"] == 200
    assert set(captured["body"]["materials"][0]) == {"id", "version_id", "text"}
    assert set(captured["body"]["sentences"][0]) == {"id", "kind", "text", "cites", "uses"}

    def fail_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout(f"timeout with {fake_token}")

    fail_client = httpx.Client(transport=httpx.MockTransport(fail_handler))
    err_res = ripple.verify_facts_with_biocheck(cfg, facts, mats, client=fail_client)
    assert err_res["ran"] is False and err_res["error_type"] == "ReadTimeout"
    assert fake_token not in json.dumps(err_res, ensure_ascii=False)
