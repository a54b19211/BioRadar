"""The two hand-written files of the data-holdings page (M55) and their checks.

catalog.json (R1): the categories, their columns, which of Fabric's source plans each column covers
("plans"), the official links,
the words of the page ("ui"), the three provenance items, the plans that are not shown ("hidden_plans") and
the word lists
("vocab": coded values -> Chinese). fields.json (R8): per category, the fields of "每条记录记了哪些内容":
Chinese name, use, an example, which
columns have it, and the keys that must be found in a current record (any one of "keys" is enough). The
product manager writes both;
the words are data, not code. fields.json keeps its text when the database is wiped."""

import json
from pathlib import Path

DIR = Path(__file__).parent


def load_catalog() -> dict:
    return json.loads((DIR / "catalog.json").read_text(encoding="utf-8"))


def load_fields() -> dict:
    return json.loads((DIR / "fields.json").read_text(encoding="utf-8"))


def translate(catalog: dict, vocab: str, value) -> str:
    """A coded value of a fixed word list in Chinese ("PHASE3" -> "三期"); one the list does not have is shown
    as it is."""
    return (catalog.get("vocab", {}).get(vocab) or {}).get(str(value), str(value))


def all_columns(catalog: dict) -> list[tuple[dict, dict]]:
    return [(category, column) for category in catalog["categories"] for column in category["columns"]]


def check_catalog(catalog: dict, plan_ids: set[str] | None = None) -> list[str]:
    """Problems with the list: a plan covered twice, a plan the list does not know (when plan_ids, the plans
    Fabric has, is given:
    one missing from the list and not hidden, one in the list that Fabric does not have), a column without
    words."""
    found, seen, ids = [], {}, set()
    for category, column in all_columns(catalog):
        if column["id"] in ids:
            found.append(f"column {column['id']} twice")
        ids.add(column["id"])
        if not column.get("name"):
            found.append(f"column {column['id']} has no name")
        for plan in column.get("plans") or []:
            if plan in seen:
                found.append(f"plan {plan} in columns {seen[plan]} and {column['id']}")
            seen[plan] = column["id"]
    hidden = set(catalog.get("hidden_plans") or [])
    found += [f"plan {p} is both shown and hidden" for p in sorted(hidden & set(seen))]
    if plan_ids is not None:
        found += [
            f"plan {p} is not in any column and not hidden" for p in sorted(plan_ids - set(seen) - hidden)
        ]
        found += [
            f"plan {p} is in the list but Fabric has no such plan"
            for p in sorted((set(seen) | hidden) - plan_ids)
        ]
    return found


def check_fields(catalog: dict, fields: dict) -> list[str]:
    """Problems with the field list: an unknown category or column, a missing name, use, example or where, a
    key outside facts."""
    found, columns = (
        [],
        {category["id"]: {c["id"] for c in category["columns"]} for category in catalog["categories"]},
    )
    for category_id, given in (fields.get("categories") or {}).items():
        if category_id not in columns:
            found.append(f"fields for unknown category {category_id}")
            continue
        for field in given.get("fields", []):
            label = f"{category_id}/{field.get('name') or '?'}"
            found += [
                f"{label}: {part} is empty"
                for part in ("name", "use", "example", "where")
                if not str(field.get(part) or "").strip()
            ]
            found += [
                f"{label}: unknown column {c}"
                for c in field.get("columns", [])
                if c not in columns[category_id]
            ]
            found += [f"{label}: bad_key {k}" for k in field.get("keys", []) if not k.startswith("facts.")]
            if not field.get("keys") and not field.get("atlas"):
                found.append(f"{label}: no keys and no atlas check")
    return found
