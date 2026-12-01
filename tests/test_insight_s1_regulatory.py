"""M22: the weight 监管认定 (research/detectors.py regulatory_designations, the gate, the card's words)."""

from test_insight_s1 import DRUG, MNC, RULE, diff_of

from bioradar.adapters.atlas import AtlasError
from bioradar.research import cards, detectors

CFG = RULE["object_gate"]["weights"]["regulatory_designation"]
YL201 = {"name": "YL201", "object_id": "drug:dev_code:YL201"}
D3S = {"name": "D3S-001", "object_id": "drug:dev_code:D3S001"}
BY_NAME = {"name": "Toripalimab", "object_id": "drug:name:toripalimab"}


def entry(list_code="btd", stage="已纳入", date="2024-10-24", oid="regulatory:cde_list:btd:r1"):
    return {"object_id": oid, "list": list_code, "stage": stage, "source_date": date}


class FakeAtlas:
    def __init__(self, by_drug=None, fail=False):
        self.by_drug, self.fail, self.asked = by_drug or {}, fail, []

    def drug_regulatory(self, object_id):
        self.asked.append(object_id)
        if self.fail:
            raise AtlasError("unreachable")
        return {"regulatory": self.by_drug.get(object_id, [])}


def found(trial, atlas, event_date="2026-11-30"):
    return detectors.regulatory_designations(trial, event_date, CFG, atlas)


def test_a_dev_code_drug_on_the_btd_list_gives_the_weight_with_its_evidence():
    atlas = FakeAtlas({YL201["object_id"]: [entry()]})
    rows, check = found({"test_drugs": [YL201]}, atlas)
    assert check is None and len(rows) == 1
    assert rows[0] == {
        "drug": "YL201",
        "drug_id": "drug:dev_code:YL201",
        "list": "btd",
        "stage": "已纳入",
        "list_date": "2024-10-24",
        "regulatory_id": "regulatory:cde_list:btd:r1",
    }


def test_only_the_stage_taken_in_counts_and_data_protection_does_not():
    atlas = FakeAtlas(
        {
            YL201["object_id"]: [
                entry(stage="拟纳入（公示中）"),
                entry(stage="终止程序"),
                entry(list_code="data_protection", stage="已公示"),
            ]
        }
    )
    assert found({"test_drugs": [YL201]}, atlas) == ([], None)


def test_priority_and_conditional_count_and_each_list_keeps_its_earliest_entry():
    atlas = FakeAtlas(
        {
            YL201["object_id"]: [
                entry("priority", date="2025-05-01", oid="r-late"),
                entry("priority", date="2023-11-01", oid="r-early"),
                entry("conditional", date="2024-01-02", oid="r-c"),
            ]
        }
    )
    rows, _ = found({"test_drugs": [YL201]}, atlas)
    assert [(r["list"], r["list_date"], r["regulatory_id"]) for r in rows] == [
        ("conditional", "2024-01-02", "r-c"),
        ("priority", "2023-11-01", "r-early"),
    ]


def test_a_list_date_after_the_event_date_is_not_written_back():
    atlas = FakeAtlas({YL201["object_id"]: [entry(date="2026-12-01")]})
    assert found({"test_drugs": [YL201]}, atlas, "2026-11-30") == ([], None)
    assert found({"test_drugs": [YL201]}, atlas, "2026-12-01T08:00:00Z")[0] != []  # same day counts
    assert found({"test_drugs": [YL201]}, atlas, None) == ([], None)  # no event date, no weight


def test_only_dev_code_objects_are_asked_for_never_a_name():
    atlas = FakeAtlas({BY_NAME["object_id"]: [entry()]})
    assert found({"test_drugs": [BY_NAME]}, atlas) == ([], None)
    assert atlas.asked == []
    assert found({"test_drugs": []}, atlas) == ([], None) and found(None, atlas) == ([], None)
    assert found({"test_drugs": [YL201]}, None) == ([], None)


def test_atlas_failing_gives_no_weight_and_says_so_it_is_not_a_no():
    rows, check = found({"test_drugs": [YL201]}, FakeAtlas(fail=True))
    assert rows == [] and check == "failed"


def test_the_gate_adds_the_weight_last_and_keeps_old_keys_when_there_is_none():
    atlas = FakeAtlas({D3S["object_id"]: [entry(date="2026-05-13")]})
    trial = {"test_drugs": [D3S]}
    g = detectors.gate(DRUG, diff_of(), RULE, MNC, trial, atlas, "2026-11-30")
    assert g["weights"] == ["regulatory_designation"] and g["pass"] is True
    assert g["regulatory"][0]["drug"] == "D3S-001" and "reg_check" not in g
    plain = detectors.gate(DRUG, diff_of(), RULE, MNC, {"test_drugs": []}, atlas, "2026-11-30")
    assert plain == {"is_drug": True, "industry": True, "weights": [], "pass": False}
    down = detectors.gate(DRUG, diff_of(), RULE, MNC, trial, FakeAtlas(fail=True), "2026-11-30")
    assert down["reg_check"] == "failed" and down["pass"] is False


def test_a_deviation_with_only_this_weight_becomes_a_card_and_a_normal_event_stays_a_ledger_entry():
    atlas = FakeAtlas({YL201["object_id"]: [entry()]})
    g = detectors.gate(DRUG, diff_of(), RULE, MNC, {"test_drugs": [YL201]}, atlas, "2026-11-30")
    assert detectors.disposition("deviation", g) == "card" and detectors.disposition("normal", g) == "ledger"
    none = detectors.gate(DRUG, diff_of(), RULE, MNC, {"test_drugs": []}, atlas, "2026-11-30")
    assert detectors.disposition("deviation", none) == "listed"


def test_the_card_words_use_the_site_table_and_never_say_the_trial_has_the_designation():
    gate = detectors.gate(
        DRUG | {"phase": ["PHASE2"]},
        diff_of(),
        RULE,
        MNC,
        {"test_drugs": [YL201]},
        FakeAtlas({YL201["object_id"]: [entry("priority", oid="regulatory:cde_list:priority:r9")]}),
        "2026-11-30",
    )
    signal = {"trial": {"phase": ["PHASE2"], "test_drugs": [YL201]}, "gate": gate, "events": []}
    assert "有份量：监管认定（优先审评品种，已纳入）" in cards.gate_sentence(signal, DRUG)
    line = cards._reg_line(signal)
    assert line.startswith(
        "监管认定：YL201 2024-10-24 优先审评品种（按研发代号对上，已纳入；"
        "名单原件见药审中心优先审评品种栏目）"
    )
    assert "regulatory:" not in line
    (m3,) = cards._regulatory_material(signal)
    assert m3["id"] == "m3" and m3["url"].startswith("https://www.cde.org.cn/main/xxgk/listpage/")
    assert (
        "名单：优先审评品种" in m3["text"]
        and "药品：YL201；名单日期：2024-10-24；公示阶段：已纳入" in m3["text"]
    )
    assert "这类名单没有单条网址，这是官方栏目页" in m3["text"] and "regulatory:" not in m3["text"]
    assert cards._regulatory_material({"gate": {}}) == []
    assert "这个药进过优先审评品种名单（名单按适应症给，不一定是这个试验的适应症）" in line
    assert "这个试验受" not in line
    assert cards.WHY_LAST.startswith("目前只按五条判断份量：") and "监管认定" in cards.WHY_LAST.split("；")[0]
