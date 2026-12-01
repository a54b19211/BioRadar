"""S1 detector rules (research/detectors.py) and the card's sentence pruning (research/cards.py)."""

from datetime import UTC, datetime

from bioradar.adapters.atlas import AtlasError
from bioradar.research import cards, detectors

NOW = datetime(2026, 11, 25, tzinfo=UTC)
RULE = detectors.rules("s1")
MNC = detectors.mnc()


def change(field, old, new, **extra):
    return {
        "field": field,
        "material": True,
        "old_value": {"present": True, "value": old},
        "new_value": {"present": True, "value": new},
        **extra,
    }


def diff_of(*changes):
    return {"from_version_id": "a", "changes": list(changes)}


def evts(*changes, facts=None):
    return detectors.events(diff_of(*changes), facts or {}, None, RULE, NOW)


def kinds(found):
    return [(e["kind"], e["class"]) for e in found]


def date_detail(days, direction):
    return {"days": days, "direction": direction, "precision": "day"}


def outcomes(added, removed):
    return change("primary_outcomes", removed, added, detail={"added": added, "removed": removed})


# --- R3 events ---


def test_status_to_a_stop_is_deviation():
    for new in ("TERMINATED", "SUSPENDED", "WITHDRAWN"):
        found = evts(change("status", "RECRUITING", new))
        assert kinds(found) == [(f"status:{new}", "deviation")]
    assert (
        found[0]["field"] == "status" and found[0]["old"] == "RECRUITING" and found[0]["new"] == "WITHDRAWN"
    )


def test_status_to_anything_else_is_normal():
    assert kinds(evts(change("status", "RECRUITING", "COMPLETED"))) == [("status:COMPLETED", "normal")]


def test_only_material_changes_count():
    found = evts(change("status", "RECRUITING", "TERMINATED") | {"material": False})
    assert found == []


def test_enrollment_cut_needs_thirty_percent():
    assert kinds(evts(change("enrollment", 600, 320))) == [("enrollment_cut", "deviation")]
    assert evts(change("enrollment", 600, 500)) == []
    assert kinds(evts(change("enrollment", 600, 420))) == [("enrollment_cut", "deviation")]  # exactly 0.3


def test_enrollment_needs_integers_and_a_positive_old_value():
    assert evts(change("enrollment", 0, 0)) == []
    assert evts(change("enrollment", "600", 100)) == []
    assert evts(change("enrollment", 600, None)) == []


def test_actual_enrollment_below_plan_is_under_enrolled():
    facts = {"enrollment_type": "ACTUAL"}
    assert kinds(evts(change("enrollment", 600, 14), facts=facts)) == [("under_enrolled", "deviation")]


def test_enrollment_type_in_the_diff_wins_over_facts():
    both = [change("enrollment", 600, 14), change("enrollment_type", "ESTIMATED", "ACTUAL")]
    assert kinds(evts(*both, facts={"enrollment_type": "ESTIMATED"})) == [("under_enrolled", "deviation")]
    both = [change("enrollment", 600, 14), change("enrollment_type", "ACTUAL", "ESTIMATED")]
    assert kinds(evts(*both, facts={"enrollment_type": "ACTUAL"})) == [("enrollment_cut", "deviation")]


def test_primary_outcome_added_or_removed_is_a_swap():
    found = evts(outcomes(["Overall survival"], ["Progression free survival"]))
    assert kinds(found) == [("primary_outcome_swap", "deviation")]
    assert found[0]["detail"] == {"added": ["Overall survival"], "removed": ["Progression free survival"]}
    assert kinds(evts(outcomes(["ORR", "OS"], ["ORR"]))) == [("primary_outcome_swap", "deviation")]
    assert kinds(evts(outcomes([], ["ORR"]))) == [("primary_outcome_swap", "deviation")]


def test_primary_outcome_only_reworded_is_normal():
    found = evts(outcomes(["Overall survival (OS), months"], ["overall survival"]))
    assert kinds(found) == [("primary_outcome_wording", "normal")]
    assert kinds(evts(outcomes(["PFS"], ["PFS"]))) == [("primary_outcome_wording", "normal")]
    assert kinds(evts(change("primary_outcomes", [], [], detail={"same_names_content_changed": True}))) == [
        ("primary_outcome_wording", "normal")
    ]


