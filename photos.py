#!/usr/bin/env python3
"""Start a book from a folder of photos, with any file names: JPEG, PNG, HEIC (iPhone), TIFF or WebP.

  python3 photos.py FOLDER NEWBOOK                      # in the order of the file names (2 before 10)
  python3 photos.py FOLDER NEWBOOK --order time         # in the order they were taken
  python3 process.py run NEWBOOK && python3 ocr.py NEWBOOK

The photos are only read. Copies go to NEWBOOK/raw as page_0001.jpg, page_0002.jpg ..., and NEWBOOK/from-photos.json
says which photo became which page.
"""
import argparse
import json
import os
import re
import shutil
import sys
import time

import numpy as np
from PIL import Image, ImageOps

KINDS = (".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp")
HEIC = (".heic", ".heif")
RECORD = "from-photos.json"


class CannotImport(Exception):
    pass


def name_key(name):
    """File names as people read them: IMG_2 before IMG_10, capitals or not."""
    return [(0, int(t), "") if t.isdecimal() else (1, 0, t) for t in re.split(r"(\d+)", name.casefold()) if t], name


def find(folder):
    """(photos, other files) in the folder itself; hidden files and folders inside it are not looked at."""
    names = [n for n in os.listdir(folder) if not n.startswith(".") and os.path.isfile(os.path.join(folder, n))]
    photos = sorted((n for n in names if n.lower().endswith(KINDS)), key=name_key)
    return photos, sorted(n for n in names if not n.lower().endswith(KINDS) and n.lower() not in ("thumbs.db", "desktop.ini"))


def need_heic(names):
    if any(n.lower().endswith(HEIC) for n in names):
        try:
            import pillow_heif
        except ImportError:
            raise CannotImport("HEIC photos need the Python package pillow-heif (Arch Linux: python-pillow-heif), "
                               "which is not installed") from None
        pillow_heif.register_heif_opener()


def taken(path):
    """When the camera took it, as text that sorts, or None."""
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            sub = exif.get_ifd(0x8769)
            when = str(sub.get(36867) or exif.get(306) or "").strip("\0 ")
            part = str(sub.get(37521) or "").strip("\0 ")
    except Exception:  # noqa  (unreadable photos are reported when they are copied)
        return None
    return when + "." + part if re.match(r"[12]\d{3}:\d\d:\d\d \d\d:\d\d:\d\d", when) else None


def to_jpeg(src, dst):
    """A JPEG of the photo, the right way up. Ordinary JPEGs are copied unchanged."""
    with Image.open(src) as im:
        if im.format == "TIFF" and getattr(im, "n_frames", 1) > 1:
            raise CannotImport(f"{os.path.basename(src)} has several pages in one file; save them as separate pictures first")
        im.load()   # fails here if the file is cut short
        if im.format == "JPEG" and im.mode in ("RGB", "L"):
            with open(src, "rb") as f:
                f.seek(-2, os.SEEK_END)
                whole = f.read(2) == b"\xff\xd9"
            if whole:   # its turn is written in the file, and process.py follows it
                shutil.copyfile(src, dst)
                return
        im = ImageOps.exif_transpose(im)
        if im.mode.startswith("I"):   # 16 bits per pixel
            im = Image.fromarray((np.asarray(im).astype(np.uint32) >> 8).clip(0, 255).astype(np.uint8))
        if im.has_transparency_data:
            im = im.convert("RGBA")
            im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im)
        im.convert("RGB").save(dst, "JPEG", quality=95)


