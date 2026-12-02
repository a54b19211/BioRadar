"""The drugs of the radar's cards and hits, as Atlas drug object numbers, for Atlas's human-check list (tier 1 of the
drug-link list: "现有卡和命中里的药"). Run it again whenever the cards change:

    python -m bioradar.ops export-card-drugs [--out /data/atlas-audit/card_drugs.txt]

Cards: every ready card. Hits: every signal not left in the ledger. A trial signal gives the drugs the registry lists
for the trial (Atlas); a signal on a drug object is that drug; a regulatory list entry gives the drug named in its
title when Atlas knows it by exactly that name. The file has one drug object number per line; it is written whole
and put in place in one step, so Atlas never reads half of it."""

import os
import re
from pathlib import Path

from sqlalchemy import select

from bioradar import db
from bioradar.adapters.atlas import Atlas, AtlasError

DEFAULT_OUT = Path("/data/atlas-audit/card_drugs.txt")
TITLE_DRUG = re.compile(r"[:：]\s*([^（(]+)")


def signal_keys() -> list[tuple[str, str, dict]]:
    """(signal type, object key, payload) of the signals behind a ready card and of every signal that is not ledger."""
    with db.session() as s:
        ready = set(s.scalars(select(db.InsightCard.signal_id).where(db.InsightCard.status == "ready")))
        rows = s.execute(
            select(db.InsightSignal.id, db.InsightSignal.signal_type, db.InsightSignal.object_key, db.InsightSignal.payload, db.InsightSignal.disposition)
        ).all()
    return [(t, k, p or {}) for i, t, k, p, d in rows if i in ready or d in ("card", "listed")]


def _drugs_of_trial(atlas: Atlas, nct: str) -> set[str]:
    got = atlas.trial(nct) or {}
    return {d["object_id"] for key in ("drugs", "test_drugs") for d in got.get(key) or [] if isinstance(d, dict) and str(d.get("object_id", "")).startswith("drug:")}


def _drug_of_title(atlas: Atlas, title: str) -> set[str]:
    m = TITLE_DRUG.search(title or "")
    if not m or len(m.group(1).strip()) < 2:
        return set()
    got = atlas.object_search(m.group(1).strip()) or {}
    ref = ((got.get("exact") or {}).get("ref")) if isinstance(got.get("exact"), dict) else None
    return {ref} if ref and ref.startswith("drug:") else set()


def collect(atlas: Atlas) -> dict:
    drugs: set[str] = set()
    seen = {"signals": 0, "trial": 0, "drug": 0, "regulatory": 0, "skipped": 0, "atlas_errors": 0}
    for _type, key, payload in signal_keys():
        seen["signals"] += 1
        try:
            if re.fullmatch(r"NCT\d{8}", key):
                got = _drugs_of_trial(atlas, key)
                seen["trial"] += 1
            elif key.startswith("drug:"):
                got = {key}
                seen["drug"] += 1
            elif key.startswith("regulatory:"):
                got = _drug_of_title(atlas, payload.get("title", ""))
                seen["regulatory"] += 1
            else:
                got = set()
        except AtlasError:
            seen["atlas_errors"] += 1
            continue
        if not got:
            seen["skipped"] += 1
        drugs |= got
    return {"drugs": sorted(drugs), **seen}


def write(drugs: list[str], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text("".join(d + "\n" for d in drugs), encoding="utf-8")
    os.replace(tmp, out)