def test_each_removed_outcome_pairs_only_once():
    # two added names both match the single removed one: the second has no partner left
    found = evts(outcomes(["Overall survival", "Overall survival at 2 years"], ["Overall survival"]))
    assert kinds(found) == [("primary_outcome_swap", "deviation")]


def test_primary_outcome_items_given_as_dicts_use_their_measure():
    found = evts(outcomes([{"measure": "Overall survival"}], [{"measure": "overall  SURVIVAL"}]))
    assert kinds(found) == [("primary_outcome_wording", "normal")]


def test_completion_delay_needs_180_days_later():
    found = evts(
        change("primary_completion_date", "2026-01-01", "2026-12-01", detail=date_detail(334, "later"))
    )
    assert kinds(found) == [("completion_delay", "deviation")]
    assert found[0]["detail"]["days"] == 334
    assert evts(change("primary_completion_date", "a", "b", detail=date_detail(179, "later"))) == []
    assert evts(change("primary_completion_date", "a", "b", detail={})) == []


def test_completion_earlier_by_180_days_is_normal():
    found = evts(change("primary_completion_date", "a", "b", detail=date_detail(-200, "earlier")))
    assert kinds(found) == [("completion_earlier", "normal")]
    assert evts(change("primary_completion_date", "a", "b", detail=date_detail(-100, "earlier"))) == []


def test_sponsor_change_compares_normalized_names():
    old, new = {"name": "Alpha Pharma", "class": "INDUSTRY"}, {"name": "Beta Bio", "class": "INDUSTRY"}
    assert kinds(evts(change("lead_sponsor", old, new))) == [("sponsor_change", "deviation")]
    same = {"name": "ALPHA  pharma.", "class": "INDUSTRY"}
    assert evts(change("lead_sponsor", old, same)) == []


def test_results_posted_only_when_true():
    assert kinds(evts(change("has_results", False, True))) == [("results_posted", "normal")]
    assert evts(change("has_results", True, False)) == []


def test_new_registration_when_recent():
    found = detectors.events({}, {}, "2026-11-10", RULE, NOW)
    assert kinds(found) == [("new_registration", "normal")]
    assert found[0]["field"] == "study_first_post_date" and found[0]["new"] == "2026-11-10"


def test_new_registration_not_when_old_or_unknown():
    assert detectors.events({}, {}, "2019-03-01", RULE, NOW) == []
    assert detectors.events({}, {}, None, RULE, NOW) == []


def test_a_version_with_a_previous_one_is_not_a_new_registration():
    assert detectors.events(diff_of(), {}, "2026-11-10", RULE, NOW) == []


def test_event_class_is_deviation_if_any():
    normal = {"class": "normal"}
    assert detectors.event_class([normal, {"class": "deviation"}]) == "deviation"
    assert detectors.event_class([normal]) == "normal"


def test_norm():
    assert detectors.norm("  Novo-Nordisk A/S,  Inc. ") == "novo nordisk a s inc"
    assert detectors.norm(None) == ""


# --- R2 scope ---


def test_scope_is_phase_two_or_three_and_a_chinese_sponsor_or_a_jiangsu_site():
    trial = {"nct": "NCT1", "phase": ["PHASE3"], "sponsor": {"china": True}}
    jiangsu = {"locations": [{"state": "Jiangsu", "country": "China"}]}
    assert detectors.in_scope(trial, {}, RULE) == {"china_sponsor": True, "jiangsu_site": False}
    assert detectors.in_scope(trial, jiangsu, RULE) == {"china_sponsor": True, "jiangsu_site": True}
    assert detectors.in_scope(trial | {"phase": ["PHASE1"]}, jiangsu, RULE) is None
    foreign = trial | {"sponsor": {"china": False, "country": "US"}}
    assert detectors.in_scope(foreign, {}, RULE) is None
    assert detectors.in_scope(foreign, jiangsu, RULE) == {"china_sponsor": False, "jiangsu_site": True}
    assert detectors.in_scope(trial | {"sponsor": None}, jiangsu, RULE)["china_sponsor"] is False
    assert detectors.in_scope(None, {}, RULE) is None


