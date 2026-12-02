"""The data-holdings page's two read-only routes (M55): GET /api/inventory and GET /api/inventory/{category}.
app.py includes this router
with the viewer login dependency. No route writes anything, calls the model or reads a big table: the
numbers are Fabric's daily
snapshot and Atlas's counts, read with a 5 second limit; when either is missing the page still opens
(R9)."""

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Query

from bioradar.inventory import build, source, table
from bioradar.inventory.data import load_catalog, load_fields
from bioradar.inventory.privacy import strip_contacts

router = APIRouter(prefix="/api/inventory")


def readable_snapshot() -> dict:
    """The snapshot, or 503: Fabric could not be read and nothing earlier is kept. The page keeps what it shows and says
    so; it never draws a row of zeros."""
    snap = source.snapshot()
    if snap.get("unreadable"):
        raise HTTPException(503, load_catalog()["ui"]["unreadable_retry"])
    return snap


@router.get("")
def inventory_overview():
    now = datetime.now(timezone.utc)
    return build.public(build.overview(readable_snapshot(), source.live(), source.counts(), now))


@router.get("/numbers")
def inventory_numbers():
    """M58: the plain numbers behind the 业务全景 page, from the same snapshot and counts as the page above.
    Also the count of ready cards (one bounded count query)."""
    from sqlalchemy import func, select

    from bioradar import db

    now = datetime.now(timezone.utc)
    out = build.numbers(source.snapshot(), source.live(), source.counts(), now)
    try:
        with db.session() as s:
            out["cards_ready"] = s.scalar(
                select(func.count()).select_from(db.InsightCard).where(db.InsightCard.status == "ready")
            )
    except Exception:  # noqa: BLE001 -- the page opens whatever happened
        out["cards_ready"] = None
    return out


@router.get("/ledger")
def inventory_ledger():
    """The status card on top of the page: Fabric's daily ledger of collected sources x six domains,
    five columns (net originals, long runs, cleaning, downstream, domains) and the red lights. Read only;
    the words are Chinese and carry no internal ids. Not made yet or not readable: {"ok": false}, the
    page then leaves the card out."""
    return build.ledger_card(source.ledger())


@router.get("/{category_id}/{column_id}/rows")
def inventory_rows(category_id: str, column_id: str, cursor: str | None = None, start: int = Query(0, ge=0)):
    """小窗看表：一个栏目的一页记录（只读，最新入库的在前，一页 50
    行，游标往后翻；上一页由页面记着上一页的游标
    ）。"""
    page = table.page(
        category_id, column_id, cursor, start, source.snapshot(), source.live(), source.counts()
    )
    if page is None:
        raise HTTPException(404, "没有这个栏目")
    return page


@router.get("/{category_id}/{column_id}/value")
def inventory_value(category_id: str, column_id: str, version: str, key: str):
    """小窗里点开一个被截断的单元格：全文。只给这个栏目的字段清单里列着的键。"""
    category, column = table.find(load_catalog(), category_id, column_id)
    allowed = (
        {k for f in table.column_fields(category, column, load_fields()) for k in f["keys"]}
        if column
        else set()
    )
    if column is None or key not in allowed:
        raise HTTPException(404, "没有这个键")
    text = source.read_value(version, key)
    return {"text": strip_contacts(text) if text is not None else "暂时读不到"}


@router.get("/{category_id}")
def inventory_category(category_id: str):
    now = datetime.now(timezone.utc)
    category = next((c for c in load_catalog()["categories"] if c["id"] == category_id), None)
    plans = build.date_plans(category) if category else []
    page = build.category_page(
        category_id,
        readable_snapshot(),
        source.live(),
        source.counts(),
        now,
        dates=source.read_dates(plans) if plans else None,
    )
    if page is None:
        raise HTTPException(404, "没有这一类")
    return build.public(page)
