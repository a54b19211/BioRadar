"""Replay evaluation (M33): bank, fixtures, the S1 verdicts, the counts, official and practice runs.
Everything here is made up for the tests: a small bank, fixtures and fake sources; no Fabric, Atlas, model."""

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from bioradar import db
from bioradar.app import app
from bioradar.config import settings
from bioradar.research import detectors, evaluate

GIT = lambda: ("c" * 40, False)  # noqa: E731
FIRST_RULES = {"s1.json": "s1.test.1", "mnc.json": "m.1"}


def case(cid, nct, *, expect=True, signal="S1", day="2026-11-24", replay="fixture", **kw):
    base = {
        "id": cid,
        "signal": signal,
        "event": "made up",
        "strong_ids": [nct],
        "event_date": day,
        "date_kind": "registry_update_posted",
        "expect_card": expect,
        "why": "",
        "rule_basis": ["M1"],
        "source_url": "",
        "source_level": "first_hand",
        "pending": None,
        "replay": replay,
        "labeled_by": "t",
        "labeled_at": "2026-11-30",
        "frozen_after": None,
    }
    return {**base, **kw}


def facts(**kw):
    base = {
        "status": "RECRUITING",
        "enrollment": 100,
        "enrollment_type": "ESTIMATED",
        "primary_completion_date": "2027-01-31",
        "phase": ["PHASE3"],
        "interventions": [{"type": "DRUG", "name": "X"}],
        "lead_sponsor": {"name": "Acme", "class": "INDUSTRY"},
        "collaborators": [],
        "design_info": {"allocation": "RANDOMIZED"},
        "locations": [],
    }
    return {**base, **kw}