# --- R4 object gate ---

DRUG = {"interventions": [{"type": "DRUG", "name": "x"}], "lead_sponsor": {"name": "a", "class": "INDUSTRY"}}


def gate(facts, *changes):
    return detectors.gate(facts, diff_of(*changes), RULE, MNC)


def test_gate_is_drug():
    assert gate(DRUG)["is_drug"] is True
    assert gate({"interventions": [{"type": "DEVICE"}]})["is_drug"] is False
    assert gate({})["is_drug"] is False
    for kind in ("BIOLOGICAL", "GENETIC"):
        assert gate({"interventions": [{"type": kind}]})["is_drug"] is True


def test_gate_industry_from_lead_or_collaborator():
    assert gate(DRUG)["industry"] is True
    academic = {"lead_sponsor": {"name": "a", "class": "OTHER"}}
    assert gate(academic)["industry"] is False
    with_partner = academic | {"collaborators": [{"name": "b", "class": "INDUSTRY"}]}
    assert gate(with_partner)["industry"] is True


def test_gate_key_trial_by_phase_three():
    assert gate(DRUG | {"phase": ["PHASE2", "PHASE3"]})["weights"] == ["key_trial"]
    assert gate(DRUG | {"phase": ["PHASE2"]})["weights"] == []


def test_gate_key_trial_by_randomized_size():
    facts = DRUG | {"phase": ["PHASE2"], "design_info": {"allocation": "RANDOMIZED"}}
    assert gate(facts | {"enrollment": 200})["weights"] == ["key_trial"]
    assert gate(facts | {"enrollment": 199})["weights"] == []
    other = {"design_info": {"allocation": "NON_RANDOMIZED"}, "enrollment": 500, "phase": ["PHASE2"]}
    assert gate(DRUG | other)["weights"] == []


def test_gate_key_trial_uses_the_larger_of_now_and_before():
    facts = DRUG | {"phase": ["PHASE2"], "design_info": {"allocation": "RANDOMIZED"}, "enrollment": 14}
    assert gate(facts, change("enrollment", 600, 14))["weights"] == ["key_trial"]
    assert gate(facts, change("enrollment", "n/a", 14))["weights"] == []


def test_gate_mnc_partner_needs_an_industry_collaborator_with_a_keyword():
    partner = {"name": "Genentech, Inc.", "class": "INDUSTRY"}
    assert gate(DRUG | {"collaborators": [partner]})["weights"] == ["mnc_partner"]
    assert gate(DRUG | {"collaborators": [partner | {"class": "OTHER"}]})["weights"] == []
    assert gate(DRUG | {"collaborators": [{"name": "Small Bio", "class": "INDUSTRY"}]})["weights"] == []
    only_lead = {"lead_sponsor": {"name": "Pfizer", "class": "INDUSTRY"}}
    assert gate(only_lead)["weights"] == []


def test_gate_jiangsu_site():
    facts = DRUG | {"locations": [{"state": "Shanghai"}, {"state": "Jiangsu Province"}]}
    assert gate(facts)["weights"] == ["jiangsu_site"]
    assert gate(DRUG | {"locations": [{"state": "Zhejiang"}, {"state": None}]})["weights"] == []


def test_gate_weights_keep_their_order_and_pass_needs_all_three_parts():
    full = DRUG | {
        "phase": ["PHASE3"],
        "collaborators": [{"name": "Pfizer Inc", "class": "INDUSTRY"}],
        "locations": [{"state": "Jiangsu"}],
    }
    assert gate(full) == {
        "is_drug": True,
        "industry": True,
        "weights": ["key_trial", "mnc_partner", "jiangsu_site"],
        "pass": True,
    }
    assert gate(full | {"interventions": []})["pass"] is False
    assert gate(full | {"lead_sponsor": {"class": "OTHER"}, "collaborators": []})["pass"] is False
    assert gate(DRUG)["pass"] is False


# --- R5 disposition ---


def test_disposition():
    passed, failed = {"pass": True}, {"pass": False}
    assert detectors.disposition("deviation", passed) == "card"
    assert detectors.disposition("deviation", failed) == "listed"
    assert detectors.disposition("normal", passed) == "ledger"
    assert detectors.disposition("normal", failed) == "ledger"


