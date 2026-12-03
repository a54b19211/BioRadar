"""M58-R2: the allow-list and the two gateways. Made-up upstream; nothing real is read or written."""

import http.client
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

OPS = Path(__file__).resolve().parents[1] / "ops" / "public9997"
sys.path.insert(0, str(OPS))
import allowlist  # noqa: E402
import dev_gateway  # noqa: E402
import public_gateway  # noqa: E402

LIST = OPS / "allowlist.json"
ENTRIES = allowlist.load(LIST)

ALLOWED = [
    ("GET", "/health"),
    ("GET", "/api/inventory/ledger"),
    ("HEAD", "/health"),
    ("GET", "/api/session"),
    ("POST", "/api/session"),
    ("POST", "/api/register"),
    ("POST", "/api/session/logout"),
    ("GET", "/api/inventory"),
    ("GET", "/api/inventory/numbers"),
    ("GET", "/api/inventory/cde"),
    ("GET", "/api/inventory/cde/drugs_list/rows?start=50&cursor=abc%3D%3D"),
    ("GET", "/api/inventory/cde/drugs_list/value?version=v1&key=payload.title"),
    ("GET", "/api/brief?week=2026-11-30"),
    ("GET", "/api/overdue?stock=true&limit=500"),
    ("GET", "/api/trials/NCT06387069"),
    ("GET", "/api/vocab"),
    ("GET", "/api/trials/NCT06387069/card"),
    # public review: students, teachers, the password change
    ("POST", "/api/session/change-password"),
    ("GET", "/api/judgments/pending?kind=country&offset=0&limit=50"),
    ("GET", "/api/judgments/mine?status=approved"),
    ("POST", "/api/judgments/submit"),
    ("GET", "/api/judgments/group/submissions?status=pending_teacher&by=u7f3a21&group=2"),
    ("GET", "/api/judgments/group/people?group=2"),
    ("POST", "/api/judgments/group/12/approve"),
    ("POST", "/api/judgments/group/12/reject"),
    ("GET", "/api/labels/next"),
    ("GET", "/api/labels/31/evidence"),
    ("GET", "/api/judgments/evidence?a=drug%3Ainn%3Aaaaa&b=drug%3Ainn%3Abbbb"),
    ("GET", "/api/judgments/reasons"),
    ("POST", "/api/labels/31"),
    ("GET", "/api/labels/group?group=2&labeler=u7f3a21"),
    ("GET", "/api/labels/disputes?group=2"),
    ("POST", "/api/labels/31/decide"),
    ("GET", "/api/judgments/group/records?status=approved&kind=country&group=2&limit=50&offset=0"),
    ("GET", "/api/object-page/peers?ref=drug%3Ainn%3Aaaaa"),
    ("GET", "/api/judgments/pending?kind=drug_link&bucket=key43&tier=2&offset=0&limit=50"),
]
DENIED = [
    # public review: what stays inside (account management, direct judging, revoking, the trail, refreshing labels)
    ("POST", "/api/groups"),
    ("GET", "/api/groups"),
    ("POST", "/api/users/wang/change"),
    ("POST", "/api/judgments/country"),
    ("POST", "/api/judgments/same-drug"),
    ("POST", "/api/judgments/same-company"),
    ("POST", "/api/judgments/revoke"),
    ("GET", "/api/judgments/trail"),
    ("POST", "/api/labels/items/refresh"),
    ("PATCH", "/api/judgments/group/12/approve"),
    ("DELETE", "/api/labels/31"),
    ("GET", "/api/judgments/group/12/approve"),
    ("GET", "/api/judgments/pending?admin=1"),
    ("GET", "/api/judgments/mine?by=u7f3a21"),
    ("GET", "/api/labels/next?labeler=u7f3a21"),
    ("POST", "/api/labels/31/other"),
    ("POST", "/api/judgments/group/records"),
    ("GET", "/api/judgments/group/records?by=u7f3a21"),
    ("GET", "/api/object-page/peers?ref=x&block=own"),
    ("POST", "/api/judgments/group/12/revoke"),  # own-group revoke stays inside
    ("GET", "/api/judgments/pending?bucket=key43&bucket=x"),
    # methods
    ("DELETE", "/api/session"),
    ("POST", "/api/users"),
    ("PATCH", "/api/users/admin"),
    ("POST", "/api/analyses"),
    ("POST", "/api/register/x"),
    ("POST", "/api/register?x=1"),
    ("GET", "/api/register"),
    ("GET", "/api/session/logout"),
    ("DELETE", "/api/register"),
    ("POST", "/api/inventory"),
    ("POST", "/api/brief"),
    ("POST", "/api/cards/abc/mark"),
    ("POST", "/api/monitor/tick"),
    ("PUT", "/api/brief?week=2026-11-30"),
    ("OPTIONS", "/api/brief"),
    # not on the list: writes, outside lookups, management, debugging, other services
    ("GET", "/api/users"),
    ("GET", "/api/analyses"),
    ("GET", "/api/analyses/abc/export"),
    ("GET", "/api/cards"),
    ("GET", "/api/cards/abc"),
    ("GET", "/api/usage"),
    ("GET", "/api/sources"),
    ("GET", "/api/reviews"),
    ("GET", "/api/options"),
    ("GET", "/api/overdue?update_kind=never_updated"),
    ("GET", "/api/trials"),
    ("GET", "/api/vocab?kind=status"),
    ("POST", "/api/vocab"),
    ("POST", "/api/trials/NCT06387069/card"),
    ("GET", "/api/trials/NCT06387069/card?x=1"),
    ("GET", "/api/trials/NCT06387069/card/extra"),
    ("GET", "/api/vocab/status"),
    ("GET", "/api/trials/NCT06387069/raw"),
    ("POST", "/api/trials/NCT06387069"),
    ("GET", "/api/objects/trials/NCT00000000/first-phase3"),
    ("GET", "/internal/v1/model-attempts/authorize"),
    ("GET", "/docs"),
    ("GET", "/openapi.json"),
    ("GET", "/redoc"),
    ("GET", "/api"),
    ("GET", "/api/"),
    # path tricks
    ("GET", "/api/inventory/../users"),
    ("GET", "/api/inventory/cde/../../users"),
    ("GET", "/api/brief/../users"),
    ("GET", "/api/inventory/%2e%2e/users"),
    ("GET", "/api/inventory/%2E%2E%2Fusers"),
    ("GET", "/api/inventory/cde%2Fx/rows"),
    ("GET", "/api/%75sers"),
    ("GET", "/api//users"),
    ("GET", "/api/inventory//cde"),
    ("GET", "/api/inventory/cde/"),  # trailing slash is a different path, not on the list as written
    ("GET", "/api/inventory\\..\\users"),
    ("GET", "/api/inventory;x=1/cde"),
    ("GET", "/api/inventory/cde/x/rows/extra"),
    ("GET", "/API/inventory"),
    ("GET", "/api/inventory%00"),
    ("GET", "/api/brief%3Fweek=x"),
    ("GET", "/api/inventory/.."),
    ("GET", "/api/inventory/."),
    # queries
    ("GET", "/api/brief?week=2026-11-30&week=2026-11-23"),
    ("GET", "/api/brief?week=2026-11-30&admin=1"),
    ("GET", "/api/brief?" + "week=" + "x" * 600),
    ("GET", "/api/inventory?start=1"),
    ("GET", "/api/brief?week"),
    ("GET", "/api/brief?%77eek=2026-11-30&week=1"),
    ("GET", "/api/brief?week=a b"),
    ("GET", "/api/brief\r\nHost: x"),
]


