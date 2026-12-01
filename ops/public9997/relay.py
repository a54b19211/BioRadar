"""Shared by both gateways: the refusal, and the relay of one allow-listed request to an upstream.

Only these things cross, whatever the visitor sent: Accept; for a listed POST the JSON body (at most 4 KB)
and its Content-Type; the radar's own session cookie (bioradar_session, checked for plain token characters).
Back come the content type, cache and validator headers and the session Set-Cookie (sign-in / sign-out)."""

import http.client
import json
import logging
import re
from http.server import BaseHTTPRequestHandler

import allowlist

log = logging.getLogger("m58")
PASS_BACK = ("cache-control", "etag", "last-modified", "set-cookie")
MAX_BODY = 32 * 1024 * 1024
MAX_POST = 4096
SESSION = re.compile(r"(?:^|;\s*)bioradar_session=([A-Za-z0-9._-]{1,300})(?:;|$)")


class Base(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "gw"
    sys_version = ""
    entries: list = []  # set by the program that starts the server
    upstream: tuple = ("127.0.0.1", 0)
    timeout = 30

    def log_message(self, fmt, *args):  # one line per request: method, path without the query
        log.info("%s %s", self.command, self.path.split("?")[0][:120])

    def send_bytes(self, status: int, body: bytes, ctype="application/json", extra=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def refuse(self, status=403):
        self.send_bytes(status, json.dumps({"error": "not allowed"}).encode(), extra=[("Cache-Control", "no-store")])

    def has_body(self) -> bool:
        return bool(self.headers.get("Transfer-Encoding")) or self.headers.get("Content-Length", "0") not in ("", "0")

    def read_post(self) -> bytes | None:
        """The JSON body of a listed POST, or None when it is not acceptable."""
        length = self.headers.get("Content-Length", "")
        if self.headers.get("Transfer-Encoding") or not length.isdigit() or not 0 < int(length) <= MAX_POST:
            return None
        if not self.headers.get("Content-Type", "").lower().startswith("application/json"):
            return None
        return self.rfile.read(int(length))

    def upstream_headers(self, body: bytes | None = None) -> dict:
        h = {"Accept": "application/json", "Connection": "close"}
        found = SESSION.search(self.headers.get("Cookie", ""))
        if found:
            h["Cookie"] = f"bioradar_session={found.group(1)}"
        if body is not None:
            h["Content-Type"] = "application/json"
        return h

    def peers_refused(self) -> bool:
        return False

    def relay(self):
        """Allow-list check, then the request to the upstream with only the headers upstream_headers gives."""
        if self.peers_refused():
            return self.refuse(403)
        try:
            target = allowlist.forward_target(self.command, self.path, self.entries)
        except allowlist.Denied:
            return self.refuse(405 if self.command not in allowlist.METHODS else 403)
        body = None
        if self.command == "POST":
            body = self.read_post()
            if body is None:
                return self.refuse(400)
        elif self.has_body():
            return self.refuse(400)
        status, headers, data = self.fetch(target, body)
        if status is None:
            return self.send_bytes(502, json.dumps({"error": "upstream unavailable"}).encode())
        extra = [(k, v) for k, v in headers if k.lower() in PASS_BACK]
        ctype = next((v for k, v in headers if k.lower() == "content-type"), "application/json")
        self.send_bytes(status, data, ctype, extra)

    def fetch(self, target: str, body: bytes | None = None):
        try:
            conn = http.client.HTTPConnection(*self.upstream, timeout=25)
            conn.request(self.command, target, body=body, headers=self.upstream_headers(body))
            res = conn.getresponse()
            data = res.read(MAX_BODY + 1)
            conn.close()
            if len(data) > MAX_BODY:
                return None, [], b""
            return res.status, res.getheaders(), data
        except (OSError, http.client.HTTPException):
            return None, [], b""

    do_GET = do_HEAD = do_POST = relay

    def refuse_other(self):
        self.refuse(405)

    do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_TRACE = do_CONNECT = refuse_other
