"""The "看表" window of the data-holdings page (M55-R11): the records of one column as a read-only sheet, one
row per record, newest stored
first, 50 to a page, paged forward and back with a cursor (never OFFSET). Columns are the column's own "每条
记了什么" fields (Chinese
header, the field's use as the hover text, the database key under it when asked); to the left a row number
and the date, to the right the
original's address. Long cells are cut and open in full on a click. Nothing here writes, exports or sorts:
it only turns what Fabric's and
Atlas's read-only paging routes return into the table the page shows. When a source cannot be read the
answer says so (unreadable) and has no rows."""

import json

from bioradar.inventory import build, source
from bioradar.inventory import status as st
from bioradar.inventory.data import load_catalog, load_fields, translate
from bioradar.inventory.privacy import strip_contacts

PAGE = 50
HOPS = 5  # further stretches read when one comes back empty but has a cursor


def find(catalog: dict, category_id: str, column_id: str) -> tuple[dict, dict] | tuple[None, None]:
    for category in catalog["categories"]:
        if category["id"] == category_id:
            for column in category["columns"]:
                if column["id"] == column_id and column.get("enabled", True):
                    return category, column
    return None, None


def column_fields(category: dict, column: dict, fields: dict) -> list[dict]:
    """The fields of this column: those of its category that list it."""
    given = (fields.get("categories") or {}).get(category["id"]) or {}
    return [f for f in given.get("fields", []) if column["id"] in (f.get("columns") or [])]


def say(cell: dict | None, vocab: str | None, catalog: dict) -> str:
    """A cell's words: a fixed-word value in Chinese (phase, status ...), anything else as it is in the
    original."""
    if cell is None:
        return ""
    text = cell["text"]
    if not vocab:
        return listed(text)
    if text.startswith("["):
        try:
            return "、".join(translate(catalog, vocab, v) for v in json.loads(text))
        except ValueError:
            return text
    return translate(catalog, vocab, text)


def listed(text: str) -> str:
    """A list of plain values the database keeps as JSON text (["NDA 021164", "NDA 021165"]) in words:
    NDA 021164、NDA 021165. Anything else, or a list cut short, as it is."""
    if text.startswith("[") and text.endswith("]"):
        try:
            items = json.loads(text)
        except ValueError:
            return text
        if isinstance(items, list) and all(isinstance(i, (str, int, float)) for i in items):
            return "、".join(str(i) for i in items)
    return text


def fabric_cells(field: dict, cells: dict, catalog: dict) -> dict:
    """The first of the field's keys the record has (any one will do: 企业 is called 申请人 in one list and 企
    业名称 in another)."""
    for key in field["keys"]:
        if cells.get(key) is not None:
            cell = cells[key]
            return {
                "text": strip_contacts(say(cell, field.get("vocab"), catalog)),
                "long": cell["long"] and not field.get("vocab"),
                "key": key,
            }
    return {"text": field.get("blank", ""), "long": False, "key": None}


def totals(column: dict, snapshot: dict, live: dict | None) -> int | None:
    rows = build.plan_rows(snapshot, live)
    own = [rows[p] for p in column.get("plans") or [] if p in rows]
    return build.column_stored(column, own) if own else None


def fabric_table(
    category: dict,
    column: dict,
    fields: list[dict],
    cursor: str | None,
    start: int,
    snapshot: dict,
    live: dict | None,
    catalog: dict,
    read=None,
) -> dict:
    """One page of a fabric column. read(plans, paths, cursor) is Fabric's paging route (the test gives its
    own)."""
    paths = list(dict.fromkeys(k for f in fields for k in f["keys"]))
    reader = read or source.read_rows
    got = reader(column["plans"], paths, cursor)
    total = totals(column, snapshot, live)
    # A column that shares its source with a bigger one (默示许可 with 受理品种) can come back with an empty stretch
    # while the column holds thousands: Fabric reads a bounded stretch of the source and keeps what belongs to the
    # column. An empty stretch with a cursor is not "nothing": read on a few stretches before saying so.
    hops = 0
    while got is not None and not got["rows"] and got.get("cursor") and hops < HOPS:
        got, hops = reader(column["plans"], paths, got["cursor"]), hops + 1
    if got is None:
        return unreadable(column, fields, total, start, catalog)
    rows = [
        {
            "n": start + i + 1,
            "dated": r["dated"] or "—",
            "arrived": st.clock(r["received_at"], ""),
            "url": r["url"] or column.get("official_url"),
            "url_is_page": bool(not r["url"] and column.get("official_url")),
            "version": r["version_id"],
            "cells": [fabric_cells(f, r["cells"], catalog) for f in fields],
        }
        for i, r in enumerate(got["rows"])
    ]
    return frame(column, fields, rows, got.get("cursor"), total, start, catalog, False)