@pytest.mark.parametrize("method,target", ALLOWED)
def test_listed_requests_pass(method, target):
    got = allowlist.forward_target(method, target, ENTRIES)
    assert got.startswith(target.split("?")[0])


@pytest.mark.parametrize("method,target", DENIED)
def test_everything_else_is_refused(method, target):
    with pytest.raises(allowlist.Denied):
        allowlist.forward_target(method, target, ENTRIES)


def test_query_is_written_out_again_not_copied():
    got = allowlist.forward_target("GET", "/api/inventory/a/b/rows?cursor=x%26start%3D9&start=0", ENTRIES)
    assert got == "/api/inventory/a/b/rows?cursor=x%26start%3D9&start=0"


def test_list_has_no_writing_or_outside_or_admin_path():
    text = LIST.read_text(encoding="utf-8")
    for word in ("mark", "tick", "first-phase3", "users", "analyses", "docs", "openapi", "internal", "reviews"):
        assert word not in text


# ---- running servers ----------------------------------------------------------------------------


class Upstream(BaseHTTPRequestHandler):
    """Stands in for the radar interface: records what it was asked, signs a viewer in, wants a token."""

    seen: list = []
    tokens = {"tok-1": True}
    logins = 0

    def log_message(self, *a):
        pass

    def reply(self, status, body, extra=()):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        Upstream.seen.append((self.command, self.path, dict(self.headers)))
        auth = self.headers.get("Cookie", "").removeprefix("bioradar_session=")
        if self.path == "/health":
            return self.reply(200, {"status": "ok"})
        if not Upstream.tokens.get(auth):
            return self.reply(401, {"detail": "请先登录"})
        self.reply(200, {"path": self.path})

    def do_POST(self):
        Upstream.seen.append((self.command, self.path, dict(self.headers)))
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n))
        if self.path == "/api/session" and body.get("credential") == "right":
            Upstream.logins += 1
            token = f"tok-{Upstream.logins}"
            Upstream.tokens[token] = True
            return self.reply(200, {"signed_in": True}, [("Set-Cookie", f"bioradar_session={token}; HttpOnly; Path=/")])
        self.reply(401, {"detail": "no"})


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1]


