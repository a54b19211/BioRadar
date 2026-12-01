"""M60: the follow chain after a country judgment, the ranked pending list, the reviewer role, and the public gateway
refusing every judgment route. SQLite, fake Atlas, fake Fabric, fake card writer; no network."""

import sys
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_insight_s1_store import (  # noqa: F401  (fixtures and helpers of the replay tests)
    NEW,
    OLD,
    Fabric,
    old_signal,
    rules_of_the_test,
    verdict,
    verdicts,
)

from bioradar import db, judgments, judgments_api
from bioradar.adapters.atlas import AtlasError
from bioradar.app import app
from bioradar.config import settings
from bioradar.research import replay

MONDAY, TODAY = date(2026, 11, 23), date(2026, 11, 25)
OPS = Path(__file__).resolve().parents[1] / "ops" / "public9997"
sys.path.insert(0, str(OPS))
import allowlist  # noqa: E402


def sig_of(nct):
    with db.session() as s:
        return s.scalar(select(db.InsightSignal).where(db.InsightSignal.object_key == nct))


def prepare(verdicts, tmp_path):
    """Three trials on the new rules after a first replay: NCTA, NCTB this week, NCTOLD an earlier week."""
    for nct, cards in (("NCTA", ["ready"]), ("NCTB", ["ready"]), ("NCTOLD", ["ready"])):
        old_signal(nct, cards)
    verdicts.update(NCTA=verdict("card"), NCTB=verdict("card"), NCTOLD=verdict("card"))
    replay.replay(OLD, fabric=Fabric(), out_dir=str(tmp_path))
    with db.session() as s:
        s.scalar(select(db.InsightSignal).where(db.InsightSignal.object_key == "NCTOLD")).week = date(
            2026, 11, 16
        )


def run_follow(tmp_path, redo, ncts=("NCTA", "NCTB", "NCTOLD", "NCTNONE")):
    return judgments.follow_country(
        7,
        "org:registry_name:x",
        list(ncts),
        today=TODAY,
        replay_fn=lambda **kw: replay.replay(fabric=Fabric(), **kw),
        redo_fn=redo,
        out_dir=str(tmp_path),
    )


def test_follow_judges_only_this_weeks_signals_again_and_rewrites_the_cards_still_worth_one(
    verdicts, tmp_path
):
    prepare(verdicts, tmp_path)
    verdicts.update(NCTB=verdict("listed"))  # under the new country NCTB no longer earns a card
    calls = []
    out = run_follow(
        tmp_path, lambda week, names: calls.append((week, names)) or {"ready": 1, "withheld": 0, "failed": 0}
    )
    assert calls == [
        ("2026-11-23", ["NCTA"])
    ]  # NCTB left the cards; the earlier week and the unknown trial are not touched
    assert out == {"state": "done", "signals_rejudged": 2, "cards_rewritten": 1, "failed": 0}
    assert sig_of("NCTB").disposition == "listed" and sig_of("NCTOLD").disposition == "card"
    with db.session() as s:
        rows = list(s.scalars(select(db.InsightSignalHistory).where(db.InsightSignalHistory.reason != "")))
        follow = s.get(db.JudgmentFollow, 7)
    assert sorted(r.signal_id for r in rows) == sorted(
        [sig_of("NCTA").id, sig_of("NCTB").id]
    )  # the old week has none
    assert {r.reason for r in rows} == {"country_judgment:7"}
    assert (follow.state, follow.signals_rejudged, follow.cards_rewritten, follow.week) == (
        "done",
        2,
        1,
        MONDAY,
    )
    assert judgments.follow_of([7])[7]["cards_rewritten"] == 1


def test_follow_again_changes_nothing_and_a_second_judgment_keeps_its_own_history(verdicts, tmp_path):
    prepare(verdicts, tmp_path)
    redo = lambda week, names: {"ready": len(names), "withheld": 0, "failed": 0}  # noqa: E731
    run_follow(tmp_path, redo)
    run_follow(tmp_path, redo)  # the same judgment again (a retry): no second history row for it
    with db.session() as s:
        assert (
            s.scalar(
                select(func.count())
                .select_from(db.InsightSignalHistory)
                .where(db.InsightSignalHistory.reason == "country_judgment:7")
            )
            == 2
        )
    judgments.follow_country(
        8,
        "org:registry_name:x",
        ["NCTA"],
        today=TODAY,
        redo_fn=redo,
        out_dir=str(tmp_path),
        replay_fn=lambda **kw: replay.replay(fabric=Fabric(), **kw),
    )
    with db.session() as s:
        assert {r.reason for r in s.scalars(select(db.InsightSignalHistory))} == {
            "",
            "country_judgment:7",
            "country_judgment:8",
        }


