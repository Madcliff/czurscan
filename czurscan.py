#!/usr/bin/env python3
"""czurscan: one local app for scanning books and cleaning up PDFs.

  czurscan                     # opens in your browser, on port 8765 or the next free one
  czurscan --port 9000         # exactly this port, or an error if it is taken
  czurscan --scanner auto --book ~/scans/tracts-1642     # open the connected scanner straight away

Tabs:
  Scan      live view, capture by pedal / Space / button, each page as it is processed,
            redo, drop or restore a shot, optional reading aid; or start from a PDF or a folder of photos
  Export    make the PDF (Tesseract or Kraken) and the Word file
  Check text  decide the words where two readings differ
  Review    page warnings and tables of contents
  Library   clean up scanned PDFs and phone photos, e.g. in Zotero's storage folder
            (cleaned copies by default; replacing originals keeps a backup of each)
  Models    which local models are downloaded, and whether an NVIDIA card is attached

Everything runs on this computer. It listens on this computer only; --host 0.0.0.0
makes it reachable from your network, with no password.

Capture has been tried on one real scanner model only (see README.md); the rest with a fake camera.
"""
import argparse
import errno
import glob
import http.client
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import osdep  # noqa: E402  (first: puts the bundled programs on PATH)
import models  # noqa: E402,F401
import photos  # noqa: E402
import process  # noqa: E402
import refs  # noqa: E402


