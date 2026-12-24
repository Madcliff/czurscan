#!/usr/bin/env python3
"""Clean up scanned PDFs and phone-photo PDFs, e.g. the odd ones in a Zotero library.

For each PDF that has no usable text layer:
  1. render each page to an image (pdftoppm, 300 dpi by default)
  2. find the page in the picture without needing a dark mat: a four-cornered
     page in a phone photo is straightened (perspective), a scan's dark border is cut off
  3. flatten curved photo pages with the learned model if models/aadd_full.onnx is there
  4. split two-page spreads, deskew, remove fingers in the margins, even the lighting
  5. OCR (Tesseract via OCRmyPDF, or Kraken) and rebuild one PDF/A
  6. carry over the bookmarks, links, page labels, title and author; positions follow the page through
     every step above, and a link that cannot be placed for certain is left out and listed

Originals are never changed unless you ask for --replace.

  # safe default: cleaned copies go to a separate folder, same sub-folders and names
  python3 zotero_clean.py ~/Zotero/storage --out ~/zotero-cleaned
  python3 zotero_clean.py ~/Downloads/odd-pdfs --out ~/cleaned --dry-run

  # replace inside Zotero's storage, with a verified backup of every original (close Zotero first)
  python3 zotero_clean.py ~/Zotero/storage --replace --backup ~/zotero-originals

A PDF is skipped when it already has text on most pages (use --force to redo it),
when it carries annotations inside the file, or when Zotero holds annotations for it
(read from zotero.sqlite beside the storage folder), because cropping and straightening would move your highlights
(--include-annotated overrides both). If the text or annotations of a PDF cannot be checked,
--replace always skips it and says why. That includes PDFs outside Zotero's storage that Zotero links to; --out still makes a copy, with a warning. A report is written as clean_report.csv,
and every link or bookmark target that was left out is listed in clean_left_out.csv.

UNTESTED ON REAL ZOTERO FILES: tested on generated PDFs and a mock Zotero folder.
"""
import argparse
import csv
import glob
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
import warnings

import cv2
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import osdep  # noqa: E402
import process  # noqa: E402
import ocr  # noqa: E402
import models  # noqa: E402
import pdfnav  # noqa: E402


# ---------- checks -----------------------------------------------------------

class CannotCheck(Exception):
    """A safety check could not be made. The message is the plain reason; never read it as "nothing there"."""


def text_stats(pdf):
    """(pages, pages with real text) from pdftotext."""
    try:
        r = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", pdf, "-"],
                           capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        raise CannotCheck("reading its text took too long") from None
    except OSError as e:
        raise CannotCheck(f"its text could not be read ({e.strerror or e})") from None
    if r.returncode != 0:
        raise CannotCheck("its text could not be read (the PDF is damaged or locked with a password)")
    pages = r.stdout.decode("utf-8", "replace").split("\f")
    if pages and not pages[-1].strip():
        pages = pages[:-1]
    good = 0
    for p in pages:
        letters = sum(ch.isalpha() for ch in p)
        words = [w for w in p.split() if sum(c.isalpha() for c in w) >= 3]
        if letters >= 200 and len(words) >= 30:
            good += 1
    return len(pages), good


def has_text_layer(pdf, share=0.8):
    n, good = text_stats(pdf)
    return n > 0 and good >= share * n


def embedded_annotations(pdf):
    """True if the file holds annotations. Raises CannotCheck if that cannot be known."""
    import pikepdf
    try:
        with pikepdf.open(pdf) as p:
            found = False
            for page in p.pages:
                for a in page.obj.get("/Annots", None) or []:
                    if a.get("/Subtype") not in ("/Link", "/Widget", "/Popup"):
                        found = True
            # a repaired file may have lost its annotations in the repair
            repaired = any(re.search("damaged|reconstruct|recover", str(w), re.I) for w in p.get_warnings())
    except pikepdf.PasswordError:
        raise CannotCheck("the PDF is locked with a password") from None
    except Exception as e:  # noqa
        raise CannotCheck(f"the PDF could not be read ({type(e).__name__})") from None
    if repaired and not found:
        raise CannotCheck("the PDF is damaged, so its annotations may not all be readable")
    return found