def test_a_failing_rewrite_leaves_the_judgment_and_marks_the_follow_failed(verdicts, tmp_path):
    prepare(verdicts, tmp_path)

    def boom(week, names):
        raise RuntimeError("model down")

    out = run_follow(tmp_path, boom)
    assert out["state"] == "failed"
    assert judgments.follow_of([7])[7]["state"] == "failed"
    out = run_follow(tmp_path, lambda week, names: {"ready": 2, "withheld": 0, "failed": 0})  # run again
    assert out["state"] == "done" and judgments.follow_of([7])[7]["state"] == "done"


def test_no_follow_row_for_a_judgment_that_touches_nothing():
    assert judgments.note_no_follow(3, "same_drug", "drug:x:y")["state"] == "none"
    assert judgments.follow_of([3])[3]["state"] == "none"


def test_pending_is_ranked_by_cards_then_signals_then_trials_and_keeps_the_whole_counts(verdicts, tmp_path):
    prepare(verdicts, tmp_path)
    row = lambda i, ncts, kind="country": {
        "kind": kind,
        "object": {"id": i, "name": i},
        "other": None,
        "reason": "r",
        "trials": len(ncts),
        "ncts": ncts,
    }  # noqa: E731
    pending = {
        "counts": {"country": 3, "same_drug": 0, "not_drug_name": 0, "total": 3},
        "rows": [row("many", ["T1", "T2", "T3", "T4"]), row("card", ["NCTA"]), row("none", [])],
    }
    out = judgments.ranked(pending, today=TODAY)
    assert [r["object"]["id"] for r in out["rows"]] == [
        "card",
        "many",
        "none",
    ]  # one ready card beats four trials without any
    top = out["rows"][0]
    assert top["impact"] == {"trials": 1, "signals": 1, "cards": 1} and top["score"] == 111
    assert out["counts"]["total"] == 3 and out["next"] is None
    assert judgments.ranked(pending, today=TODAY, limit=2)["next"] == 2


# ── roles and routes ──────────────────────────────────────────────────
class FakeAtlas:
    calls = []

    def judge(self, kind, body, by):
        FakeAtlas.calls.append((kind, by, body))
        if body.get("note") == "stale":
            raise AtlasError("http_409", '{"detail": {"error": "changed", "message": "刚被别人改过"}}')
        if kind == "country":
            return {
                "ok": True,
                "judgment_id": 11,
                "before": {"china": False},
                "after": {"china": True},
                "affected": {
                    "trials": [],
                    "trials_n": 0,
                    "china_orgs_delta": 1,
                    "scope": "org",
                    "object_id": body["org_id"],
                },
            }
        return {
            "ok": True,
            "judgment_id": 12,
            "merged": None,
            "affected": {"object_id": body["drug_a"], "scope": "drug"},
        }

    def judgments_pending(self, kind=None):
        return {"counts": {"country": 0, "same_drug": 0, "not_drug_name": 0, "total": 0}, "rows": []}


@pytest.fixture
def people(monkeypatch):
    monkeypatch.setattr(judgments_api, "atlas", lambda: FakeAtlas())
    FakeAtlas.calls = []
    admin = TestClient(app)
    assert admin.post("/api/session", json={"credential": settings().dev_credential}).status_code == 200
    out = {"admin": admin}
    for name, role in (("wang", "viewer"), ("li", "analyst"), ("张三", "reviewer")):
        assert (
            admin.post(
                "/api/users", json={"name": name, "role": role, "credential": f"{name}-secret-1"}
            ).status_code
            == 200
        )
        c = TestClient(app)
        assert (
            c.post("/api/session", json={"name": name, "credential": f"{name}-secret-1"}).status_code == 200
        )
        out[role] = c
    return out


BODY = {"org_id": "org:registry_name:x", "country": "CN", "note": "官网在苏州"}


