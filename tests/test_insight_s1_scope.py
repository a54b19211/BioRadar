"""M13: the Jiangsu-site scope, Atlas's verdict on the sponsor, the going_abroad label, the card's sponsor
line, the reread and the weekly brief. SQLite, fake Fabric and Atlas."""

import json
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from bioradar import db
from bioradar.adapters.atlas import AtlasError
from bioradar.vocab import zh
from bioradar.research import brief, cards, detectors, reread

RULE = detectors.rules("s1")
SITE_CFG = RULE["object_gate"]["weights"]["jiangsu_site"]
ABROAD_CFG = RULE["object_gate"]["weights"]["going_abroad"]


def site(city="", state="", country="China"):
    return {"city": city, "state": state, "country": country}


@pytest.mark.parametrize(
    "where,expected",
    [
        (site("Nanjing", "Jiangsu"), True),
        (site("Suzhou", "Jiangsu Province"), True),  # the state holds jiangsu
        (site("Nanjing", ""), True),  # no state: the city is on the list
        (site("Nanjing City", ""), True),  # a closing "City" is dropped
        (site("Wuxi, Jiangsu", ""), True),  # text after the comma is dropped
        (site("", "Huai’an"), True),  # the state field holds the city; a curly apostrophe
        (site("Huaian", ""), True),
        (site("Suzhou", ""), False),  # Suzhou and Taizhou only through the state
        (site("Taizhou", ""), False),
        (site("Nanjing", "Shandong"), False),  # the state names another province
        (site("Nanjing", "", "Taiwan"), False),  # not China
        (site("Xuzhou Medical Hospital", ""), False),  # equal, not contained
        (site("Wuhan", "Hubei"), False),
    ],
)
def test_jiangsu_sites_follow_the_card(where, expected):
    assert bool(detectors.jiangsu_sites({"locations": [where]}, SITE_CFG)) is expected


def test_the_radar_only_reads_atlas_verdict_on_the_sponsor_and_a_missing_one_is_an_error():
    assert detectors.sponsor_is_china({"nct": "N", "sponsor": {"china": True}}) is True
    assert detectors.sponsor_is_china({"nct": "N", "sponsor": {"china": False, "country": "CN"}}) is False
    assert detectors.sponsor_is_china({"nct": "N", "sponsor": None}) is False
    with pytest.raises(AtlasError):
        detectors.sponsor_is_china({"nct": "N", "sponsor": {"name": "X", "country": "CN"}})  # no fallback


def test_scope_matrix_phase_sponsor_and_site():
    phase = {"PHASE1": False, "PHASE2": True, "PHASE3": True}
    for ph, ok in phase.items():
        for china in (True, False):
            for jiangsu in (True, False):
                trial = {"nct": "N", "phase": [ph], "sponsor": {"china": china}}
                facts = (
                    {"locations": [site("Nanjing", "Jiangsu")]}
                    if jiangsu
                    else {"locations": [site("Wuhan", "Hubei")]}
                )
                got = detectors.in_scope(trial, facts, RULE)
                assert (got is not None) is (ok and (china or jiangsu)), (ph, china, jiangsu)


def test_going_abroad_needs_a_chinese_sponsor_that_is_not_dual_headquarters():
    facts = {
        "locations": [
            site("Boston", "MA", "United States"),
            site("Paris", "", "France"),
            site("X", "", "Peru"),
        ]
    }
    china = {"sponsor": {"china": True}}
    assert detectors.abroad_countries(facts, china, ABROAD_CFG) == [
        "United States",
        "France",
    ]  # the list's order
    assert detectors.abroad_countries(facts, {"sponsor": {"china": True, "dual_hq": True}}, ABROAD_CFG) == []
    assert detectors.abroad_countries(facts, {"sponsor": {"china": False}}, ABROAD_CFG) == []
    assert detectors.abroad_countries(facts, None, ABROAD_CFG) == []
    facts_in_china = {
        "phase": ["PHASE3"],
        "interventions": [{"type": "DRUG"}],
        "lead_sponsor": {"class": "INDUSTRY"},
        **facts,
    }
    g = detectors.gate(facts_in_china, {}, RULE, detectors.mnc(), china)
    assert "going_abroad" in g["weights"] and g["pass"]


