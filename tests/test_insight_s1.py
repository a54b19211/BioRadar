"""S1 detector rules (research/detectors.py) and the card's sentence pruning (research/cards.py)."""

from datetime import UTC, datetime

from bioradar.research import cards, detectors

NOW = datetime(2026, 11, 25, tzinfo=UTC)
RULE = detectors.rules("s1")


def change(field, old, new, **extra):
    return {
        "field": field,
        "material": True,
        "old_value": {"present": True, "value": old},
        "new_value": {"present": True, "value": new},
        **extra,
    }


def test_enrollment_drop_needs_thirty_percent():
    diff = {"from_version_id": "a", "changes": [change("enrollment", 600, 320)]}
    assert [h["kind"] for h in detectors.triggers(diff, None, RULE, NOW)] == ["enrollment_drop"]
    diff = {"from_version_id": "a", "changes": [change("enrollment", 600, 500)]}
    assert detectors.triggers(diff, None, RULE, NOW) == []


def test_status_delay_and_immaterial():
    diff = {
        "from_version_id": "a",
        "changes": [
            change("status", "RECRUITING", "TERMINATED"),
            change("primary_completion_date", "2026-01", "2026-12", detail={"days": 334}),
            change("conditions", ["a"], ["a"]) | {"material": False},
        ],
    }
    kinds = [h["kind"] for h in detectors.triggers(diff, None, RULE, NOW)]
    assert kinds == ["status:TERMINATED", "completion_delay"]


def test_first_adoption_is_new_only_when_recent():
    assert detectors.triggers({}, "2026-11-10", RULE, NOW)[0]["kind"] == "new_registration"
    assert detectors.triggers({}, "2019-03-01", RULE, NOW) == []
    assert detectors.triggers({}, None, RULE, NOW) == []


def test_scope_is_chinese_sponsor_phase_two_or_three():
    trial = {"phase": ["PHASE3"], "sponsor": {"country": "CN"}}
    assert detectors.in_scope(trial, RULE)
    assert not detectors.in_scope(trial | {"phase": ["PHASE1"]}, RULE)
    assert not detectors.in_scope(trial | {"sponsor": {"country": "US"}}, RULE)
    assert not detectors.in_scope(None, RULE)


def test_tags_and_fixed_order():
    trial = {"phase": ["PHASE3"]}
    facts = {"locations": [{"state": "Jiangsu"}]}
    tags = detectors.tags(trial, facts, [{"kind": "status:TERMINATED"}], RULE)
    assert tags == ["jiangsu", "phase3", "bad_news"]
    first = detectors.order_key(tags, 1, RULE)
    later = detectors.order_key(["phase3"], 1, RULE)
    assert sorted([later, first]) == [first, later]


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
        return {"sentences": [{"id": "f1", "verdict": "supported"}]}

    monkeypatch.setattr(cards.services, "_post", post)
    conf = type("S", (), {"biocheck_url": "x", "biocheck_token": "", "service_timeout_seconds": 1})
    body, _ = cards.check(conf, draft, [])
    assert sent["ids"] == ["f1"]
    assert body["logic"] == []