def small_jpeg(data, width=1024, quality=70):
    """Downscale a camera JPEG for the live view (decodes at 1/4 size first)."""
    arr = np.frombuffer(data, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_REDUCED_COLOR_4)
    if img is None:
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return None
    if img.shape[1] > width:
        img = cv2.resize(img, (width, int(img.shape[0] * width / img.shape[1])), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else None


# ---------- cameras ----------------------------------------------------------
# Each backend calls on_shot(page_bytes, laser_bytes_or_None) for every shot,
# whether it came from the pedal or from capture().

class ShineCamera:
    def __init__(self, device, size, pedal, on_shot):
        import capture_shine
        self.cs = capture_shine
        w, h = map(int, size.lower().split("x"))
        self.stream = capture_shine.Stream(device, (w, h))
        self.on_shot = on_shot
        self.lock = threading.Lock()
        self._prev = (None, None)
        self.pedal_note = "off"
        self.dark = False
        if pedal:
            threading.Thread(target=self._pedal, args=(device,), daemon=True).start()

    def _pedal(self, device):
        import czur_xu
        try:
            self.pedal_note = "listening"
            for _ in czur_xu.pedal_events(device):
                self.capture()
        except Exception as e:  # noqa
            self.pedal_note = f"stopped: {e}"

    def preview(self):
        with self.stream.lock:
            seq, frame = self.stream.seq, self.stream.frame
        if frame is None:
            return None
        if self._prev[0] == seq:
            return self._prev[1]
        data, _ = self.cs.to_jpeg_bytes(frame)
        jp = small_jpeg(data) if data else None
        if jp:
            tiny = cv2.imdecode(np.frombuffer(jp, np.uint8), cv2.IMREAD_REDUCED_GRAYSCALE_8)
            self.dark = tiny is not None and float(tiny.mean()) < 25
        self._prev = (seq, jp)
        return jp

    def note(self):
        """What the page should say about the live view, or ''."""
        if time.time() - self.stream.last_time > 4:
            return ("The scanner is open but sends no picture. Check its cable and power, "
                    "then quit and start czurscan again.")
        return "The picture is very dark. Turn on the scanner's lamp or a room light." if self.dark else ""

    def capture(self):
        with self.lock:
            frame = self.stream.next_frame()
            if frame is None:
                raise RuntimeError("no frame from the camera")
            data, _ = self.cs.to_jpeg_bytes(frame)
        self.on_shot(data, None)

    def close(self):
        self.stream.close()


class AuraCamera:
    """Uses the czuraura driver. One worker thread owns the device."""

    def __init__(self, device, exposure, on_shot):
        try:
            from czuraura import AuraPro
        except ImportError:
            raise RuntimeError("The Aura driver (czuraura) is not installed; start czurscan with the "
                               "installed czurscan command, or see README.md") from None
        self.dev = AuraPro(device) if device else AuraPro()
        self.dev.__enter__()
        if exposure is not None:
            self.dev.set_exposure(exposure)
        self.on_shot = on_shot
        self.cmds = queue.Queue()
        self.pedal_note = "listening"
        self.running = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _save(self, scan):
        self.on_shot(scan.page, scan.laser)  # files are on disk before the scanner gets its ack

    def _loop(self):
        while self.running:
            try:
                cmd = self.cmds.get(timeout=0.5)
            except queue.Empty:
                cmd = None
            try:
                while self.dev.pending(before_ack=self._save) is not None:  # pedal or queued scans
                    pass
                if cmd is not None:
                    self.dev.scan(before_ack=self._save)
                    cmd.set()
            except Exception as e:  # noqa
                self.pedal_note = f"error: {e}"
                if cmd is not None:
                    cmd.set()
                time.sleep(1)

    def preview(self):
        return self.dev.latest_preview()  # 1536x1152 JPEG, already small enough

    def capture(self):
        done = threading.Event()
        self.cmds.put(done)
        done.wait(30)

    def close(self):
        self.running = False
        self.dev.close()


class FakeCamera:
    """Plays back page_NNNN.jpg (+ laser) files from a folder; for trying the page without a scanner."""

    def __init__(self, folder, on_shot):
        self.pages = sorted(glob.glob(os.path.join(folder, "page_*.jpg")))
        if not self.pages:
            raise RuntimeError("no page_*.jpg in " + folder)
        self.i = 0
        self.on_shot = on_shot
        self.pedal_note = "fake camera"
        self._cache = {}

    def preview(self):
        p = self.pages[self.i % len(self.pages)]
        if p not in self._cache:
            with open(p, "rb") as f:
                self._cache[p] = small_jpeg(f.read())
        return self._cache[p]

    def capture(self):
        p = self.pages[self.i % len(self.pages)]
        self.i += 1
        lp = p.replace("page_", "laser_")
        with open(p, "rb") as f:
            page = f.read()
        laser = open(lp, "rb").read() if os.path.exists(lp) else None
        self.on_shot(page, laser)

    def close(self):
        pass


end_group = osdep.end_group


# ---------- the book ---------------------------------------------------------

class Book:
    def __init__(self, path, process_args):
        self.path = os.path.abspath(path)
        self.raw = os.path.join(self.path, "raw")
        self.pages = os.path.join(self.path, "pages")
        self.dropped = os.path.join(self.path, "dropped")
        self.thumbs = os.path.join(self.path, ".thumbs")
        for d in (self.raw, self.pages, self.thumbs):
            os.makedirs(d, exist_ok=True)
        self.args = process.make_args(self.path, *process_args)
        self.lock = threading.RLock()
        self.status = {}        # n -> "queued" | "processing" | "done" | "error"
        self.info = {}          # n -> log dict from process_shot
        self.retake = None      # n to replace with the next shot
        self.work = queue.Queue()
        self.pdf = {"state": "idle", "message": ""}
        self.pdf_proc = None
        self.read_proc, self.read_note, self.read_seen = None, "", (0.0, False, None)
        self.closing = False
        for n in self.shot_numbers():
            if self.page_files(n):
                self.status[n] = "done"
            else:
                self.queue(n)
        threading.Thread(target=self._worker, daemon=True).start()

    # files
    def shot_numbers(self):
        return sorted(int(m.group(1)) for f in os.listdir(self.raw)
                      if (m := re.match(r"page_(\d+)\.jpg$", f)))

    def page_files(self, n):
        return sorted(f for f in os.listdir(self.pages) if re.match(rf"{n:04d}_\d+\.(jpg|png)$", f))

    def _write(self, path, data):
        with open(path + ".part", "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path + ".part", path)

    def add_shot(self, page, laser):
        with self.lock:
            if self.retake is not None:
                n, self.retake = self.retake, None
                photos.forget(self.path, n)
                self._remove_pages(n)
            else:
                nums = self.shot_numbers()
                nums += [int(m.group(1)) for f in (os.listdir(self.dropped) if os.path.isdir(self.dropped) else [])
                         if (m := re.match(r"page_(\d+)\.jpg$", f))]
                n = max(nums, default=0) + 1
            if laser:
                self._write(os.path.join(self.raw, f"laser_{n:04d}.jpg"), laser)
            else:
                lp = os.path.join(self.raw, f"laser_{n:04d}.jpg")
                if os.path.exists(lp):
                    os.remove(lp)  # a retake without laser must not reuse the old one
            self._write(os.path.join(self.raw, f"page_{n:04d}.jpg"), page)
            self.queue(n)
        return n

    def _remove_pages(self, n):
        for f in self.page_files(n):
            os.remove(os.path.join(self.pages, f))

    def queue(self, n):
        self.status[n] = "queued"
        self.info.pop(n, None)
        self.work.put(n)

    def drop(self, n):
        with self.lock:
            os.makedirs(self.dropped, exist_ok=True)
            for f in [f"page_{n:04d}.jpg", f"laser_{n:04d}.jpg"]:
                p = os.path.join(self.raw, f)
                if os.path.exists(p):
                    shutil.move(p, os.path.join(self.dropped, f))
            for f in self.page_files(n):
                shutil.move(os.path.join(self.pages, f), os.path.join(self.dropped, f))
            self.status.pop(n, None)
            if self.retake == n:
                self.retake = None

    def restore(self, n):
        with self.lock:
            for f in os.listdir(self.dropped):
                if re.match(rf"(page|laser)_{n:04d}\.jpg$", f):
                    shutil.move(os.path.join(self.dropped, f), os.path.join(self.raw, f))
                elif re.match(rf"{n:04d}_\d+\.(jpg|png)$", f):
                    shutil.move(os.path.join(self.dropped, f), os.path.join(self.pages, f))
            self.status[n] = "done" if self.page_files(n) else "queued"
            if self.status[n] == "queued":
                self.work.put(n)

    def dropped_numbers(self):
        if not os.path.isdir(self.dropped):
            return []
        return sorted(int(m.group(1)) for f in os.listdir(self.dropped)
                      if (m := re.match(r"page_(\d+)\.jpg$", f)))

    def _worker(self):
        cfg = process.load_config()
        while True:
            n = self.work.get()
            page = os.path.join(self.raw, f"page_{n:04d}.jpg")
            laser = os.path.join(self.raw, f"laser_{n:04d}.jpg")
            if not os.path.exists(page):
                continue
            with self.lock:
                if self.closing:
                    return
                self.status[n] = "processing"
                self._remove_pages(n)
            try:
                with open(os.path.join(self.path, "process_log.jsonl"), "a") as log:
                    process.process_shot(page, laser if os.path.exists(laser) else None,
                                         self.pages, self.args, cfg, _Capture(log, self.info, n))
                with self.lock:
                    if self.status.get(n) == "processing":
                        self.status[n] = "done"
            except Exception as e:  # noqa
                with self.lock:
                    self.status[n] = "error"
                    self.info[n] = {"error": str(e)}

    def busy(self):
        with self.lock:
            left = sum(s in ("queued", "processing") for s in self.status.values())
            out = [f"processing {left} shot(s)"] if left else []
            if self.pdf["state"] == "running":
                out.append("making the PDF or sending it to Zotero")
            if self.read_proc is not None and self.read_proc.poll() is None:
                out.append("the reading aid (it can go on later from the same page)")
            return out

    def close(self):
        """Let the page being processed finish, so no shot is left half done; the rest wait for next time."""
        with self.lock:
            self.closing = True
        end_group(self.pdf_proc)
        end_group(self.read_proc)
        t0 = time.time()
        while "processing" in list(self.status.values()) and time.time() - t0 < 60:
            time.sleep(0.05)

    # PDF
    # The reading aid: hours of work, so it runs beside everything else and can stop and go on
    def start_reading(self, model):
        import readaid
        if self.read_proc is not None and self.read_proc.poll() is None:
            raise RuntimeError("the reading aid is already running")
        if any(s in ("queued", "processing") for s in self.status.values()):
            raise RuntimeError("some pages are still being processed; try again shortly")
        full, _ = readaid.find_model(model)
        self.read_note = "Starting"
        proc = self.read_proc = osdep.popen(
            [sys.executable, os.path.join(HERE, "readaid.py"), self.path, "--model", full],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, stoppable=True)

        def follow():
            for ln in proc.stdout:
                if ln.strip():
                    self.read_note = ln.strip()
            proc.wait()
        threading.Thread(target=follow, daemon=True).start()

    def stop_reading(self):
        if self.read_proc is not None and self.read_proc.poll() is None:
            self.read_note = "Stopping"
            osdep.ask_stop(self.read_proc)

    def reading(self):
        import readaid
        running = self.read_proc is not None and self.read_proc.poll() is None
        if time.time() - self.read_seen[0] > 3 or running != self.read_seen[1]:
            self.read_seen = (time.time(), running, readaid.status(self.path))
        st = self.read_seen[2]
        return {"running": running, "note": self.read_note, "model": st["model"], "pages": st["pages"], "read": st["read"],
                "blank": st["blank"], "check": st["check"], "line": readaid.line(st),
                "exists": os.path.exists(self.reading_path())}

    def reading_path(self):
        return os.path.join(self.path, os.path.basename(self.path) + ".vlm.txt")

    def build_pdf(self, engine, lang, device="auto", pdfa=True):
        if self.pdf["state"] == "running":
            return
        if any(s in ("queued", "processing") for s in self.status.values()):
            self.pdf = {"state": "error", "message": "Some pages are still being processed; try again shortly."}
            return
        cmd = [sys.executable, os.path.join(HERE, "ocr.py"), self.path, "--engine", engine]
        if not pdfa:
            cmd.append("--no-pdfa")
        if engine == "kraken":
            cmd += ["--device", device]
            shutil.rmtree(os.path.join(self.path, "alto"), ignore_errors=True)  # redo after page changes
        else:
            cmd += ["--lang", lang]
        self.pdf = {"state": "running", "message": "Running " + engine}

        def run():
            r = self.pdf_proc = osdep.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            lines = "".join(r.communicate()).strip().splitlines()
            keep = [ln for ln in lines if ln.startswith(("PDF/A check", "note:", "wrote"))] or lines[-3:]
            key = None
            if r.returncode == 0:
                self.pdf = {"state": "running", "message": "Checking the page numbers and looking for a table of contents"}
                try:
                    import toc
                    it = toc.queue(self.pdf_path(), "copy", lang=lang)
                    key = it and it["key"]
                    keep.append(toc.found(it))
                except Exception as e:  # noqa
                    keep.append(f"The page numbers and contents could not be checked ({e}).")
            self.pdf = {"state": "done" if r.returncode == 0 else "error", "message": " ".join(keep), "toc": key}
        threading.Thread(target=run, daemon=True).start()

    def send_to_zotero(self):
        if self.pdf["state"] == "running":
            return
        self.pdf = {"state": "running", "message": "Sending to Zotero"}

        def run():
            import zotero_send
            try:
                self.pdf = {"state": "done", "message": zotero_send.send(self.path)}
            except Exception as e:  # noqa
                self.pdf = {"state": "error", "message": str(e)}
        threading.Thread(target=run, daemon=True).start()

    def pdf_path(self):
        return os.path.join(self.path, os.path.basename(self.path) + ".pdf")

    def state(self):
        with self.lock:
            shots = []
            for n in self.shot_numbers():
                inf = self.info.get(n, {})
                shots.append({"n": n, "status": self.status.get(n, "queued"), "pages": self.page_files(n),
                              "error": inf.get("error") or inf.get("laser_error"),
                              "flattened_by": inf.get("flattened_by"),
                              "fingers": bool(inf.get("fingers_removed"))})
            pdf = dict(self.pdf)
            pdf["exists"] = os.path.exists(self.pdf_path())
            meta = refs.load(self.path)
            return {"book": os.path.basename(self.path), "shots": shots, "retake": self.retake, "reading": self.reading(),
                    "dropped": self.dropped_numbers(), "pdf": pdf, "meta": meta,
                    "labels": dict(refs.labels(self.path, meta))}

    def thumb(self, name, folder, width=360):
        src = os.path.join(folder, name)
        if not os.path.isfile(src):
            return None
        dst = os.path.join(self.thumbs, f"{os.path.basename(folder)}_{name}_{int(os.path.getmtime(src))}.jpg")
        if not os.path.exists(dst):
            img = cv2.imread(src, cv2.IMREAD_REDUCED_COLOR_4)
            if img is None:
                return None
            img = cv2.resize(img, (width, max(1, int(img.shape[0] * width / img.shape[1]))),
                             interpolation=cv2.INTER_AREA)
            cv2.imwrite(dst, img, [cv2.IMWRITE_JPEG_QUALITY, 80])
        with open(dst, "rb") as f:
            return f.read()


class _Capture:
    """File-like log that also keeps the last result for the page."""

    def __init__(self, log, info, n):
        self.log, self.info, self.n = log, info, n

    def write(self, s):
        self.log.write(s)
        try:
            self.info[self.n] = json.loads(s)
        except ValueError:
            pass

    def flush(self):
        self.log.flush()


# ---------- library clean-up and models (run in the background) -------------

class Job:
    """One background command whose output lines the page shows."""

    def __init__(self):
        self.proc = None
        self.lines = []
        self.state = "idle"
        self.title = ""

    def start(self, title, cmd, stoppable=False):
        if self.state == "running":
            raise RuntimeError("a job is already running")
        self.title, self.lines, self.state = title, [], "running"

        def run():
            try:
                self.proc = osdep.popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, bufsize=1, stoppable=stoppable)
                for line in self.proc.stdout:
                    self.lines.append(line.rstrip())
                    del self.lines[:-400]
                rc = self.proc.wait()
                self.state = "done" if rc == 0 else ("stopped" if rc < 0 or rc == 143 else "error")
            except Exception as e:  # noqa
                self.lines.append(str(e))
                self.state = "error"
        threading.Thread(target=run, daemon=True).start()

    def stop(self):
        if self.proc and self.state == "running":
            osdep.ask_stop(self.proc)

    def view(self):
        return {"state": self.state, "title": self.title, "lines": self.lines[-200:]}


def library_command(o):
    cmd = [sys.executable, os.path.join(HERE, "zotero_clean.py"), os.path.expanduser(o["source"])]
    if o.get("dry_run"):
        cmd.append("--dry-run")
    if o.get("mode") == "replace":   # also for a check, which then shows what replacing would skip
        cmd += ["--replace", "--backup", os.path.expanduser(o["backup"])]
    elif not o.get("dry_run"):
        cmd += ["--out", os.path.expanduser(o["out"])]
    for flag in ("force", "fingers", "include_annotated"):
        if o.get(flag):
            cmd.append("--" + flag.replace("_", "-"))
    cmd += ["--colour", o.get("colour", "grey"), "--engine", o.get("engine", "tesseract"),
            "--lang", o.get("lang", "eng"), "--device", o.get("device", "auto")]
    return cmd


# ---------- web server -------------------------------------------------------

PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>czurscan</title>
<style>
:root{color-scheme:light dark;--b:#8884;--a:#2b6cb0}
body{font:15px system-ui,sans-serif;margin:0}
nav{display:flex;gap:4px;padding:8px 12px;border-bottom:1px solid var(--b)}
nav button.on{background:var(--a);color:#fff;border-color:var(--a)}
.tab{display:none}.tab.on{display:block}
#scan.on{display:flex;height:calc(100vh - 52px)}
#left{flex:0 0 46%;padding:12px;display:flex;flex-direction:column;gap:10px;border-right:1px solid var(--b);overflow:auto}
#live{width:100%;background:#000;border-radius:6px;object-fit:contain;max-height:62vh;min-height:120px}
#right{flex:1;overflow:auto;padding:12px}
button{font:inherit;padding:6px 12px;border-radius:6px;border:1px solid var(--b);background:transparent;cursor:pointer}
button:disabled{opacity:.45;cursor:default}button.primary{background:var(--a);color:#fff;border-color:var(--a)}#cap{font-size:18px;padding:12px}
input,select{font:inherit;padding:4px}
#banner{padding:8px;border-radius:6px;background:#d97706;color:#fff;display:none}
.shot{border:1px solid var(--b);border-radius:8px;padding:8px;margin-bottom:10px}
.shot.error{border-color:#c53030}.shot.retake{outline:3px solid #d97706}
.pages{display:flex;gap:6px;margin:6px 0}.pages img{width:180px;border:1px solid var(--b);background:#fff}
.meta{font-size:13px;opacity:.75}.row{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:4px 0}
.pad{padding:12px;max-width:900px}pre{background:#8881;padding:8px;border-radius:6px;max-height:50vh;overflow:auto;white-space:pre-wrap}
table{border-collapse:collapse}td,th{border-bottom:1px solid var(--b);padding:4px 8px;text-align:left}
.toc{display:flex;gap:16px;padding:0 12px 12px;align-items:flex-start}.toc>div:first-child{flex:1 1 640px;min-width:0}
#tocpic{flex:0 1 440px;position:sticky;top:8px}#tocpic img{width:100%;border:1px solid var(--b);background:#fff}
#tocrows td{padding:3px 5px;vertical-align:top}#tocrows input[type=number]{width:3.6em}#tocrows .t{width:100%;box-sizing:border-box;min-width:220px}
#tocstrip{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:8px}#tocstrip figure{margin:0;position:relative}#tocstrip .pic{position:relative}
#tocstrip .box{position:absolute;outline:3px solid #d97706;border-radius:2px}
.w{border:1px solid var(--b);border-radius:8px;padding:8px;margin:8px 0}.w.cur{outline:3px solid var(--a)}.w img{max-width:min(100%,560px);display:block;margin-bottom:6px;background:#fff}
.w.done{opacity:.65}.w button.on{background:var(--a);color:#fff;border-color:var(--a)}.w mark{background:#d9770655;color:inherit;border-radius:3px;padding:0 3px}
.sure{font-size:12px;border-radius:4px;padding:1px 6px;white-space:nowrap;border:1px solid var(--b)}.sure.high{background:#2f855a;color:#fff}.sure.check{background:#b45309;color:#fff}.sure.low{background:#c53030;color:#fff}
#tocrows tr.off .t{opacity:.55}
</style></head><body>
<nav><button data-t="scan" class="on">Scan</button><button data-t="export">Export</button><button data-t="words">Check text</button><button data-t="contents">Review</button><button data-t="library">Library clean-up</button><button data-t="models">Models</button><button id="quit" style="margin-left:auto">Quit czurscan</button></nav>

<div id="scan" class="tab on">
 <div id="left">
  <div id="openbox">
   <div class="row"><b>Open a book</b></div>
   <div class="row">Folder <input id="bookdir" size="34"></div>
   <div class="row">Scanner <select id="scanner"><option value="shine">Shine Ultra</option><option value="aura">Aura</option><option value="fake">Fake camera (test folder)</option><option value="none">No scanner, just open the book</option></select>
     <select id="device"></select> <button id="rescan" title="Look for scanners again">Refresh</button></div>
   <div class="row" id="otherrow" style="display:none">Path <input id="other" size="34" title="A video device such as /dev/video2, or for the fake camera a folder of page_*.jpg files"></div>
   <div class="meta" id="devnote"></div>
   <div class="row">Archive <input id="m_archive" size="22"> Shelfmark <input id="m_shelfmark" size="12"></div>
   <div class="row">Title <input id="m_title" size="34"></div>
   <div class="row">Numbering <select id="m_scheme"><option value="folio">folios (1r, 1v)</option><option value="page">pages</option><option value="none">none</option></select>
     starting at <input id="m_start" size="5" value="1r"> Zotero type <select id="m_item_type"><option>manuscript</option><option>book</option><option>document</option></select></div>
   <div class="row"><button class="primary" id="open">Open</button><span class="meta" id="openmsg"></span></div>
   <details><summary>Start from a PDF you already have</summary>
    <p class="meta">Makes the folder above as a new book from the PDF: page pictures and a copy of the PDF. Your PDF is only read. If it has no text, make the PDF again here to add it.</p>
    <div class="row">PDF <input id="frompdf" size="34" placeholder="~/Downloads/book.pdf"> <button id="fromgo">Make the book</button></div>
    <p class="meta" id="frommsg"></p></details>
   <details><summary>Start from a folder of photos</summary>
    <p class="meta">Makes the folder above as a new book from photos with any file names: JPEG, PNG, HEIC (iPhone), TIFF or WebP. Your photos are only read. Folders inside the folder are not included.</p>
    <div class="row">Photos <input id="phfolder" size="34" placeholder="~/Pictures/book"></div>
    <div class="row"><label>Order <select id="phorder"><option value="name">file names</option><option value="time">time taken</option></select></label>
     <label>Page height <input id="phmm" type="number" min="20" max="2000" style="width:5em"> mm</label> <button id="phgo">Make the book</button></div>
    <p class="meta">Page height is optional. It gives the PDF pages their true size.</p>
    <p class="meta" id="phmsg"></p></details>
  </div>
  <div id="livemsg" class="row" style="padding:10px;border:1px solid var(--b);border-radius:6px">The live view starts when you press Open.</div>
  <img id="live" alt="Live camera view" style="display:none">
  <button class="primary" id="cap" disabled title="Open a book first">Capture (Space or pedal)</button>
  <div id="banner"></div>
  <div class="meta" id="pedal"></div>
  <div>
    <div class="row"><b>Reading aid</b> <select id="vlmsel" title="Local models in Ollama"></select> <button id="read">Start reading</button></div>
    <div class="meta" id="readmsg"></div>
    <div class="row"><button id="goexport">Make the PDF or Word file</button><span class="meta">On the Export tab, when all pages are in.</span></div>
  </div>
 </div>
 <div id="right"><h3 id="title">No book open</h3><div class="meta" id="metaline"></div><div id="shots"></div><div id="dropped" class="meta"></div></div>
</div>

<div id="library" class="tab"><div class="pad">
 <h3>Clean up scanned PDFs and phone photos</h3>
 <p class="meta">PDFs that already have text, or that you have annotated, are skipped. If that cannot be checked, the original is never replaced; a copy is still made, with a warning. Each page is found, straightened, cleaned and read again, and a new PDF/A is made with the same title, author, page labels, bookmarks and links. A link that cannot be placed for certain is left out and listed in clean_left_out.csv. For a PDF without bookmarks, a table of contents is prepared for you to review on the Review tab, and the printed page numbers are checked for missing, doubled or misplaced pages.</p>
 <div class="row">Source folder <input id="src" size="40" value="~/Zotero/storage"></div>
 <div class="row"><label><input type="radio" name="mode" value="copy" checked> Write cleaned copies to</label> <input id="out" size="30" value="~/zotero-cleaned"></div>
 <div class="row"><label><input type="radio" name="mode" value="replace"> Replace the originals, keeping a copy of each in</label> <input id="backup" size="30" value="~/zotero-originals"></div>
 <div class="row"><label><input type="checkbox" id="force"> also redo PDFs that have text</label>
   <label><input type="checkbox" id="fingers"> remove fingers in photos</label>
   <select id="lcolour"><option value="grey">grey</option><option value="colour">colour</option><option value="bw">black and white</option></select>
   <select id="lengine"><option value="tesseract">Tesseract</option><option value="kraken">Kraken, CATMuS-Print</option></select>
   <input id="llang" value="eng" size="8"></div>
 <div class="row"><button id="check">Check first (changes nothing)</button><button class="primary" id="clean">Clean</button><button id="stop">Stop</button></div>
 <p class="meta" id="libnote"></p>
 <pre id="liblog"></pre>
</div></div>

<div id="contents" class="tab">
 <div class="pad" style="padding-bottom:0"><h3>Ready for review</h3>
 <p class="meta">Cleaned PDFs and new scans. <b>Page warnings</b>: printed page numbers that do not join up, so a page may be missing, doubled or out of order. They change nothing. <b>Contents</b>: for PDFs without bookmarks, a table of contents. The entries come from the printed contents page or from headings in the text. Nothing is put into a PDF until you press Save, and the pictures and text of its pages stay as they are.</p>
 <table id="toclist"></table><p class="meta" id="tocnote"></p></div>
 <div class="toc" id="tocedit" style="display:none"><div>
  <h3 id="tocname"></h3>
  <div id="tocwarn"></div>
  <h4>Table of contents</h4><p class="meta" id="tochow"></p>
  <table id="tocrows"></table>
  <div class="row"><button id="tocadd">Add an entry</button><button id="tocall">Tick all</button><button id="tocnone">Untick all</button></div>
  <div id="toclinks"></div>
  <div class="row"><button class="primary" id="tocsave">Save to the PDF</button><button id="tocagain">Look again</button><button id="tocclose">Close</button><span class="meta" id="tocmsg"></span></div>
 </div><div id="tocpic"><p class="meta" id="tocpicmsg">Press Look on a line to see its page.</p><img id="tocimg" alt="" style="display:none"><div id="tocstrip"></div>
  <div class="row"><button id="tocprev">Page before</button><button id="tocnext">Page after</button><button id="tocuse">Use this page</button></div></div></div>
</div>

<div id="export" class="tab"><div class="pad">
 <p class="meta" id="xbook"></p>
 <h3>1. PDF</h3>
 <p class="meta">A searchable PDF of all pages. Make it first: the Word file is made from its text.</p>
 <div class="row">
  <select id="engine"><option value="tesseract">Tesseract (fast)</option><option value="kraken">Kraken, CATMuS-Print (early modern)</option></select>
  <label>Languages <input id="lang" value="eng" size="8" title="Tesseract languages, e.g. eng+lat"></label>
  <select id="pdev"><option value="auto">GPU if attached</option><option value="cpu">CPU</option></select>
  <label><input type="checkbox" id="pdfa" checked> PDF/A</label>
 </div>
 <div class="row"><button class="primary" id="build">Make PDF</button><button id="zot">Send to Zotero</button><span class="meta">Zotero must be open; the item goes into the collection selected there.</span></div>
 <p class="meta" id="pdfmsg"></p>
 <h3>2. Check the text (optional)</h3>
 <div class="row"><span id="xopen"></span><button id="gocheck">Check text</button></div>
 <h3>3. Word file</h3>
 <p class="meta">Running text, headings, italics, linked notes and the original page numbers, and a second file that lists every place to check. Words you have not decided are highlighted.</p>
 <div class="row"><label>Undecided words: <select id="xuse"><option value="aid">reading aid's</option><option value="pdf">PDF's</option></select></label>
  <label>Underlining: <select id="xunder"><option value="auto">italics if typewritten</option><option value="italics">means italics</option><option value="ignore">ignore</option></select></label>
  <label>Languages for the spelling list <input id="xlang" value="eng" size="8"></label></div>
 <div class="row"><button class="primary" id="xmake">Make the Word file</button></div>
 <p class="meta" id="xmsg"></p>
</div></div>

<div id="words" class="tab"><div class="pad">
 <h3>Check the doubtful words</h3>
 <p class="meta">Compares the text in the PDF (Tesseract or Kraken) with the reading aid, word by word, for the book that is open on the Scan tab. You decide every difference; nothing is chosen for you. Words that both readings got wrong in the same way cannot be found like this.</p>
 <div class="row"><button class="primary" id="wcompare">Compare the readings</button><button id="wapply">Put the corrections into the PDF</button><button id="wexport">Make the Word file</button><label><input type="checkbox" id="wmarks"> also punctuation</label></div>
 <p class="meta" id="wmsg"></p>
 <div id="wbox" style="display:none">
  <div class="row"><button id="wprev">Page before</button><select id="wpage"></select><button id="wnext">Page after</button><button id="wopen">Next page with open places</button></div>
  <div class="row"><span class="meta">All open places on this page:</span> <button id="walla">keep the PDF text</button><button id="wallb">take the reading aid</button></div>
  <p class="meta">Keys: 1 PDF text, 2 reading aid, 3 type it, 0 undo, arrows up and down.</p>
  <div id="wlist"></div>
 </div>
</div></div>

<div id="models" class="tab"><div class="pad">
 <h3>Local models</h3>
 <p class="meta">Everything runs on this computer. The two models below come with the installers; otherwise they are downloaded once.</p>
 <table id="mtable"></table>
 <p id="hw" class="meta"></p>
 <h4>Kraken, for early modern print</h4>
 <p class="meta">A second OCR program, better with long s, ligatures and early type. It is large (about 1 GB, more with an NVIDIA card), so it is downloaded only when you want it. After that it works offline.</p>
 <div class="row"><button id="getkraken">Install Kraken</button></div>
 <h4>Optional reading aid</h4>
 <p class="meta">A local vision-language model through Ollama writes a separate transcription for hard pages; start it on the Scan tab. It can guess words that are not on the page, so it never goes into the PDF's search layer.</p>
 <div class="row"><input id="vlmname" size="16"><button id="pull">Download with Ollama</button></div>
 <pre id="mlog"></pre>
</div></div>

<script>
const H={'X-Requested-With':'scan'};const esc=s=>String(s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');const $=id=>document.getElementById(id);
async function post(u,b){const r=await fetch(u,{method:'POST',headers:{...H,'Content-Type':'application/json'},body:JSON.stringify(b||{})});return r.json();}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>{document.querySelectorAll('nav button,.tab').forEach(x=>x.classList.remove('on'));b.classList.add('on');$(b.dataset.t).classList.add('on');});
let stopped=false;
async function quit(force){
  let r;try{r=await post('/api/quit',{force});}catch(e){r={error:'czurscan is not answering; it may have stopped already.'};}
  if(r.busy){if(confirm('czurscan is still busy: '+r.busy.join(', ')+'. Quit anyway and stop this work?'))quit(true);return;}
  if(r.error){alert(r.error);return;}
  stopped=true;document.body.innerHTML='<div class="pad"><h3>czurscan has stopped</h3><p>You can close this tab. Start czurscan again from the applications menu.</p></div>';
}
$('quit').onclick=()=>quit(false);
const cap=$('cap');
let capturing=false;
async function capture(){if(cap.disabled||capturing)return;capturing=true;cap.disabled=true;try{const r=await post('/api/capture');if(r.error)alert('No picture taken: '+r.error);}finally{capturing=false;refresh();}}
cap.onclick=capture;
document.addEventListener('keydown',e=>{if(e.code==='Space'&&$('scan').classList.contains('on')&&!['INPUT','SELECT','TEXTAREA'].includes(document.activeElement.tagName)){e.preventDefault();capture();}});
const MF=['archive','shelfmark','title','scheme','start','item_type'];
const edited=new Set();   // only what you filled in is saved, so reopening a book keeps its own details
MF.forEach(f=>$('m_'+f).addEventListener('input',()=>edited.add(f)));
$('m_scheme').onchange=()=>{edited.add('scheme');edited.add('start');$('m_start').value=$('m_scheme').value==='folio'?'1r':'1';};
$('open').onclick=async()=>{$('openmsg').textContent='Opening...';const meta={};MF.forEach(f=>{if(edited.has(f))meta[f]=$('m_'+f).value;});const r=await post('/api/open',{book:$('bookdir').value,scanner:$('scanner').value,device:$('device').value==='other'?$('other').value.trim():$('device').value,meta});$('openmsg').textContent=r.error?'Not opened.':'';openError=r.error||'';last='';refresh();};
$('build').onclick=()=>post('/api/pdf',{engine:$('engine').value,lang:$('lang').value,device:$('pdev').value,pdfa:$('pdfa').checked}).then(refresh);
$('read').onclick=()=>post('/api/reading/'+(reading?'stop':'start'),{model:$('vlmsel').value}).then(r=>{readErr=r.error||'';last='';refresh();});
$('zot').onclick=()=>post('/api/zotero').then(refresh);
let found=[],foundKey=null,lastScan=0;
function pickDevice(){
  const v=$('device').value,c=found.find(x=>x.id===v);
  if(c&&c.kind)$('scanner').value=c.kind;
  $('otherrow').style.display=v==='other'?'':'none';
  $('devnote').textContent=!found.length?'No CZUR scanner found. Check its cable and power, and that it is switched on.'
    :(c&&!c.kind?'czurscan does not know this model. Choose the scanner type yourself; it may not work.'
    :(!v?'More than one scanner is connected. Choose one.':''));
}
async function scan(){
  lastScan=Date.now();
  const r=await (await fetch('/api/scanners')).json(),key=JSON.stringify(r);
  if(key===foundKey)return;
  const old=$('device').value;foundKey=key;found=r;
  $('device').innerHTML=(r.length===1?'':'<option value="">'+(r.length?'Choose a scanner':'No scanner found')+'</option>')
    +r.map(c=>`<option value="${esc(c.id)}">${esc(c.name)}, ${esc(c.node)}</option>`).join('')+'<option value="other">Other path or test folder...</option>';
  if(old==='other'||r.some(c=>c.id===old))$('device').value=old;
  pickDevice();
}
$('device').onchange=pickDevice;$('rescan').onclick=()=>{foundKey=null;scan();};
$('scanner').onchange=()=>{const c=found.find(x=>x.id===$('device').value);
  if($('scanner').value==='none'){$('otherrow').style.display='none';return;}
  if($('scanner').value==='fake'||(c&&c.kind&&c.kind!==$('scanner').value)){const o=found.find(x=>x.kind===$('scanner').value);$('device').value=o?o.id:'other';}
  $('otherrow').style.display=$('device').value==='other'?'':'none';};
function fixLabel(stem,cur){const v=prompt('Label for this page (e.g. 12r). Counting carries on from it. Leave empty to undo a correction.',cur);if(v===null)return;post('/api/label',{stem,label:v.trim()}).then(()=>{last='';refresh();});}
function lib(dry){const mode=document.querySelector('input[name=mode]:checked').value;
  if(!dry&&mode==='replace'&&!confirm('Close Zotero first. Each original is copied to the backup folder before it is replaced. Go ahead?'))return;
  post('/api/library',{dry_run:dry,source:$('src').value,mode,out:$('out').value,backup:$('backup').value,force:$('force').checked,fingers:$('fingers').checked,colour:$('lcolour').value,engine:$('lengine').value,lang:$('llang').value}).then(r=>{$('libnote').textContent=r.error||'';});}
$('check').onclick=()=>lib(true);$('clean').onclick=()=>lib(false);$('stop').onclick=()=>post('/api/library/stop');
$('pull').onclick=()=>post('/api/models/pull',{name:$('vlmname').value}).then(r=>{$('mlog').textContent=r.error||'';});
function act(a,n){post('/api/'+a+'/'+n).then(refresh);}
$('getkraken').onclick=()=>post('/api/models/get-kraken').then(r=>{$('mlog').textContent=r.error||'';});
function getModel(n){post('/api/models/get/'+n).then(r=>{$('mlog').textContent=r.error||'';});}
let T=null,tocRow=null,tocPage=0,tocDirty=false;
const mk=(t,p,...k)=>{const e=Object.assign(document.createElement(t),p||{});e.append(...k);return e;};
const pageName=i=>'page '+(i+1)+(T.labels&&T.labels[i]&&T.labels[i]!==String(i+1)?' ('+T.labels[i]+')':'');
async function tocList(){
  const l=await (await fetch('/api/toc')).json(),t=$('toclist');t.innerHTML='';
  if(!l.length){t.append(mk('tr',{},mk('td',{className:'meta',textContent:'Nothing to review.'})));return;}
  for(const i of l){
    const open=mk('button',{textContent:'Review',disabled:!i.there,onclick:()=>tocOpen(i.key)});
    const drop=mk('button',{textContent:'Remove from list',title:'The PDF is not changed',onclick:()=>post('/api/toc/'+i.key+'/dismiss').then(r=>{$('tocnote').textContent=r.error||'';if(T&&T.key===i.key)tocHide();tocList();})});
    t.append(mk('tr',{},mk('td',{textContent:i.name,title:i.pdf}),mk('td',{},mk('span',{className:'sure '+(i.warnings?'check':'high'),textContent:i.warnings?i.warnings+' page warning'+(i.warnings>1?'s':''):'no page warnings'})),
      mk('td',{className:'meta',textContent:(i.entries?i.entries+' contents entries':'no contents found')+(i.links?', '+i.links+' web links':'')}),
      mk('td',{className:'meta',textContent:!i.there?'the PDF is gone':i.saved?'saved '+i.saved:'ready for review'}),mk('td',{},open,' ',drop)));
  }
}
function tocHide(){T=null;tocDirty=false;$('tocedit').style.display='none';}
async function tocOpen(key){
  if(tocDirty&&!confirm('Your changes are not saved in the PDF. Leave them?'))return;
  const r=await (await fetch('/api/toc/'+key)).json();if(r.error){$('tocnote').textContent=r.error;return;}
  T=r;tocDirty=false;tocRow=null;$('tocedit').style.display='';$('tocname').textContent=r.pdf.split(/[\\/]/).pop();$('tocmsg').textContent='';
  $('tochow').textContent=r.has_bookmarks?'This PDF keeps the bookmarks it already had. Only web links can be added.':r.how==='contents page'?'Read from the printed contents page ('+r.contents_pages.map(pageName).join(', ')+'). Its lines become clickable too. Compare it with the picture.':r.how==='headings'?'There is no readable contents page, so these are lines that look like headings.':'No contents page or headings were found. You can add entries yourself.';
  const box=$('tocrows');box.innerHTML='<tr><th></th><th>Title</th><th>Level</th><th>PDF page</th><th></th><th></th></tr>';
  r.entries.forEach((e,i)=>box.append(tocLine({...e,i})));
  for(const b of ['tocadd','tocall','tocnone'])$(b).style.display=r.has_bookmarks?'none':'';
  box.style.display=r.has_bookmarks?'none':'';
  const W=$('tocwarn');W.innerHTML='';const ws=r.warnings||[];
  W.append(mk('h4',{textContent:'Page numbers'}),mk('p',{className:'meta',textContent:(ws.length?'Look at the pages before you scan anything again. ':'No warnings. ')+(r.numbering?r.numbering[0].toUpperCase()+r.numbering.slice(1)+'.':'')}));
  const row=w=>mk('div',{className:'row'},mk('span',{className:'sure '+{high:'low',check:'check',low:''}[w.sure],textContent:{high:'very likely',check:'look',low:'hint'}[w.sure]}),mk('span',{textContent:w.text[0].toUpperCase()+w.text.slice(1),style:'flex:1 1 300px'}),mk('button',{textContent:'Show pages',onclick:()=>tocShow(w)}));
  ws.filter(w=>w.sure!=='low').forEach(w=>W.append(row(w)));
  const low=ws.filter(w=>w.sure==='low');if(low.length)W.append(mk('details',{},mk('summary',{className:'meta',textContent:low.length+' weak hint'+(low.length>1?'s':'')+', mostly misread numbers'}),...low.map(row)));
  const L=$('toclinks');L.innerHTML='';
  if(r.links.length){L.append(mk('h4',{textContent:'Web addresses and DOIs in the text'}),mk('p',{className:'meta',textContent:'Well formed, but not opened or checked. Read them against the page before you tick them.'}));
    r.links.forEach((l,i)=>L.append(mk('div',{className:'row'},mk('input',{type:'checkbox',checked:l.on,className:'lk',value:i,onchange:()=>{tocDirty=true;}}),mk('span',{className:'sure '+l.sure,textContent:l.sure,title:l.why}),mk('span',{textContent:l.uri,style:'overflow-wrap:anywhere'}),mk('button',{textContent:'Look',onclick:()=>{tocRow=null;tocLook(l.page);}}))));}
  tocLook(r.contents_pages.length?r.contents_pages[0]:r.entries.length&&r.entries[0].page!==null?r.entries[0].page:0);
}
function tocLine(e){
  const on=mk('input',{type:'checkbox',checked:e.on,title:'Ticked entries are saved'}),t=mk('input',{className:'t',value:e.title}),
    lv=mk('input',{type:'number',min:1,max:6,value:e.level}),pg=mk('input',{type:'number',min:1,max:T.pages,value:e.page===null?'':e.page+1});
  t.style.marginLeft=(e.level-1)*18+'px';t.style.width='calc(100% - '+(e.level-1)*18+'px)';
  const tr=mk('tr',{className:e.on?'':'off'}),ch=()=>{tocDirty=true;tr.className=on.checked?'':'off';const l=Math.max(1,Math.min(6,+lv.value||1));t.style.marginLeft=(l-1)*18+'px';t.style.width='calc(100% - '+(l-1)*18+'px)';};
  for(const x of [on,t,lv,pg])x.oninput=ch;
  const look=()=>{tocRow=tr;if(pg.value)tocLook(pg.value-1);else $('tocpicmsg').textContent='This entry has no page yet. Leaf to its page and press Use this page.';};
  pg.onchange=look;
  tr.append(mk('td',{},on),mk('td',{style:'width:100%'},t,mk('div',{className:'meta',textContent:(e.number?'printed number '+e.number+'; ':'')+e.why})),mk('td',{},lv),mk('td',{},pg),mk('td',{},mk('span',{className:'sure '+e.sure,textContent:e.sure})),
    mk('td',{style:'white-space:nowrap'},mk('button',{textContent:'Look',onclick:look}),' ',mk('button',{textContent:'Delete',onclick:()=>{tocDirty=true;if(tocRow===tr)tocRow=null;tr.remove();}})));
  tr.get=()=>({i:e.i,on:on.checked,title:t.value,level:+lv.value||1,page:pg.value?pg.value-1:null});tr.set=(p)=>{pg.value=p+1;on.checked=true;ch();};tr.tick=v=>{on.checked=v;ch();};tr.level=()=>+lv.value||1;
  return tr;
}
function tocShow(w){
  $('tocimg').style.display='none';$('tocstrip').innerHTML='';$('tocpicmsg').textContent=w.text[0].toUpperCase()+w.text.slice(1);
  for(const i of w.show){const pic=mk('div',{className:'pic'},mk('img',{src:'/toc/'+T.key+'/'+i+'.jpg?'+T.sha256.slice(0,8),alt:'PDF page '+(i+1)})),b=w.boxes&&w.boxes[i],s=T.sizes&&T.sizes[i];
    if(b&&s)pic.append(mk('div',{className:'box',style:`left:${100*(b[0]-10)/s[0]}%;top:${100*(b[1]-10)/s[1]}%;width:${100*(b[2]-b[0]+20)/s[0]}%;height:${100*(b[3]-b[1]+20)/s[1]}%`}));
    $('tocstrip').append(mk('figure',{},pic,mk('figcaption',{className:'meta',textContent:'PDF '+pageName(i)})));}
  if(w.show.length){tocPage=w.show[0];}
}
function tocLook(i){if(!T||i<0||i>=T.pages)return;tocPage=i;$('tocstrip').innerHTML='';$('tocimg').src='/toc/'+T.key+'/'+i+'.jpg?'+T.sha256.slice(0,8);$('tocimg').style.display='';
  $('tocpicmsg').textContent='PDF '+pageName(i)+(tocRow&&tocRow.isConnected?', for: '+tocRow.get().title:'');}
$('tocprev').onclick=()=>tocLook(tocPage-1);$('tocnext').onclick=()=>tocLook(tocPage+1);
$('tocuse').onclick=()=>{if(tocRow&&tocRow.isConnected){tocRow.set(tocPage);tocLook(tocPage);}else $('tocpicmsg').textContent='Press Look on an entry first, then choose its page.';};
const tocTrs=()=>[...$('tocrows').querySelectorAll('tr')].filter(r=>r.get);
$('tocadd').onclick=()=>{const tr=tocLine({i:null,on:true,title:'',level:tocRow&&tocRow.isConnected?tocRow.level():1,page:tocPage,sure:'high',why:'added by you',number:null});if(tocRow&&tocRow.isConnected)tocRow.after(tr);else $('tocrows').append(tr);tocRow=tr;tocDirty=true;tr.querySelector('.t').focus();};
$('tocall').onclick=()=>tocTrs().forEach(r=>{if(r.get().page!==null)r.tick(true);});$('tocnone').onclick=()=>tocTrs().forEach(r=>r.tick(false));
$('tocclose').onclick=()=>{if(!tocDirty||confirm('Your changes are not saved in the PDF. Leave them?'))tocHide();};
$('tocagain').onclick=async()=>{if(tocDirty&&!confirm('This drops your changes. Go ahead?'))return;$('tocmsg').textContent='Looking...';const k=T.key,r=await post('/api/toc/'+k+'/again');tocDirty=false;if(r.error){$('tocmsg').textContent=r.error;return;}if(r.none){tocHide();$('tocnote').textContent='No contents page, headings or page warnings were found.';}else await tocOpen(k);tocList();};
$('tocsave').onclick=async()=>{
  if(T.mode==='replace'&&!confirm('This changes a PDF in place. Close Zotero first. The PDF as it is now is copied to the backup folder before it is changed. Go ahead?'))return;
  $('tocsave').disabled=true;$('tocmsg').textContent='Saving and checking...';
  try{const k=T.key,r=await post('/api/toc/'+k+'/save',{entries:T.has_bookmarks?[]:tocTrs().map(r=>r.get()),links:[...document.querySelectorAll('.lk')].filter(x=>x.checked).map(x=>+x.value)});
    if(r.error){$('tocmsg').textContent='Not saved: '+r.error;return;}
    tocDirty=false;await tocOpen(k);$('tocmsg').textContent='Saved: '+r.entries+' entries and '+r.links+' web links. The pages were checked and are unchanged.'+(r.backup?' Backup: '+r.backup:'');tocList();
  }finally{$('tocsave').disabled=false;}};
document.querySelector('nav button[data-t=contents]').addEventListener('click',tocList);
let W=null,wAt=0,wCur=0;
const wShown=()=>W.items.map((it,k)=>[it,k]).filter(([it])=>$('wmarks').checked||it.kind!=='marks');
async function wLoad(page,keep){
  const r=await (await fetch('/api/words?page='+(page===undefined?wAt:page))).json();
  if(r.error||!r.ready){W=null;$('wbox').style.display='none';$('wmsg').textContent=r.error||'Not compared yet. The PDF and the reading aid must be finished, or the reading aid at least begun.';return;}
  const same=W&&W.page===r.page;W=r;wAt=r.page;if(!same||!keep)wCur=0;wDraw();
}
function wTotals(){const t=W.totals;$('wmsg').textContent=`${t.compared} of ${t.pages} pages compared: ${t.same} words are the same in both, ${t.words} places differ and ${t.marks} more only in punctuation or spacing. Open: ${$('wmarks').checked?t.open:t.open_words}.`+(t.applied?` In the PDF since ${t.applied.when}: ${t.applied.changes} corrections.`:'')+(t.lost?` ${t.lost} earlier decisions no longer have a place; they are kept in the check folder.`:'');}
function wDraw(){
  $('wbox').style.display='';wTotals();
  $('wpage').innerHTML=W.pages.map((p,i)=>`<option value="${i}">page ${i+1}: ${p[2]?(p[0]+($('wmarks').checked?p[1]:0))+' open':'not read'}</option>`).join('');$('wpage').value=W.page;
  const L=$('wlist'),v=wShown();L.innerHTML='';
  if(W.note)L.append(mk('p',{className:'meta',textContent:'This page: '+W.note+'.'}));
  if(!v.length)L.append(mk('p',{textContent:W.read?'Nothing to decide on this page.':'This page has no second reading yet.'}));
  v.forEach(([it,k],n)=>{
    const say=(c,t)=>wChoose(k,c,t),show=t=>t===''?'(nothing)':t,inp=mk('input',{value:it.choice==='typed'?it.text:'',size:Math.max(16,Math.min(50,it.b.length+4)),placeholder:'type what is there',onkeydown:e=>{if(e.key==='Enter'){e.preventDefault();e.stopPropagation();e.target.blur();if(e.target.value.trim())say('typed',e.target.value);}}});
    const B=(l,c,t,on)=>mk('button',{textContent:l,className:on?'on':'',onclick:()=>{wCur=n;say(c,t);}});
    const card=mk('div',{className:'w'+(it.choice?' done':'')+(n===wCur?' cur':''),onclick:()=>{if(wCur!==n){wCur=n;wMark();}}},
      mk('img',{loading:'lazy',alt:'The place on the page',src:`/words/${W.page}/${k}.jpg?${encodeURIComponent(W.made)}`}),
      mk('div',{className:'meta'},'\u2026 '+it.before+' ',mk('mark',{textContent:it.choice?show(it.choice==='a'?it.a:it.choice==='b'?it.b:it.text):'?'}),' '+it.after+' \u2026'),
      mk('div',{className:'row'},B('1  PDF: '+show(it.a),'a',null,it.choice==='a'),B('2  Reading aid: '+show(it.b),'b',null,it.choice==='b'),inp,B('Use what I typed','typed0',null,it.choice==='typed'&&it.text!==''),B('Nothing is there','typed','',it.choice==='typed'&&it.text===''),it.choice?B('Undo',null,null,false):''));
    card.querySelectorAll('button')[2].onclick=()=>{wCur=n;if(inp.value.trim())say('typed',inp.value);else inp.focus();};
    L.append(card);});
}
function wMark(){const c=[...document.querySelectorAll('#wlist .w')];c.forEach((x,i)=>x.classList.toggle('cur',i===wCur));if(c[wCur])c[wCur].scrollIntoView({block:'center'});}
async function wChoose(k,choice,text){
  const r=await post('/api/words/choose',{page:W.page,k,choice,text});if(r.error){$('wmsg').textContent=r.error;return;}
  const n=wShown().length;if(choice&&wCur<n-1)wCur++;await wLoad(W.page,true);wMark();
}
$('wmarks').onchange=()=>{if(W){wCur=0;wDraw();}};$('wpage').onchange=()=>wLoad(+$('wpage').value);
$('wprev').onclick=()=>wLoad(Math.max(0,W.page-1));$('wnext').onclick=()=>wLoad(W.page+1);
$('wopen').onclick=()=>{const o=i=>W.pages[i][0]+($('wmarks').checked?W.pages[i][1]:0),n=W.pages.length;for(let d=1;d<=n;d++){const i=(W.page+d)%n;if(o(i)){wLoad(i);return;}}$('wmsg').textContent='No open places are left.';};
const wAll=c=>{const o=W.items.filter(i=>!i.choice).length;if(o&&confirm((c==='a'?'Keep the text of the PDF':'Take the reading aid')+' for all '+o+' open places on this page, without looking at each?'))post('/api/words/page',{page:W.page,choice:c}).then(()=>wLoad(W.page,true));};
$('walla').onclick=()=>wAll('a');$('wallb').onclick=()=>wAll('b');
$('wcompare').onclick=async()=>{$('wmsg').textContent='Comparing...';const r=await post('/api/words/compare');if(r.error){$('wmsg').textContent=r.error[0].toUpperCase()+r.error.slice(1)+'.';return;}wLoad(0);};
$('wapply').onclick=async()=>{$('wapply').disabled=true;$('wmsg').textContent='Putting them in and checking...';try{const r=await post('/api/words/apply');if(!r.error)await wLoad(wAt,true);$('wmsg').textContent=r.error?'Not saved: '+r.error+'.':`Corrections now in the PDF's text: ${r.changes}, on ${r.pages} page${r.pages===1?'':'s'}. The pictures are unchanged. ${r.open} places are still open and keep the text they had. The PDF from before is kept in the book's check folder.`;}finally{$('wapply').disabled=false;}};
let xTimer=0,xBusy=false,hasBook=false;
async function xLook(){
  const r=await (await fetch('/api/word')).json(),j=r.job;clearTimeout(xTimer);
  const busy=j.state==='running';xBusy=busy;$('xmake').disabled=busy||!hasBook;$('fromgo').disabled=$('phgo').disabled=busy;
  if(j.kind==='book'){$('frommsg').textContent=busy?j.message+'...':j.state==='error'?j.message:j.state==='done'?`${j.result.pages} pages are ready. `+(j.result.text?'Press Open with "No scanner".':'The PDF has no text: press Open with "No scanner", then make the PDF.'):'';}
  if(j.kind==='photos')$('phmsg').textContent=busy?j.message+'...':j.state==='error'?j.message:j.state==='done'?j.result.note+' Now press Open with "No scanner".':'';
  const L=r.last,m=$('xmsg');m.textContent='';
  if(j.kind==='word'&&j.here&&j.state!=='done')m.textContent=busy?j.message+'...':j.message;
  else if(L){m.append(mk('a',{href:'/word/text',textContent:L.text}),' and ',mk('a',{href:'/word/report',textContent:L.report}),` (${L.made}): ${L.words} words, ${L.notes} notes. To check: ${L.open} undecided words, ${L.notes_check} note numbers, ${L.italics_check} italics, ${L.headings_check} headings.`+(L.typed?' Underlining was taken as italics.':'')+' Both are in the book folder.');}
  if(busy)xTimer=setTimeout(xLook,1000);
}
$('xmake').onclick=async()=>{const r=await post('/api/word/start',{use:$('xuse').value,underline:$('xunder').value,lang:$('xlang').value.trim()});if(r.error){$('xmsg').textContent=r.error[0].toUpperCase()+r.error.slice(1)+'.';return;}xLook();};
$('fromgo').onclick=async()=>{const r=await post('/api/from-pdf',{pdf:$('frompdf').value.trim(),book:$('bookdir').value.trim()});if(r.error){$('frommsg').textContent=r.error[0].toUpperCase()+r.error.slice(1)+'.';return;}$('scanner').value='none';$('scanner').dispatchEvent(new Event('change'));xLook();};
$('phgo').onclick=async()=>{const r=await post('/api/from-photos',{folder:$('phfolder').value.trim(),book:$('bookdir').value.trim(),order:$('phorder').value,height:$('phmm').value});if(r.error){$('phmsg').textContent=r.error[0].toUpperCase()+r.error.slice(1)+'.';return;}$('scanner').value='none';$('scanner').dispatchEvent(new Event('change'));xLook();};
const go=t=>document.querySelector('nav button[data-t='+t+']').click();
$('goexport').onclick=$('wexport').onclick=()=>go('export');$('gocheck').onclick=()=>go('words');
async function xOpen(){
  const r=await (await fetch('/api/words')).json();
  $('xopen').textContent=r.error?'':!r.ready?'Not checked yet. This needs the PDF and the reading aid (Scan tab).':r.totals.open_words?r.totals.open_words+' word'+(r.totals.open_words>1?'s are':' is')+' still undecided.':'No undecided words are left.';
}
$('lang').addEventListener('input',()=>{if(!$('xlang').dataset.set)$('xlang').value=$('lang').value;});$('xlang').addEventListener('input',()=>{$('xlang').dataset.set=1;});
document.querySelector('nav button[data-t=words]').addEventListener('click',()=>wLoad(undefined,true));
document.querySelector('nav button[data-t=export]').addEventListener('click',()=>{xOpen();xLook();});
document.addEventListener('keydown',e=>{
  if(!W||!$('words').classList.contains('on')||e.ctrlKey||e.altKey||e.metaKey||['INPUT','SELECT','TEXTAREA'].includes(document.activeElement.tagName)&&document.activeElement.type!=='checkbox')return;
  const v=wShown();if(!v.length)return;const k=v[Math.min(wCur,v.length-1)][1];
  if(e.key==='1')wChoose(k,'a');else if(e.key==='2')wChoose(k,'b');else if(e.key==='0')wChoose(k,null);
  else if(e.key==='3')document.querySelectorAll('#wlist .w')[wCur].querySelector('input').focus();
  else if(e.key==='ArrowDown'&&wCur<v.length-1){wCur++;wMark();}else if(e.key==='ArrowUp'&&wCur>0){wCur--;wMark();}else return;
  e.preventDefault();});
let tocJob='',pdfWas='';
let reading=false,readErr='';
let last='',streaming=false,openError='';
async function refresh(){
  if(stopped) return;
  const s=await (await fetch('/api/state')).json();
  if(stopped) return;
  if(!$('bookdir').value) $('bookdir').value=s.default_book;
  const lg=s.job; const logtxt=(lg.title?lg.title+' ('+lg.state+')\n':'')+lg.lines.join('\n');
  if(lg.title.startsWith('Library')){ if($('liblog').textContent!==logtxt){$('liblog').textContent=logtxt;$('liblog').scrollTop=1e9;} }
  else if(lg.title){ $('mlog').textContent=logtxt; }
  $('mtable').innerHTML='<tr><th>Model</th><th>Used for</th><th>Size</th><th>Memory</th><th>Licence</th><th></th></tr>'+s.models.map(m=>`<tr><td>${m.name}</td><td>${m.used_for}</td><td>${m.size}</td><td>${m.memory}</td><td>${m.licence}</td><td>${m.present?'downloaded':`<button onclick="getModel('${m.name}')">Download</button>`}</td></tr>`).join('');
  if(tocJob!==lg.state+logtxt.length){tocJob=lg.state+logtxt.length;if($('contents').classList.contains('on'))tocList();}
  const hw=s.hardware; $('getkraken').disabled=hw.kraken||!hw.kraken_possible||s.job.state==='running';$('getkraken').textContent=hw.kraken?'Kraken is installed':hw.kraken_possible?'Install Kraken':'Not available for Macs with an Intel processor'; $('hw').textContent='NVIDIA card: '+(hw.nvidia||'none attached, so models run on the CPU')+'. ONNX Runtime: '+(hw.onnx_providers.join(', ')||'not installed')+'. Kraken: '+(hw.kraken?'installed':'not installed')+'. Ollama models: '+(hw.ollama?hw.ollama.join(', ')||'none yet':'Ollama not installed')+'.';
  if(!$('vlmname').value) $('vlmname').value=s.vlm_model;
  const vm=(hw.ollama||[]).filter(m=>!/embed/.test(m)),vk=vm.join();if($('vlmsel').dataset.k!==vk){const o=$('vlmsel').value||s.vlm_model;$('vlmsel').dataset.k=vk;$('vlmsel').innerHTML=vm.map(m=>`<option>${esc(m)}</option>`).join('')||'<option value="">no model yet (see Models)</option>';if(vm.includes(o))$('vlmsel').value=o;}
  const b=s.book; $('openbox').style.display=b?'none':'block';
  if(s.camera&&!streaming){$('live').src='/stream.mjpg';$('live').style.display='';streaming=true;}
  const lm=s.camera?s.camera_note:b?'This book was opened without a scanner. To scan more pages, quit czurscan and open the book with one.':(openError?'The camera did not open: '+openError:'The live view starts when you press Open.');
  $('livemsg').textContent=lm;$('livemsg').style.display=lm?'':'none';
  cap.disabled=capturing||!s.camera;cap.title=s.camera?'':b?'No scanner':'Open a book first';
  hasBook=!!b;$('build').disabled=$('zot').disabled=!b;$('xmake').disabled=xBusy||!b;$('xbook').textContent=b?'Book: '+b.book:'Open a book on the Scan tab first.';
  if(!b){$('title').textContent='No book open';if(Date.now()-lastScan>3000)scan();return;}
  const key=JSON.stringify(b)+s.pedal; if(key===last) return; last=key;
  $('title').textContent=b.book+' \u2013 '+b.shots.length+' shots';
  const L=Object.values(b.labels);const mm=b.meta;$('metaline').textContent=[mm.archive,mm.shelfmark,mm.title].filter(x=>x).join(', ')+(L.length&&mm.scheme!=='none'?(' \u00b7 '+(mm.scheme==='folio'?'ff. ':'pp. ')+L[0]+'\u2013'+L[L.length-1]):'');
  const bn=$('banner');
  if(b.retake!==null){bn.style.display='block';bn.innerHTML='The next shot replaces shot '+b.retake+'. <button onclick="post(\'/api/cancel-retake\').then(refresh)">Cancel</button>';}
  else bn.style.display='none';
  $('pedal').textContent='Pedal: '+s.pedal;
  const box=$('shots'); box.innerHTML='';
  for(const sh of [...b.shots].reverse()){
    const d=document.createElement('div');
    d.className='shot'+(sh.status==='error'?' error':'')+(b.retake===sh.n?' retake':'');
    const imgs=sh.pages.length?sh.pages.map(p=>{const st=p.replace(/\.\w+$/,'');const lb=b.labels[st]||'';const fixed=b.meta.overrides&&b.meta.overrides[st]?' (corrected)':'';return `<figure style="margin:0"><a href="/pages/${p}" target="_blank"><img loading="lazy" src="/thumb/pages/${p}"></a><figcaption class="meta">${esc(lb)}${fixed} <button onclick="fixLabel('${st}',${esc(JSON.stringify(lb))})">Fix label</button></figcaption></figure>`;}).join(''):`<img src="/thumb/raw/page_${String(sh.n).padStart(4,'0')}.jpg">`;
    const notes=[sh.status, sh.flattened_by?'flattened by '+sh.flattened_by:'', sh.fingers?'fingers removed':'', sh.error?'problem: '+sh.error:''].filter(x=>x).join(' \u00b7 ');
    d.innerHTML=`<div class="row"><b>Shot ${sh.n}</b><span class="meta">${esc(notes)}</span></div><div class="pages">${imgs}</div>
      <div class="row"><button onclick="act('retake',${sh.n})">Redo shot</button><button onclick="act('reprocess',${sh.n})">Process again</button><button onclick="act('drop',${sh.n})">Drop</button></div>`;
    box.appendChild(d);
  }
  $('dropped').innerHTML=b.dropped.length?'Dropped: '+b.dropped.map(n=>`${n} <button onclick="act('restore',${n})">Restore</button>`).join(' '):'';
  const rd=b.reading;reading=rd.running;$('read').textContent=rd.running?'Stop reading':rd.read+rd.blank>0&&rd.read+rd.blank<rd.pages?'Go on reading':'Start reading';
  $('readmsg').innerHTML=esc(readErr?readErr[0].toUpperCase()+readErr.slice(1)+'.':rd.running?rd.line+' with '+(rd.model||'the model')+'. Last: '+rd.note:rd.model?(/not |Stopped|Not /.test(rd.note)?rd.note:rd.line+' with '+rd.model+'.'):'A local vision model writes a second transcription. It takes minutes per page, saves each page, and can be stopped at any time. It can guess words, so it never goes into the PDF.')+(rd.exists?' <a href="/reading.txt" target="_blank">Open the text</a>':'');
  const p=b.pdf; if(pdfWas!==p.state){pdfWas=p.state;if($('export').classList.contains('on'))xOpen();} $('pdfmsg').innerHTML=esc(p.message||'')+(p.exists&&p.state!=='running'?' <a href="/book.pdf" target="_blank">Open PDF</a>':'')+(p.toc&&p.state!=='running'?` <button onclick="document.querySelector('nav button[data-t=contents]').click();tocOpen('${p.toc}')">Review</button>`:'');
}
setInterval(refresh,1000); refresh();
</script></body></html>"""


class App:
    def __init__(self, process_args):
        self.book = None
        self.cam = None
        self.process_args = process_args
        self.job = Job()
        self.lock = threading.Lock()
        self._hw = (0.0, None)
        self.capturing = 0

    def hardware(self):
        import models
        if time.time() - self._hw[0] > 20 or self.job.state == "running":
            self._hw = (time.time(), models.gpu_info())
        return self._hw[1]

    def busy(self):
        """What would be interrupted by quitting now."""
        out = ["taking a picture"] if self.capturing else []
        if self.book:
            out += self.book.busy()
        if self.job.state == "running":
            out.append(self.job.title)
        if "wordout" in sys.modules and sys.modules["wordout"].JOB["state"] == "running":
            out.append({"word": "making a Word file", "photos": "making a book from photos"}.get(sys.modules["wordout"].JOB["kind"], "making a book from a PDF"))
        if "doubt" in sys.modules and getattr(sys.modules["doubt"], "BUSY", False):
            out.append("putting corrections into the PDF")
        if "toc" in sys.modules and sys.modules["toc"].SAVING.locked():
            out.append("saving a table of contents")
        return out

    def close(self):
        end_group(self.job.proc)
        if "readaid" in sys.modules:
            end_group(sys.modules["readaid"].SERVER)
        if self.cam:
            self.cam.close()
        if self.book:
            self.book.close()

    def on_shot(self, page, laser):
        n = self.book.add_shot(page, laser)
        print(f"shot {n} saved", flush=True)

    def open(self, book_dir, scanner, device=None, size="4608x3456", pedal=True, exposure=None):
        with self.lock:
            if self.cam is not None or self.book is not None:
                raise RuntimeError("a book is already open; restart czurscan to switch")
            if scanner == "none":
                if not os.path.isdir(os.path.join(os.path.expanduser(book_dir), "pages")):
                    raise RuntimeError("there is no scanned book in " + book_dir)
                self.book = Book(os.path.expanduser(book_dir), self.process_args)
                return
            if scanner != "fake":
                import czur_xu   # finds the scanner by its USB identity, never just the first camera
                scanner, device = czur_xu.resolve(scanner or "auto", device)
            self.book = Book(os.path.expanduser(book_dir), self.process_args)
            try:
                if scanner == "shine":
                    self.cam = ShineCamera(device, size, pedal, self.on_shot)
                elif scanner == "aura":
                    self.cam = AuraCamera(device, exposure, self.on_shot)
                elif scanner == "fake":
                    self.cam = FakeCamera(os.path.expanduser(device or os.path.join(HERE, "tests", "out", "raw")),
                                          self.on_shot)
                else:
                    raise RuntimeError("unknown scanner " + str(scanner))
            except Exception:
                self.book.close()
                self.book = None   # so the page shows the form again and another try is possible
                raise

    def state(self):
        import models
        return {"book": self.book.state() if self.book else None, "camera": self.cam is not None,
                "pedal": self.cam.pedal_note if self.cam else "",
                "camera_note": self.cam.note() if hasattr(self.cam, "note") else "", "job": self.job.view(),
                "models": models.status(), "hardware": self.hardware(), "vlm_model": models.OLLAMA_MODEL,
                "default_book": os.path.expanduser("~/scans/" + time.strftime("%Y-%m-%d"))}


def make_handler(app, local_only):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _host_ok(self):
            if not local_only:
                return True
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return host in ("localhost", "127.0.0.1", "[::1]")

        def _send(self, code, body, ctype="application/json", name=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            if name:
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "host"})
            p = urlparse(self.path).path
            book = app.book
            if p == "/":
                return self._send(200, PAGE, "text/html; charset=utf-8")
            if p == "/api/scanners":
                import czur_xu
                return self._send(200, czur_xu.scanners())
            if p == "/api/state":
                return self._send(200, app.state())
            if p == "/api/word":
                import wordout
                return self._send(200, {"job": {**wordout.JOB, "here": book is not None and wordout.JOB["book"] == book.path},
                                        "last": wordout.last(book.path) if book else None})
            if p in ("/word/text", "/word/report") and book is not None:
                import wordout
                got = wordout.last(book.path)
                if not got:
                    return self._send(404, {"error": "none"})
                name = got[p.rsplit("/", 1)[1]]
                with open(os.path.join(book.path, name), "rb") as f:
                    data = f.read()
                return self._send(200, data, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", name)
            if p == "/api/words":
                if book is None:
                    return self._send(200, {"error": "Open a book on the Scan tab first."})
                import doubt
                m = re.search(r"page=(\d+)", self.path)
                return self._send(200, doubt.view(book.path, int(m.group(1)) if m else 0))
            m = re.match(r"^/words/(\d+)/(\d+)\.jpg$", p)
            if m and book is not None:
                import doubt
                data = doubt.crop(book.path, int(m.group(1)), int(m.group(2)))
                return self._send(200, data, "image/jpeg") if data else self._send(404, {"error": "none"})
            if p == "/api/toc":
                import toc
                return self._send(200, toc.listing())
            m = re.match(r"^/api/toc/([0-9a-f]{16})$", p)
            if m:
                import toc
                try:
                    return self._send(200, toc.load(m.group(1)))
                except toc.CannotSave as e:
                    return self._send(404, {"error": str(e)})
            m = re.match(r"^/toc/([0-9a-f]{16})/(\d{1,5})\.jpg$", p)
            if m:
                import toc
                try:
                    data = toc.page_picture(m.group(1), int(m.group(2)))
                except toc.CannotSave:
                    data = None
                return self._send(200, data, "image/jpeg") if data else self._send(404, {"error": "none"})
            if p == "/stream.mjpg" and app.cam is not None:
                return self._stream()
            if book is not None:
                m = re.match(r"^/thumb/(pages|raw)/([\w.-]+)$", p)
                if m:
                    folder = book.pages if m.group(1) == "pages" else book.raw
                    data = book.thumb(m.group(2), folder)
                    return self._send(200, data, "image/jpeg") if data else self._send(404, {"error": "none"})
                m = re.match(r"^/pages/(\d+_\d+\.(jpg|png))$", p)
                if m and os.path.isfile(os.path.join(book.pages, m.group(1))):
                    with open(os.path.join(book.pages, m.group(1)), "rb") as f:
                        return self._send(200, f.read(), "image/png" if m.group(2) == "png" else "image/jpeg")
                if p == "/reading.txt" and os.path.isfile(book.reading_path()):
                    with open(book.reading_path(), "rb") as f:
                        return self._send(200, f.read(), "text/plain; charset=utf-8")
                if p == "/book.pdf" and os.path.isfile(book.pdf_path()):
                    with open(book.pdf_path(), "rb") as f:
                        return self._send(200, f.read(), "application/pdf")
            return self._send(404, {"error": "not found"})

        def _stream(self):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                while True:
                    jp = app.cam.preview()
                    if jp:
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(jp)).encode() + b"\r\n\r\n" + jp + b"\r\n")
                    time.sleep(0.2)
            except ConnectionError:
                pass

        def do_POST(self):
            # A custom header can't be sent by another website's form, so this blocks cross-site posts.
            if not self._host_ok() or self.headers.get("X-Requested-With") != "scan":
                return self._send(403, {"error": "forbidden"})
            n_len = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n_len) or b"{}") if n_len else {}
            p = urlparse(self.path).path
            book = app.book
            try:
                if p == "/api/quit":
                    busy = app.busy()
                    if busy and body.get("force") is not True:
                        return self._send(409, {"busy": busy})
                    self._send(200, {"ok": True})
                    # shutdown() waits for the server loop, so it cannot run in that loop's way
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return None
                if p == "/api/from-pdf":
                    import wordout
                    src, dst = str(body.get("pdf") or ""), str(body.get("book") or "")
                    if not src or not dst:
                        return self._send(400, {"error": "give the PDF and a new folder"})
                    try:
                        wordout.start("book", os.path.abspath(os.path.expanduser(dst)), lambda say: wordout.from_pdf(src, dst, say))
                    except wordout.CannotExport as e:
                        return self._send(409, {"error": str(e)})
                    return self._send(200, {"ok": True})
                if p == "/api/from-photos":
                    import wordout
                    src, dst = str(body.get("folder") or ""), str(body.get("book") or "")
                    if not src or not dst:
                        return self._send(400, {"error": "give the folder of photos and a new folder for the book"})
                    order = "time" if body.get("order") == "time" else "name"
                    try:
                        height = float(body.get("height") or 0)
                    except ValueError:
                        height = -1
                    if height and not 20 <= height <= 2000:
                        return self._send(400, {"error": "the page height must be between 20 and 2000 mm"})

                    def work(say):
                        try:
                            res = photos.make_book(src, dst, order, height, say)
                        except photos.CannotImport as e:
                            raise wordout.CannotExport(str(e)) from None
                        return {**res, "note": photos.notes(res)}
                    try:
                        wordout.start("photos", os.path.abspath(os.path.expanduser(dst)), work)
                    except wordout.CannotExport as e:
                        return self._send(409, {"error": str(e)})
                    return self._send(200, {"ok": True})
                if p == "/api/open":
                    app.open(body.get("book") or app.state()["default_book"], body.get("scanner"),
                             body.get("device") or None)
                    if body.get("meta"):
                        meta = refs.load(app.book.path)
                        meta.update({k: v for k, v in body["meta"].items() if k in refs.FIELDS and v})
                        refs.save(app.book.path, meta)
                    return self._send(200, {"ok": True})
                if p == "/api/library":
                    for k in ("source",):
                        if not body.get(k):
                            return self._send(400, {"error": "Give a source folder."})
                    app.job.start("Library " + ("check" if body.get("dry_run") else "clean-up"),
                                  library_command(body), stoppable=True)
                    return self._send(200, {"ok": True})
                m = re.match(r"^/api/toc/([0-9a-f]{16})/(save|dismiss|again)$", p)
                if m:
                    import toc
                    try:
                        if m.group(2) == "save":
                            return self._send(200, toc.save(m.group(1), body.get("entries") or [], body.get("links") or []))
                        if m.group(2) == "again":
                            return self._send(200, {"ok": True, "none": toc.again(m.group(1)) is None})
                        toc.dismiss(m.group(1))
                        return self._send(200, {"ok": True})
                    except toc.CannotSave as e:
                        return self._send(409, {"error": str(e)})
                if p == "/api/library/stop":
                    app.job.stop()
                    return self._send(200, {"ok": True})
                if p == "/api/models/get-kraken":
                    app.job.start("Kraken installation", [sys.executable, os.path.join(HERE, "models.py"), "get-kraken"])
                    return self._send(200, {"ok": True})
                m = re.match(r"^/api/models/get/(\w+)$", p)
                if m:
                    app.job.start("Model download: " + m.group(1),
                                  [sys.executable, os.path.join(HERE, "models.py"), "get", m.group(1)])
                    return self._send(200, {"ok": True})
                if p == "/api/models/pull":
                    name = body.get("name", "")
                    import readaid
                    if not re.match(r"^[\w.:/-]+$", name) or not shutil.which("ollama") or not readaid.ensure_server():
                        return self._send(400, {"error": "Ollama is not installed or not running, or the model name is not valid."})
                    app.job.start("Ollama download: " + name, ["ollama", "pull", name])
                    return self._send(200, {"ok": True})
                if book is None:
                    return self._send(400, {"error": "Open a book first."})
                if p == "/api/capture":
                    if app.cam is None:
                        return self._send(400, {"error": "The book was opened without a scanner."})
                    app.capturing += 1
                    try:
                        app.cam.capture()
                    finally:
                        app.capturing -= 1
                    return self._send(200, {"ok": True})
                if p == "/api/label":
                    meta = refs.load(book.path)
                    if body.get("label"):
                        meta["overrides"][body["stem"]] = body["label"]
                    else:
                        meta["overrides"].pop(body.get("stem"), None)
                    refs.save(book.path, meta)
                    return self._send(200, {"ok": True})
                if p == "/api/zotero":
                    book.send_to_zotero()
                    return self._send(200, {"ok": True})
                if p == "/api/cancel-retake":
                    book.retake = None
                    return self._send(200, {"ok": True})
                if p == "/api/word/start":
                    import wordout
                    if book.pdf["state"] == "running":
                        return self._send(409, {"error": "the PDF is being made; try again shortly"})
                    under = {"italics": True, "ignore": False}.get(body.get("underline"))
                    use = "pdf" if body.get("use") == "pdf" else "aid"
                    lang = body.get("lang") if re.fullmatch(r"[a-z_+]{0,60}", str(body.get("lang") or "")) else "eng"
                    where = book.path
                    try:
                        wordout.start("word", where, lambda say: wordout.export(where, use, under, lang or "", say))
                    except wordout.CannotExport as e:
                        return self._send(409, {"error": str(e)})
                    return self._send(200, {"ok": True})
                m = re.match(r"^/api/words/(compare|choose|page|apply)$", p)
                if m:
                    import doubt
                    if m.group(1) in ("compare", "apply") and book.pdf["state"] == "running":
                        return self._send(409, {"error": "the PDF is being made; try again shortly"})
                    try:
                        if m.group(1) == "compare":
                            return self._send(200, doubt.totals(doubt.compare(book.path)))
                        if m.group(1) == "apply":
                            return self._send(200, doubt.apply(book.path))
                        if m.group(1) == "page":
                            return self._send(200, doubt.choose_page(book.path, int(body["page"]), body.get("choice")))
                        return self._send(200, doubt.choose(book.path, int(body["page"]), int(body["k"]), body.get("choice"), body.get("text")))
                    except doubt.CannotCheck as e:
                        return self._send(409, {"error": str(e)})
                if p == "/api/reading/start":
                    book.start_reading(body.get("model") or "")
                    return self._send(200, {"ok": True})
                if p == "/api/reading/stop":
                    book.stop_reading()
                    return self._send(200, {"ok": True})
                if p == "/api/pdf":
                    book.build_pdf(body.get("engine", "tesseract"), body.get("lang", "eng"),
                                   body.get("device", "auto"), body.get("pdfa", True))
                    return self._send(200, {"ok": True})
                m = re.match(r"^/api/(retake|drop|reprocess|restore)/(\d+)$", p)
                if m:
                    n = int(m.group(2))
                    if m.group(1) == "retake":
                        book.retake = n
                    elif m.group(1) == "drop":
                        book.drop(n)
                    elif m.group(1) == "restore":
                        book.restore(n)
                    else:
                        book.queue(n)
                    return self._send(200, {"ok": True})
            except Exception as e:  # noqa
                return self._send(500, {"error": str(e)})
            return self._send(404, {"error": "not found"})

    return Handler


def open_browser(url):
    """Open the page; the browser gets no share of our output, which may be the log file."""
    osdep.popen([sys.executable, "-m", "webbrowser", url], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _interrupt(*_):
    raise KeyboardInterrupt


class Server(ThreadingHTTPServer):
    allow_reuse_address = not osdep.WINDOWS   # on Windows it would let two programs share one port


DEFAULT_PORT = 8765
PORT_TRIES = 100


def running_czurscan(port):
    """True if the program on this port is czurscan (and not some other service)."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/api/state", timeout=5) as r:
            state = json.loads(r.read(1 << 20))
        return isinstance(state, dict) and {"camera", "default_book", "vlm_model"} <= state.keys()
    except (OSError, ValueError, http.client.HTTPException):
        return False


def bind_server(host, port, handler, join_running):
    """Return (server, None), or (None, port) of a czurscan that is already running.

    An explicit port is used as given. Otherwise the server binds the first free port
    from DEFAULT_PORT up; binding itself is the test, so nothing can take it in between.
    """
    ports = [port] if port is not None else range(DEFAULT_PORT, DEFAULT_PORT + PORT_TRIES)
    for p in ports:
        try:
            return Server((host, p), handler), None
        except OSError as e:
            if e.errno not in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", None), errno.EACCES):
                sys.exit(f"czurscan: cannot listen on {host}:{p}: {e.strerror or e}")
        if port is None and join_running and running_czurscan(p):
            return None, p
    if port is not None:
        sys.exit(f"czurscan: port {port} is already in use. Choose another, "
                 "or leave out --port to use the first free one.")
    sys.exit(f"czurscan: no free port between {ports[0]} and {ports[-1]}.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scanner", choices=["auto", "shine", "aura", "fake"],
                    help="open a scanner at start (or do it in the page); auto: the CZUR scanner that is connected")
    ap.add_argument("--book", help="book folder to open at start (raw/ and pages/ go inside)")
    ap.add_argument("--device", help="video node, e.g. /dev/video2 (default: found automatically); fake: a folder")
    ap.add_argument("--size", default="4608x3456", help="Shine Ultra MJPEG size")
    ap.add_argument("--no-pedal", dest="pedal", action="store_false")
    ap.add_argument("--exposure", type=int, help="Aura exposure 0..4000 (higher is darker)")
    ap.add_argument("--fake-dir", help="same as --device for --scanner fake")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int,
                    help=f"use exactly this port (default: the first free one from {DEFAULT_PORT} up)")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("process_args", nargs="*", help="options passed to process.py, after --, e.g. -- --colour grey")
    args = ap.parse_args()

    app = App(args.process_args)
    local_only = args.host in ("127.0.0.1", "localhost")
    url_host = "127.0.0.1" if local_only else "localhost"
    # A plain start while czurscan is already running shows that one; asking for a scanner,
    # book or other options starts a separate copy.
    plain = local_only and not (args.scanner or args.book or args.process_args)
    srv, running = bind_server(args.host, args.port, make_handler(app, local_only), plain)
    if srv is None:
        url = f"http://{url_host}:{running}"
        print(f"czurscan is already running at {url}", flush=True)
        if not args.no_browser:
            open_browser(url)
        return
    if args.scanner:
        try:
            app.open(args.book or app.state()["default_book"], args.scanner,
                     args.fake_dir or args.device, args.size, args.pedal, args.exposure)
        except Exception as e:  # noqa
            sys.exit(f"czurscan: cannot open the scanner: {e}")

    srv.daemon_threads = True
    url = f"http://{url_host}:{srv.server_address[1]}"
    print(f"czurscan is running at {url}  (Ctrl-C to stop)", flush=True)
    if not args.no_browser:
        open_browser(url)
    # Logging out or closing the terminal stops czurscan as cleanly as Ctrl-C or Quit does.
    signal.signal(signal.SIGTERM, _interrupt)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _interrupt)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        app.close()
        print("czurscan stopped", flush=True)


if __name__ == "__main__":
    main()