def pikepdf_open(path):
    import pikepdf
    return pikepdf.open(path)


def will_be_lost(pdf):
    """What cleaning can already be seen to drop. Links in odd places are only known after cleaning."""
    try:
        return pdfnav.read(pdf).lost
    except Exception:  # noqa
        return [(None, "bookmarks and links", "they could not be read")]


def db_stamp(db):
    return [(os.stat(db + e).st_size, os.stat(db + e).st_mtime_ns) if os.path.exists(db + e) else None
            for e in ("", "-wal", "-journal")]


def zotero_annotated(db):
    """[(item key, link mode, path)] of the attachments that have Zotero annotations. Raises CannotCheck."""
    try:
        with tempfile.TemporaryDirectory() as td:
            copy = os.path.join(td, "z.sqlite")
            before = db_stamp(db)
            if before[0] is None:
                raise CannotCheck("Zotero's database was not found")
            for e, st in zip(("", "-wal", "-journal"), before):   # never open the live database
                if st is not None:
                    shutil.copyfile(db + e, copy + e)
            if db_stamp(db) != before:
                raise CannotCheck("Zotero was changing its database; close Zotero and try again")
            con = sqlite3.connect(copy)
            try:
                return con.execute("SELECT DISTINCT items.key, itemAttachments.linkMode, itemAttachments.path "
                                   "FROM itemAnnotations JOIN items ON itemAnnotations.parentItemID = items.itemID "
                                   "LEFT JOIN itemAttachments ON itemAttachments.itemID = items.itemID").fetchall()
            finally:
                con.close()
    except (OSError, sqlite3.Error) as e:
        raise CannotCheck(f"Zotero's database could not be read ({e})") from None


LINKED_FILE = 2   # Zotero's linkMode for a file that stays outside its storage folder


def zotero_setup():
    """(databases, base folders for linked files) from the Zotero profiles of this user."""
    home = os.path.expanduser("~")
    dbs, bases = [], []
    found = False
    for root in (home, os.path.join(home, ".var/app/org.zotero.Zotero"), os.path.join(home, "snap/zotero-snap/common")):
        for prefs in glob.glob(os.path.join(root, ".zotero/zotero/*/prefs.js")):
            found = True
            vals = {}
            try:
                with open(prefs, encoding="utf-8") as f:
                    for m in re.finditer(r'^user_pref\("extensions\.zotero\.(\w+)",\s*(.+)\);\s*$', f.read(), re.M):
                        try:
                            vals[m.group(1)] = json.loads(m.group(2))
                        except ValueError:
                            pass
            except (OSError, UnicodeDecodeError):
                raise CannotCheck("Zotero's settings could not be read, so linked files cannot be checked") from None
            if vals.get("baseAttachmentPath"):
                bases.append(vals["baseAttachmentPath"])
            if vals.get("useDataDir") and vals.get("dataDir"):
                dbs.append(os.path.join(vals["dataDir"], "zotero.sqlite"))
    default = os.path.join(home, "Zotero", "zotero.sqlite")
    if os.path.exists(default) or (found and not dbs):   # a profile without a database is a failed check
        dbs.append(default)
    return list(dict.fromkeys(dbs)), list(dict.fromkeys(bases))


def _name(path):
    return unicodedata.normalize("NFC", re.split(r"[\\/]", path)[-1]).casefold()


