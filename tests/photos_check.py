"""Tests for photos.py with small made-up pictures: order, formats, turning, refusals, page size.  python3 tests/photos_check.py"""
import argparse
import io
import os
import sys
import tempfile

import cv2
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import photos  # noqa: E402
import process  # noqa: E402

bad = 0


def ok(name, cond, extra=""):
    global bad
    bad += not cond
    print("ok  " if cond else "FAIL", name, str(extra)[:300], flush=True)


def picture(level, size=(400, 300)):
    """Its grey level says which photo it is; the top left corner is white."""
    im = Image.new("RGB", size, (level,) * 3)
    im.paste((255, 255, 255), (0, 0, size[0] // 4, size[1] // 4))
    return im


def level(book, n):
    im = cv2.imread(os.path.join(book, "raw", f"page_{n:04d}.jpg"))
    return int(im[im.shape[0] // 2, im.shape[1] // 2].mean())


def refuses(*a, **k):
    try:
        photos.make_book(*a, **k)
    except photos.CannotImport as e:
        return str(e)
    return ""


def main():
    with tempfile.TemporaryDirectory(prefix="czurscan-photos-") as tmp:
        def folder(name):
            os.makedirs(os.path.join(tmp, name))
            return os.path.join(tmp, name)
        src = folder("photos é")
        picture(40).save(os.path.join(src, "Page 2.png"))
        picture(20).save(os.path.join(src, "page 1.JPG"), quality=95)
        turned = Image.Exif()
        turned[274] = 6   # held upright: the file is stored lying on its side
        picture(60).transpose(Image.Transpose.ROTATE_90).save(os.path.join(src, "page 10.jpeg"), quality=95, exif=turned)
        see = Image.new("RGBA", (400, 300), (0, 0, 0, 0))
        see.save(os.path.join(src, "page 11.png"))
        Image.fromarray(np.full((300, 400), 80 * 257, np.uint16)).save(os.path.join(src, "page 12.tif"))
        picture(100).save(os.path.join(src, "page 13.webp"), lossless=True)
        with open(os.path.join(HERE, "sample.heic"), "rb") as f:
            heic = f.read()
        with open(os.path.join(src, "page 14.HEIC"), "wb") as f:
            f.write(heic)
        cut = io.BytesIO()
        picture(120).save(cut, "JPEG", quality=95)
        with open(os.path.join(src, "page 15.jpg"), "wb") as f:   # some phones add their own data at the end
            f.write(cut.getvalue() + b"phone data")
        for extra in ("notes.txt", "._page 1.JPG", "Thumbs.db"):
            open(os.path.join(src, extra), "w").close()
        os.makedirs(os.path.join(src, "page 0.jpg"))   # a folder, whatever its name
        before = {n: os.path.getmtime(os.path.join(src, n)) for n in os.listdir(src)}

        book = os.path.join(tmp, "book")
        res = photos.make_book(src, book)
        got = [level(book, n) for n in (1, 2, 3, 4, 5, 6, 8)]
        ok("order of the names, 2 before 10; all formats", all(abs(a - b) <= 2 for a, b in zip(got, (20, 40, 60, 255, 80, 100, 120))) and res["pages"] == 8, got)
        im = cv2.imread(os.path.join(book, "raw", "page_0003.jpg"))
        ok("a turned photo stands upright", im.shape[:2] == (300, 400) and im[10, 10].mean() > 250 and im[-10, 10].mean() < 100, im.shape)
        im = cv2.imread(os.path.join(book, "raw", "page_0007.jpg"))
        ok("HEIC is read", im is not None and min(im.shape[:2]) > 500 and im.std() > 20, im is not None and im.shape)
        with open(os.path.join(src, "page 1.JPG"), "rb") as a, open(os.path.join(book, "raw", "page_0001.jpg"), "rb") as b:
            ok("an ordinary JPEG is copied unchanged", a.read() == b.read())
        ok("process.py takes every page", len(list(process.pending_shots(os.path.join(book, "raw"), os.path.join(book, "pages")))) == 8
           and all(process.jpeg_complete(p, 0) for p, _ in process.pending_shots(os.path.join(book, "raw"), "")))
        ok("other files are named, hidden ones ignored", res["others"] == ["notes.txt"], res["others"])
        ok("the photos are untouched", before == {n: os.path.getmtime(os.path.join(src, n)) for n in os.listdir(src)})
        ok("a used folder is refused", "not empty" in refuses(src, book))
        ok("time order is refused without times", "do not say when" in refuses(src, os.path.join(tmp, "x"), "time") and not os.path.exists(os.path.join(tmp, "x")))

        src = folder("times")
        for name, lv, t in (("a.jpg", 30, "2026:01:02 10:00:05"), ("b.jpg", 50, "2026:01:02 10:00:01"), ("a.png", 70, "2026:01:02 10:00:03")):
            exif = Image.Exif()
            exif[271] = "A phone"   # Pillow leaves out details that have only the inner part
            exif.get_ifd(0x8769)[36867] = t
            picture(lv).save(os.path.join(src, name), exif=exif)
        res = photos.make_book(src, os.path.join(tmp, "by name"))
        ok("a different order in time is reported", res["differs"] and res["twice"] == ["a.jpg and a.png"], photos.notes(res))
        res = photos.make_book(src, os.path.join(tmp, "by time"), "time")
        got = [level(os.path.join(tmp, "by time"), n) for n in (1, 2, 3)]
        ok("order in time", all(abs(a - b) <= 2 for a, b in zip(got, (50, 70, 30))), got)

        with open(os.path.join(src, "c.jpg"), "wb") as f:
            f.write(cut.getvalue()[:900])
        why = refuses(src, os.path.join(tmp, "half", "made"))
        ok("a damaged photo is named and nothing is left behind", "c.jpg" in why and not os.path.exists(os.path.join(tmp, "half", "made")), why)
        ok("an empty folder is refused", "no photos" in refuses(folder("empty"), os.path.join(tmp, "y")))

        # Page size: a photo of one page on a dark table
        src = folder("size")
        table = np.full((2000, 1600, 3), 25, np.uint8)
        table[200:1800, 250:1350] = 235
        for y in range(350, 1650, 50):
            cv2.line(table, (380, y), (1220, y), (40, 40, 40), 8)
        cv2.imwrite(os.path.join(src, "x.png"), table)
        for mm, want in ((0, 300), (200, 1600 / (200 / 25.4))):
            book = os.path.join(tmp, f"size {mm}")
            photos.make_book(src, book, page_height_mm=mm)
            out = process.process_shot(os.path.join(book, "raw", "page_0001.jpg"), None, os.path.join(book, "pages"),
                                       process.make_args(book, "--dewarp", "none"), {}, io.StringIO())
            with Image.open(os.path.join(book, "pages", out[0])) as im:
                dpi = im.info["dpi"][0]
            ok(f"page height {mm or 'not given'}", len(out) == 1 and abs(dpi - want) <= 4, dpi)
        photos.forget(book, 1)
        ok("a shot taken again with a scanner is no photo any more", photos.page_height(book, "0001") is None)
    print(f"{bad} FAILED" if bad else "all passed")
    sys.exit(bool(bad))


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