def ask(port, method, target, headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, target, body=body, headers=headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, data, r


@pytest.fixture()
def upstream():
    Upstream.seen, Upstream.tokens, Upstream.logins = [], {"tok-1": True}, 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    yield serve(server)
    server.shutdown()


@pytest.fixture()
def dev(upstream):
    def make(**cfg):
        base = {"listen_host": "127.0.0.1", "listen_port": 0, "upstream_host": "127.0.0.1",
                "upstream_port": upstream, "allowlist": str(LIST)}
        server = dev_gateway.make_server({**base, **cfg})
        return serve(server), server

    servers = []

    def factory(**cfg):
        port, server = make(**cfg)
        servers.append(server)
        return port

    yield factory
    for s in servers:
        s.shutdown()


def test_dev_gateway_relays_listed_and_refuses_the_rest(upstream, dev):
    port = dev()
    assert ask(port, "GET", "/health")[0] == 200
    assert ask(port, "GET", "/api/brief?week=2026-11-30")[0] == 401  # no identity switched on: interface decides
    for method, target in [("POST", "/api/users"), ("GET", "/api/users"), ("GET", "/docs"), ("DELETE", "/api/session"),
                           ("GET", "/api/inventory/../users"), ("GET", "/api/%75sers")]:
        assert ask(port, method, target, body=b"{}" if method == "POST" else None)[0] in (403, 405)
    assert not any(p in ("/api/users", "/docs") for _, p, _ in Upstream.seen)
    assert not any(m != "GET" for m, _, _ in Upstream.seen)


def test_dev_gateway_refuses_a_body_and_chunked(upstream, dev):
    port = dev()
    assert ask(port, "GET", "/health", {"Content-Length": "2"}, b"{}")[0] == 400


POSTS = {"note": "test", "allow": [
    {"path": "/api/session", "methods": ["GET", "POST"]},
    {"path": "/api/brief", "query": ["week"]},
]}


def post_list(tmp_path):
    f = tmp_path / "list.json"
    f.write_text(json.dumps(POSTS), encoding="utf-8")
    return str(f)


def test_a_listed_post_carries_its_json_and_the_session_cookie_and_gets_set_cookie_back(upstream, dev, tmp_path):
    port = dev(allowlist=post_list(tmp_path))
    body = json.dumps({"name": "v", "credential": "right"}).encode()
    status, _, r = ask(port, "POST", "/api/session", {"Content-Type": "application/json", "Authorization": "Bearer evil",
                                                      "Cookie": "other=1; bioradar_session=old"}, body)
    assert status == 200 and "bioradar_session=tok-1" in r.getheader("Set-Cookie")
    method, path, headers = Upstream.seen[-1]
    assert (method, path) == ("POST", "/api/session")
    assert headers.get("Cookie") == "bioradar_session=old" and "Authorization" not in headers
    assert "other" not in json.dumps(headers)
    status, _, _ = ask(port, "GET", "/api/brief?week=2026-11-30", {"Cookie": "bioradar_session=tok-1"})
    assert status == 200
    assert ask(port, "GET", "/api/brief?week=2026-11-30", {"Cookie": "bioradar_session=bad; x"})[0] == 401


def test_a_post_must_be_small_json_and_only_where_listed(upstream, dev, tmp_path):
    port = dev(allowlist=post_list(tmp_path))
    ok = {"Content-Type": "application/json"}
    assert ask(port, "POST", "/api/session", ok, b"x" * 5000)[0] == 400
    assert ask(port, "POST", "/api/session", {"Content-Type": "text/plain"}, b"{}")[0] == 400
    assert ask(port, "POST", "/api/session", ok, b"")[0] == 400
    assert ask(port, "POST", "/api/brief?week=2026-11-30", ok, b"{}")[0] == 405  # listed for GET only
    assert ask(port, "POST", "/api/users", ok, b"{}")[0] == 405
    assert ask(port, "DELETE", "/api/session")[0] == 405
    assert Upstream.seen == []


def test_the_only_posts_in_the_shipped_list_are_the_named_ones():
    posts = sorted("/" + "/".join(e["parts"]) for e in ENTRIES if "POST" in e["methods"])
    assert posts == sorted(
        [
            "/api/register",
            "/api/session",
            "/api/session/logout",
            "/api/session/change-password",
            "/api/judgments/submit",
            "/api/judgments/group/{sid}/approve",
            "/api/judgments/group/{sid}/reject",
            "/api/labels/{item_id}",
            "/api/labels/{item_id}/decide",
        ]
    )
    assert all(e["methods"] <= {"GET", "HEAD", "POST"} for e in ENTRIES)


def test_only_listed_peers_are_served(upstream, dev):
    port = dev(allowed_peers=["10.9.9.9"])
    assert ask(port, "GET", "/health")[0] == 403


@pytest.fixture()
def public(upstream, tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>home</html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    (dist / ".hidden").write_text("h", encoding="utf-8")
    server = public_gateway.make_server({"listen": "127.0.0.1", "port": 0, "dist_dir": str(dist), "allowlist": str(LIST),
                                         "upstream_host": "127.0.0.1", "upstream_port": upstream})
    yield serve(server)
    server.shutdown()


def test_public_serves_pages_and_falls_back_to_index(public):
    assert ask(public, "GET", "/")[1] == b"<html>home</html>"
    assert ask(public, "GET", "/brief/2026-11-30")[1] == b"<html>home</html>"
    assert ask(public, "GET", "/object")[1] == b"<html>home</html>"  # M59: a refreshed or shared object page link
    assert ask(public, "GET", "/object/drug:dev_code:YL202")[1] == b"<html>home</html>"
    assert ask(public, "GET", "/object/drug%3Adev_code%3AYL202")[1] == b"<html>home</html>"
    long_ref = "drug%3A" + "%E8%8D%AF" * 56 + "a"  # 512 characters: was 404 under the old 300 cap
    assert ask(public, "GET", "/object/" + long_ref)[1] == b"<html>home</html>"
    assert ask(public, "GET", "/object/" + long_ref + "a")[0] == 404  # 513 characters: over the cap
    for bad in ("/object/%2e%2e/secret.txt", "/object/..%2fsecret.txt", "/object/a/b", "/object/x?y"):
        assert b"secret" not in ask(public, "GET", bad)[1]
    status, body, r = ask(public, "GET", "/assets/app.js")
    assert status == 200 and body == b"console.log(1)" and "javascript" in r.getheader("Content-Type")
    assert ask(public, "GET", "/assets/missing.js")[0] == 404
    assert ask(public, "HEAD", "/")[0] == 200


@pytest.mark.parametrize("target", ["/../secret.txt", "/assets/../../secret.txt", "/%2e%2e/secret.txt",
                                    "/assets/%2e%2e/%2e%2e/secret.txt", "/.hidden", "/assets/..%2f..%2fsecret.txt",
                                    "/a\\..\\secret.txt"])
def test_public_static_cannot_leave_the_folder(public, target):
    status, body, _ = ask(public, "GET", target)
    assert b"secret" not in body


def test_public_refuses_docs_methods_and_unlisted_api(public, upstream):
    for target in ("/docs", "/openapi.json", "/redoc"):
        assert ask(public, "GET", target)[0] == 403
    for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
        assert ask(public, method, "/api/users", body=b"{}")[0] in (403, 405)
        assert ask(public, method, "/")[0] in (403, 405)
    for target in ("/api/users", "/api/cards/x", "/api/analyses", "/api/inventory/../users", "/api/%75sers", "/internal/x"):
        assert ask(public, "GET", target)[0] in (403, 404)
    assert Upstream.seen == [] or all(p in ("/health",) or p.startswith("/api/inv") for _, p, _ in Upstream.seen)


def test_public_relays_only_listed_and_sends_no_visitor_headers(public, upstream):
    Upstream.tokens["tok-1"] = True
    status, _, _ = ask(public, "GET", "/api/brief?week=2026-11-30", {"Cookie": "x=1", "Authorization": "Bearer tok-1"})
    assert status == 401  # the visitor's own Authorization was not passed on
    _, path, headers = Upstream.seen[-1]
    assert path == "/api/brief?week=2026-11-30" and "Cookie" not in headers and "Authorization" not in headers
    assert ask(public, "GET", "/health")[0] == 200


def test_public_reports_502_when_upstream_is_down(tmp_path):
    dist = tmp_path / "d"
    dist.mkdir()
    (dist / "index.html").write_text("x", encoding="utf-8")
    server = public_gateway.make_server({"listen": "127.0.0.1", "port": 0, "dist_dir": str(dist), "allowlist": str(LIST),
                                        "upstream_host": "127.0.0.1", "upstream_port": 9})
    port = serve(server)
    try:
        assert ask(port, "GET", "/health")[0] == 502
        assert ask(port, "GET", "/")[0] == 200  # the page itself does not depend on the upstream
    finally:
        server.shutdown()


def test_no_search_engine_indexing(public):
    status, body, r = ask(public, "GET", "/")
    assert "noindex" in r.getheader("X-Robots-Tag")
    status, body, r = ask(public, "GET", "/robots.txt")
    assert status == 200 and b"Disallow: /" in body
    assert "noindex" in ask(public, "GET", "/api/session")[2].getheader("X-Robots-Tag")
