"""M58: GET /api/trials/{nct}/card, the newest ready card of one trial, cut down to what the 业务全景 page shows."""

from datetime import UTC, date, datetime

from fastapi.testclient import TestClient

from bioradar import db
from bioradar.app import app
from bioradar.config import settings

NCT = "NCT07028268"


def client():
    c = TestClient(app)
    c.post("/api/session", json={"credential": settings().dev_credential})
    return c


def add(nct, status, hour, why):
    with db.session() as s:
        sig = db.InsightSignal(
            signal_type="S1",
            object_key=nct,
            version_id=f"v-{nct}-{hour}",
            rules_version="r",
            payload={"events": [{"kind": "status:ACTIVE_NOT_RECRUITING"}]},
            tags=["key_trial"],
            order_key=[1],
            event_date=date(2026, 11, 30),
        )
        s.add(sig)
        s.flush()
        s.add(
            db.InsightCard(
                signal_id=sig.id,
                signal_type="S1",
                day="2026-12-01",
                status=status,
                body={
                    "why": [why],
                    "happened": [
                        {"id": "f1", "kind": "fact", "text": "program", "cites": ["m1"], "uses": []},
                        {"id": "f4", "kind": "fact", "text": "model", "cites": ["m2"], "uses": []},
                    ],
                    "counter": ["c"],
                    "gaps": ["g"],
                    "direction": "d",
                    "logic": [{"id": "i1", "kind": "inference", "text": "i", "cites": [], "uses": ["f4"]}],
                },
                check={
                    "sentences": [
                        {"id": "f1", "verdict": "程序核过", "reason": "r", "quote": ""},
                        {"id": "f4", "verdict": "supported", "reason": "r", "quote": ""},
                    ]
                },
                materials=[{"id": "f1", "version_id": "v", "text": "t", "url": None}],
                tags=["key_trial"],
                order_key=[1],
                rules_version="r",
                model="m",
                created_at=datetime(2026, 12, 1, hour, tzinfo=UTC),
            )
        )


def test_newest_ready_card_without_internal_fields():
    add(NCT, "ready", 1, "old")
    add(NCT, "ready", 3, "new")
    add(NCT, "withheld", 5, "withheld")
    got = client().get(f"/api/trials/{NCT.lower()}/card").json()
    assert got["body"]["why"] == ["new"] and got["event_date"] == "2026-11-30"
    assert got["events"] and "model" not in got and "rules_version" not in got and "check" not in got


def test_no_ready_card_is_404_and_a_bad_number_400():
    add(NCT, "withheld", 1, "x")
    assert client().get(f"/api/trials/{NCT}/card").status_code == 404
    assert client().get("/api/trials/abc/card").status_code == 400


def test_the_models_sentences_and_views_are_held_back_while_the_switch_is_on(monkeypatch):
    add(NCT, "ready", 1, "why")
    got = client().get(f"/api/trials/{NCT}/card").json()
    assert [x["id"] for x in got["body"]["happened"]] == ["f1"]
    assert got["body"]["counter"] == [] and got["body"]["gaps"] == [] and got["body"]["direction"] == ""
    monkeypatch.setattr(settings(), "hide_model_facts", False)
    got = client().get(f"/api/trials/{NCT}/card").json()
    assert [x["id"] for x in got["body"]["happened"]] == ["f1", "f4"] and got["body"]["gaps"] == ["g"]
