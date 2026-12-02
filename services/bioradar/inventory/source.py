"""Where the page's numbers come from: Fabric's daily snapshot and Atlas's counts. Each read has a 5 second
limit and any failure is an
empty answer, never an error to the person looking at the page (R9). Only the error type is logged, never an
address or a token."""

import logging
import time

import httpx

from bioradar.adapters.atlas import Atlas
from bioradar.adapters.fabric import Fabric
from bioradar.config import Settings, settings
from bioradar.inventory.build import EMPTY_SNAPSHOT

LIMIT = 5
logger = logging.getLogger(__name__)


def read_snapshot(s: Settings | None = None, client: httpx.Client | None = None) -> dict | None:
    s = s or settings()
    try:
        client = client or httpx.Client(base_url=s.fabric_url, timeout=LIMIT)
        snapshot = Fabric(s, client=client).inventory()
        if (
            isinstance(snapshot, dict)
            and isinstance(snapshot.get("watches"), list)
            and isinstance(snapshot.get("samples"), list)
        ):
            return snapshot
    except Exception as exc:  # noqa: BLE001 -- the page opens whatever happened
        logger.warning("inventory snapshot unreadable: %s", type(exc).__name__)
    return None  # not readable: never an empty snapshot that looks like a real one (and so never cached as one)


def read_live(s: Settings | None = None, client: httpx.Client | None = None) -> dict | None:
    """Fabric's light numbers (count arrived since the reconciliation, newest 20, which plan is
    being written).
    None: not readable."""
    s = s or settings()
    try:
        client = client or httpx.Client(base_url=s.fabric_url, timeout=LIMIT)
        live = Fabric(s, client=client).inventory_live()
        return live if isinstance(live, dict) and isinstance(live.get("sources"), dict) else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("inventory live unreadable: %s", type(exc).__name__)
        return None


def read_rows(
    plans: list[str],
    paths: list[str],
    cursor: str | None,
    s: Settings | None = None,
    client: httpx.Client | None = None,
) -> dict | None:
    """One page of a column's records from Fabric (read-only, newest stored first, cursor paging). None: not
    readable."""
    s = s or settings()
    try:
        client = client or httpx.Client(base_url=s.fabric_url, timeout=LIMIT)
        got = Fabric(s, client=client).inventory_rows(plans, paths, cursor)
        return got if isinstance(got, dict) and isinstance(got.get("rows"), list) else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("inventory rows unreadable: %s", type(exc).__name__)
        return None


def read_dates(plans: list[str]) -> dict:
    """{version: date} of the newest page of the table window for these plans: the dates by the column's own
    rule, for the samples to say the same as the window (one read, shared for the same seconds as the rest).
    Nothing readable: empty, the samples then keep the light layer's dates."""
    key = "dates:" + ",".join(plans)
    value, at = CACHE.get(key, (None, 0.0))
    if value is not None and time.monotonic() - at < TTL["live"]:
        return value
    got = read_rows(plans, [], None)
    if got is None:
        return value or {}
    found = {r["version_id"]: r.get("dated") for r in got["rows"] if r.get("version_id") and r.get("dated")}
    CACHE[key] = (found, time.monotonic())
    return found


def read_value(
    version: str, path: str, s: Settings | None = None, client: httpx.Client | None = None
) -> str | None:
    s = s or settings()
    try:
        client = client or httpx.Client(base_url=s.fabric_url, timeout=LIMIT)
        got = Fabric(s, client=client).inventory_value(version, path)
        return got.get("text") if isinstance(got, dict) else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("inventory value unreadable: %s", type(exc).__name__)
        return None


def read_atlas_rows(
    kind: str,
    after: str | None,
    predicates: list[str],
    s: Settings | None = None,
    client: httpx.Client | None = None,
) -> dict | None:
    s = s or settings()
    try:
        client = client or httpx.Client(base_url=s.atlas_url, timeout=LIMIT)
        got = Atlas(s, client=client).inventory_rows(kind, after, predicates)
        return got if isinstance(got, dict) and isinstance(got.get("rows"), list) else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("inventory atlas rows unreadable: %s", type(exc).__name__)
        return None


def read_ledger(s: Settings | None = None, client: httpx.Client | None = None) -> dict | None:
    """Fabric's daily ledger (the five-column status card on top of the page).
    None: not readable or not made yet."""
    s = s or settings()
    try:
        client = client or httpx.Client(base_url=s.fabric_url, timeout=LIMIT)
        got = Fabric(s, client=client).ledger()
        return got if isinstance(got, dict) and got.get("ok") and isinstance(got.get("card"), dict) else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("inventory ledger unreadable: %s", type(exc).__name__)
        return None


def read_counts(s: Settings | None = None, client: httpx.Client | None = None) -> dict | None:
    s = s or settings()
    try:
        client = client or httpx.Client(base_url=s.atlas_url, timeout=LIMIT)
        counts = Atlas(s, client=client).inventory()
        return counts if isinstance(counts, dict) else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("inventory counts unreadable: %s", type(exc).__name__)
        return None


# What the two routes call: the same read is shared by everyone looking, for TTL seconds; a read that fails
# gives the last good one
# (the page then shows its own time, so it is never passed off as new). Fabric keeps the light numbers 60
# seconds on its side as well.
TTL = {"snapshot": 60, "live": 15, "counts": 60, "ledger": 300}
CACHE: dict = {}


def cached(name: str, read, empty):
    value, at = CACHE.get(name, (None, 0.0))
    if value is not None and time.monotonic() - at < TTL[name]:
        return value
    fresh = read()
    if fresh is None or fresh is empty or (name == "snapshot" and not fresh.get("watches")):
        return value if value is not None else fresh  # an empty or unreadable answer is not kept for a minute
    CACHE[name] = (fresh, time.monotonic())
    return fresh


def snapshot() -> dict:
    """The nightly snapshot; when Fabric cannot be read and there is no earlier good one, an empty one marked
    unreadable (the routes answer 503 for it instead of drawing a row of zeros)."""
    return cached("snapshot", read_snapshot, EMPTY_SNAPSHOT) or {**EMPTY_SNAPSHOT, "unreadable": True}


def live() -> dict | None:
    return cached("live", read_live, None)


def counts() -> dict | None:
    return cached("counts", read_counts, None)


def ledger() -> dict | None:
    return cached("ledger", read_ledger, None)