def test_why_sponsor_line_has_three_writings_and_the_abroad_line_names_up_to_three_countries():
    trial = {
        "phase": ["PHASE3"],
        "sponsor": {"name": "A", "china": True, "country": "CN", "country_method": "reviewed"},
    }
    base = {"object_key": "NCT1", "trial": trial, "events": [], "gate": {"weights": []}}
    assert cards.why(base, {})[2] == "申办方：A（登记库类别 未登记）；中国机构（已复核）"
    dual = {**base, "trial": {**trial, "sponsor": {**trial["sponsor"], "dual_hq": True}}}
    assert cards.why(dual, {})[2].endswith("中国机构（已复核）；中美双总部")
    foreign = {
        **base,
        "trial": {
            **trial,
            "sponsor": {"name": "P", "china": False, "country": "US", "country_method": "model"},
        },
    }
    assert cards.why(foreign, {})[2].endswith("申办方国家：US（模型判定）；因江苏有试验点进入范围")
    many = [site("x", "", c) for c in ("United States", "Canada", "Germany", "France", "Italy")]
    with_abroad = {**base, "gate": {"weights": ["going_abroad"]}}
    line = cards.why(with_abroad, {"facts": {"locations": many}})
    assert (
        line[3] == "走出去：境外试验点分布在 5 个国家和地区（美国、加拿大、德国等），都在“走出去”认定的国家里"
    )
    few = cards.why(with_abroad, {"facts": {"locations": many[:2]}})
    assert few[3] == "走出去：境外试验点分布在 2 个国家和地区（美国、加拿大），都在“走出去”认定的国家里"
    # the card counts every country of the sites outside China; the rule says which of them make the label;
    # Hong Kong, Macau and Taiwan are not foreign countries and are named apart
    places = ["China", "China", "United States", "Spain", "Australia", "Italy", "France", "South Korea"]
    places += ["Germany", "Japan", "Brazil", "Hong Kong", "Taiwan"]
    wide = cards.why(with_abroad, {"facts": {"locations": [site("", "", c) for c in places]}})
    assert wide[3] == (
        "走出去：境外试验点分布在 9 个国家和地区，其中美国、德国、法国等 8 个在“走出去”认定的国家里；另有中国香港、中国台湾"
    )
    assert zh("country", "Atlantis") == "Atlantis"  # a country the table lacks is shown as it is
    assert "model_sites" in cards.COUNTRY_METHOD and "model_sites" in cards.MODEL_METHODS


def sig(nct, version, disposition="card", week="2026-11-23", scope=None):
    return {
        "signal_type": "S1",
        "rules_version": "s1.t",
        "object_key": nct,
        "version_id": version,
        "from_version_id": None,
        "title": "t",
        "events": [{"kind": "new_registration", "class": "normal"}],
        "event_class": "normal",
        "gate": {"pass": disposition == "card", "weights": []},
        "disposition": disposition,
        "tags": [],
        "order_key": [1, 1, 1, 1],
        "event_date": week,
        "week": week,
        "trial": {},
        "diff": [],
        "text": "",
        "scope": scope,
    }


def test_queue_holds_old_weeks_only_when_asked():
    old, new = sig("NCT1", "v1", week="2026-10-05"), sig("NCT2", "v2", week="2026-11-23")
    assert cards.queue([old, new], hold_before=date(2026, 11, 2)) == 2
    with db.session() as s:
        states = {r.object_key: r.card_state for r in s.scalars(select(db.InsightSignal))}
    assert states == {"NCT1": "none", "NCT2": "queued"}
    assert cards.queue([sig("NCT3", "v3", week="2026-10-05")]) == 1  # no hold: the normal rule
    with db.session() as s:
        assert (
            s.scalar(select(db.InsightSignal.card_state).where(db.InsightSignal.object_key == "NCT3"))
            == "queued"
        )


def test_hold_before_is_this_week_and_the_three_before():
    assert reread.hold_before(RULE, date(2026, 12, 2)) == date(
        2026, 11, 9
    )  # Wed 12-02: Monday 11-30, minus 3 weeks


class Feed:
    """Fabric stand-in: the change feed, the diffs and the version text of the reread."""

    def __init__(self, docs, facts):
        self.docs, self.facts = docs, facts
        self.client = self
        self.settings = type("S", (), {"fabric_read_token": ""})()

    def changes(self, source, *, is_demo, after=0, limit=100):
        items = [d for d in self.docs if d["seq"] > after][:limit]
        return items, max([after] + [d["seq"] for d in items])

    def registry_changes(self, source, ids, **kw):
        return {i: {"from_version_id": None, "changes": []} for i in ids}

    def _get(self, path, params):
        seen = next(d["first_seen_at"] for d in self.docs if d["record_id"] == params["source_record_id"])
        return {"facts": self.facts.get(params["source_record_id"], {}), "first_seen_at": seen}

    def get(self, *a, **kw):  # the version's original record, for the first-posted date
        body = {"protocolSection": {"statusModule": {"studyFirstPostDateStruct": {"date": "2026-11-20"}}}}
        return type("R", (), {"status_code": 200, "json": lambda self: body})()


class TrialsAtlas:
    def __init__(self, trials):
        self.trials, self.synced = trials, []

    def trial(self, nct):
        return self.trials.get(nct)

    def sync_trials(self, ids):
        self.synced.append(ids)

    def first_phase3(self, nct):
        return {"applicable": False}


