"""M58-R2: the one allow-list both gateways read. Only what is listed passes; everything else is refused.

A request passes only when ALL of these hold:
  - the method is GET or HEAD (POST only for an entry that lists it: sign-in, sign-up, sign-out, change-password, the review posts), and a GET/HEAD has no body;
  - the raw path (before "?") is made of letters, digits and "_ - . /" only: no "%" (so no encoded dots or
    slashes), no "..", no "//", no ";" or "\\";
  - the path equals one listed pattern segment by segment ("{name}" matches exactly one segment of
    letters, digits, "_" and "-");
  - the query has only the keys that pattern lists, each at most once, each value at most 512 characters.
The query is parsed and written out again by `forward_target`, so what is forwarded is never the raw text."""

import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

METHODS = ("GET", "HEAD")
WRITES = ("POST",)  # only for an entry that lists it (sign-in, sign-up, sign-out, change-password, review)
RAW_PATH = re.compile(r"^/[A-Za-z0-9_./-]*$")
PARAM = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
MAX_VALUE = 512
MAX_QUERY = 2048


class Denied(Exception):
    pass


def load(path: str | Path) -> list[dict]:
    entries = json.loads(Path(path).read_text(encoding="utf-8"))["allow"]
    out = []
    for e in entries:
        pattern = e["path"]
        if not RAW_PATH.match(pattern.replace("{", "x").replace("}", "x")):
            raise ValueError(f"bad pattern {pattern!r}")
        methods = {m.upper() for m in e.get("methods", ["GET"])}
        if not methods <= {"GET", "POST"}:
            raise ValueError(f"bad methods {methods!r}")
        if "GET" in methods:
            methods.add("HEAD")
        out.append({"parts": pattern.strip("/").split("/") if pattern != "/" else [], "query": set(e.get("query", [])), "methods": methods})
    return out


def _match(parts: list[str], pattern: list[str]) -> bool:
    if len(parts) != len(pattern):
        return False
    for got, want in zip(parts, pattern):
        if want.startswith("{") and want.endswith("}"):
            if not PARAM.match(got):
                return False
        elif got != want:
            return False
    return True


def forward_target(method: str, raw_target: str, entries: list[dict]) -> str:
    """The path and query to forward, or raise Denied."""
    if method not in METHODS + WRITES:
        raise Denied("method")
    if len(raw_target) > MAX_QUERY + 256 or any(ord(ch) < 33 or ord(ch) > 126 for ch in raw_target):
        raise Denied("characters")
    path, _, query = raw_target.partition("?")
    if not RAW_PATH.match(path) or ".." in path or "//" in path or (path != "/" and path.endswith("/")):
        raise Denied("path")
    parts = [p for p in path.split("/") if p]
    for entry in entries:
        if _match(parts, entry["parts"]) and method in entry["methods"]:
            break
    else:
        raise Denied("not listed")
    if len(query) > MAX_QUERY:
        raise Denied("query")
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=8, errors="strict") if query else []
    except ValueError:
        raise Denied("query") from None
    seen = set()
    for key, value in pairs:
        if key not in entry["query"] or key in seen or len(value) > MAX_VALUE:
            raise Denied("query")
        seen.add(key)
    return path + ("?" + urlencode(pairs) if pairs else "")
