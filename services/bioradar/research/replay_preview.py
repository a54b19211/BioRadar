"""Read-only preview of an S1 replay (M22-R3): what the replay would change, without changing anything.

    scripts/radar.sh run bioradar.research.replay_preview [--from-rules s1.2026-12-01.1]

Each S1 signal of the old rules version (all not on the current version without the flag) is judged again
under the current rules file, exactly as research/replay.py does it (the same _evaluate: Fabric and Atlas are
only read), and the verdict is set against the one stored on the signal. Nothing is written: no signal, no
history row, no card, no file. Prints {signals, errors, by_change {"old -> new": n}, listed_to_card [...],
card_to_listed [...], gained_regulatory [...]}."""

import argparse
import json
import logging
from collections import Counter

from sqlalchemy import select

from bioradar import db
from bioradar.adapters.atlas import Atlas
from bioradar.adapters.fabric import Fabric
from bioradar.config import settings
from bioradar.research import detectors, replay

log = logging.getLogger("bioradar")
REG = "regulatory_designation"


def preview(from_rules: str | None = None, *, fabric=None, atlas=None) -> dict:
    rule, mnc = detectors.rules("s1"), detectors.mnc()
    current = rule["version"]
    fabric, atlas = fabric or Fabric(settings()), atlas or Atlas(settings())
    with db.session() as sess:
        q = select(db.InsightSignal.id).where(db.InsightSignal.signal_type == "S1")
        q = q.where(
            db.InsightSignal.rules_version == from_rules
            if from_rules
            else db.InsightSignal.rules_version != current
        )
        ids = list(sess.scalars(q.order_by(db.InsightSignal.created_at, db.InsightSignal.id)))
    changes: Counter = Counter()
    listed_to_card, card_to_listed, gained = [], [], []
    errors = 0
    for signal_id in ids:
        try:
            with db.session() as sess:
                sig = sess.get(db.InsightSignal, signal_id)
                old_disposition, old_weights = sig.disposition, list((sig.gate or {}).get("weights") or [])
                found = replay._evaluate(fabric, rule, mnc, sig, atlas)
                new_disposition, new_weights = (
                    found["disposition"],
                    list((found.get("gate") or {}).get("weights") or []),
                )
                sess.rollback()  # read only, whatever happens above
        except Exception as exc:  # one signal Fabric cannot answer for must not stop the preview
            errors += 1
            log.warning("preview skipped %s: %s", signal_id, exc)
            continue
        changes[f"{old_disposition} -> {new_disposition}"] += 1
        if old_disposition == "listed" and new_disposition == "card":
            listed_to_card.append(sig.object_key)
        if old_disposition == "card" and new_disposition == "listed":
            card_to_listed.append(sig.object_key)
        if REG in new_weights and REG not in old_weights:
            gained.append({"nct": sig.object_key, "from": old_disposition, "to": new_disposition})
    return {
        "to_rules": current,
        "signals": len(ids),
        "errors": errors,
        "by_change": dict(changes),
        "listed_to_card": listed_to_card,
        "card_to_listed": card_to_listed,
        "gained_regulatory": gained,
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description="Read-only preview of an S1 replay under the current rules")
    parser.add_argument("--from-rules", help="rules version of the signals to look at")
    print(json.dumps(preview(parser.parse_args().from_rules), ensure_ascii=False))
