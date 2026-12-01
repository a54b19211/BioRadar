"""Slow state of a track (M15): a quarterly series becomes one of steady, rising_suspected, rising, high,
falling_suspected, falling.

    scripts/radar.sh run bioradar.research.slow --all --as-of 2026-11-26
        every track's `sponsors` series from Atlas (/api/tracks), judged and stored in insight_group_states
    scripts/radar.sh run bioradar.research.slow --series '1,0,2,1,4,2,1,2,9,14' --start 2022Q1
        --as-of 2026-11-26
        only this series by the rules: no Atlas, nothing written

The thresholds are in rules/e1.json only. `run_machine` is a plain function of (values, start, as_of,
rules), so the replay of M19 can call it again with another as_of. It makes no cards: `card_candidates`
in the last line only lists the tracks whose latest quarter just became rising or falling (M17 makes the
cards). The last line is always JSON.

The latest finished quarter is only provisional (rules `provisional_periods`): registrations come in late, so
its number is usually low. It is never used to judge rising or falling; its row carries the state of the
quarter before, with provisional=True and PROVISIONAL_NOTE, which the card shows."""

import argparse
import json
import re
import sys
from datetime import UTC, date, datetime, timedelta, timezone

from sqlalchemy import delete

from bioradar import db
from bioradar.adapters.atlas import Atlas, AtlasError
from bioradar.config import settings
from bioradar.research import detectors

STATES = ("steady", "rising_suspected", "rising", "high", "falling_suspected", "falling")
FIRST_PERIOD = "2020Q1"
BEIJING = timezone(timedelta(hours=8))
PERIOD_RE = re.compile(r"^(\d{4})Q([1-4])$")
PROVISIONAL_NOTE = "最近一个季度数偏低，可能是登记滞后，下季度再看"


class SlowError(Exception):
    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


# ── quarters ───────────────────────────────────────────────────────────
def period_index(period: str) -> int:
    m = PERIOD_RE.match(period)
    if not m:
        raise ValueError(f"bad period: {period}")
    return int(m.group(1)) * 4 + int(m.group(2)) - 1


def period_name(index: int) -> str:
    return f"{index // 4}Q{index % 4 + 1}"