# --- R7 tags and order ---


def test_tags_and_fixed_order():
    g = {"weights": ["key_trial", "jiangsu_site"]}
    found = [{"kind": "status:TERMINATED"}]
    tags = detectors.signal_tags(found, g)
    assert tags == ["jiangsu", "key_trial", "stopped"]
    assert detectors.signal_tags([{"kind": "status:RECRUITING"}], {"weights": ["mnc_partner"]}) == []
    for kind in ("status:SUSPENDED", "status:WITHDRAWN"):
        assert detectors.signal_tags([{"kind": kind}], {"weights": []}) == ["stopped"]
    assert detectors.order_key(tags, RULE) == [0, 0, 0, 1]
    assert detectors.order_key(["key_trial"], RULE) == [1, 0, 1, 1]
    assert detectors.order_key([], RULE) == [1, 1, 1, 1]
    up = detectors.signal_tags([{"kind": "first_phase3", "class": "upgrade"}], {"weights": []})
    assert up == ["upgrade"] and detectors.order_key(up, RULE) == [1, 1, 1, 0]
    first, later = detectors.order_key(tags, RULE), detectors.order_key(["key_trial"], RULE)
    assert sorted([later, first]) == [first, later]


# --- week ---


def test_week_of_is_the_beijing_monday():
    assert detectors.week_of("2026-11-25T19:22:32.148058Z") == "2026-11-23"  # Wednesday
    assert detectors.week_of("2026-11-29T15:59:00Z") == "2026-11-23"  # Sunday 23:59 in Beijing
    assert detectors.week_of("2026-11-29T16:00:00Z") == "2026-11-30"  # already Monday 00:00 in Beijing
    assert detectors.week_of("2026-11-29T16:00:00+00:00") == "2026-11-30"
    assert detectors.week_of("2026-11-30T00:30:00+08:00") == "2026-11-30"
    assert detectors.week_of(datetime(2026, 11, 29, 16, 0, tzinfo=UTC)) == "2026-11-30"


# --- evaluate ---


def test_evaluate_without_events_is_none():
    version = {"facts": DRUG, "first_seen_at": "2026-11-25T19:22:32Z"}
    args = dict(trial={}, version=version, first_posted=None, rule=RULE, mnc_rule=MNC, now=NOW)
    assert detectors.evaluate(diff=diff_of(change("status", "A", "B") | {"material": False}), **args) is None


def test_evaluate_puts_it_together():
    facts = DRUG | {"phase": ["PHASE3"], "locations": [{"state": "Jiangsu"}]}
    version = {
        "facts": facts,
        "first_seen_at": "2026-11-29T16:00:00Z",
        "source_updated_at": {"value": "2026-11-28"},
        "source_published_at": {"value": "2026-11-20"},
    }
    got = detectors.evaluate(
        trial={},
        version=version,
        diff=diff_of(change("status", "RECRUITING", "TERMINATED")),
        first_posted=None,
        rule=RULE,
        mnc_rule=MNC,
        now=NOW,
    )
    assert kinds(got["events"]) == [("status:TERMINATED", "deviation")]
    assert got["event_class"] == "deviation" and got["disposition"] == "card"
    assert got["gate"]["pass"] is True
    assert got["tags"] == ["jiangsu", "key_trial", "stopped"] and got["order_key"] == [0, 0, 0, 1]
    assert got["event_date"] == "2026-11-28" and got["week"] == "2026-11-30"


def test_evaluate_event_date_falls_back_to_published_then_none():
    base = {"facts": DRUG, "first_seen_at": "2026-11-25T01:00:00Z"}
    args = dict(trial={}, diff=diff_of(change("status", "A", "RECRUITING")), first_posted=None)
    args |= dict(rule=RULE, mnc_rule=MNC, now=NOW)
    got = detectors.evaluate(version=base | {"source_published_at": {"value": "2026-11-20"}}, **args)
    assert got["event_date"] == "2026-11-20" and got["disposition"] == "ledger"
    assert detectors.evaluate(version=base, **args)["event_date"] is None


# --- cards.check ---


