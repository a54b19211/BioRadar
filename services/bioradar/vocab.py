"""The one Chinese word table of the site for the registry's codes: phase, trial status, sponsor class, the
estimated / actual type of a date or a count, a country the trials' sites are in, and (S2) the CDE list a code stands for and the notice stage. The words are written once, in inventory/catalog.json ("vocab",
the file the data-holdings page reads); the cards, the weekly brief, the 业务全景 page and /api/vocab all take
them from here. A code the table does not have is shown as it is."""

from functools import lru_cache

from bioradar.inventory.data import load_catalog, translate

KINDS = ("source", "phase", "status", "sponsor_class", "value_type", "country", "reg_list", "reg_stage", "recall_class")


@lru_cache(maxsize=1)
def _catalog() -> dict:
    return load_catalog()


def zh(kind: str, code) -> str:
    """One code in Chinese: zh("status", "RECRUITING") -> 招募中."""
    return translate(_catalog(), kind, code)


def phase_zh(phases) -> str:
    """A trial's phase list or text in Chinese: ["PHASE1", "PHASE2"] and "PHASE1/PHASE2" -> 一/二期;
    ["PHASE2"] -> 二期. A combination the table has is taken as one word, else each phase by itself."""
    parts = phases if isinstance(phases, list | tuple) else [p for p in str(phases or "").split("/") if p]
    joined = "/".join(parts)
    if joined in _catalog()["vocab"]["phase"]:
        return zh("phase", joined)
    return "/".join(zh("phase", p) for p in parts)


CODE_KINDS = ("phase", "status", "sponsor_class", "value_type")


def english_codes() -> list[str]:
    """The English codes of the site's word table (RECRUITING, PHASE2, INDUSTRY, ESTIMATED ...): what a card must
    never show, longest first. Country names and the S2 list words are not codes."""
    vocab = _catalog()["vocab"]
    return sorted({code for kind in CODE_KINDS for code in vocab[kind]}, key=lambda c: (-len(c), c))


def tables() -> dict[str, dict[str, str]]:
    """Every table as {kind: {code: Chinese}}, for the pages (GET /api/vocab)."""
    vocab = _catalog()["vocab"]
    return {kind: dict(vocab[kind]) for kind in KINDS}
