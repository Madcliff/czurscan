#!/usr/bin/env python3
"""Reading aid: a local vision model (through Ollama) transcribes the pages of a scanned book.

  python3 readaid.py BOOK                    # start, or carry on where it stopped
  python3 readaid.py BOOK --model NAME       # another model gets its own folder; readings are never mixed
  python3 readaid.py BOOK --status

Every finished page is saved at once in BOOK/reading/<model and settings>/, so a stop, a crash or a power
cut costs at most the page being read. A page is read again only if its picture has changed. Blank pages
are not sent to the model. When memory gets low it unloads the model and stops; start it again later.
The result is BOOK/<name>.vlm.txt. It is kept out of the PDF's search layer on purpose: these models can
put a plausible word where the page has another one.
"""
import argparse
import atexit
import base64
import datetime
import glob
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import models  # noqa: E402
import osdep  # noqa: E402

HOST = os.environ.get("CZURSCAN_OLLAMA", "http://127.0.0.1:11434")
KEEP_FREE = 6.0      # GB that must stay available while it reads
LONG_SIDE = 1800     # pixels; more only costs time and memory with these models
OPTIONS = {"temperature": 0, "num_ctx": 8192, "num_predict": 3500}
PROMPT = ("Transcribe all text on this page exactly as it appears, line by line. Keep the original "
          "spelling, punctuation, line breaks, long s (\u017f) and abbreviations. Do not modernise, "
          "correct, translate or add anything. Put *asterisks* around words set in italics. "
          "Write [illegible] where you cannot read a word. Output only the transcription.")


class Stop(Exception):
    """Reading ends here in an orderly way; the message says why."""


available = osdep.free_memory
SERVER = None        # the Ollama that czurscan started itself, if any


def answers():
    try:
        call("version", timeout=2)
        return True
    except (OSError, ValueError):
        return False


def has_models():
    """Whether Ollama models were downloaded on this computer, without starting Ollama."""
    d = os.environ.get("OLLAMA_MODELS") or os.path.join(osdep.HOME, ".ollama", "models")
    return os.path.isdir(os.path.join(d, "manifests"))


def ensure_server():
    """Start the Ollama that comes with czurscan, unless one is already running here. True if one answers."""
    global SERVER
    if answers():
        return True
    if not osdep.BUNDLED or not shutil.which("ollama") or "CZURSCAN_OLLAMA" in os.environ:
        return False
    if SERVER is None or SERVER.poll() is not None:
        SERVER = osdep.popen(["ollama", "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env={**os.environ, "OLLAMA_HOST": "127.0.0.1:11434"})
        atexit.register(osdep.end_group, SERVER)
    for _ in range(60):
        if answers():
            return True
        if SERVER.poll() is not None:
            return False
        time.sleep(0.5)
    return False


def gpu_free():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], capture_output=True,
                           text=True, timeout=10)
        return max(float(x) for x in r.stdout.split()) / 1024 if r.returncode == 0 and r.stdout.strip() else 0.0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0.0