def test_unsupported_fact_takes_its_inference_out(monkeypatch):
    draft = cards.CardDraft(
        happened=[
            cards.Line(id="f1", kind="fact", text="人数 600 降到 320", cites=["m1"]),
            cards.Line(id="f2", kind="fact", text="终止", cites=["m1"]),
        ],
        logic=[cards.Line(id="i1", kind="inference", text="可能中期不理想", uses=["f2"])],
        counter=[],
        gaps=[],
        direction="",
    )
    answer = {
        "sentences": [
            {"id": "f1", "verdict": "supported"},
            {"id": "f2", "verdict": "insufficient"},
            {"id": "i1", "verdict": "bad_inference"},
            {"id": "view-f1", "verdict": "ok"},
            {"id": "view-f2", "verdict": "ok"},
        ]
    }
    monkeypatch.setattr(cards.services, "_post", lambda *a, **k: answer)
    body, _ = cards.check(
        type("S", (), {"biocheck_url": "x", "biocheck_token": "", "service_timeout_seconds": 1}), draft, []
    )
    assert [x["id"] for x in body["happened"]] == ["f1"]
    assert body["logic"] == []
    assert body["counter"] == ["未找到反面材料"]


def test_repeated_fact_id_is_checked_once(monkeypatch):
    f1 = cards.Line(id="f1", kind="fact", text="终止", cites=["m1"])
    draft = cards.CardDraft(happened=[f1], logic=[f1], counter=[], gaps=[], direction="")
    sent = {}

    def post(*a, **k):
        sent["ids"] = [x["id"] for x in a[4]["sentences"]]
        return {"sentences": [{"id": "f1", "verdict": "supported"}, {"id": "view-f1", "verdict": "ok"}]}

    monkeypatch.setattr(cards.services, "_post", post)
    conf = type("S", (), {"biocheck_url": "x", "biocheck_token": "", "service_timeout_seconds": 1})
    body, _ = cards.check(conf, draft, [])
    assert sent["ids"] == [
        "f1",
        "view-f1",
    ]  # the fact once as a fact, once as a view (names looked up in the material)
    assert body["logic"] == []


# --- M2 template sentences: every value filled in is word for word in m1 (M2-R2, R9) ---


def card_signal(*changes):
    found = evts(*changes)
    return {
        "signal_type": "S1",
        "object_key": "NCT1",
        "version_id": "v2",
        "from_version_id": "a",
        "title": "t",
        "events": found,
        "tags": [],
        "gate": {},
        "trial": {},
        "diff": list(changes),
        "event_date": "2026-11-24",
        "first_seen_at": "2026-11-24T01:00:00Z",
    }


def check_template_values(signal, *needles):
    """The real m1 and sentences: each value is in the sentence and in m1, and all but the date are in an
    event row (the lines between the three header lines and the last one)."""
    m1 = cards.m1_text(signal, {}, None)
    rows = "\n".join(m1.split("\n")[3:-1])  # the collection-day line and the rows
    pairs = cards.template_facts_with_values(signal)
    assert len(pairs) == 1
    fact, values = pairs[0]
    assert values[0] == "2026-11-24" and len(values) > 1
    for v in values:
        assert v in fact["text"] and v in m1
    for v in values[1:]:
        assert v in rows
    for needle in needles:
        assert needle in values
    assert cards.missing_values(pairs, m1) == []


def test_template_completion_delay_values_are_in_the_m1_row():
    signal = card_signal(
        change("primary_completion_date", "2028-12-31", "2031-09-30", detail=date_detail(1003, "later"))
    )
    check_template_values(signal, "2028-12-31", "2031-09-30", "推迟 1003 天")


def test_template_completion_delay_month_precision_values_are_in_the_m1_row():
    detail = {"days": 303, "direction": "later", "precision": "month"}
    signal = card_signal(change("primary_completion_date", "2027-02", "2027-12", detail=detail))
    check_template_values(signal, "2027-02", "2027-12", "推迟约 10 个月（登记只精确到月）")
    assert "推迟约 10 个月（登记只精确到月）" in cards.template_facts(signal)[0]["text"]
    assert "推迟约 10 个月（登记只精确到月）" in cards.m1_text(signal, {}, None)


