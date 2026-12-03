#!/usr/bin/env python3
"""M58 public side (port 9997): serves the built web files (dist) itself and relays only the allow-listed
GET/HEAD /api/... and /health to the gateway on the development machine's tailscale address. Everything
else is refused. No database, key, or interface service lives here.

Config (JSON, default /etc/bioradar-public9997.json):
  {"listen": "0.0.0.0", "port": 9997, "dist_dir": "/opt/bioradar-public9997/dist",
   "allowlist": "/opt/bioradar-public9997/allowlist.json",
   "upstream_host": "100.71.2.63", "upstream_port": 8771}"""

import json
import logging
import mimetypes
import os
import re
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import allowlist  # noqa: E402
import relay  # noqa: E402

SECURITY = [
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
]
PAGES = ("brief", "inventory", "object", "calendar", "login", "register", "judgments", "label", "review", "change-password")  # the front end routes the public build has
# An object page link carries the object's number (drug:dev_code:YL202, sent percent-encoded): it never names a file,
# it only gets the front end's index.html back, so it may hold ':' and '%' that file paths may not.
OBJECT_PAGE = re.compile(r"^/object/[A-Za-z0-9_.:%-]{1,512}$")  # 512: a percent-encoded object number can pass 300


class Handler(relay.Base):
    dist: Path = Path("/nonexistent")

    def relay_or_static(self):
        path = self.path.split("?")[0]
        if path == "/health" or path.startswith("/api/") or path == "/api":
            return self.relay()
        return self.static(path)

    def static(self, path: str):
        if self.command not in allowlist.METHODS:
            return self.refuse(405)
        if path == "/robots.txt":
            return self.send_bytes(200, b"User-agent: *\nDisallow: /\n", "text/plain; charset=utf-8")
        if self.has_body():
            return self.refuse(400)
        if OBJECT_PAGE.match(path) and ".." not in path and "%2e" not in path.lower() and "%2f" not in path.lower():
            file = self.dist.resolve() / "index.html"  # the front end draws the object page itself
            if not file.is_file():
                return self.refuse(404)
            return self.send_bytes(200, file.read_bytes(), "text/html; charset=utf-8", [("Cache-Control", "no-cache"), *SECURITY])
        # /docs, /openapi.json, /redoc and the like are the interface's own pages: never served here.
        if path in ("/docs", "/openapi.json", "/redoc") or not allowlist.RAW_PATH.match(path) or ".." in path:
            return self.refuse(403 if path in ("/docs", "/openapi.json", "/redoc") else 404)
        parts = [p for p in path.split("/") if p]
        if any(p.startswith(".") for p in parts):
            return self.refuse(404)
        root = self.dist.resolve()
        file = (root / "/".join(parts)).resolve()
        inside = file == root or root in file.parents
        if not inside:
            return self.refuse(404)
        if not file.is_file():
            if parts and ("." in parts[-1] or parts[0] not in PAGES):  # only the front end own pages fall back
                return self.refuse(404)
            file = root / "index.html"  # the front end's own routes (/brief, /inventory/x ...)
            if not file.is_file():
                return self.refuse(404)
        body = file.read_bytes()
        ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        cache = "public, max-age=31536000, immutable" if "assets" in file.relative_to(root).parts[:1] else "no-cache"
        self.send_bytes(200, body, ctype, [("Cache-Control", cache), *SECURITY])

    do_GET = do_HEAD = do_POST = relay_or_static


def make_server(cfg: dict) -> ThreadingHTTPServer:
    handler = type("H", (Handler,), {})
    handler.dist = Path(cfg["dist_dir"])
    handler.entries = allowlist.load(cfg["allowlist"])
    handler.upstream = (cfg["upstream_host"], int(cfg["upstream_port"]))
    return ThreadingHTTPServer((cfg.get("listen", "0.0.0.0"), int(cfg["port"])), handler)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    cfg = json.loads(Path(os.environ.get("M58_PUBLIC_CONFIG", "/etc/bioradar-public9997.json")).read_text(encoding="utf-8"))
    server = make_server(cfg)
    logging.getLogger("m58").info("listening on %s:%s", *server.server_address)
    server.serve_forever()


if __name__ == "__main__":
    main()