def frame(
    column: dict,
    fields: list[dict],
    rows: list[dict],
    cursor: str | None,
    total: int | None,
    start: int,
    catalog: dict,
    unread: bool,
) -> dict:
    ui = catalog["ui"]
    first, last = (start + 1, start + len(rows)) if rows else (0, 0)
    return {
        "ui": ui,
        "name": column["name"],
        "unreadable": unread,
        # an empty stretch that still has a cursor is not an empty column
        "no_rows": ui["empty_more"] if not rows and cursor else ui["empty"],
        # the objects of "我们整理出来的" are listed by number: they have no stored-at or official date to show
        "dates": column.get("kind") != "atlas",
        "date_label": column.get("date_label"),
        "note": ui["table_note_id"] if column.get("kind") == "atlas" else ui["table_note"],
        "headers": [
            {
                "name": f["name"],
                "use": f.get("use", ""),
                "raw": " / ".join(f.get("keys") or []) or f.get("raw", ""),
            }
            for f in fields
        ],
        "rows": rows,
        "cursor": cursor,
        "from": first,
        "to": last,
        "total": total,
        "has_more": bool(cursor) and (total is None or last < total),
    }


def unreadable(column: dict, fields: list[dict], total: int | None, start: int, catalog: dict) -> dict:
    return frame(column, fields, [], None, total, start, catalog, True)


def plain(value, unknown: str = "") -> str:
    """A claim's value in words: a name, a term, a country, a list joined with 、. A trial's drugs
    ({"drugs": [...], "arm_unknown": ...}) are their names joined, or `unknown` when none was recognised.
    Internal keys (object ids, aliases, flags) are never shown, and an object this does not know shows nothing."""
    if isinstance(value, dict):
        if "drugs" in value:
            return plain(value["drugs"], unknown) or unknown
        return str(value.get("name") or value.get("term") or value.get("country") or "")
    if isinstance(value, list):
        return "、".join(t for t in (plain(v, unknown) for v in value) if t)
    return "" if value is None else str(value)


def atlas_cell(spec: dict, row: dict, catalog: dict) -> dict:
    kind = spec["from"]
    if kind == "name":
        text = row["name"]
    elif kind == "id":
        text = row["id_value"]
    else:
        parts = [
            translate(catalog, p["vocab"], plain((row["claims"] or {}).get(p["predicate"])))
            if p.get("vocab")
            else plain((row["claims"] or {}).get(p["predicate"]), p.get("unknown") and catalog["ui"]["unknown_drug"] or "")
            for p in spec["parts"]
        ]
        text = "，".join(p for p in parts if p)
    text = strip_contacts(text)
    return {"text": text[:300], "long": len(text) > 300, "key": None}


def atlas_table(
    column: dict, cursor: str | None, start: int, counts: dict | None, catalog: dict, fields: dict, read=None
) -> dict:
    """One page of "公司、药、试验、疾病": name, official number and the claims, from Atlas's paging route."""
    specs = column["table"]
    uses = {f["name"]: f["use"] for f in (fields.get("categories", {}).get("made") or {}).get("fields", [])}
    heads = [{"name": s["header"], "use": uses.get(s["header"], ""), "raw": s.get("raw", "")} for s in specs]
    predicates = [p["predicate"] for s in specs if s["from"] == "claims" for p in s["parts"]]
    got = (read or source.read_atlas_rows)(column["count_key"], cursor, predicates)
    total = ((counts or {}).get("kinds") or {}).get(column["count_key"])
    if got is None:
        return {**frame(column, [], [], None, total, start, catalog, True), "headers": heads}
    rows = [
        {
            "n": start + i + 1,
            "dated": "—",
            "arrived": "",
            "url": None,
            "url_is_page": False,
            "version": None,
            "cells": [atlas_cell(s, r, catalog) for s in specs],
        }
        for i, r in enumerate(got["rows"])
    ]
    out = frame(column, [], rows, got.get("cursor"), total, start, catalog, False)
    return {**out, "headers": heads}


def page(
    category_id: str,
    column_id: str,
    cursor: str | None,
    start: int,
    snapshot: dict,
    live: dict | None,
    counts: dict | None,
) -> dict | None:
    catalog, fields = load_catalog(), load_fields()
    category, column = find(catalog, category_id, column_id)
    if column is None:
        return None
    if column.get("kind") == "atlas":
        return atlas_table(column, cursor, start, counts, catalog, fields)
    return fabric_table(
        category, column, column_fields(category, column, fields), cursor, start, snapshot, live, catalog
    )
