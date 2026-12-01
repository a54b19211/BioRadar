"""Commands for the data-holdings page (M55); each prints the numbers its acceptance item needs. Read-only:
nothing is written, no model is called.

  python -m bioradar.inventory text [--category ID]        the page as plain text (A4, A5: what the tester
  is given)
  python -m bioradar.inventory banned                      A2 banned words in the page texts and the list
  files; A4 zero counts
  python -m bioradar.inventory urls [--per-category 3]     A3 page address against the ledger's address,
  string against string
  python -m bioradar.inventory check-fields                A6 every listed field has its key in a current
  record; the list's own checks
  python -m bioradar.inventory sums                        A1 snapshot counts against Fabric's
  reconciliation, per category
  python -m bioradar.inventory hardcoded                   A9 no count written into the lists or the page code
  python -m bioradar.inventory summary                     one line for the project manager
By default the numbers are read from Fabric and Atlas; --snapshot FILE and --counts FILE (JSON) read them
from files instead (made-up data)."""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from bioradar.inventory import build, check, render
from bioradar.inventory.data import DIR, check_catalog, load_catalog, load_fields

WEB_PAGE = Path(__file__).resolve().parents[3] / "apps" / "web" / "src" / "pages" / "InventoryPage.vue"


def say(data) -> None:
    print(json.dumps(data, ensure_ascii=False), flush=True)


def inputs(args) -> tuple[dict, dict | None, dict | None]:
    from bioradar.inventory import source

    def given(path, read, offline):
        return json.loads(Path(path).read_text(encoding="utf-8")) if path else (None if offline else read())

    offline = bool(args.snapshot)
    return (
        given(args.snapshot, source.read_snapshot, False),
        given(args.live, source.read_live, offline),
        given(args.counts, source.read_counts, offline),
    )


def pages(snapshot, live, counts, now):
    catalog = load_catalog()
    yield build.overview(snapshot, live, counts, now, catalog)
    for category in catalog["categories"]:
        yield build.category_page(category["id"], snapshot, live, counts, now, catalog)


def run_text(args, snapshot, live, counts, now) -> int:
    if args.category:
        page = build.category_page(args.category, snapshot, live, counts, now)
        if page is None:
            say({"error": "unknown_category"})
            return 2
        lines = render.category_lines(build.public(page))
    else:
        lines = render.overview_lines(build.public(build.overview(snapshot, live, counts, now)))
    print("\n".join(lines))
    return 0


def run_banned(snapshot, live, counts, now) -> int:
    texts = [t for page in pages(snapshot, live, counts, now) for t in check.strings(build.public(page))]
    files = [DIR / "catalog.json", DIR / "fields.json"] + ([WEB_PAGE] if WEB_PAGE.exists() else [])
    report = check.banned_report(texts + check.file_texts(*files))
    say(
        {
            **report,
            "files_checked": [p.name for p in files],
            "ok": not any(report["banned"].values()) and not report["zero_counts"],
        }
    )
    return 0 if not any(report["banned"].values()) and not report["zero_counts"] else 1


def run_hardcoded() -> int:
    files = [DIR / "catalog.json", DIR / "fields.json"] + ([WEB_PAGE] if WEB_PAGE.exists() else [])
    found = check.hardcoded_report(files)
    say({"files_checked": [p.name for p in files], "found": found, "ok": not found})
    return 0 if not found else 1


def run_urls(args, snapshot, live, now) -> int:
    from bioradar.adapters.fabric import Fabric
    from bioradar.config import settings

    catalog, picked = load_catalog(), []
    for category in catalog["categories"]:
        page = build.category_page(category["id"], snapshot, live, None, now, catalog)
        picked += [(category["id"], s) for s in page["samples"][: args.per_category]]
    ledger = {}
    if picked:
        body = Fabric(settings())._get(
            "/api/fabric/versions", {"version_ids": ",".join(s["_version"] for _, s in picked)}
        )
        ledger = {item["version_id"]: item.get("source_url") for item in body.get("items", [])}
    rows = [
        {
            "category": c,
            "title": s["title"][:40],
            "page_url": s["url"],
            "ledger_url": ledger.get(s["_version"]),
            "same": s["url"] == ledger.get(s["_version"]) if not s["url_is_page"] else None,
        }
        for c, s in picked
    ]
    for row in rows:
        say(row)
    say(
        {
            "samples": len(rows),
            "all_same": all(r["same"] is not False for r in rows),
            "official_page_instead": sum(1 for r in rows if r["same"] is None),
            "categories_without_samples": [
                c["id"] for c in catalog["categories"] if c["id"] not in {r["category"] for r in rows}
            ],
        }
    )
    return 0 if all(r["same"] is not False for r in rows) else 1


def run_sums(snapshot, live) -> int:
    from bioradar.adapters.fabric import Fabric
    from bioradar.config import settings

    coverage = Fabric(settings())._get("/api/fabric/collection/coverage", {})
    rows = check.sums_report(load_catalog(), snapshot, live, coverage["rows"])
    for row in rows:
        say(row)
    say({"categories": len(rows), "all_equal": all(r["equal"] for r in rows)})
    return 0 if all(r["equal"] for r in rows) else 1


def run_fields(snapshot, counts) -> int:
    catalog, fields = load_catalog(), load_fields()
    report = check.fields_report(catalog, fields, snapshot, counts)
    plan_ids = {row["watch_id"] for row in snapshot.get("watches") or []}
    report["list_problems"] = check_catalog(catalog, plan_ids or None)
    say(report)
    return 0 if report["ok"] and not report["list_problems"] else 1


def run_summary(snapshot, live, counts, now) -> int:
    view = build.overview(snapshot, live, counts, now)
    catalog = load_catalog()
    say(
        {
            "categories": len(view["categories"]),
            "columns": view["facts"][1]["value"],
            "stored_total": view["total"],
            "collecting": view["facts"][2]["value"],
            "snapshot_at": snapshot.get("snapshot_at"),
            "plans_covered": sum(
                len(c.get("plans") or []) for cat in catalog["categories"] for c in cat["columns"]
            ),
            "plans_hidden": len(catalog.get("hidden_plans") or []),
        }
    )
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bioradar.inventory")
    parser.add_argument(
        "command", choices=["text", "banned", "urls", "check-fields", "sums", "summary", "hardcoded"]
    )
    parser.add_argument("--category")
    parser.add_argument("--per-category", type=int, default=3)
    parser.add_argument("--snapshot")
    parser.add_argument("--live")
    parser.add_argument("--counts")
    args = parser.parse_args(argv)
    if args.command == "hardcoded":  # reads only the files, needs no database
        return run_hardcoded()
    snapshot, live, counts = inputs(args)
    now = datetime.now(timezone.utc)
    return {
        "text": lambda: run_text(args, snapshot, live, counts, now),
        "banned": lambda: run_banned(snapshot, live, counts, now),
        "urls": lambda: run_urls(args, snapshot, live, now),
        "check-fields": lambda: run_fields(snapshot, counts),
        "sums": lambda: run_sums(snapshot, live),
        "summary": lambda: run_summary(snapshot, live, counts, now),
        "hardcoded": run_hardcoded,
    }[args.command]()


if __name__ == "__main__":
    sys.exit(main())
