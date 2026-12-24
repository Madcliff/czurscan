"""Stopping and resuming the reading aid, with a stand-in for Ollama. python3 readaid_check.py WORKDIR(new)"""
import os, sys, subprocess, time, json, signal, glob, re
import numpy as np, cv2
W = os.path.abspath(sys.argv[1]); os.makedirs(W + "/b/pages"); HERE = os.path.dirname(os.path.abspath(__file__)); APP = os.path.join(HERE, "..", "readaid.py"); LOG = W + "/log"
os.environ["CZURSCAN_OLLAMA"] = "http://127.0.0.1:18434"; sys.path.insert(0, os.path.dirname(APP)); import readaid as ra
srv = subprocess.Popen([sys.executable, HERE + "/mock_ollama.py", "18434", LOG]); time.sleep(1); bad = 0
def ok(n, c, x=""):
    global bad; bad += not c; print("ok  " if c else "FAIL", n, x)
def page(i, words=True, noise=0):
    a = np.full((1600, 1100), 245, np.uint8); a = (a - np.linspace(0, 60, 1100)[None, :]).astype(np.uint8)   # uneven light
    if words:
        for y in range(200, 1400, 60): cv2.putText(a, f"page {i} line {y} some words here", (120, y), cv2.FONT_HERSHEY_SIMPLEX, 1, 30, 2)
    if noise: a = np.clip(a + np.random.default_rng(i).normal(0, noise, a.shape), 0, 255).astype(np.uint8)
    cv2.imwrite(W + f"/b/pages/{i:04d}_1.jpg", a)
for i in range(1, 9): page(i, i not in (3, 6), 6 if i == 6 else 0)
def mode(m): open(LOG + ".mode", "w").write(m)
def log(): return open(LOG).read().split("\n") if os.path.exists(LOG) else []
def chats(): return [x for x in log() if x.startswith("chat")]
def run(*a, **k): return subprocess.run([sys.executable, APP, W + "/b", *a], capture_output=True, text=True, **k)
def start(*a): return subprocess.Popen([sys.executable, APP, W + "/b", *a], stdout=subprocess.PIPE, text=True)
def txt(): return open(W + "/b/b.vlm.txt").read()
try:
    mode("slow"); p = start("--model", "small"); time.sleep(5.5); p.send_signal(signal.SIGTERM); o = p.communicate()[0]
    n = len(glob.glob(W + "/b/reading/small*/0*.json")); ok("stop: orderly, says so", p.returncode == 3 and "Stopped" in o, o.strip().splitlines()[-1]); ok("stop: model unloaded", log()[-2] == "unload")
    ok("text file shows what is missing", txt().count("[not read yet]") == 8 - n and n >= 1, str(n))
    p = start("--model", "small"); time.sleep(3.5); p.kill(); p.communicate(); m2 = len(glob.glob(W + "/b/reading/small*/0*.json")); ok("killed: pages so far are kept", m2 > n, f"{n} -> {m2}")
    before = {f: open(f).read() for f in glob.glob(W + "/b/reading/small*/0*.json")}
    mode("ok"); r = run("--model", "small"); ok("goes on and finishes", "finished" in r.stdout, r.stdout.strip().splitlines()[-1])
    ok("earlier pages not read again", all(open(f).read() == t for f, t in before.items())); c = len(chats()); ok("blank pages not sent (2, one of them noisy)", "2 blank" in r.stdout and txt().count("[blank page]") == 2)
    r = run("--model", "small"); ok("nothing left: model not used", len(chats()) == c)
    page(2, True); r = run("--model", "small"); ok("same picture written again: not read again", len(chats()) == c)
    page(2, True, 9); r = run("--model", "small"); ok("changed picture: only that page", len(chats()) == c + 1)
    r = run("--model", "other:1"); t = txt(); ok("other model: own folder, all pages", len(chats()) == c + 7); ok("text never mixes models", "small" not in t and t.count("other:1 read") == 6)
    r = run("--model", "small"); ok("going back needs no reading and does not mix", len(chats()) == c + 7 and "other" not in txt())
    old = ra.OPTIONS["num_ctx"]; s1 = ra.settings("m", {"digest": "x"})[1]; ra.OPTIONS["num_ctx"] = 1; s2 = ra.settings("m", {"digest": "x"})[1]; ra.OPTIONS["num_ctx"] = old
    ok("other settings or model version: own folder", len({s1, s2, ra.settings("m", {"digest": "y"})[1]}) == 3)
    r = run("--model", "huge:1"); ok("too big for memory: says so, not loaded", r.returncode == 3 and "not enough free memory" in r.stdout.lower() and not any("huge" in x for x in log()), r.stdout.strip().splitlines()[-1][:150])
    ok("not a vision model", "cannot read pictures" in run("--model", "embed:1").stdout); ok("not installed", "not installed" in run("--model", "nope").stdout)
    page(4, True, 7); mode("fail"); r = run("--model", "small"); ok("failed page left for later", "left for the next time" in r.stdout and "1 left" in r.stdout); mode("cut"); r = run("--model", "small"); ok("cut-off page marked", "cut off" in r.stdout and "[check: cut off" in txt())
    page(5, True, 7); mode("repeat"); r = run("--model", "small"); ok("repeating page marked", "repeats itself" in r.stdout)
    # memory falls while reading
    for i in range(1, 9): page(i, True, 8)
    mode("ok"); seq = [50, 50, 50, 3, 3]; ra.available = lambda: seq.pop(0) if len(seq) > 1 else seq[0]; ra.gpu_free = lambda: 0; ra.time.sleep = lambda s: None; u = log().count("unload")
    try: ra.read(W + "/b", "small", say=lambda t: None); ok("low memory stops it", False)
    except ra.Stop as e: st = ra.status(W + "/b", "small"); ok("low memory: unloads, stops, keeps pages", log().count("unload") > u and st["read"] >= 2, f"{ra.line(st)}; {e}"[:150])
    mode("slow"); p = start("--model", "small"); p.stdout.readline(); r = run("--model", "small"); ok("two at once are refused", "already being read" in r.stdout); p.send_signal(signal.SIGINT); p.communicate()
    srv.terminate(); srv.wait(); r = run("--model", "small"); ok("Ollama not running", "not answering" in r.stdout and r.returncode == 3)
finally: srv.terminate()
print("FAILED" if bad else "all passed", bad or "")