def make_book(folder, book, order="name", page_height_mm=0, say=lambda s: None):
    folder, book = (os.path.abspath(os.path.expanduser(p)) for p in (folder, book))
    if not os.path.isdir(folder):
        raise CannotImport("there is no such folder of photos")
    if os.path.isdir(book) and os.listdir(book):
        raise CannotImport("the folder for the new book is not empty; give a new one")
    names, others = find(folder)
    if not names:
        raise CannotImport("there are no photos in that folder (JPEG, PNG, HEIC, TIFF or WebP)")
    need_heic(names)
    say("looking at the photos")
    when = {n: taken(os.path.join(folder, n)) for n in names}
    timed = all(when.values())
    by_time = sorted(names, key=lambda n: (when[n], name_key(n))) if timed else None
    if order == "time":
        if not timed:
            without = [n for n in names if not when[n]]
            raise CannotImport(f"{len(without)} of {len(names)} photos do not say when they were taken, such as {without[0]}; use the order of the file names")
        differs, names = by_time != names, by_time
    else:
        differs = timed and by_time != names

    parent = os.path.dirname(book)
    while not os.path.isdir(parent):
        parent = os.path.dirname(parent)
    need = sum(os.path.getsize(os.path.join(folder, n)) * (4 if n.lower().endswith(HEIC) else 1.5) for n in names)
    if shutil.disk_usage(parent).free < need + 1e9:
        raise CannotImport("there is not enough room on the disk")
    raw, pages = os.path.join(book, "raw"), os.path.join(book, "pages")
    made = [d for d in (book, raw, pages) if not os.path.isdir(d)]
    for d in (raw, pages):
        os.makedirs(d, exist_ok=True)
    written = []
    try:
        for i, n in enumerate(names, 1):
            say(f"photo {i} of {len(names)}")
            dst = os.path.join(raw, f"page_{i:04d}.jpg")
            written.append(dst)
            try:
                to_jpeg(os.path.join(folder, n), dst)
            except CannotImport:
                raise
            except Exception as e:  # noqa
                raise CannotImport(f"{n} cannot be read ({e}); repair it or take it out of the folder, then try again") from None
        record = {"source": folder, "when": time.strftime("%Y-%m-%d %H:%M"), "order": order,
                  "page_height_mm": page_height_mm or 0, "shots": {f"{i:04d}": n for i, n in enumerate(names, 1)}}
        written.append(os.path.join(book, RECORD))
        with open(written[-1], "w", encoding="utf-8") as f:
            json.dump(record, f, indent=1, ensure_ascii=False)
    except BaseException:   # leave nothing half made, so the same folder can be tried again
        for p in written:
            if os.path.exists(p):
                os.remove(p)
        for d in reversed(made):
            if not os.listdir(d):
                os.rmdir(d)
        raise
    stems = {}
    for n in names:
        stems.setdefault(os.path.splitext(n)[0].casefold(), []).append(n)
    return {"pages": len(names), "book": book, "order": order, "first": names[0], "last": names[-1], "differs": differs,
            "others": others, "twice": [" and ".join(v) for v in stems.values() if len(v) > 1]}


def notes(res):
    """What the person should know about the result, as sentences."""
    out = [f"{res['pages']} photos, from {res['first']} to {res['last']}."]
    if res["differs"]:
        out.append("The file names and the times the photos were taken give different orders; the "
                   + ("times were" if res["order"] == "time" else "names were") + " used. Check the order of the pages.")
    if res["twice"]:
        out.append("Perhaps the same photo twice: " + "; ".join(res["twice"][:3]) + (f" and {len(res['twice']) - 3} more" if len(res["twice"]) > 3 else "") + ".")
    if res["others"]:
        out.append(f"Left out, not a photo: {', '.join(res['others'][:3])}" + (f" and {len(res['others']) - 3} more" if len(res["others"]) > 3 else "") + ".")
    return " ".join(out)


def record(book):
    try:
        with open(os.path.join(book, RECORD), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def forget(book, n):
    """Shot n was taken again with a scanner, so it is no longer one of the photos."""
    rec = record(book)
    if rec and rec["shots"].pop(f"{n:04d}", None):
        tmp = os.path.join(book, RECORD + ".part")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, indent=1, ensure_ascii=False)
        os.replace(tmp, os.path.join(book, RECORD))


def page_height(book, stem):
    """None if this shot did not come from a photo; else the page height in mm, 0 when it was not given."""
    rec = record(book)
    return float(rec.get("page_height_mm") or 0) if rec and stem in rec["shots"] else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("book", help="a new folder")
    ap.add_argument("--order", choices=("name", "time"), default="name")
    ap.add_argument("--page-height-mm", type=float, default=0, help="height of a page of the book, for true page sizes in the PDF")
    a = ap.parse_args()
    try:
        print(notes(make_book(a.folder, a.book, a.order, a.page_height_mm)))
    except CannotImport as e:
        sys.exit(f"photos: {e}")


if __name__ == "__main__":
    main()
