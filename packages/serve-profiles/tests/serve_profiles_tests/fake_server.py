"""A stand-in llama-server for the smoke tests: /health and /v1/chat/completions on --port.

The mode is the FAKE_MODE environment variable: `ok` (healthy, a completion that drafted),
`nodraft` (a completion with no draft counters), `exit` (exits 3 at once), `never` (never
healthy), `loading` (503 twice, then ok), `garbage` (the completion body is not JSON), `error`
(the completion is a 500), `nomodels` (healthy, but /models answers 503).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODE = os.environ.get("FAKE_MODE", "ok")
HITS = {"health": 0}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def _send(self, code: int, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        HITS["health"] += 1
        if (
            MODE == "never"
            or (MODE == "loading" and HITS["health"] <= 2)
            or (MODE == "nomodels" and self.path == "/models")
        ):
            self._send(503, b'{"status":"loading"}')
            return
        self._send(200, b'{"data":[]}' if self.path == "/models" else b'{"status":"ok"}')

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        if MODE == "error":
            self._send(500, b'{"error":"boom"}')
            return
        if MODE == "garbage":
            self._send(200, b"not json")
            return
        body: dict[str, object] = {
            "choices": [{"message": {"role": "assistant", "content": "", "reasoning_content": "A model file."}}],
            "usage": {"completion_tokens": 5},
        }
        if MODE != "nodraft":
            body["timings"] = {"draft_n": 6, "draft_n_accepted": 3}
        self._send(200, json.dumps(body).encode())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    args, _ = ap.parse_known_args()
    print("argv:", " ".join(sys.argv[1:]), flush=True)
    if MODE == "exit":
        sys.exit(3)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