def quarter_end(period: str) -> date:
    """The last day of the quarter."""
    index = period_index(period) + 1
    return date(index // 4, index % 4 * 3 + 1, 1) - timedelta(days=1)


# ── the state machine (M15-R2 .. R5) ───────────────────────────────────
def _row(period, v, state, baseline_max, prev, immature=False):
    return {
        "period": period,
        "value": v,
        "state": state,
        "baseline_max": baseline_max,
        "changed": state != prev,
        "immature_drop": immature,
        "provisional": False,
    }


def _from_steady(values, i, period, prev, mem, rule):
    """R3 from `steady` (also the first quarter after `falling`): above the max of the 8 quarters before,
    and not below the floor."""
    v, ceiling = values[i], max(values[i - rule["baseline_periods"] : i])
    if v > ceiling and v >= rule["floor"]:
        mem["b0"] = ceiling
        return _row(period, v, "rising_suspected", ceiling, prev)
    return _row(period, v, "steady", ceiling, prev)


def _from_suspected(values, i, period, prev, mem, rule):
    """R3 from `rising_suspected`: above B0 and the floor confirms (this quarter is the 1st of rising),
    otherwise back to steady."""
    v = values[i]
    if v > mem["b0"] and v >= rule["floor"]:
        mem["rise_n"] = 1
        return _row(period, v, "rising", mem["b0"], prev)
    return _row(period, v, "steady", max(values[i - rule["baseline_periods"] : i]), prev)


def _drop(values, i, period, as_of, rule):
    """R5 conditions: (below half of the mean of the 4 quarters before, below half of the same quarter last
    year, mature)."""
    v, ratio = values[i], rule["drop_ratio"]
    c1 = v < sum(values[i - 4 : i]) / 4 * ratio
    c2 = v < values[i - 4] * ratio
    return c1, c2, (as_of - quarter_end(period)).days >= rule["mature_days"]


def _from_watch(values, i, period, prev, mem, rule, as_of):
    """From rising, high or falling_suspected: the drop rule first (R5), then the plain progress (R4)."""
    v, b0 = values[i], mem["b0"]
    mem["rise_n"] += 1
    c1, c2, mature = _drop(values, i, period, as_of, rule)
    if c1 and c2 and mature:
        if prev == "falling_suspected":
            return _row(period, v, "falling", b0, prev)
        mem["before"] = prev  # a doubt that is not confirmed goes back to the state before it
        return _row(period, v, "falling_suspected", b0, prev)
    if c1 and c2:  # the quarter is not old enough: the state stays, flagged
        return _row(period, v, prev, b0, prev, immature=True)
    state = mem["before"] if prev == "falling_suspected" else prev
    if state == "rising" and mem["rise_n"] > rule["high_after_periods"]:
        state = "high"
    return _row(period, v, state, b0, prev)


def run_machine(values: list[int], start_period: str, as_of: date, rule: dict) -> list[dict]:
    """One row per quarter: {period, value, state, baseline_max, changed, immature_drop, provisional}.
    `values` are finished quarters only; the last `provisional_periods` of them are not judged: they keep
    the state before and are marked provisional."""
    first, rows = period_index(start_period), []
    mem = {"b0": None, "rise_n": 0, "before": None}
    cut = max(len(values) - rule.get("provisional_periods", 0), 0)
    for i, v in enumerate(values[:cut]):
        period = period_name(first + i)
        prev = rows[-1]["state"] if rows else "steady"
        if i < rule["baseline_periods"]:
            rows.append(
                {
                    "period": period,
                    "value": v,
                    "state": "steady",
                    "baseline_max": None,
                    "changed": False,
                    "immature_drop": False,
                    "provisional": False,
                }
            )
        elif prev in ("steady", "falling"):
            rows.append(_from_steady(values, i, period, prev, mem, rule))
        elif prev == "rising_suspected":
            rows.append(_from_suspected(values, i, period, prev, mem, rule))
        else:
            rows.append(_from_watch(values, i, period, prev, mem, rule, as_of))
    for i in range(cut, len(values)):
        keep = rows[-1]["state"] if rows else "steady"
        row = _row(period_name(first + i), values[i], keep, rows[-1]["baseline_max"] if rows else None, keep)
        rows.append({**row, "provisional": True, "note": PROVISIONAL_NOTE})
    return rows


# ── --all: Atlas -> machine -> insight_group_states (R6, R7, R8) ───────
def _checked_points(track_id: str, series: dict | None) -> tuple[str, list[int]]:
    if not series or not series.get("points"):
        raise SlowError("no_series", track_id)
    periods = [p["period"] for p in series["points"]]
    first = period_index(periods[0])
    if [period_index(p) for p in periods] != list(range(first, first + len(periods))):
        raise SlowError("series_not_continuous", track_id)
    return periods[0], [int(p["value"]) for p in series["points"]]


def judge_all(atlas, rule: dict, as_of: date) -> list[dict]:
    """Every track from Atlas, judged. Nothing is written; any track that cannot be read stops the whole
    run."""
    listing = atlas.tracks()
    if not listing or not listing.get("tracks"):
        raise SlowError("no_tracks")
    out = []
    for track in listing["tracks"]:
        series = atlas.series(track["id"], rule["measure"], FIRST_PERIOD)
        start, values = _checked_points(track["id"], series)
        out.append(
            {
                "track_id": track["id"],
                "role": track.get("role"),
                "track_version": series["track_version"],
                "pull_id": series["pull_id"],
                "states": run_machine(values, start, as_of, rule),
            }
        )
    return out


def store(judged: list[dict], rule: dict, as_of: date) -> int:
    """One transaction: for each (track, pull) the old rows go, the new ones come (the same snapshot again
    replaces; a new one adds)."""
    now = datetime.now(UTC)
    with db.session() as s:
        for item in judged:
            s.execute(
                delete(db.InsightGroupState).where(
                    db.InsightGroupState.track_id == item["track_id"],
                    db.InsightGroupState.pull_id == item["pull_id"],
                )
            )
            s.add_all(
                db.InsightGroupState(
                    track_id=item["track_id"],
                    period=r["period"],
                    value=r["value"],
                    baseline_max=r["baseline_max"],
                    state=r["state"],
                    changed=r["changed"],
                    immature_drop=r["immature_drop"],
                    provisional=r["provisional"],
                    rules_version=rule["version"],
                    track_version=item["track_version"],
                    pull_id=item["pull_id"],
                    as_of=as_of,
                    computed_at=now,
                )
                for r in item["states"]
            )
    return sum(len(item["states"]) for item in judged)


def card_candidates(judged: list[dict]) -> list[dict]:
    """R8: the latest quarter just became rising or falling; the control series never makes a card. Printed
    only."""
    out = []
    for item in judged:
        last = [r for r in item["states"] if not r["provisional"]][-1]  # the provisional quarter never judges
        if item["role"] != "control" and last["changed"] and last["state"] in ("rising", "falling"):
            out.append({"track_id": item["track_id"], "period": last["period"], "state": last["state"]})
    return out


def run_all(as_of: date, atlas=None) -> dict:
    rule = detectors.rules("e1")
    judged = judge_all(atlas or Atlas(settings()), rule, as_of)
    rows = store(judged, rule, as_of)
    return {
        "as_of": as_of.isoformat(),
        "rules_version": rule["version"],
        "pull_id": judged[0]["pull_id"],
        "tracks": len(judged),
        "rows": rows,
        "card_candidates": card_candidates(judged),
    }


# ── command line ───────────────────────────────────────────────────────
def _as_of(text: str | None) -> date:
    return date.fromisoformat(text) if text else datetime.now(BEIJING).date()


def _series_values(text: str) -> list[int]:
    return [int(x) for x in text.split(",") if x.strip() != ""]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Slow state of the tracks (M15)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--all", action="store_true", help="judge every track from Atlas and store it")
    mode.add_argument("--series", help="comma-separated numbers: judge only these, no Atlas, nothing stored")
    parser.add_argument("--start", default=FIRST_PERIOD, help="the first quarter of --series, e.g. 2022Q1")
    parser.add_argument("--as-of", help="YYYY-MM-DD; default today (Beijing)")
    args = parser.parse_args(argv)
    try:
        as_of = _as_of(args.as_of)
        values = _series_values(args.series) if args.series is not None else None
        period_index(args.start)
    except ValueError:
        print(json.dumps({"error": "bad_arguments"}))
        return 2
    if values is not None:
        states = run_machine(values, args.start, as_of, detectors.rules("e1"))
        print(json.dumps({"states": states}))
        return 0
    try:
        print(json.dumps(run_all(as_of)))
    except (SlowError, AtlasError) as exc:
        print(json.dumps({"error": exc.code, "detail": exc.detail if isinstance(exc, SlowError) else ""}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
