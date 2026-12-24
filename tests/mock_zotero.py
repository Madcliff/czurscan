#!/usr/bin/env python3
"""A small imitation of Zotero's local connector, for testing zotero_send.py without Zotero.

  python3 tests/mock_zotero.py OUTDIR [--port 23119]

Implements /connector/ping, /connector/saveItems and /connector/saveAttachment the way
Zotero's server_connector.js does (sessions, item ids, X-Metadata header), and writes what
it receives to OUTDIR (items.json and the attached PDF).
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OUT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/mock-zotero"
PORT = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[2] == "--port" else 23119
SESSIONS = {}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _reply(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/connector/ping":
            return self._reply(200, b"Zotero is running")
        self._reply(404)

    def do_POST(self):
        if self.headers.get("User-Agent", "").startswith("Mozilla/") and not self.headers.get("Zotero-Allowed-Request"):
            return self._reply(403)  # Zotero drops browser requests without this header
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/connector/saveItems":
            body = json.loads(data)
            if body["sessionID"] in SESSIONS:
                return self._reply(409, b'{"error":"SESSION_EXISTS"}')
            SESSIONS[body["sessionID"]] = {it["id"]: it for it in body["items"]}
            with open(os.path.join(OUT, "items.json"), "w") as f:
                json.dump(body, f, indent=1)
            return self._reply(201)
        if self.path == "/connector/saveAttachment":
            md = json.loads(self.headers.get("X-Metadata") or "null")
            if not md:
                return self._reply(400, b'{"error":"METADATA_NOT_PROVIDED"}')
            items = SESSIONS.get(md.get("sessionID"))
            if items is None:
                return self._reply(400, b'{"error":"SESSION_NOT_FOUND"}')
            if md.get("parentItemID") not in items:
                return self._reply(500)
            with open(os.path.join(OUT, "attachment.pdf"), "wb") as f:
                f.write(data)
            with open(os.path.join(OUT, "attachment.json"), "w") as f:
                json.dump({"metadata": md, "content_type": self.headers.get("Content-Type"), "bytes": len(data)}, f)
            return self._reply(201)
        self._reply(404)


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