def doc(nct, seq, week_day="2026-11-25T00:00:00Z"):
    return {
        "version_id": f"v-{nct}",
        "record_id": nct,
        "seq": seq,
        "title": "t",
        "url": None,
        "text": "",
        "first_seen_at": week_day,
    }


def feed_world():
    docs = [doc("NCT1", 1), doc("NCT2", 2), doc("NCT3", 3), doc("NCT4", 4, "2026-09-01T00:00:00Z")]
    base = {
        "phase": ["PHASE3"],
        "interventions": [{"type": "DRUG", "name": "d"}],
        "lead_sponsor": {"class": "INDUSTRY", "name": "S"},
    }
    at_jiangsu = [site("Nanjing", "Jiangsu")]
    facts = {
        "NCT1": {**base, "locations": at_jiangsu},
        "NCT2": {**base, "locations": [site("Wuhan", "Hubei")]},
        "NCT3": {**base, "locations": at_jiangsu},
        "NCT4": {**base, "locations": at_jiangsu},
    }
    trial = lambda nct, china: {  # noqa: E731
        "nct": nct,
        "phase": ["PHASE3"],
        "sponsor": {"china": china},
        "claims": [{"predicate": "trial.site_countries", "value": ["China"]}],
    }
    atlas = TrialsAtlas(
        {"NCT1": trial("NCT1", False), "NCT2": trial("NCT2", True), "NCT4": trial("NCT4", False)}
    )
    return Feed(docs, facts), atlas  # NCT3 is not in Atlas


def test_reread_reads_known_trials_skips_signalled_versions_and_writes_the_four_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(detectors, "rules", lambda name="s1": RULE | {"version": "s1.t"})
    fabric, atlas = feed_world()
    delay = {
        "kind": "completion_delay",
        "class": "deviation",
        "field": "x",
        "old": None,
        "new": None,
        "detail": None,
    }
    monkeypatch.setattr(detectors, "events", lambda diff, facts, posted, rule, now: [delay])
    cards.queue([sig("NCT2", "v-NCT2")])  # NCT2's version already has a signal
    now = datetime(2026, 11, 26, 4, tzinfo=UTC)
    dry = reread.reread(None, dry_run=True, fabric=fabric, atlas=atlas, now=now, out_dir=str(tmp_path))
    assert (
        dry["dry_run"] and dry["new_cards"] == ["NCT1"] and dry["held_old_cards"] == 1
    )  # NCT4 is an old week
    assert not list(tmp_path.iterdir()) and atlas.synced == []  # nothing written, no sync asked
    with db.session() as s:
        assert s.scalar(select(db.InsightCursor).where(db.InsightCursor.name == "r:s1.t")) is None
    out = reread.reread(None, fabric=fabric, atlas=atlas, now=now, out_dir=str(tmp_path))
    assert out["not_in_atlas"] == 1 and out["skipped_known"] == 1 and atlas.synced == []
    body = json.loads((tmp_path / "s1-reread-s1.t.json").read_text())
    assert sorted(body) == ["new_by_jiangsu_site", "new_cards", "new_signals", "out_of_scope"]
    assert (
        body["new_cards"] == ["NCT1"] and body["new_by_jiangsu_site"] == 2
    )  # NCT1 and NCT4: foreign sponsors
    assert body["new_signals"]["card"] == 2
    with db.session() as s:
        states = {
            r.object_key: (r.card_state, r.payload["scope"]) for r in s.scalars(select(db.InsightSignal))
        }
        cursor = s.scalar(select(db.InsightCursor.value).where(db.InsightCursor.name == "r:s1.t"))
        assert (
            s.scalar(select(db.InsightCursor.value).where(db.InsightCursor.name == "s1")) is None
        )  # S1 cursor untouched
    assert states["NCT1"][0] == "queued" and states["NCT4"][0] == "none" and cursor == 4
    again = reread.reread(None, fabric=fabric, atlas=atlas, now=now, out_dir=str(tmp_path))
    assert again["new_signals"]["card"] == 0 and again["versions_read"] == 0  # goes on from its cursor


class NoFabric:
    def latest(self, source, *, is_demo):
        return None


def test_the_weekly_brief_shows_no_out_of_scope_signal():
    cards.queue([sig("NCT1", "v1", "listed"), sig("NCT2", "v2", "out_of_scope"), sig("NCT3", "v3", "ledger")])
    got = brief.week_brief(date(2026, 11, 23), fabric=NoFabric())
    assert [r["object_key"] if "object_key" in r else r.get("nct") for r in got["listed"]] == ["NCT1"]
    shown = json.dumps(got, ensure_ascii=False)
    assert "NCT2" not in shown and got["counts"]["listed"] == 1
