"""M58 业务全景: the plain numbers behind the page. Made-up snapshot and counts; nothing is read."""

from datetime import datetime, timezone

from bioradar.inventory import build
from bioradar.inventory.data import load_catalog

NOW = datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc)


def test_nothing_readable_gives_zero_originals_and_unknown_object_numbers():
    got = build.numbers(None, None, None, NOW)
    assert got["originals"] == 0 and got["counts_ok"] is False
    assert got["objects"] == {} and "claims" not in got and got["graph"] is None
    assert "made" not in got["originals_by_category"]  # the made-by-us category is not an original


def test_object_claim_and_original_numbers_come_straight_from_the_sources():
    plan = next(
        p
        for cat in load_catalog()["categories"]
        for col in cat["columns"]
        if cat["id"] == "trials" and col.get("kind") != "atlas"
        for p in (col.get("plans") or [])
    )
    snap = {
        "snapshot_at": "2026-11-30T21:00:00+00:00",
        "samples": [],
        "watches": [
            {"watch_id": plan, "tier": "must", "scheduled": True, "state": "idle", "verdict": "ok", "stored": 7,
             "site_total": 7, "gap": 0, "earliest_date": None, "latest_date": None, "last_success_at": None,
             "snapshot_at": "2026-11-30T21:00:00+00:00"}
        ],
    }
    counts = {"kinds": {"org": 2, "trial": 3, "bad": "x"}, "predicates": {"a": 4, "b": 5, "c": None}, "graph": None}
    got = build.numbers(snap, None, counts, NOW)
    assert got["originals_by_category"]["trials"] == 7 and got["originals"] == 7
    assert got["originals_by_column"]["trials/ct"] == 7 and got["originals_by_column"]["trials/ctr"] == 0
    assert got["objects"] == {"org": 2, "trial": 3}
    assert got["counts_ok"] is True
