"""Slow state of a track (M15): the state machine by the card's sample curves, the transitions of R5, and
--all with a fake Atlas."""

import json
from datetime import date

import pytest
from sqlalchemy import select

from bioradar import db
from bioradar.adapters.atlas import AtlasError
from bioradar.research import detectors, slow

RULE = detectors.rules("e1")
CURVE = [
    1,
    0,
    2,
    1,
    4,
    2,
    1,
    2,
    9,
    14,
    10,
    8,
    19,
    21,
    13,
    7,
    22,
    17,
    3,
]  # the sample of 12.md (acceptance A1)
LATE = date(2027, 6, 1)  # every quarter is old enough


def judged(values, as_of=LATE, start="2022Q1"):
    """The rows of `values` as judged: one more quarter is added and dropped, because the latest finished
    quarter is only provisional and never judged."""
    return slow.run_machine(values + [0], start, as_of, RULE)[:-1]


def states(values, as_of=LATE, start="2022Q1"):
    return [r["state"] for r in judged(values, as_of, start)]


def test_rules_file_holds_the_thresholds():
    assert RULE["version"].startswith("e1.") and RULE["baseline_periods"] == 8 and RULE["floor"] == 5


def test_card_sample_curve_a1():
    rows = judged(CURVE, date(2026, 11, 26))
    assert [r["state"] for r in rows] == ["steady"] * 8 + ["rising_suspected"] + ["rising"] * 4 + ["high"] * 6
    assert rows[-1]["immature_drop"] is True and rows[-1]["period"] == "2026Q3"  # 57 days: not old enough
    assert [r["immature_drop"] for r in rows[:-1]] == [
        False
    ] * 18  # 2025Q4 (7) is not below half of last year's 8
    later = judged(CURVE, date(2026, 12, 1))  # 62 days
    assert (later[-1]["period"], later[-1]["state"], later[-1]["immature_drop"]) == (
        "2026Q3",
        "falling_suspected",
        False,
    )
    assert rows[8]["baseline_max"] == 4 and rows[9]["baseline_max"] == 4 and rows[0]["baseline_max"] is None
    assert rows[8]["changed"] and not rows[3]["changed"] and rows[13]["changed"]  # rising -> high


def test_card_boundaries_a2():
    assert states([1] * 8 + [3, 4])[-2:] == ["steady", "steady"]  # below the floor
    assert states([1] * 8 + [6, 1])[-2:] == ["rising_suspected", "steady"]  # one quarter is not confirmed
    assert states([1, 2, 3]) == ["steady"] * 3  # shorter than the baseline


def test_falling_is_suspected_then_confirmed_then_starts_again_as_steady():
    values = [1] * 8 + [10, 12, 20, 20, 20, 20, 20, 20, 20, 2, 2, 2]
    got = states(values)
    assert got[8:14] == ["rising_suspected", "rising", "rising", "rising", "rising", "high"]
    assert got[17:] == [
        "falling_suspected",
        "falling",
        "steady",
    ]  # after falling the next quarter goes by R3 again


def test_a_doubt_that_is_not_confirmed_goes_back_to_the_state_before_and_the_count_goes_on():
    values = [4] * 8 + [20, 20, 20, 1, 20, 20]  # the dip comes in the 3rd rising quarter
    got = states(values)
    assert got[8:] == ["rising_suspected", "rising", "rising", "falling_suspected", "rising", "high"]
    from_high = states([1] * 8 + [10, 12, 20, 20, 20, 20, 20, 20, 20, 2, 20])
    assert from_high[-2:] == ["falling_suspected", "high"]
    assert [r["changed"] for r in judged(values)][11:13] == [True, True]


def test_year_ago_zero_never_triggers_and_immature_keeps_the_state():
    assert (
        states([0] * 8 + [10, 10, 0])[-1] == "rising"
    )  # below half of the mean before, but 0 is not below half of 0
    rows = judged([1] * 8 + [10, 12, 20, 20, 20, 20, 20, 20, 20, 2], date(2026, 11, 26), "2022Q2")
    assert rows[-1]["state"] == "high" and rows[-1]["immature_drop"] is True


class FakeAtlas:
    def __init__(self, series, tracks=None, fail=False):
        self._series, self.fail = series, fail
        self._tracks = tracks or [
            {"id": t, "role": "control" if t == "all_cn_drug" else None} for t in series
        ]

    def tracks(self):
        if self.fail:
            raise AtlasError("unreachable", "down")
        return {"tracks": self._tracks}

    def series(self, track_id, measure, start="2020Q1"):
        values, pull = self._series[track_id]
        first = slow.period_index(start)
        points = [{"period": slow.period_name(first + i), "value": v} for i, v in enumerate(values)]
        return {
            "track_id": track_id,
            "track_version": track_id + ".1",
            "pull_id": pull,
            "measure": measure,
            "points": points,
        }


