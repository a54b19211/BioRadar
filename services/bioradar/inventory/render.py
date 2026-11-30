"""The page as plain text (M55 acceptance A2, A4, A5): the words a person reads on the overview and on one
category page, one item per line,
built from the same view the page shows. The A5 tester gets these two texts and nothing else."""


def overview_lines(view: dict) -> list[str]:
    ui = view["ui"]
    lines = [ui["headline"], view["intro"], f"{ui['total_caption']}：{view['total']} {ui['total_unit']}"]
    lines.append(f"{ui['updated_at']} {view['read_at']}" if view["read_at"] else ui["unreadable"])
    lines += [f"{f['label']}：{f['value']}" for f in view["facts"]]
    lines.append(f"{ui['total_recon']}：{view['reconciled_at'] or ui['unreadable']}")
    lines.append(ui["ticker_tag"])
    lines += [f"{t['arrived']} {t['title']}" for t in view["ticker"]] or [ui["empty"]]
    lines.append(ui["by_category"])
    for c in view["categories"]:
        state = ui["collecting"] if c["collecting"] else c["status"]["text"]
        lines.append(f"{c['name']}｜{state}｜{c['what']}｜{c['count']}｜{c['span']}｜{c['fresh']}")
    p = view["provenance"]
    lines += [p["title"], p["hint"]] + [f"{i['name']}：{i['what']}" for i in p["items"]]
    return lines


def column_line(c: dict, ui: dict) -> str:
    as_of = "（" + ui["as_of"].format(t=c["as_of"]) + "）" if c.get("as_of") else ""
    total = "｜" + c["site_note"] if c.get("site_note") else ""
    working = "｜" + ui["collecting"] if c["collecting"] else ""
    link = "｜" + ui["official_site"] if c.get("url") else ""
    head = f"{c['name']}｜{c['note']}｜{c['count']}{as_of}｜{c['span']}｜{c['fresh']}"
    return f"{head}｜{c['status']['text']}{working}{link}{total}"


def category_lines(view: dict) -> list[str]:
    ui = view["ui"]
    state = ui["collecting"] if view["collecting"] else view["status"]["text"]
    lines = [
        f"{view['name']}｜{state}",
        view["what"],
        f"{ui['count']}：{view['count']}｜{ui['span']}：{view['span']}｜{ui['status']}：{state}｜{ui['source']}：{view['source']}",
        ui["columns_title"],
    ]
    lines += [column_line(c, ui) for c in view["columns"]]
    lines.append(ui["fields_title"])
    lines += [f"{f['name']}｜{f['use']}｜{f['example']}｜{f['where']}" for f in view["fields"]["rows"]]
    if view["fields"]["note"]:
        lines.append(view["fields"]["note"])
    lines.append(ui["samples_title"])
    lines += [f"{s['dated']} {s['title']}｜{s['column']}" for s in view["samples"]] or [view["no_samples"]]
    return lines