def test_only_a_reviewer_or_an_admin_writes_and_the_name_is_the_signed_in_one(people):
    for who in ("viewer", "analyst"):
        assert people[who].post("/api/judgments/country", json=BODY).status_code == 403
    assert TestClient(app).post("/api/judgments/country", json=BODY).status_code == 401
    assert FakeAtlas.calls == []
    ok = people["reviewer"].post("/api/judgments/country", json={**BODY, "by": "someone else"})
    assert (
        ok.status_code == 200 and ok.json()["follow"]["state"] == "none"
    )  # no trial touched: nothing to rejudge
    assert FakeAtlas.calls == [
        ("country", "张三", {**BODY, "province": "", "city": "", "expect_claim_id": None})
    ]
    assert (
        people["admin"]
        .post(
            "/api/judgments/same-drug",
            json={"drug_a": "drug:a:b", "drug_b": "drug:a:c", "verdict": "same", "note": "x"},
        )
        .status_code
        == 200
    )


def test_reads_are_open_to_every_signed_in_person_and_an_atlas_refusal_comes_back_in_words(people):
    assert people["viewer"].get("/api/judgments/pending").json()["counts"]["total"] == 0
    assert TestClient(app).get("/api/judgments/pending").status_code == 401
    refused = people["reviewer"].post("/api/judgments/country", json={**BODY, "note": "stale"})
    assert refused.status_code == 409 and "别人改过" in refused.text


def test_a_reviewer_can_be_made_and_has_the_analysts_rights(people):
    assert people["admin"].get("/api/users").json()[0]["role"] in ("admin", "viewer", "analyst", "reviewer")
    assert people["reviewer"].get("/api/options").status_code == 200
    assert (
        people["reviewer"]
        .post("/api/users", json={"name": "x", "role": "viewer", "credential": "x" * 8})
        .status_code
        == 403
    )


# ── the public gateway ────────────────────────────────────────────────
@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/api/judgments/country"),
        ("POST", "/api/judgments/same-drug"),
        ("POST", "/api/judgments/revoke"),
        ("GET", "/api/judgments/pending"),
        ("GET", "/api/judgments/trail"),
        ("GET", "/api/judgments/object/drug%3Ax"),
        ("GET", "/api/judgments/object/drug:a:b"),
        ("PUT", "/api/judgments/country"),
        ("DELETE", "/api/judgments/country"),
    ],
)
def test_the_public_gateway_refuses_every_judgment_route(method, path):
    with pytest.raises(allowlist.Denied):
        allowlist.forward_target(method, path, allowlist.load(OPS / "allowlist.json"))


def test_same_drug_bridge_company_candidates_go_first_and_applications_count(verdicts, tmp_path):
    prepare(verdicts, tmp_path)
    co = lambda i, source, apps, ncts=(): {
        "kind": "same_company",
        "relation": "same",
        "source": source,
        "object": {"id": i, "name": i},  # noqa: E731
        "other": {"id": i + "b", "name": i + "b"},
        "reason": "r",
        "trials": len(ncts),
        "ncts": list(ncts),
        "applications": apps,
    }
    pending = {
        "counts": {"total": 3},
        "rows": [
            co("model", "model", 500),
            co("bridge", "same_drug_bridge", 1),
            co("prefix", "prefix", 0, ["NCTA"]),
        ],
    }
    out = judgments.ranked(pending, today=TODAY)
    assert [r["object"]["id"] for r in out["rows"]] == [
        "bridge",
        "model",
        "prefix",
    ]  # the bridge first, whatever the rest scores
    assert out["rows"][0]["source"] == "same_drug_bridge" and out["rows"][1]["impact"]["applications"] == 500
    judgments.BRIDGE_FIRST = False
    try:
        assert (
            judgments.ranked(pending, today=TODAY)["rows"][0]["object"]["id"] == "model"
        )  # applications 500 + ...
    finally:
        judgments.BRIDGE_FIRST = True


def test_same_company_route_needs_the_reviewer_and_passes_the_verdict_through(people, monkeypatch):
    body = {
        "org_a": "org:cn_name:甲",
        "org_b": "org:registry_name:b",
        "verdict": "subsidiary",
        "parent": "org:cn_name:甲",
        "note": "年报",
    }
    assert people["analyst"].post("/api/judgments/same-company", json=body).status_code == 403
    monkeypatch.setattr(
        FakeAtlas,
        "judge",
        lambda self, kind, b, by: {
            "ok": True,
            "judgment_id": 21,
            "affected": {"object_id": b["org_b"], "scope": "org"},
        },
    )
    ok = people["reviewer"].post("/api/judgments/same-company", json=body)
    assert ok.status_code == 200 and ok.json()["follow"]["state"] == "none"
    assert (
        people["reviewer"].post("/api/judgments/same-company", json={**body, "verdict": "merge"}).status_code
        == 422
    )
