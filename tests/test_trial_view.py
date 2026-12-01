"""M58: the trial the 业务全景 page walks through, read from Fabric's current version (and its diff, if any)."""

from bioradar.research import trial_view

NCT = "NCT06387069"


class FakeFabric:
    def __init__(self, items, diff):
        self.items, self.diff = items, diff

    def _get(self, path, params):
        assert path == "/api/fabric/records" and params["source_record_ids"] == [NCT] and params["mode"] == "current"
        return {"items": self.items}

    def registry_changes(self, source, version_ids, **kw):
        return {version_ids[0]: self.diff}


def record(**facts):
    base = {
        "lead_sponsor": {"name": "Hutchmed", "class": "INDUSTRY"},
        "phase": ["PHASE3"],
        "status": "RECRUITING",
        "start_date": "2024-04-26",
        "primary_completion_date": "2031-09-30",
        "enrollment": 316,
        "enrollment_type": "ESTIMATED",
        "locations": [{}] * 64,
        "primary_outcomes": [{"measure": "OS"}],
    }
    return {
        "source_record_id": NCT,
        "version_id": "v2",
        "title": "A Study",
        "source_url": f"https://clinicaltrials.gov/study/{NCT}",
        "first_seen_at": "2026-11-27T13:35:31Z",
        "facts": {**base, **facts},
    }


def test_first_version_has_no_compare():
    got = trial_view.trial_view(NCT, FakeFabric([record()], {"state": "first_adoption", "from_version_id": None}))
    assert got["fields"]["sponsor"] == "Hutchmed" and got["fields"]["sites"] == "64"
    assert got["fields"]["enrollment"] == "316" and got["fields"]["primary_outcome"] == "OS"
    assert got["first_seen_at"].startswith("2026-11-27") and got["compare"] is None


def test_second_version_lists_old_and_new_of_the_fields_shown():
    diff = {
        "state": "processed",
        "from_version_id": "v1",
        "changes": [
            {"field": "enrollment", "old_value": {"present": True, "value": 300}, "new_value": {"present": True, "value": 316}},
            {"field": "status", "old_value": {"present": True, "value": "RECRUITING"}, "new_value": {"present": True, "value": "RECRUITING"}},
            {"field": "collaborators", "old_value": {"present": False}, "new_value": {"present": True, "value": ["x"]}},
        ],
    }
    got = trial_view.trial_view(NCT, FakeFabric([record()], diff))
    assert got["compare"]["changes"] == [
        {"field": "enrollment", "old": "300", "new": "316", "old_type": "ESTIMATED", "new_type": "ESTIMATED"}
    ]
    assert got["compare"]["from_version_id"] == "v1" and got["compare"]["previous_first_seen_at"] is None


def test_unknown_trial_is_none_and_a_failing_diff_does_not_hide_the_trial():
    assert trial_view.trial_view(NCT, FakeFabric([], {})) is None

    class Broken(FakeFabric):
        def registry_changes(self, *a, **k):
            raise RuntimeError("down")

    assert trial_view.trial_view(NCT, Broken([record()], {}))["compare"] is None


def test_only_an_nct_number_is_accepted():
    assert trial_view.NCT.match(NCT) and not trial_view.NCT.match("../x") and not trial_view.NCT.match("NCT1")