class ZoteroNotes:
    """Which PDFs have annotations in Zotero. Each database is read once, and again if it changes."""

    def __init__(self, db=None):
        self.db = db
        self.cache = {}
        self.setup = None

    def place(self, pdf):
        """(database, storage key) for a PDF inside a Zotero storage folder, else (None, None)."""
        d = os.path.dirname(os.path.realpath(pdf))
        while os.path.dirname(d) != d:
            up = os.path.dirname(d)
            if os.path.basename(up) == "storage" and re.fullmatch(r"[A-Z0-9]{8}", os.path.basename(d)):
                return self.db or os.path.join(os.path.dirname(up), "zotero.sqlite"), os.path.basename(d)
            d = up
        return None, None

    def rows(self, db):
        """Annotated attachments in one database."""
        try:
            stamp = db_stamp(db)
        except OSError:
            stamp = None
        if db not in self.cache or self.cache[db][0] != stamp:
            try:
                self.cache[db] = (stamp, zotero_annotated(db))
            except CannotCheck as e:
                self.cache[db] = (stamp, e)
        got = self.cache[db][1]
        if isinstance(got, CannotCheck):
            raise got
        return got

    def annotated(self, pdf):
        db, key = self.place(pdf)
        if db is not None:
            return any(r[0] == key for r in self.rows(db))
        # Not in a storage folder: Zotero may still link to it where it is.
        if self.setup is None:
            self.setup = zotero_setup()
        dbs, bases = self.setup
        unsure = False
        for d in ([self.db] if self.db else dbs):
            for _, mode, path in self.rows(d):
                if mode != LINKED_FILE:
                    continue
                if not path:
                    unsure = True
                    continue
                rel = path[len("attachments:"):] if path.startswith("attachments:") else None
                places = [path] if rel is None else [os.path.join(b, rel) for b in bases]
                here = [x for x in places if os.path.exists(x)]
                if any(os.path.samefile(x, pdf) for x in here):
                    return True
                # The link points somewhere that is not on this computer, or its base folder is unknown.
                if not here and _name(path) == _name(pdf):
                    unsure = True
        if unsure:
            raise CannotCheck("Zotero has highlights on a linked file that may be this one, "
                              "but where that link points could not be worked out")
        return False


def zotero_running():
    try:
        return osdep.running("zotero", "zotero-bin")
    except OSError as e:
        raise CannotCheck(f"whether Zotero is open could not be checked ({e})") from None


# ---------- replacing an original ------------------------------------------------

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


sync = osdep.sync


def make_backup(pdf, digest, backup_root, rel):
    """Copy the original to a new file (never over an existing one) and verify it. Returns its path."""
    first = os.path.join(backup_root, rel)
    os.makedirs(os.path.dirname(first), exist_ok=True)
    stem, ext = os.path.splitext(first)
    n = 1
    while True:
        bak = first if n == 1 else f"{stem} (backup {n}){ext}"
        try:
            out = open(bak, "xb")
            break
        except FileExistsError:
            n += 1
    try:
        with out, open(pdf, "rb") as f:
            shutil.copyfileobj(f, out, 1 << 20)
            out.flush()
            os.fsync(out.fileno())
        shutil.copystat(pdf, bak)
        if sha256(bak) != digest:
            raise OSError("the backup does not match the original")
        sync(os.path.dirname(bak))
    except BaseException:
        os.remove(bak)   # only the file made just now
        raise
    return bak


def replace_original(pdf, new, digest, backup_root, rel, zotero, args):
    """Back up, record, then swap in the finished file in one step. Returns the backup's path, or
    raises CannotCheck with the original untouched."""
    if zotero_running():
        raise CannotCheck("Zotero was opened during the run")
    if sha256(pdf) != digest:
        raise CannotCheck("the PDF changed while it was being cleaned")
    if zotero.annotated(pdf) and not args.include_annotated:   # the database is read again if it changed
        raise CannotCheck("it was annotated in Zotero during the run")
    try:
        bak = make_backup(pdf, digest, backup_root, rel)
        index = os.path.join(backup_root, "backups.csv")
        with open(index, "a", newline="") as f:
            w = csv.writer(f)
            if f.tell() == 0:
                w.writerow(["time", "original", "backup", "sha256_original", "sha256_cleaned"])
            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), os.path.abspath(pdf), bak, digest, sha256(new)])
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        raise CannotCheck(f"no verified backup could be made ({e.strerror or e})") from None
    sync(new)
    os.replace(new, pdf)
    sync(os.path.dirname(pdf))
    return bak


