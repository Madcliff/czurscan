"""Try a whole installation with a made-up book: scan, clean, OCR, contents, Word, replacing with a backup.

  python3 tests/release_check.py [--keep FOLDER] [--port N] [--serve]

Uses only its own temporary folder and a stand-in camera; no scanner, network or model download is needed.
--serve leaves czurscan open on the made-up book (for screenshots) until Enter is pressed.
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
bad = 0

BOOK = [
    ("The Clerk of Hollin Vale", "The clerk of the vale kept two books. In the first he wrote the names of the "
     "tenants and the rents they paid, and in the second he wrote whatever else seemed to him worth keeping. "),
    ("The Bridge and the Ford", "The bridge had been repaired eleven times before the great flood, and each repair "
     "was entered with its cost in timber, stone and beer. After the flood the travellers used the ford again. "),
    ("Letters from the Harbour", "Every letter from the harbour was opened at the long table and read aloud, for "
     "the captain wrote a difficult hand and three readers together made fewer mistakes than one. "),
    ("The Winter Accounts", "In winter the accounts were made up by candle light. The candles themselves were an "
     "expense, and the clerk noted them faithfully below the salt, the paper and the ink. "),
]


def ok(name, cond, extra=""):
    global bad
    bad += not cond
    print("ok  " if cond else "FAIL", name, str(extra)[:400], flush=True)


def make_pages():
    """The pages of the made-up book as pictures: (picture, printed text)."""
    from PIL import Image, ImageDraw, ImageFont

    def font(size, style=""):
        return ImageFont.truetype(os.path.join(APP, "fonts", f"DejaVuSerif{style}.ttf"), size)
    W, H = 1500, 2150

    def page(draw):
        im = Image.new("RGB", (W, H), (243, 238, 226))
        draw(ImageDraw.Draw(im))
        return im

    def centred(d, y, text, f):
        d.text(((W - d.textlength(text, font=f)) / 2, y), text, font=f, fill=(35, 30, 28))

    def title(d):
        centred(d, 560, "Annals of", font(64))
        centred(d, 680, "Hollin Vale", font(110, "-Bold"))
        centred(d, 900, "a made-up book for testing", font(44, "-Italic"))

    def contents(d):
        centred(d, 260, "Contents", font(64, "-Bold"))
        for i, (t, _) in enumerate(BOOK):
            y, f, no = 480 + i * 110, font(42), str(1 + 2 * i)
            d.text((180, y), t, font=f, fill=(35, 30, 28))
            x = 180 + d.textlength(t + " ", font=f)
            while x < 1240:
                d.text((x, y), ".", font=f, fill=(35, 30, 28))
                x += 24
            d.text((1320 - d.textlength(no, font=f), y), no, font=f, fill=(35, 30, 28))

    def body(chapter, first, no):
        def draw(d):
            f, y = font(38), 230
            if first:
                centred(d, 260, BOOK[chapter][0], font(56, "-Bold"))
                y = 460
            line = ""
            with open(os.path.join(HERE, "sample_text.txt"), encoding="utf-8") as src:   # Elizabeth Gaskell, Cranford (1853)
                prose = src.read().split()
            text = (BOOK[chapter][1] if first else "") + " ".join(prose[(no - 1) * 300:no * 300])
            for w in text.split():
                if d.textlength(line + w, font=f) > W - 360:
                    d.text((180, y), line, font=f, fill=(35, 30, 28))
                    line, y = "", y + 66
                    if y > H - 330:
                        break
                line += w + " "
            centred(d, H - 200, str(no), f)
        return draw
    out = [page(title), page(contents)]
    for c in range(len(BOOK)):
        out += [page(body(c, True, 2 * c + 1)), page(body(c, False, 2 * c + 2))]
    return out


def make_shots(folder):
    """Two pages per shot on a dark mat, a little crooked and unevenly lit, as a scanner sees them."""
    import cv2
    import numpy as np
    os.makedirs(folder)
    pages = [np.array(p)[:, :, ::-1] for p in make_pages()]
    n = 0
    for i in range(0, len(pages), 2):
        n += 1
        spread = np.concatenate([pages[i], pages[i + 1]], axis=1).astype(np.float32)
        x = np.arange(spread.shape[1])
        spread *= (1 - 0.4 * np.exp(-((x - spread.shape[1] / 2) / 45.0) ** 2))[None, :, None]
        mat = np.full((2700, 3600, 3), 24, np.float32)
        mat[275:275 + spread.shape[0], 300:300 + spread.shape[1]] = spread
        mat *= np.linspace(1.0, 0.82, 3600)[None, :, None]
        turn = cv2.getRotationMatrix2D((1800, 1350), 0.8 if n % 2 else -0.6, 1)
        shot = cv2.warpAffine(mat, turn, (3600, 2700), borderValue=(24, 24, 24)).clip(0, 255).astype(np.uint8)
        cv2.imwrite(os.path.join(folder, f"page_{n:04d}.jpg"), shot, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return n


class Web:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def __call__(self, path, body=None, raw=False):
        req = urllib.request.Request(self.base + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={"X-Requested-With": "scan", "Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=120) as r:
                data = r.read()
        except urllib.error.HTTPError as e:
            data = e.read()
        return data if raw else json.loads(data)

    def wait(self, test, seconds):
        t0, s = time.time(), None
        while time.time() - t0 < seconds:
            try:
                s = self("/api/state")
                if test(s):
                    return s
            except OSError:
                pass
            time.sleep(0.5)
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep")
    ap.add_argument("--port", type=int, help="default: a free one")
    ap.add_argument("--serve", action="store_true")
    ap.add_argument("--kraken", action="store_true", help="also install Kraken (about 1 GB, into the test folder) and read a page with it")
    a = ap.parse_args()
    if not a.port:
        with socket.socket() as k:
            k.bind(("127.0.0.1", 0))
            a.port = k.getsockname()[1]
    work = os.path.abspath(a.keep) if a.keep else tempfile.mkdtemp(prefix="czurscan-test-")
    os.makedirs(work, exist_ok=True)
    # Nothing of the user's is read or written: settings and state go into the test folder too.
    for k, d in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_STATE_HOME", "state"), ("XDG_DATA_HOME", "data"),
                 ("LOCALAPPDATA", "local")):
        os.environ[k] = os.path.join(work, d)
    os.environ["OLLAMA_MODELS"] = os.path.join(work, "ollama")
    sys.path.insert(0, APP)
    import osdep
    import models
    print("system:", sys.platform, "python", sys.version.split()[0], "bundled:", osdep.BUNDLED, "in", APP)

    for exe in ("tesseract", "pdftotext", "pdftoppm", "pdfinfo", "ocrmypdf"):
        where = shutil.which(exe) or ""
        ok(exe + " found" + (" inside the bundle" if osdep.BUNDLED else ""), where and (not osdep.BUNDLED or where.lower().startswith(sys.prefix.lower())), where)
    gs = next((w for w in map(shutil.which, ("gs", "gswin64c", "gswin32c")) if w), "")
    ok("ghostscript found", gs, gs)
    langs = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True).stdout.split()
    ok("tesseract languages", {"eng", "lat", "deu", "fra"} <= set(langs) or not osdep.BUNDLED, f"{len(langs)}")
    if osdep.BUNDLED:
        ok("models are in the bundle", all(models.path(n).startswith(APP) and models._check(models.path(n), models.REGISTRY[n]["hash"]) for n in models.REGISTRY))
        import readaid
        if shutil.which("ollama") and not readaid.answers():
            ok("the bundled Ollama starts", readaid.ensure_server() and readaid.installed() == {})
            osdep.end_group(readaid.SERVER)
            time.sleep(1)
            ok("and stops", not readaid.answers())

    shots = make_shots(os.path.join(work, "camera"))
    import cv2
    import learned_dewarp
    if os.path.exists(models.path("aadd")):
        img = cv2.imread(os.path.join(work, "camera", "page_0001.jpg"))
        ok("the flattening model runs", learned_dewarp.dewarp(img, models.path("aadd")).shape == img.shape)

    book = os.path.join(work, "Annals of Hollin Vale")
    log = open(os.path.join(work, "server.log"), "w")
    srv = osdep.popen([sys.executable, os.path.join(APP, "czurscan.py"), "--port", str(a.port), "--no-browser", "--scanner", "fake",
                       "--device", os.path.join(work, "camera"), "--book", book], stdout=log, stderr=log, stdin=subprocess.DEVNULL)
    web = Web(a.port)
    try:
        s = web.wait(lambda s: s["camera"], 90)
        ok("the app starts", s is not None and srv.poll() is None)
        if bad and (s is None or srv.poll() is not None):
            raise SystemExit(1)
        ok("the page is served", b"<title>czurscan" in web("/", raw=True))
        for _ in range(shots):
            web("/api/capture", {})
        s = web.wait(lambda s: len(s["book"]["shots"]) == shots and all(x["status"] in ("done", "error") for x in s["book"]["shots"]), 600)
        ok("every shot becomes two pages", s and all(x["status"] == "done" and len(x["pages"]) == 2 for x in s["book"]["shots"]),
           "" if not s else [(x["status"], len(x["pages"]), x["error"]) for x in s["book"]["shots"]])
        web("/api/pdf", {"engine": "tesseract", "lang": "eng"})
        time.sleep(1)
        s = web.wait(lambda s: s["book"]["pdf"]["state"] in ("done", "error"), 900)
        ok("the PDF is made", s and s["book"]["pdf"]["state"] == "done", s and s["book"]["pdf"]["message"])
        pdf = os.path.join(book, "Annals of Hollin Vale.pdf")
        text = subprocess.run(["pdftotext", pdf, "-"], capture_output=True, text=True).stdout
        flat = " ".join(text.split())
        ok("its text is right", "kept two books" in flat and "Letters from the Harbour" in flat and "candle light" in flat, len(flat))
        if not os.path.exists(pdf):
            print(s and s["book"]["pdf"]["message"])
            raise SystemExit(1)
        import pikepdf
        with pikepdf.open(pdf) as p:
            ok("it has every page and is PDF/A", len(p.pages) == 2 * shots and p.open_metadata().pdfa_status == "2B", p.open_metadata().pdfa_status)
        toc = web("/api/toc/" + s["book"]["pdf"]["toc"]) if s["book"]["pdf"].get("toc") else {}
        found = [e.get("title") for e in toc.get("entries", [])]
        ok("the contents page is understood", len(found) == len(BOOK) and all(t in f for (t, _), f in zip(BOOK, found)),   # OCR may add a stray mark
           found)
        web("/api/word/start", {})
        t0, w = time.time(), {}
        while time.time() - t0 < 300:
            w = web("/api/word")
            if w["job"]["state"] != "running" and (w["last"] or w["job"]["state"] == "error"):
                break
            time.sleep(1)
        ok("the Word file is made", w.get("last") and web("/word/text", raw=True)[:2] == b"PK", w.get("job"))

        # A second book from photos with a phone's names; page 3 of the camera's folder as HEIC.
        phone = os.path.join(work, "phone")
        os.makedirs(phone)
        shutil.copy(os.path.join(HERE, "sample.heic"), os.path.join(phone, "IMG_10.HEIC"))
        cv2.imwrite(os.path.join(phone, "IMG_9.png"), cv2.imread(os.path.join(work, "camera", "page_0002.jpg")))
        second = os.path.join(work, "From photos")
        r = web("/api/from-photos", {"folder": phone, "book": second, "height": 200})
        t0 = time.time()
        while time.time() - t0 < 120:
            w = web("/api/word")["job"]
            if w["state"] != "running":
                break
            time.sleep(0.5)
        ok("photos become a book, HEIC too", r.get("ok") and w["state"] == "done" and w["result"]["pages"] == 2, w)
        r = subprocess.run([sys.executable, os.path.join(APP, "process.py"), "run", second], capture_output=True, text=True)
        made = sorted(os.listdir(os.path.join(second, "pages")))
        ok("with two pages per photo", made == ["0001_1.jpg", "0001_2.jpg", "0002_1.jpg", "0002_2.jpg"], (made, (r.stdout + r.stderr)[-300:]))
        r = subprocess.run([sys.executable, os.path.join(APP, "ocr.py"), second], capture_output=True, text=True)
        text = subprocess.run(["pdftotext", os.path.join(second, "From photos.pdf"), "-"], capture_output=True, text=True).stdout
        spots = [" ".join(text.split()).find(t) for t in ("kept two books", "The Bridge and the Ford")]
        ok("in the right order, with text", 0 <= spots[0] < spots[1], (spots, (r.stdout + r.stderr)[-300:]))

        # Library: a copy, and a replacement with a verified backup, on PDFs of the raw shots.
        import img2pdf
        lib = os.path.join(work, "library")
        os.makedirs(lib)
        with open(os.path.join(lib, "scan é.pdf"), "wb") as f:
            f.write(img2pdf.convert([os.path.join(work, "camera", f"page_000{i}.jpg") for i in (2, 3)]))
        before = open(os.path.join(lib, "scan é.pdf"), "rb").read()

        def library(**kw):
            r = web("/api/library", {"source": lib, **kw})
            time.sleep(1)
            s = web.wait(lambda s: s["job"]["state"] != "running", 900)
            return r, s and s["job"]
        r, j = library(out=os.path.join(work, "cleaned"))
        ok("a cleaned copy is made", os.path.exists(os.path.join(work, "cleaned", "scan é.pdf")) and open(os.path.join(lib, "scan é.pdf"), "rb").read() == before, j and j["lines"][-3:])
        if osdep.running("zotero", "zotero-bin"):
            print("skip replacing: Zotero is open")
        else:
            r, j = library(mode="replace", backup=os.path.join(work, "backup"))
            bak = os.path.join(work, "backup", "scan é.pdf")
            ok("replacing keeps a true backup", os.path.exists(bak) and open(bak, "rb").read() == before
               and open(os.path.join(lib, "scan é.pdf"), "rb").read() != before, j and j["lines"][-3:])
        if a.kraken and models.KRAKEN_POSSIBLE:
            web("/api/models/get-kraken", {})
            time.sleep(1)
            s = web.wait(lambda s: s["job"]["state"] != "running", 2400)
            ok("Kraken can be installed", models.kraken_exe() and models.kraken_exe().startswith(work), s and s["job"]["lines"][-5:])
            one = os.path.join(work, "one")
            os.makedirs(os.path.join(one, "pages"))
            shutil.copy(os.path.join(book, "pages", "0002_2.jpg"), os.path.join(one, "pages"))
            r = subprocess.run([sys.executable, os.path.join(APP, "ocr.py"), one, "--engine", "kraken", "--device", "cpu"], capture_output=True, text=True)
            got = os.path.join(one, "one.txt")
            ok("Kraken reads a page", os.path.exists(got) and "Cranford" in open(got, encoding="utf-8").read(), (r.stdout + r.stderr)[-400:])
        if a.serve:
            input(f"czurscan is open at {web.base}; press Enter to stop ")
        web("/api/quit", {"force": True})
        try:
            srv.wait(60)
        except subprocess.TimeoutExpired:
            pass
        ok("Quit stops it", srv.poll() == 0, srv.poll())
    finally:
        osdep.end_group(srv)
        log.close()
        if bad:
            print(open(os.path.join(work, "server.log")).read()[-3000:])
    if not a.keep:
        shutil.rmtree(work, ignore_errors=True)
    print(f"{bad} FAILED" if bad else "all passed")
    sys.exit(bool(bad))


if __name__ == "__main__":
    main()