def test_template_status_stop_with_why_stopped_values_are_in_the_m1_rows():
    signal = card_signal(
        change("status", "RECRUITING", "TERMINATED"), change("why_stopped", None, "资金不足")
    )
    check_template_values(signal, "招募中", "已终止", "资金不足")
    assert "登记的停止原因（why_stopped）：资金不足" in cards.m1_text(signal, {}, None)


def test_template_enrollment_cut_values_are_in_the_m1_row():
    check_template_values(card_signal(change("enrollment", 600, 320)), "600", "320", "47")


def test_template_under_enrolled_values_are_in_the_m1_row():
    signal = card_signal(change("enrollment", 600, 320), change("enrollment_type", "ESTIMATED", "ACTUAL"))
    check_template_values(signal, "600", "320", "47")
    assert "（实际）" in cards.m1_text(signal, {}, None)


def test_template_primary_outcome_swap_values_are_in_the_m1_row():
    check_template_values(card_signal(outcomes(["PFS at 2y", "OS"], ["ORR"])), "PFS at 2y", "OS", "ORR")


def test_template_sponsor_change_values_are_in_the_m1_row():
    check_template_values(
        card_signal(change("lead_sponsor", {"name": "A Co"}, {"name": "B Co"})), "A Co", "B Co"
    )