def call(path, body=None, timeout=1800):
    req = urllib.request.Request(HOST + "/api/" + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def installed():
    """{name: {"digest", "size" in GB}} of the models Ollama has. Raises Stop when it does not answer."""
    try:
        return {m["name"]: {"digest": m.get("digest", ""), "size": m.get("size", 0) / 1e9} for m in call("tags", timeout=10)["models"]}
    except (OSError, ValueError, KeyError):
        raise Stop("Ollama is not answering. Start Ollama and try again") from None


def find_model(name):
    ensure_server()
    have = installed()
    full = name if name in have else name + ":latest"
    if full not in have:
        raise Stop(f"the model {name} is not installed; download it on the Models tab")
    try:
        about = call("show", {"model": full}, 30)
    except (OSError, ValueError):
        about = {}
    caps = about.get("capabilities")
    if caps is not None and "vision" not in caps:
        raise Stop(f"{name} cannot read pictures; choose a vision model such as {models.OLLAMA_MODEL}")
    # Some models think aloud for thousands of words whatever they are told (qwen3-vl). Their answer is
    # begun for them, after an empty thought; that takes a minute per page instead of five, or no answer at all.
    think = "skip" if str(about.get("renderer", "")).endswith("-thinking") else "off" if caps and "thinking" in caps else "none"
    return full, {**have[full], "think": think}


def settings(full, info):
    s = {"model": full, "digest": info["digest"], "think": info.get("think"), "prompt": PROMPT, "options": OPTIONS, "long_side": LONG_SIDE}
    tag = hashlib.sha256(json.dumps(s, sort_keys=True).encode()).hexdigest()[:8]
    return s, re.sub(r"[^\w.-]+", "_", full) + "-" + tag


def write_json(path, data):
    with open(path + ".part", "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".part", path)


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def page_files(book):
    return sorted(p for p in glob.glob(os.path.join(book, "pages", "*")) if re.search(r"\.(jpe?g|png|tiff?)$", p, re.I))


def marks(gray):
    """How many letter-sized marks a page has. A page without any is blank."""
    import cv2
    import numpy as np
    h, w = gray.shape
    k = 1400 / max(h, w)
    img = cv2.resize(gray, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else gray
    h, w = img.shape
    paper = cv2.medianBlur(cv2.dilate(img, np.ones((15, 15), np.uint8)), 31)
    dark = cv2.subtract(paper, img)                       # darker than the paper around it, also on an uneven page
    bw = (dark > 40).astype(np.uint8)
    bw[:int(.02 * h)] = bw[-int(.02 * h):] = 0
    bw[:, :int(.02 * w)] = bw[:, -int(.02 * w):] = 0
    n, _, st, _ = cv2.connectedComponentsWithStats(bw)
    return int(sum(1 for i in range(1, n) if 5 <= st[i][3] <= 0.1 * h and 2 <= st[i][2] <= 0.3 * w and st[i][4] >= 10))


def trouble(text, reason):
    """Why a reading should be looked at, or None."""
    if reason == "length":
        return "cut off: the model did not come to an end"
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    for size in (1, 2, 3):
        if len(lines) >= 6 * size and all(lines[-1 - i] == lines[-1 - i % size] for i in range(6 * size)):
            return "the model repeats itself"
    if not lines:
        return "the model gave no text"
    return None


def load_page(folder, path):
    """The saved reading of a page if its picture is still the same, else None."""
    got = read_json(os.path.join(folder, os.path.splitext(os.path.basename(path))[0] + ".json"))
    if not got or "text" not in got:
        return None
    st = os.stat(path)
    if got.get("stamp") == [st.st_size, st.st_mtime_ns]:
        return got
    return got if got.get("sha256") == sha256(path) else None


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def write_text(book, folder, pages, s):
    """BOOK/<name>.vlm.txt from the readings of this model and these settings only."""
    name = os.path.basename(os.path.abspath(book))
    out = os.path.join(book, name + ".vlm.txt")
    with open(out + ".part", "w") as f:
        f.write(f"# Reading aid from {s['model']} (local, via Ollama), {datetime.date.today()}. May contain guessed words; "
                "check against the page image before quoting.\n\n")
        for p in pages:
            got = load_page(folder, p)
            f.write(f"=== {os.path.basename(p)} ===\n")
            if got is None:
                f.write("[not read yet]\n\n")
            elif got["status"] == "blank":
                f.write("[blank page]\n\n")
            else:
                f.write((f"[check: {got['trouble']}]\n" if got.get("trouble") else "") + got["text"].strip() + "\n\n")
    os.replace(out + ".part", out)
    return out


def status(book, model=None):
    """What has been read so far, without asking Ollama: the newest reading folder, or that of one model."""
    found = []
    for f in glob.glob(os.path.join(book, "reading", "*", "settings.json")):
        s = read_json(f)
        if s and (model is None or s["model"] in (model, model + ":latest")):
            found.append((os.path.getmtime(f), os.path.dirname(f), s))
    pages = page_files(book)
    if not found:
        return {"model": None, "folder": None, "pages": len(pages), "read": 0, "blank": 0, "check": 0}
    _, folder, s = max(found, key=lambda x: x[0])
    got = [g for g in (load_page(folder, p) for p in pages) if g]
    return {"model": s["model"], "folder": folder, "pages": len(pages), "read": sum(g["status"] != "blank" for g in got),
            "blank": sum(g["status"] == "blank" for g in got), "check": sum(bool(g.get("trouble")) for g in got)}


def unload(model):
    try:
        call("generate", {"model": model, "keep_alive": 0}, 30)
    except (OSError, ValueError):
        pass


def loaded(model):
    try:
        return any(m.get("name") == model for m in call("ps", timeout=10).get("models", []))
    except (OSError, ValueError):
        return False


def room(model, size, is_loaded):
    """Raise Stop if there is not enough memory to load the model, or to go on with it."""
    free = available()
    if free is None:
        return
    if is_loaded:
        if free < KEEP_FREE:
            unload(model)        # empties its caches as well
            time.sleep(4)
            free = available()
        else:
            return
    need = KEEP_FREE + 1.35 * size
    if free < need and gpu_free() < 1.2 * size:
        raise Stop(f"not enough free memory: {free:.0f} GB are available and {model} needs about {need:.0f} GB. "
                   "Close other programs and start the reading again; it goes on from here")


def read(book, model=None, say=print, limit=None):
    """Read all pages that have not been read yet. Returns (pages read now, status)."""
    import cv2
    book = os.path.abspath(book)
    pages = page_files(book)
    if not pages:
        raise Stop("there are no pages in " + os.path.join(book, "pages"))
    full, info = find_model(model or models.OLLAMA_MODEL)
    s, tag = settings(full, info)
    folder = os.path.join(book, "reading", tag)
    os.makedirs(folder, exist_ok=True)
    lock = open(os.path.join(book, "reading", ".lock"), "w")
    try:
        osdep.lock(lock)
    except OSError:
        lock.close()
        raise Stop("this book is already being read") from None
    used, done, fails = False, 0, 0
    try:
        write_json(os.path.join(folder, "settings.json"), s)
        todo = [p for p in pages if load_page(folder, p) is None]
        say(f"{len(pages) - len(todo)} of {len(pages)} pages were already read with {full}" if len(todo) < len(pages)
            else f"reading {len(pages)} pages with {full}")
        for p in todo:
            if limit is not None and done >= limit:
                break
            stem = os.path.splitext(os.path.basename(p))[0]
            st = os.stat(p)
            result = {"page": os.path.basename(p), "sha256": sha256(p), "stamp": [st.st_size, st.st_mtime_ns], "model": full}
            img = cv2.imread(p, cv2.IMREAD_COLOR)
            if img is None:
                say(f"{stem}: the picture could not be opened")
                continue
            if marks(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)) < 3:
                write_json(os.path.join(folder, stem + ".json"), {**result, "status": "blank", "text": ""})
                say(f"{stem}: blank, skipped")
                done += 1
                continue
            room(full, info["size"], used or loaded(full))
            k = LONG_SIDE / max(img.shape[:2])
            if k < 1:
                img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
            body = {"model": full, "stream": False, "keep_alive": "5m", "options": OPTIONS,
                    "messages": [{"role": "user", "content": PROMPT,
                                  "images": [base64.b64encode(cv2.imencode(".png", img)[1].tobytes()).decode()]}]}
            if info["think"] != "none":
                body["think"] = False
            if info["think"] == "skip":
                body["messages"].append({"role": "assistant", "content": "<think>\n\n</think>\n\n"})
            t = time.time()
            used = True
            try:
                r = call("chat", body)
                text = r["message"]["content"].strip()
            except (OSError, ValueError, KeyError) as e:
                fails += 1
                why = e.read().decode("utf-8", "replace")[:200] if isinstance(e, urllib.error.HTTPError) else str(e)
                say(f"{stem}: not read ({why}); it is left for the next time")
                if fails >= 3:
                    raise Stop("the model failed on three pages in a row") from None
                time.sleep(2)
                continue
            fails = 0
            text = re.sub(r"^```\w*\n|\n?```$", "", text)
            bad = trouble(text, r.get("done_reason"))
            write_json(os.path.join(folder, stem + ".json"),
                       {**result, "status": "read", "text": text, "seconds": round(time.time() - t, 1), "trouble": bad})
            done += 1
            say(f"{stem}: read in {time.time() - t:.0f} s" + (f", check it: {bad}" if bad else ""))
    finally:
        try:
            if used:
                unload(full)
            write_text(book, folder, pages, s)
        finally:
            lock.close()
    return done, status(book, full)


def line(st):
    left = st["pages"] - st["read"] - st["blank"]
    return (f"{st['read']} of {st['pages']} pages read" + (f", {st['blank']} blank" if st["blank"] else "")
            + (f", {st['check']} to check" if st["check"] else "") + (f", {left} left" if left else ", finished"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("book")
    ap.add_argument("--model", default=models.OLLAMA_MODEL)
    ap.add_argument("--limit", type=int, help="stop after this many pages")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args()
    if args.status:
        print(line(status(args.book)))
        return

    def halt(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)     # once is enough; let the tidying up finish
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise Stop("stopped; start it again to go on from here")
    signal.signal(signal.SIGTERM, halt)
    signal.signal(signal.SIGINT, halt)
    osdep.watch_stop()
    try:
        _, st = read(args.book, args.model, say=lambda t: print(t, flush=True), limit=args.limit)
        print(line(st))
    except Stop as e:
        print(line(status(args.book)) + ". " + str(e)[0].upper() + str(e)[1:] + ".", flush=True)
        sys.exit(3)


if __name__ == "__main__":
    main()