def rows_of(pull_id):
    with db.session() as s:
        return list(s.scalars(select(db.InsightGroupState).where(db.InsightGroupState.pull_id == pull_id)))


def test_all_stores_both_tracks_replaces_the_same_pull_keeps_the_old_and_never_lists_the_control():
    values = [1] * 8 + [10, 12] + [12] * 8  # 18 quarters from 2020Q1: the latest is 2024Q2
    atlas = FakeAtlas({"autoimmune_cart": (values, 2), "all_cn_drug": (values, 2)})
    out = slow.run_all(date(2026, 11, 26), atlas)
    assert (
        out["tracks"] == 2
        and out["rows"] == 36
        and out["pull_id"] == 2
        and out["rules_version"] == RULE["version"]
    )
    assert out["card_candidates"] == []  # rising was confirmed in 2020Q4+, not in the latest quarter
    rows = rows_of(2)
    assert {r.state for r in rows} <= set(slow.STATES) and {r.as_of for r in rows} == {date(2026, 11, 26)}
    slow.run_all(date(2026, 11, 26), atlas)
    assert len(rows_of(2)) == 36  # the same snapshot again replaces
    slow.run_all(date(2026, 11, 26), FakeAtlas({"autoimmune_cart": (values, 3), "all_cn_drug": (values, 3)}))
    assert len(rows_of(2)) == 36 and len(rows_of(3)) == 36  # a new snapshot adds, the old stays


def test_card_candidates_only_for_the_latest_quarter_and_not_for_the_control():
    values = [1] * 8 + [10, 12, 3]  # rising is confirmed in the latest judged quarter; the last is provisional
    out = slow.run_all(
        date(2026, 11, 26), FakeAtlas({"autoimmune_cart": (values, 5), "all_cn_drug": (values, 5)})
    )
    assert out["card_candidates"] == [{"track_id": "autoimmune_cart", "period": "2022Q2", "state": "rising"}]


def test_a_series_with_a_gap_or_atlas_down_stops_the_run_and_writes_nothing():
    class Gap(FakeAtlas):
        def series(self, track_id, measure, start="2020Q1"):
            out = super().series(track_id, measure, start)
            if track_id == "all_cn_drug":
                del out["points"][3]
            return out

    values = [1] * 10
    with pytest.raises(slow.SlowError):
        slow.run_all(date(2026, 11, 26), Gap({"autoimmune_cart": (values, 2), "all_cn_drug": (values, 2)}))
    with pytest.raises(AtlasError):
        slow.run_all(date(2026, 11, 26), FakeAtlas({"autoimmune_cart": (values, 2)}, fail=True))
    assert rows_of(2) == []


def test_series_command_prints_the_states_and_writes_nothing(capsys):
    code = slow.main(["--series", ",".join(map(str, CURVE)), "--start", "2022Q1", "--as-of", "2026-12-01"])
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert code == 0 and last["states"][-1]["state"] == "high" and last["states"][-1]["provisional"] is True
    assert set(last["states"][0]) >= {"period", "value", "state", "baseline_max", "immature_drop"}
    assert slow.main(["--series", "1,x", "--as-of", "2026-12-01"]) == 2
    with db.session() as s:
        assert s.scalars(select(db.InsightGroupState)).first() is None


def test_the_latest_quarter_is_provisional_and_never_judges():
    rows = slow.run_machine(CURVE, "2022Q1", date(2026, 12, 1), RULE)  # 2026Q3 = 3 would be falling_suspected
    assert (rows[-1]["period"], rows[-1]["state"], rows[-1]["provisional"], rows[-1]["changed"]) == (
        "2026Q3",
        "high",
        True,
        False,
    )
    assert rows[-1]["note"] == slow.PROVISIONAL_NOTE and not any(r["provisional"] for r in rows[:-1])
    assert rows[-1]["immature_drop"] is False
    # a jump in the latest quarter is not a rise either
    assert [r["state"] for r in slow.run_machine([1] * 8 + [10], "2022Q1", LATE, RULE)][-1] == "steady"
    # the next quarter's run judges it: the same 3, now followed by another quarter, becomes falling_suspected
    assert states(CURVE)[-1] == "falling_suspected"