def test_template_value_missing_from_m1_holds_the_card_without_asking_the_model(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the model and BioCheck must not be called")

    monkeypatch.setattr(cards, "m1_text", lambda *a: "没有任何值")
    monkeypatch.setattr(cards.llm, "chat_json", boom)
    monkeypatch.setattr(cards.services, "_post", boom)
    signal = card_signal(change("enrollment", 600, 320))
    out = cards.write_card(object(), signal, {}, None)
    assert out["status"] == "withheld"
    assert out["check"]["template_fact_rejected"] is True
    assert out["check"]["missing_value"] == "2026-11-24" and "600" in out["check"]["missing_values"]
    assert [x["id"] for x in out["body"]["happened"]] == ["f1"] and out["body"]["logic"] == []
    assert out["body"]["why"][-1] == cards.WHY_LAST and out["body"]["gaps"][-1] == cards.GAP_SOURCE


# --- M4 detection fixes: empty names (R9) and whole-word multinational names (R10) ---


def test_empty_name_outcomes_take_no_part_in_the_pairing_and_are_not_left_over():
    assert not detectors._leftover(["", "ORR"], ["!!!", "ORR"])  # nothing unpaired
    left_added, left_removed = detectors.pair_outcomes(["", "OS"], ["!!", "ORR"])
    assert (left_added, left_removed) == (["OS"], ["ORR"])  # an empty name pairs with nothing, is not left
    assert detectors._leftover(["OS"], ["ORR"])
    assert not detectors._leftover([{"measure": " - "}], [])
    assert cards.leftover_outcomes(["", "OS"], ["!!", "ORR"]) == (["OS"], ["ORR"])
    assert [k for k, _ in kinds(evts(outcomes(["", "ORR"], ["ORR", "..."])))] == ["primary_outcome_wording"]


def test_chinese_outcome_names_are_not_empty_after_normalising():
    assert detectors.norm("总生存期") == "总生存期"
    assert detectors._leftover(["总生存期"], ["无进展生存期"])


def test_rochester_is_not_roche_but_roche_is():
    rule = detectors.mnc()
    assert not detectors.mnc_match("University of Rochester", rule)
    assert not detectors.mnc_match("Rochesterfoo", rule)
    assert detectors.mnc_match("Roche", rule) and detectors.mnc_match("F. Hoffmann-La Roche Ltd", rule)
    assert detectors.mnc_match("Genentech, Inc.", rule)
    assert (
        detectors._mnc_partner({"collaborators": [{"name": "Rochester Clinic", "class": "INDUSTRY"}]}, rule)
        is False
    )


def test_merck_kgaa_and_msd_hit_their_own_entries():
    rule = detectors.mnc()
    assert len(rule["orgs"]) == 22
    kgaa = detectors.mnc_orgs("Merck KGaA, Darmstadt", rule)
    msd = detectors.mnc_orgs("MSD China Holding", rule)
    assert "Merck KGaA" in kgaa and "Merck & Co. (MSD)" not in kgaa
    assert "Merck & Co. (MSD)" in msd and "Merck KGaA" not in msd
    assert "Merck & Co. (MSD)" in detectors.mnc_orgs("Merck & Co., Inc.", rule)
    assert detectors.mnc_orgs("EMD Serono", rule) == ["Merck KGaA"]
    assert detectors.mnc_orgs("Merck Foundation", rule) == ["Merck（未分清是哪家）"]
    assert detectors.mnc_orgs("Mercks", rule) == []
    assert detectors.mnc_match("MSD", rule) and not detectors.mnc_match("AMSD Ltd", rule)


def test_mnc_line_on_the_card_uses_the_same_whole_word_match_and_keeps_the_original_name():
    facts = {
        "collaborators": [
            {"name": "Merck KGaA", "class": "INDUSTRY"},
            {"name": "Rochester Pharma", "class": "INDUSTRY"},
            {"name": "Roche Holding AG", "class": "OTHER"},
        ]
    }
    assert cards._mnc_line(facts) == "合作方有跨国药企：Merck KGaA"


# --- M12 upgrade events ---


class FakeAtlas:
    """Atlas stand-in: answers first_phase3 with what the test gives, or raises AtlasError."""

    def __init__(self, answer=None, error=False):
        self.answer, self.error, self.asked = answer, error, []

    def first_phase3(self, nct):
        self.asked.append(nct)
        if self.error:
            raise AtlasError("http_502", "x")
        return self.answer


FIRST = {
    "applicable": True,
    "suspected_first": True,
    "first_posted": "2026-11-20",
    "checks": [
        {
            "drug": "drug:dev_code:HMPL306",
            "drug_name": "HMPL-306 Regimen",
            "drug_query": "HMPL-306",
            "mesh": "D015470",
            "term": "Leukemia",
            "prior_count": 0,
            "query": "AREA[Phase]PHASE3",
            "checked_at": "t",
        },
        {
            "drug": "drug:name:x",
            "drug_name": "x",
            "drug_query": "x",
            "mesh": "D1",
            "term": "T",
            "prior_count": 4,
            "query": "q",
            "checked_at": "t",
        },
    ],
}
P3 = {
    "phase": ["PHASE3"],
    "interventions": [{"type": "DRUG", "name": "d"}],
    "lead_sponsor": {"class": "INDUSTRY", "name": "S"},
}


def run_eval(facts, diff, atlas, first_done=None, first="2026-11-20", previous=None):
    return detectors.evaluate(
        trial={"nct": "NCT1", "phase": ["PHASE3"]},
        version={"facts": facts, "first_seen_at": "2026-11-24T00:00:00Z"},
        diff=diff,
        first_posted=first,
        rule=RULE,
        mnc_rule=MNC,
        now=NOW,
        atlas=atlas,
        previous_facts=previous,
        first_done=first_done,
    )


def collab(old, new, **extra):
    return change("collaborators", old, new, **extra)


def test_first_phase3_is_an_upgrade_event_for_a_new_registration_with_phase3():
    atlas = FakeAtlas(FIRST)
    got = run_eval(P3, {"from_version_id": None, "changes": []}, atlas)
    assert kinds(got["events"]) == [("new_registration", "normal"), ("first_phase3", "upgrade")]
    detail = got["events"][1]["detail"]
    assert [c["drug_query"] for c in detail["checks"]] == ["HMPL-306"] and detail["lines_total"] == 2
    assert (
        got["event_class"] == "upgrade"
        and got["disposition"] == "card"
        and got["tags"] == ["key_trial", "upgrade"]
    )
    assert got["upgrade_check"] == "ok" and atlas.asked == ["NCT1"]


def test_first_phase3_asks_only_with_a_trigger_event_phase3_and_no_earlier_one():
    no_trigger = [change("primary_completion_date", "2027-01", "2028-01", detail=date_detail(365, "later"))]
    assert not [
        e
        for e in run_eval(P3, diff_of(*no_trigger), FakeAtlas(FIRST))["events"]
        if e["kind"] == "first_phase3"
    ]
    atlas = FakeAtlas(FIRST)
    assert (
        run_eval({**P3, "phase": ["PHASE2"]}, {"from_version_id": None, "changes": []}, atlas)[
            "upgrade_check"
        ]
        is None
    )
    got = run_eval(P3, {"from_version_id": None, "changes": []}, atlas, first_done=lambda nct: True)
    assert kinds(got["events"]) == [("new_registration", "normal")] and atlas.asked == []
    recruiting = [change("status", "NOT_YET_RECRUITING", "RECRUITING")]
    assert ("first_phase3", "upgrade") in kinds(
        run_eval(P3, diff_of(*recruiting), FakeAtlas(FIRST))["events"]
    )


def test_first_phase3_not_suspected_failed_or_not_applicable_gives_no_event():
    for answer in (
        {**FIRST, "suspected_first": False},
        {"applicable": False, "suspected_first": False},
        None,
    ):
        got = run_eval(P3, {"from_version_id": None, "changes": []}, FakeAtlas(answer))
        assert kinds(got["events"]) == [("new_registration", "normal")] and got["upgrade_check"] == "ok"
        assert got["disposition"] == "ledger"
    got = run_eval(P3, {"from_version_id": None, "changes": []}, FakeAtlas(error=True))
    assert kinds(got["events"]) == [("new_registration", "normal")] and got["upgrade_check"] == "failed"


def test_first_phase3_by_a_hospital_is_listed_not_a_card():
    facts = {**P3, "lead_sponsor": {"class": "OTHER", "name": "H"}}
    got = run_eval(facts, {"from_version_id": None, "changes": []}, FakeAtlas(FIRST))
    assert got["event_class"] == "upgrade" and got["gate"]["pass"] is False and got["disposition"] == "listed"


def test_mnc_partner_new_needs_a_new_industry_partner_on_the_list():
    old = [{"name": "Local Bio", "class": "INDUSTRY"}]
    pfizer = {"name": "Pfizer Inc.", "class": "INDUSTRY"}
    got = run_eval(P3, diff_of(collab(old, old + [pfizer])), None)
    assert kinds(got["events"]) == [("mnc_partner_new", "upgrade")]
    assert got["events"][0]["new"] == ["Pfizer Inc."] and got["event_class"] == "upgrade"
    for new in (
        old + [{"name": "Pfizer Inc.", "class": "OTHER"}],  # not industry
        old + [{"name": "Rochester Clinic", "class": "INDUSTRY"}],  # roche only as a whole word
        old + [{"name": "Small Bio", "class": "INDUSTRY"}],  # not on the list
        [pfizer, *old],  # was there before, only moved
    ):
        before = [pfizer] if pfizer in new else old
        assert run_eval(P3, diff_of(collab(before, new)), None) is None  # no event, no signal
    first = run_eval(P3, {"from_version_id": None, "changes": [collab(None, old + [pfizer])]}, None)
    assert kinds(first["events"]) == [
        ("new_registration", "normal")
    ]  # a first version has nothing to compare


def test_mnc_partner_new_reads_the_previous_version_when_the_diff_keeps_only_a_hash():
    hashed = {
        "field": "collaborators",
        "material": True,
        "old_value": {"present": True, "sha256": "x", "chars": 9000},
        "new_value": {"present": True, "sha256": "y", "chars": 9100},
    }
    facts = {
        **P3,
        "collaborators": [
            {"name": "Local Bio", "class": "INDUSTRY"},
            {"name": "Novartis AG", "class": "INDUSTRY"},
        ],
    }
    previous = lambda: {"collaborators": [{"name": "Local Bio", "class": "INDUSTRY"}]}  # noqa: E731
    got = run_eval(facts, diff_of(hashed), None, previous=previous)
    assert got["events"][0]["new"] == ["Novartis AG"]
    got = run_eval(facts, diff_of(hashed), None, previous=lambda: None)
    assert got is None  # nothing readable, nothing to say: no signal


def test_event_class_puts_deviation_before_upgrade_before_normal():
    dev, up, nor = {"class": "deviation"}, {"class": "upgrade"}, {"class": "normal"}
    assert detectors.event_class([nor, up, dev]) == "deviation"
    assert detectors.event_class([nor, up]) == "upgrade" and detectors.event_class([nor]) == "normal"
