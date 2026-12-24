"""A stand-in for Ollama. python3 mock_ollama.py PORT LOGFILE  (behaviour from the file LOGFILE.mode: ok, slow, fail, cut, repeat)"""
import http.server, json, sys, time, os, hashlib, base64
PORT, LOG = int(sys.argv[1]), sys.argv[2]
state = {"loaded": False}
def mode():
    try: return open(LOG + ".mode").read().strip()
    except OSError: return "ok"
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def out(self, d, code=200):
        b = json.dumps(d).encode(); self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path == "/api/tags": self.out({"models": [{"name": "small:latest", "digest": "aaa", "size": 1e9}, {"name": "qwen3-vl:8b", "digest": "q", "size": 1e9}, {"name": "other:1", "digest": "bbb", "size": 1e9}, {"name": "huge:1", "digest": "ccc", "size": 9e11}, {"name": "embed:1", "digest": "d", "size": 1e8}]})
        else: self.out({"models": [{"name": "small:latest"}] if state["loaded"] else []})
    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/show": return self.out({"capabilities": ["embedding"] if b["model"].startswith("embed") else ["completion", "vision"]})
        if self.path == "/api/generate": state["loaded"] = False; open(LOG, "a").write("unload\n"); return self.out({})
        m = mode(); state["loaded"] = True; h = hashlib.sha256(base64.b64decode(b["messages"][0]["images"][0])).hexdigest()[:8]
        open(LOG, "a").write(f"chat {b['model']} {h}\n")
        if m == "slow": time.sleep(2)
        if m == "fail": return self.out({"error": "boom"}, 500)
        self.out({"message": {"content": "same line\n" * 30 if m == "repeat" else f"{b['model']} read {h}"}, "done_reason": "length" if m == "cut" else "stop"})
http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
