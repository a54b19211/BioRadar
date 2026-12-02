"""The object page's two read-only routes (M59): GET /api/object-page/search and GET /api/object-page/page.
app.py includes this router with the viewer login dependency. Nothing here writes. Search and the page's
claims, timeline, links and unmatched block come from Atlas (/api/object-page/*); this layer adds what only the
radar knows (the cards the object is in, the weeks, whether it is in the "到期没有动静" list), takes contact
details out of every text, and keeps internal codes out of what it returns.
A short per-process cache (30 s) means one reader paging through does not ask Atlas twice for the same page."""

import re
import time
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select

from bioradar import db
from bioradar.adapters.atlas import Atlas, AtlasError
from bioradar.config import settings
from bioradar.inventory.privacy import strip_contacts

router = APIRouter(prefix="/api/object-page")

REF = re.compile(r"^(?:name-org:.{1,100}|[a-z]+:[a-z_]+:.{1,200})$", re.S)
TTL = 30.0
CACHE: dict = {}
CARD_MAX = 20


def _atlas() -> Atlas:
    return Atlas(settings())


def _clean(value):
    """Contacts out of every text; the same function the data-holdings page uses."""
    if isinstance(value, str):
        return strip_contacts(value)
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return value


def _cached(key, read):
    got = CACHE.get(key)
    if got and time.monotonic() - got[0] < TTL:
        return got[1]
    value = read()
    CACHE[key] = (time.monotonic(), value)
    if len(CACHE) > 200:
        for k in sorted(CACHE, key=lambda k: CACHE[k][0])[:100]:
            CACHE.pop(k, None)
    return value


def _keys(ref: str, links: list) -> list[str]:
    """What a card's signal calls this object, and the objects around it: a trial's registry number, a CDE list
    entry's own key."""
    keys = [ref]
    for kind in links or []:
        for item in kind.get("items", []):
            r = item.get("ref") or ""
            keys.append(r)
    out = []
    for r in keys:
        if r.startswith("trial:nct:"):
            out.append(r.rsplit(":", 1)[1])
        elif r.startswith(("regulatory:", "application:")):
            out.append(r)
    return list(dict.fromkeys(out))


def related(ref: str, links: list) -> dict:
    """{cards: [{id, day, week, kind, title}], weeks: [Monday dates], overdue: bool | None}. Only ready cards;
    bounded; a failure leaves the block out (None), never fails the page."""
    keys = _keys(ref, links)
    if not keys:
        return {"cards": [], "weeks": [], "overdue": False}
    try:
        with db.session() as s:
            rows = s.execute(
                select(db.InsightCard, db.InsightSignal)
                .join(db.InsightSignal, db.InsightSignal.id == db.InsightCard.signal_id)
                .where(db.InsightSignal.object_key.in_(keys), db.InsightCard.status == "ready")
                .order_by(db.InsightCard.day.desc())
                .limit(CARD_MAX)
            ).all()
            cards = [
                {
                    "id": c.id,
                    "day": c.day,
                    "week": c.week.isoformat() if c.week else None,
                    "kind": "试验登记变化" if c.signal_type == "S1" else "监管名单",
                    "title": str((g.payload or {}).get("title") or g.object_key.rsplit(":", 1)[-1])
                    if c.signal_type == "S1"
                    else "监管名单上的一条",
                }
                for c, g in rows
            ]
            late = s.scalars(
                select(db.InsightSignal.object_key).where(
                    db.InsightSignal.signal_type == "B1", db.InsightSignal.object_key.in_(keys)
                )
            ).all()
        weeks = sorted({c["week"] for c in cards if c["week"]}, reverse=True)
        return {"cards": cards, "weeks": weeks, "overdue": bool(late)}
    except Exception:  # noqa: BLE001 -- the page opens without this block
        return {"cards": None, "weeks": None, "overdue": None}


def _localize(out: dict) -> dict:
    """The site's one Chinese country table (bioradar.vocab) for a trial's site countries; the original English
    list stays as the hover text."""
    from bioradar import vocab

    for block in ("own", "about"):
        for item in (out.get("claims", {}).get(block) or {}).get("items", []):
            parts = item.pop("parts", None)
            if parts:
                item["hint"] = "、".join(map(str, parts))
                item["text"] = "、".join(vocab.zh("country", p) for p in parts)
    return out


def _ref(ref: str) -> str:
    if not REF.match(ref):
        raise HTTPException(422, "对象写法不对")
    return ref


@router.get("/search")
def object_search(q: str = Query("", max_length=100)):
    q = q.strip()
    if len(q) < 2:
        return {"query": q, "exact": None, "candidates": []}
    try:
        got = _cached(("s", q), lambda: _atlas().object_search(q))
    except AtlasError:
        raise HTTPException(503, "暂时查不了") from None
    if got is None:
        raise HTTPException(503, "暂时查不了")
    return _clean(got)


@router.get("/peers")
def object_peers(ref: str):
    """A drug's same-target list from Atlas's graph (GET /api/graph/drugs/{ref}/peers, read only): every row is a lead
    (线索), with the base-map line it stands on and our own originals. Only drugs have it."""
    ref = _ref(ref)
    if not ref.startswith("drug:"):
        raise HTTPException(422, "只有药有同靶点")
    try:
        got = _cached(("peers", ref), lambda: _atlas()._call(
            "GET", f"/api/graph/drugs/{quote(ref, safe='')}/peers", params={"limit": 200, "trial_limit": 5}, timeout=8))
    except AtlasError:
        raise HTTPException(503, "同靶点暂时读不到") from None
    if got is None:
        raise HTTPException(404, "图里没有这个药")
    return _clean(got)


@router.get("/page")
def object_page(
    ref: str,
    block: str | None = Query(None, pattern="^(own|about)$"),
    group: str | None = Query(None, max_length=20),
    cursor: int | None = Query(None, ge=1),
):
    ref = _ref(ref)
    try:
        got = _cached(("p", ref, block, group, cursor), lambda: _atlas().object_page(ref, block, group, cursor))
    except AtlasError:
        raise HTTPException(503, "暂时打不开") from None
    if got is None:
        raise HTTPException(404, "没有这个对象")
    out = _localize(dict(got))
    if block is None:  # the cards and weeks do not change when the reader pages through claims
        out["related"] = related(ref, got.get("links") or [])
    return _clean(out)