def put_fixture(root, nct, before, after, *, source="old_backup", country=None, posted="2026-11-24"):
    stamp = {"source": source, "copied_by": "t", "copied_at": "2026-11-30"}
    stamp |= {"collected_at": "2026-06-05"} if source == "old_backup" else {"version_no": 3}
    folder = root / nct
    folder.mkdir(parents=True)
    side = {"before": (before, "2026-03-12"), "after": (after, posted)}
    for name, (f, day) in side.items():
        doc = {**stamp, "last_update_post_date": day, "facts": f}
        if country and name == "after":
            doc |= {"sponsor_country": country, "country_source": "registry page, sponsor address"}
        (folder / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")


class Src:
    """Fake Fabric and Atlas reads."""

    def __init__(self, trials=None, versions=None, first=None, history=None):
        self.trials, self.versions, self.first, self.hist = trials or {}, versions or {}, first, history or {}

    def history(self, nct):
        return self.hist.get(nct, {})

    def trial(self, nct):
        return self.trials.get(nct)

    def version(self, nct):
        return self.versions.get(nct)

    def diff(self, version):
        return {"state": "first_adoption", "from_version_id": None, "changes": []}

    def first_posted(self, version):
        return self.first


def atlas(country="CN", method="model"):
    return {
        "phase": ["PHASE3"],
        "sponsor": {"country": country, "country_method": method, "china": country == "CN"},
    }


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(evaluate, "OUT_DIR", str(tmp_path))
    return tmp_path


# ---------------------------------------------------------------- fixture diff and a pushed case


def test_fixture_diff_reads_a_month_as_its_first_day_and_the_s1_rules_push_it(tmp_path):
    before, after = facts(primary_completion_date="2026-10"), facts(primary_completion_date="2027-12-31")
    diff = evaluate.fixture_diff(before, after)
    (change,) = diff["changes"]
    assert change["detail"] == {"days": 456, "precision": "month", "direction": "later"}
    put_fixture(tmp_path, "NCT1", before, after)
    rec = evaluate.judge(case("A3", "NCT1"), Src(trials={"NCT1": atlas()}), tmp_path)
    assert rec["verdict"] == "pushed" and rec["via"] == "fixture" and rec["fixture_source"] == "old_backup"
    assert rec["used_model_country"] is True and rec["as_of"] == "2026-11-30"


def test_a_field_copied_on_one_side_only_is_not_a_change():
    diff = evaluate.fixture_diff(
        {"status": "RECRUITING"}, {"status": "RECRUITING", "lead_sponsor": {"name": "A"}}
    )
    assert diff["changes"] == []


# ---------------------------------------------------------------- the verdict does not read the clock


def test_a_verdict_never_asks_the_clock(tmp_path, monkeypatch):
    put_fixture(tmp_path, "NCT1", facts(), facts(primary_completion_date="2028-01-31"))
    c, src = case("A2", "NCT1"), Src(trials={"NCT1": atlas()})
    first = evaluate.judge(c, src, tmp_path)

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            raise AssertionError("a verdict read the clock")

    monkeypatch.setattr(evaluate, "datetime", Later)
    monkeypatch.setattr(detectors, "datetime", Later)
    assert evaluate.judge(c, src, tmp_path) == first


# ---------------------------------------------------------------- why a case is not pushed


def test_misses_name_where_they_fell(tmp_path):
    put_fixture(
        tmp_path, "NCTG", facts(), facts(status="TERMINATED", lead_sponsor={"name": "Uni", "class": "OTHER"})
    )
    put_fixture(tmp_path, "NCTO", facts(), facts(status="TERMINATED"))
    put_fixture(tmp_path, "NCTE", facts(), facts(has_results=False, status="ACTIVE_NOT_RECRUITING"))
    put_fixture(tmp_path, "NCTI", facts(), facts(status="TERMINATED"))
    src = Src(trials={"NCTG": atlas(), "NCTO": atlas("TW"), "NCTE": atlas()})
    got = {n: evaluate.judge(case(n, n), src, tmp_path) for n in ("NCTG", "NCTO", "NCTE", "NCTI")}
    assert [(n, r["miss_reason"]) for n, r in got.items()] == [
        ("NCTG", "gate"),
        ("NCTO", "out_of_scope"),
        ("NCTE", "no_event"),
        ("NCTI", "identity"),
    ]
    assert "industry" in got["NCTG"]["gate_gaps"]


def test_an_id_atlas_does_not_know_is_unrecognized_not_a_right_answer(tmp_path, out):
    put_fixture(tmp_path, "NCTI", facts(), facts(status="TERMINATED"))
    cases = [case("N", "NCTI", expect=False), case("Y", "NCTI", expect=True)]
    result = evaluate.run_all(
        cases, Src(), mode="all", bank_sha="s", bank_version="t", root=tmp_path, git=GIT
    )
    by = {r["id"]: r for r in result["cases"]}
    assert (by["N"]["verdict"], by["N"]["bucket"]) == ("unrecognized", "unrecognized")
    assert by["Y"]["verdict"] == "not_pushed" and by["Y"]["miss_reason"] == "identity"  # a miss, as before
    t = result["tally"]
    assert t["by_signal"]["S1"]["should_not_push"] == {"pushed": 0, "judgeable": 0}
    assert t["single"]["unrecognized"] == ["N"]


def test_a_case_that_turns_on_the_country_needs_a_person_to_write_it(tmp_path):
    put_fixture(tmp_path, "NCT1", facts(), facts(status="TERMINATED"))
    c = case("B2", "NCT1", expect=False, tags=[evaluate.COUNTRY_TAG])
    assert evaluate.judge(c, Src(trials={"NCT1": atlas()}), tmp_path)["verdict"] == "unjudged"
    (tmp_path / "NCT1" / "after.json").unlink()
    put_fixture(tmp_path / "x", "NCT1", facts(), facts(status="TERMINATED"), country="TW")
    rec = evaluate.judge(c, Src(), tmp_path / "x")
    assert rec["verdict"] == "not_pushed" and rec["not_pushed_because"] == "out_of_scope"
    assert rec["used_model_country"] is False


def test_a_later_version_stands_in_only_for_a_new_registration():
    now = {
        "NCT9": {
            "version_id": "v",
            "source_record_id": "NCT9",
            "facts": facts(),
            "source_updated_at": {"value": "2026-12-20"},
        }
    }
    src = Src(trials={"NCT9": atlas()}, versions=now, first="2026-11-24")
    rec = evaluate.judge(case("B1", "NCT9", expect=False, replay="now"), src)
    assert rec["via"] == "fabric_current_substitute" and rec["verdict"] == "not_pushed"
    src.first = "2026-12-24"  # first posted after as_of: nothing then
    assert evaluate.judge(case("B1", "NCT9", expect=False, replay="now"), src)["verdict"] == "unjudged"


# ---------------------------------------------------------------- the bank


def write_bank(path, cases):
    path.write_text(json.dumps({"bank_version": "t", "cases": cases}), encoding="utf-8")
    return path


def test_the_bank_refuses_what_a1_and_a7_refuse(tmp_path):
    bad_date = write_bank(tmp_path / "a.json", [case("X", "NCT1", day=None)])
    with pytest.raises(evaluate.BankError):
        evaluate.load_bank(bad_date)
    early = write_bank(tmp_path / "b.json", [case("X", "NCT1", day="2026-01-01", frozen_after="2026-02-01")])
    with pytest.raises(evaluate.BankError):
        evaluate.load_bank(early)
    assert evaluate.main(["--check-bank", "--bank", str(early)]) == 2
    ok = write_bank(tmp_path / "c.json", [case("X", "NCT1", day="2026-03-01", frozen_after="2026-02-01")])
    assert evaluate.load_bank(ok)[0][0]["id"] == "X"


def test_an_empty_rule_basis_follows_the_replay_column_and_empty_strings_are_unset(tmp_path):
    bank = write_bank(
        tmp_path / "e.json",
        [
            case(
                "D1",
                "NDA 220425",
                signal="S2",
                expect=False,
                replay="no_source",
                rule_basis=[],
                pending="",
                frozen_after="",
            )
        ],
    )
    (c,), _, _ = evaluate.load_bank(bank)
    assert c["pending"] is None and evaluate.judge(c, Src())["verdict"] == "unjudged"
    c["replay"] = "now"
    assert evaluate.judge(c, Src())["verdict"] == "rule_missing"


def test_strong_ids_may_be_kinds_of_lists_and_a_related_trial_is_not_the_cases_own():
    c = case("A3", "x", strong_ids={"nct": ["NCT1"], "nct_related": ["NCT2"], "code": ["YL201"]})
    assert evaluate.ids_of(c) == ["NCT1", "YL201"] and evaluate._ncts(c) == ["NCT1"]
    assert "NCT2" in evaluate.case_print(c)["strong_ids"]


def test_check_bank_counts_and_names_what_is_missing(tmp_path):
    cases = [case("A", "NCT07955909", expect=False), case("B", "NCT07687459")]
    got = evaluate.check_bank(cases)
    assert got["must_have"]["NCT07955909"] and not got["must_have"]["taiwan_case"]
    assert got["scored"] == 2 and any("scored" in p for p in got["problems"])
    assert evaluate.ident_key("NDA 220425") == evaluate.ident_key("NDA220425") == "220425"


# ---------------------------------------------------------------- counts, official and practice


def small_bank(root):
    put_fixture(root, "NCTA", facts(), facts(primary_completion_date="2028-01-31"))
    put_fixture(root, "NCTB", facts(), facts(status="TERMINATED"))
    return [
        case("A", "NCTA"),
        case("B", "NCTB", expect=False, day="2026-11-24"),
        case("P", "NCTA", pending="fixture"),
        case("D", "NCTA", expect="disputed"),
        case("R", "NCTR", signal="S2", replay="now"),
        case("U", "NCTU", expect=False, replay="no_source"),
    ]


def run(cases, root, mode="all", rules=None, monkeypatch=None):
    src = Src(trials={"NCTA": atlas(), "NCTB": atlas("TW")})
    return evaluate.run_all(cases, src, mode=mode, bank_sha="sha1", bank_version="t", root=root, git=GIT)


def test_the_groups_are_per_signal_and_the_singled_out_kinds_stay_out(tmp_path, out):
    result = run(small_bank(tmp_path), tmp_path)
    t = result["tally"]
    assert t["by_signal"]["S1"] == {
        "should_push": {"pushed": 1, "judgeable": 1},
        "should_not_push": {"pushed": 0, "judgeable": 1},
    }
    assert t["single_counts"] == {
        "unjudged": 1,
        "unrecognized": 0,
        "pending": 1,
        "rule_missing": 1,
        "disputed": 1,
    }
    assert not evaluate._has_key(result)
    line = evaluate.summary(result)
    assert line["with_verdict"] == 6 and line["pending"] == {"in_result": 1, "in_tally": 0}
    assert (out / "eval-s1.2026-11-27.2.json").exists() or list(out.glob("eval-*.json"))


def test_only_the_first_run_is_official_and_changed_rules_make_practice(tmp_path, out, monkeypatch):
    cases = small_bank(tmp_path)
    first, second = run(cases, tmp_path), run(cases, tmp_path)
    assert (first["official"], second["official"]) == (True, False)
    assert first["rules"] == second["rules"] and first["bank_sha256"] == second["bank_sha256"]
    monkeypatch.setattr(evaluate, "rules_versions", lambda: {**FIRST_RULES, "s1.json": "s1.test.2"})
    third = run(cases, tmp_path)
    assert third["practice"] is True and all(r["practice"] for r in third["cases"])


def test_a_changed_old_case_or_a_dirty_tree_is_not_official(tmp_path, out):
    cases = small_bank(tmp_path)
    assert run(cases, tmp_path)["official"] is True
    changed = [{**c, "tags": ["new"]} if c["id"] == "A" else c for c in cases]
    again = evaluate.run_all(
        changed,
        Src(trials={"NCTA": atlas()}),
        mode="all",
        bank_sha="sha2",
        bank_version="t",
        root=tmp_path,
        git=GIT,
    )
    assert again["official"] is False and "old cases changed" in again["not_official_because"][0]
    appended = cases + [case("N", "NCTB", expect=False, day="2026-11-24")]
    dirty = evaluate.run_all(
        appended,
        Src(trials={"NCTB": atlas("TW")}),
        mode="all",
        bank_sha="sha3",
        bank_version="t",
        root=tmp_path,
        git=lambda: ("c" * 40, True),
    )
    assert dirty["official"] is False and dirty["not_official_because"] == ["uncommitted changes"]


def test_prospective_cases_run_apart(tmp_path, out):
    cases = small_bank(tmp_path) + [case("F", "NCTA", day="2026-11-24", frozen_after="2026-11-01")]
    assert [r["id"] for r in run(cases, tmp_path, mode="prospective")["cases"]] == ["F"]
    assert "F" not in [r["id"] for r in run(cases, tmp_path)["cases"]]


def test_the_latest_run_is_served(tmp_path, out):
    client = TestClient(app)
    client.post("/api/session", json={"credential": settings().dev_credential})
    assert client.get("/api/eval/latest").json() == {"run": None}
    run(small_bank(tmp_path), tmp_path)
    got = client.get("/api/eval/latest").json()
    assert got["mode"] == "all" and "tally" in got
    assert db.EvalRun.__tablename__ == "eval_runs"


def test_aact_monthly_fixture_needs_its_four_stamps():
    f = {"source": "aact_monthly", "copied_by": "t", "copied_at": "2026-12-02", "archive_month": "2025-03",
         "last_update_post_date": "2025-02-01", "facts": {"status": "RECRUITING"}}
    assert evaluate.fixture_problems({"before": f, "after": f}) == []
    bad = {**f, "archive_month": ""}
    assert evaluate.fixture_problems({"before": bad}) == ["before: archive_month is empty"]


# ---------------------------------------------------------------- older versions from the monthly archives (M65)


def archived(month, created, **kw):
    f = {"status": "RECRUITING", "primary_completion_date": "2027-01-31", "enrollment": 100, "phase": ["PHASE3"],
         "lead_sponsor": "Acme", **kw}
    return {"archive_month": month, "snapshot_created_at": created, "facts": f}


def test_the_event_is_read_between_two_archived_versions():
    hist = {"NCT1": {"versions": [archived("2026-03", "2026-03-01T06:00:00Z"),
                                  archived("2026-06", "2026-06-01T06:00:00Z", status="TERMINATED")]}}
    src = Src(trials={"NCT1": atlas()}, versions={"NCT1": {"facts": facts(status="TERMINATED")}}, history=hist)
    rec = evaluate.judge(case("A4", "NCT1", day="2026-04-03"), src)
    assert rec["via"] == "history" and rec["fixture_source"] == "aact_monthly" and rec["event_day"] == "2026-04-03"
    assert rec["events"] == ["status:TERMINATED"] and rec["verdict"] == "pushed"


def test_without_a_later_archive_the_current_version_is_the_version_after():
    hist = {"NCT1": {"versions": [archived("2026-06", "2026-06-01T06:00:00Z", primary_completion_date="2027-06-03")]}}
    src = Src(trials={"NCT1": atlas()}, versions={"NCT1": {"facts": facts(primary_completion_date="2028-12-31")}},
              history=hist)
    rec = evaluate.judge(case("A2", "NCT1", day="2026-11-24"), src)
    assert rec["fixture_source"] == "aact_monthly+fabric_current" and rec["verdict"] == "pushed"
    assert rec["events"] == ["completion_delay"]


def test_the_same_month_written_to_the_day_and_to_the_month_is_not_a_change():
    hist = {"NCT1": {"versions": [archived("2026-06", "2026-06-01T06:00:00Z", primary_completion_date="2027-10-30")]}}
    src = Src(trials={"NCT1": atlas()}, versions={"NCT1": {"facts": facts(primary_completion_date="2027-10")}},
              history=hist)
    assert evaluate.judge(case("X", "NCT1", expect=False, day="2026-11-24"), src)["verdict"] == "not_pushed"


def test_no_older_version_before_the_event_or_no_country_for_a_country_case_is_unjudged():
    src = Src(trials={"NCT1": atlas()}, history={"NCT1": {"versions": [archived("2026-06", "2026-06-01T06:00:00Z")]}})
    assert evaluate.judge(case("A", "NCT1", day="2026-01-05"), src)["verdict"] == "unjudged"
    cn = case("A5", "NCT1", day="2026-05-12", tags=["country"])
    hist = {"NCT1": {"versions": [archived("2026-03", "2026-03-01T06:00:00Z"),
                                  archived("2026-06", "2026-06-01T06:00:00Z", status="TERMINATED")]}}
    now = {"NCT1": {"facts": facts(status="TERMINATED")}}
    assert evaluate.judge(cn, Src(versions=now, history=hist))["verdict"] == "unjudged"
    cn["sponsor_country"] = {"country": "CN", "source": "owner ruling"}
    rec = evaluate.judge(cn, Src(versions=now, history=hist))
    assert rec["verdict"] == "pushed" and rec["used_model_country"] is False


def test_with_atlas_the_first_phase_3_upgrade_is_produced_and_the_trial_can_become_a_card():
    class FirstAtlas:
        def first_phase3(self, nct):
            return {"nct": nct, "applicable": True, "suspected_first": True, "first_posted": "2026-11-24", "checks": []}

    now = {
        "NCT9": {
            "version_id": "v",
            "source_record_id": "NCT9",
            "facts": facts(),
            "source_updated_at": {"value": "2026-12-20"},
        }
    }
    src = Src(trials={"NCT9": atlas()}, versions=now, first="2026-11-24")
    c = case("A1", "NCT9", expect=True, replay="now")
    plain = evaluate.judge(c, src)
    assert plain["verdict"] == "not_pushed" and plain["events"] == ["new_registration"]  # no atlas: ledger
    src.atlas = FirstAtlas()
    rec = evaluate.judge(c, src)
    assert "first_phase3" in rec.get("events", [])  # the upgrade now exists (pushed or listed by the gate)