def decide(pdf, args, zotero):
    """(skip reason or None, warning or None) for one PDF, before anything is written.

    When a check fails, the PDF is skipped in replace mode. Copies leave the original alone,
    so there it only gives a warning. No option overrides that.
    """
    problem = None
    try:
        if not args.force and has_text_layer(pdf):
            return "has text", None
    except CannotCheck as e:
        problem = str(e)
    for check in (zotero.annotated, embedded_annotations):
        try:
            if check(pdf) and not args.include_annotated:
                return "has annotations", None
        except CannotCheck as e:
            problem = problem or str(e)
        except Exception as e:  # noqa
            problem = problem or f"unexpected error ({type(e).__name__})"
    if problem and args.replace:
        return "could not be checked, original left alone: " + problem, None
    return None, problem and "annotations could not be checked: " + problem


# ---------- finding the page in a photo or scan ------------------------------

def order_corners(pts):
    pts = pts.reshape(4, 2).astype(np.float32)
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], np.float32)


def find_page_quad(img):
    """Four corners of the page if it stands out from its surroundings, else None."""
    h, w = img.shape[:2]
    s = 900.0 / max(h, w)
    small = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    area = small.shape[0] * small.shape[1]
    candidates = []
    # 1) edges; 2) brightness (page lighter than desk/border)
    edges = cv2.dilate(cv2.Canny(gray, 40, 120), np.ones((5, 5), np.uint8))
    _, bright = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    bright = cv2.morphologyEx(bright, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    for m in (edges, bright):
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(cnts, key=cv2.contourArea, reverse=True)[:5]:
            a = cv2.contourArea(c)
            if not (0.2 * area < a < 0.97 * area):
                continue
            hull = cv2.convexHull(c)
            for eps in (0.02, 0.03, 0.05):
                approx = cv2.approxPolyDP(hull, eps * cv2.arcLength(hull, True), True)
                if len(approx) == 4:
                    candidates.append((a, approx))
                    break
    for _, quad in sorted(candidates, key=lambda t: -t[0]):
        if not page_outside(gray, small, quad):
            return order_corners(quad) / s
    return None


def page_outside(gray, small, quad):
    """True if cropping to this outline would cut away more page, e.g. the other half of a spread."""
    inside = np.zeros(gray.shape, np.uint8)
    cv2.fillPoly(inside, [quad.reshape(-1, 1, 2).astype(np.int32)], 255)
    outside = cv2.dilate(inside, np.ones((9, 9), np.uint8)) == 0
    inside = cv2.erode(inside, np.ones((9, 9), np.uint8)) > 0
    if not inside.any() or not outside.any():
        return False
    light = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8)) > 0.85 * np.median(gray[inside])
    paper = outside & light
    if paper.sum() > 0.3 * gray.size:
        return True
    if paper.sum() < 0.03 * gray.size:
        return False
    sharp = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    ink = cv2.morphologyEx(sharp, cv2.MORPH_BLACKHAT, np.ones((9, 9), np.uint8)) > 40
    return ink[paper].mean() > 0.25 * ink[inside].mean()


