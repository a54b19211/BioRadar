#!/usr/bin/env python3
"""M58 development-machine side: listens only on the tailscale address and forwards the allow-listed requests
to the radar interface on 127.0.0.1, nothing else. It adds no identity of its own: sign-in is the radar's
own (its session cookie passes through, see relay.py).

Config (JSON, by default ~/.config/bioradar-m58/dev-gateway.json, never in the repository):
  {"listen_host": "100.71.2.63", "listen_port": 8771, "upstream_host": "127.0.0.1", "upstream_port": 18100,
   "allowlist": "/path/allowlist.json", "allowed_peers": []}
allowed_peers: if not empty, only these client addresses are served."""

import json
import logging
import os
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import allowlist  # noqa: E402
import relay  # noqa: E402


class Handler(relay.Base):
    peers: set = set()

    def peers_refused(self) -> bool:
        return bool(self.peers) and self.client_address[0] not in self.peers


def make_server(cfg: dict) -> ThreadingHTTPServer:
    handler = type("H", (Handler,), {})
    handler.entries = allowlist.load(cfg["allowlist"])
    handler.upstream = (cfg.get("upstream_host", "127.0.0.1"), int(cfg.get("upstream_port", 18100)))
    handler.peers = set(cfg.get("allowed_peers") or [])
    return ThreadingHTTPServer((cfg["listen_host"], int(cfg["listen_port"])), handler)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    path = Path(os.environ.get("M58_DEV_GATEWAY_CONFIG") or Path.home() / ".config/bioradar-m58/dev-gateway.json")
    server = make_server(json.loads(path.read_text(encoding="utf-8")))
    logging.getLogger("m58").info("listening on %s:%s", *server.server_address)
    server.serve_forever()


if __name__ == "__main__":
    main()