def warp_quad(img, q):
    tl, tr, br, bl = q
    wdt = int(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
    hgt = int(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
    dst = np.array([[0, 0], [wdt - 1, 0], [wdt - 1, hgt - 1], [0, hgt - 1]], np.float32)
    M = cv2.getPerspectiveTransform(q, dst)
    return cv2.warpPerspective(img, M, (wdt, hgt), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE), M


def is_photo(q, shape):
    """True when the page outline is clearly not an upright rectangle (perspective)."""
    tl, tr, br, bl = q
    top, bot = np.linalg.norm(tr - tl), np.linalg.norm(br - bl)
    left, right = np.linalg.norm(bl - tl), np.linalg.norm(br - tr)
    skew_w = abs(top - bot) / max(top, bot)
    skew_h = abs(left - right) / max(left, right)
    return max(skew_w, skew_h) > 0.02


# ---------- one PDF ----------------------------------------------------------

def clean_page(img, args, notes):
    """[(cleaned picture, pdfnav.Geometry)] for one page: two for a spread that is split."""
    squared = np.eye(3)
    q = find_page_quad(img)
    photo = False
    if q is not None:
        photo = is_photo(q, img.shape)
        img, squared = warp_quad(img, q)
        notes.add("page outline found" + (" (photo, perspective fixed)" if photo else ""))
    use_model = args.dewarp == "model" or (args.dewarp == "auto" and photo)
    if use_model and os.path.exists(args.model):
        import learned_dewarp
    elif use_model:
        notes.add("photo not flattened: no model file")
    h, w = img.shape[:2]
    halves = [(img, (0, w, h))]
    if args.split != "never":
        g = process.find_gutter(img, min_depth=14.0)
        if g is not None or args.split == "always":
            g = g if g is not None else img.shape[1] // 2
            halves = [(img[:, :g], (0, g, h)), (img[:, g:], (g, w, h))]
            notes.add("spread split")
    out = []
    for page, half in halves:
        grid = None
        if use_model and os.path.exists(args.model):
            page, grid = learned_dewarp.dewarp(page, args.model, want_grid=True)
            grid = pdfnav.flatten_grid(grid, page.shape[1], page.shape[0])
            notes.add("flattened by model")
        angle = process.deskew_angle(page)
        ph, pw = page.shape[:2]
        level = np.eye(3)
        if abs(angle) >= 0.05:   # the same limit and centre as process.rotate
            level[:2] = cv2.getRotationMatrix2D((pw / 2, ph / 2), angle, 1.0)
        page = process.rotate(page, angle)
        if abs(angle) >= 0.1:
            notes.add("deskewed")
        fm = process.finger_mask(page) if (photo and args.fingers) else np.zeros(page.shape[:2], np.uint8)
        bg = process.background(page)
        if fm.any():
            page = np.where(fm[..., None] > 0, bg, page).astype(np.uint8)
            notes.add("fingers removed")
        out.append((process.normalise(page, bg, args.colour),
                    pdfnav.Geometry(squared, half, grid, level, (pw, ph))))
    return out


def render_dpi(pdf, dpi, max_px):
    """Lower the render resolution for oversized pages (phone photos stored at 72 dpi)."""
    r = subprocess.run(["pdfinfo", "-f", "1", "-l", "100000", pdf], capture_output=True, text=True).stdout
    longest = 0.0
    for line in r.splitlines():
        if "size:" in line and "pts" in line:
            try:
                w, h = line.split("size:")[1].split("pts")[0].split("x")
                longest = max(longest, float(w), float(h))
            except ValueError:
                pass
    if longest <= 0:
        return dpi
    return max(72, min(dpi, int(max_px * 72 / longest)))


def without_links(src, folder, nav):
    """A temporary copy without link annotations, whose borders would be drawn into the page pictures."""
    if nav is None or not nav.links and not any(what == "link" for _, what, _ in nav.lost):
        return src
    copy = os.path.join(folder, "nolinks.pdf")
    with warnings.catch_warnings(), pikepdf_open(src) as pdf:
        warnings.simplefilter("ignore")
        pages = list(pdf.pages)
        if pdf.get_warnings():   # damaged: leave it as it is, so that a page that cannot be drawn is noticed
            return src
        for page in pages:
            if "/Annots" in page.obj:
                keep = [a for a in page.obj.Annots if str(a.get("/Subtype", "")) != "/Link"]
                del page.obj["/Annots"]
                if keep:
                    page.obj["/Annots"] = pdf.make_indirect(keep)
        pdf.save(copy)
    return copy


def clean_pdf(src, dst, args, tmp_root):
    """(pages in, pages out, notes, what was carried over, what was left out)."""
    notes = set()
    try:
        nav = pdfnav.read(src)
    except Exception as e:  # noqa
        if args.replace:
            raise CannotCheck(f"its bookmarks and links could not be read ({type(e).__name__})") from None
        nav = None   # a copy is still worth making
    with tempfile.TemporaryDirectory(dir=tmp_root) as td:
        res = render_dpi(src, args.dpi, args.max_px)
        subprocess.run(["pdftoppm", "-cropbox", "-r", str(res), "-png", without_links(src, td, nav), os.path.join(td, "p")], check=True)
        rendered = sorted(glob.glob(os.path.join(td, "p-*.png")),
                          key=lambda p: int(p.rsplit("-", 1)[1].split(".")[0]))
        book = os.path.join(td, "book")
        pages_dir = os.path.join(book, "pages")
        os.makedirs(pages_dir)
        n_out = 0
        if nav and len(rendered) != len(nav.boxes):
            raise RuntimeError(f"only {len(rendered)} of {len(nav.boxes)} pages could be drawn")
        maps = [pdfnav.PageMap(box, rot, res / 72)
                for box, rot in (nav.boxes if nav else [((0, 0, 1, 1), 0)] * len(rendered))]
        for i, r in enumerate(rendered, 1):
            img = cv2.imread(r, cv2.IMREAD_COLOR)
            pm = maps[i - 1]
            dpi = args.dpi
            if max(img.shape[:2]) > args.max_px:  # e.g. a phone photo stored at 72 dpi as a huge page
                f = args.max_px / max(img.shape[:2])
                was = img.shape
                img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
                dpi = max(1, int(round(args.dpi * f)))
                pm.scaled(img.shape[1] / was[1], img.shape[0] / was[0])
            for j, (page, geom) in enumerate(clean_page(img, args, notes), 1):
                name = os.path.join(pages_dir, f"{i:04d}_{j}.png" if args.colour == "bw" else f"{i:04d}_{j}.jpg")
                im = Image.fromarray(page if page.ndim == 2 else cv2.cvtColor(page, cv2.COLOR_BGR2RGB))
                if args.colour == "bw":
                    im.convert("1").save(name, dpi=(dpi, dpi))
                else:
                    im.save(name, quality=88, dpi=(dpi, dpi))
                pm.geoms.append(geom)
                pm.out.append(n_out)
                n_out += 1
        pages = ocr.page_files(book)
        tmp_pdf = os.path.join(td, "out.pdf")
        txt = os.path.join(td, "out.txt")
        if args.engine == "kraken":
            km = args.kraken_model if os.path.exists(args.kraken_model) else models.get("catmus")
            dev = models.best_torch_device() if args.device == "auto" else args.device
            ocr.run_kraken(book, pages, tmp_pdf, txt, km, dev, args.pdfa)
        else:
            quiet = subprocess.DEVNULL
            import img2pdf
            src_pdf = os.path.join(td, "in.pdf")
            with open(src_pdf, "wb") as f:
                f.write(img2pdf.convert(pages))
            subprocess.run(["ocrmypdf", "-q", "-l", args.lang, "--output-type", "pdfa" if args.pdfa else "pdf", "--optimize", "1",
                            "--jobs", str(args.jobs), src_pdf, tmp_pdf], check=True, stdout=quiet)
        with pikepdf_open(tmp_pdf) as made:
            if len(made.pages) != n_out:
                raise RuntimeError(f"the new PDF has {len(made.pages)} pages instead of {n_out}")
        carried, lost = [], [(None, "bookmarks and links", "they could not be read")]
        if nav:
            carried, lost, more = pdfnav.write(tmp_pdf, nav, maps)
            notes |= set(more)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(tmp_pdf, dst + ".part")
        os.replace(dst + ".part", dst)
    return len(rendered), n_out, notes, carried, lost


# ---------- main -------------------------------------------------------------

def list_left_out(path, rel, lost):
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if f.tell() == 0:
            w.writerow(["time", "file", "page in the original", "what", "why it was left out"])
        for page, what, why in lost:
            w.writerow([time.strftime("%Y-%m-%d %H:%M"), rel, page or "", what, why])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", help="a folder of PDFs, or Zotero's storage folder (searched recursively)")
    ap.add_argument("--out", help="write cleaned copies here (mirrors sub-folders); the default mode")
    ap.add_argument("--replace", action="store_true", help="replace the originals (needs --backup)")
    ap.add_argument("--backup", help="where originals are copied before --replace (backups.csv there lists which is which)")
    ap.add_argument("--zotero-db", help="zotero.sqlite (default: the one beside the storage folder a PDF is in)")
    ap.add_argument("--include-annotated", action="store_true")
    ap.add_argument("--force", action="store_true", help="also redo PDFs that already have text")
    ap.add_argument("--dry-run", action="store_true", help="only report what would be done (add --replace to check for that mode)")
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--max-px", type=int, default=5000, help="longest page side in pixels after rendering")
    ap.add_argument("--dewarp", choices=["auto", "model", "none"], default="auto",
                    help="auto: learned flattening only for phone photos")
    ap.add_argument("--model", default=models.path("aadd"))
    ap.add_argument("--split", choices=["auto", "always", "never"], default="auto")
    ap.add_argument("--colour", choices=["colour", "grey", "bw"], default="grey")
    ap.add_argument("--engine", choices=["tesseract", "kraken"], default="tesseract")
    ap.add_argument("--lang", default="eng")
    ap.add_argument("--kraken-model", default=models.path("catmus"))
    ap.add_argument("--device", default="auto", help="kraken: auto, cpu or cuda:0")
    ap.add_argument("--fingers", action="store_true", help="remove fingers in the margins of photos (off: red ink and stains can look like skin)")
    ap.add_argument("--no-toc", dest="toc", action="store_false",
                    help="do not prepare a table of contents or check for missing pages")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    ap.add_argument("--no-pdfa", dest="pdfa", action="store_false", help="plain PDF instead of PDF/A-2b")
    args = ap.parse_args()

    src_root = os.path.abspath(os.path.expanduser(args.source))
    if args.replace and args.out:
        sys.exit("choose either --out or --replace, not both")
    if args.replace and not args.backup:
        sys.exit("--replace needs --backup DIR, so every original is kept")
    if not args.replace and not args.out and not args.dry_run:
        sys.exit("give --out DIR for cleaned copies (or --dry-run, or --replace --backup DIR)")
    out_root = os.path.abspath(os.path.expanduser(args.out)) if args.out else None
    if out_root and (out_root == src_root or out_root.startswith(src_root + os.sep)):
        sys.exit("--out must be outside the source folder")
    backup_root = os.path.abspath(os.path.expanduser(args.backup)) if args.backup else None
    if args.replace:
        real_src, real_bak = os.path.realpath(src_root), os.path.realpath(backup_root)
        if real_bak == real_src or real_bak.startswith(real_src + os.sep):
            sys.exit("the backup folder must be outside the source folder")
        # Stop and Quit send SIGTERM: leave by an exception, so unfinished files are tidied away.
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
        osdep.watch_stop()
    if args.replace:
        try:
            why = "Zotero is running" if zotero_running() else None
        except CannotCheck as e:
            why = str(e)
        if why and not args.dry_run:
            sys.exit(why + "; close Zotero before replacing originals")
        if why:
            print(why + "; close Zotero before replacing originals")

    zotero = ZoteroNotes(os.path.abspath(os.path.expanduser(args.zotero_db)) if args.zotero_db else None)
    pdfs = sorted(p for p in glob.glob(os.path.join(src_root, "**", "*.pdf"), recursive=True)
                  if not os.path.basename(p).startswith("."))
    report_path = os.devnull if args.dry_run else os.path.join(out_root or backup_root, "clean_report.csv")
    if not args.dry_run:
        os.makedirs(os.path.dirname(report_path), exist_ok=True)
    tmp_root = tempfile.gettempdir()
    counts = {}
    with open(report_path, "a", newline="") as rf:
        rep = csv.writer(rf)
        if not args.dry_run and rf.tell() == 0:
            rep.writerow(["time", "file", "action", "pages_in", "pages_out", "notes"])
        for pdf in pdfs:
            rel = os.path.relpath(pdf, src_root)
            action, pin, pout, notes = "", "", "", set()
            carried, lost = [], []
            skip, warning = decide(pdf, args, zotero)
            if skip:
                action = "skipped: " + skip
            elif args.dry_run:
                action = "would clean"
                lost = will_be_lost(pdf)
            else:
                dst = os.path.join(out_root, rel) if out_root else pdf + ".cleaned.tmp"
                try:
                    digest = sha256(pdf) if args.replace else None
                    pin, pout, notes, carried, lost = clean_pdf(pdf, dst, args, tmp_root)
                    if args.replace:
                        bak = replace_original(pdf, dst, digest, backup_root, rel, zotero, args)
                        notes = set(notes) | {"backup: " + bak}
                        cache = os.path.join(os.path.dirname(pdf), ".zotero-ft-cache")
                        if os.path.exists(cache):
                            os.remove(cache)  # Zotero rebuilds its full-text cache from the new file
                        action = "replaced (original backed up)"
                    else:
                        action = "cleaned copy written"
                except CannotCheck as e:
                    action = f"skipped: could not be replaced safely, original left alone: {e}"
                except Exception as e:  # noqa
                    action = f"failed: {e}"
                finally:
                    if args.replace:   # nothing is left of these after a finished replacement
                        for part in (dst, dst + ".part"):
                            if os.path.exists(part):
                                os.remove(part)
            if args.toc and action.startswith(("replaced", "cleaned copy")):
                try:       # only a proposal: the PDF is finished, and nothing is added before it is reviewed
                    import toc
                    it = toc.queue(pdf if args.replace else dst, "replace" if args.replace else "copy", backup_root, rel,
                                   args.lang, zotero.db)
                    if it:
                        counts["to review on the Review tab"] = counts.get("to review on the Review tab", 0) + 1
                        notes = set(notes) | {toc.found(it).rstrip(".")}
                        strong = [w["text"] for w in it["warnings"] if w["sure"] != "low"]
                        if strong:
                            counts["with warnings about pages"] = counts.get("with warnings about pages", 0) + 1
                            warning = "; ".join(([warning] if warning else []) + strong[:3] + (["and more"] if strong[3:] else []))
                except Exception as e:  # noqa
                    notes = set(notes) | {f"no table of contents could be proposed ({type(e).__name__}: {e})"}
            kind = action.split(":")[0]
            if action.startswith("skipped: could not be checked"):
                kind = "skipped because they could not be checked"
            elif action.startswith("skipped: could not be replaced"):
                kind = "skipped because they could not be replaced safely"
            counts[kind] = counts.get(kind, 0) + 1
            if warning:
                notes = set(notes) | {warning}
                counts["with a warning"] = counts.get("with a warning", 0) + 1
            left_out = "; ".join(pdfnav.summary(lost))
            if left_out:
                left_out = ("would lose: " if args.dry_run else "left out: ") + left_out
                notes = set(notes) | {left_out}
                counts["with something left out"] = counts.get("with something left out", 0) + 1
            if carried:
                carried = "carried over: " + ", ".join(carried)
                notes = set(notes) | {carried}
            print(f"{action:32s} {rel}" + (f"  (warning: {warning})" if warning else "")
                  + (f"  ({carried})" if carried else "") + (f"  ({left_out})" if left_out else ""), flush=True)
            rep.writerow([time.strftime("%Y-%m-%d %H:%M"), rel, action, pin, pout, "; ".join(sorted(notes))])
            if lost and not args.dry_run:
                rf.flush()
                list_left_out(os.path.join(os.path.dirname(report_path), "clean_left_out.csv"), rel, lost)
    print("\n" + ", ".join(f"{v} {k}" for k, v in counts.items()))
    if not args.dry_run:
        print("report:", report_path)
    if args.replace and not args.dry_run:
        print("Open Zotero, then Settings > Search > Rebuild Index (or right-click an item > Reindex Item).")


if __name__ == "__main__":
    main()
