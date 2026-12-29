#!/usr/bin/env python3
"""Doubtful words: where two local readings of a scanned book differ, for a person to decide.

  python3 doubt.py BOOK            # compare (again); prints how many places differ
  python3 doubt.py BOOK --apply    # put the decisions into the PDF's text layer

Reading A is the text in the book's PDF (Tesseract or Kraken); it knows where each word stands. Reading B is
the reading aid (readaid.py). They are lined up word by word. Every place where they differ is kept in
BOOK/check/words.json with both readings, its position and what was decided. Nothing is settled by the
program: a place without a decision stays as it is in the PDF and is counted as open.
"""
import argparse
import difflib
import functools
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import osdep  # noqa: E402
import readaid  # noqa: E402
from pagenum import PAGE, WORD  # noqa: E402

QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201b": "'", "\u02bc": "'", "`": "'", "\u00b4": "'", "\u201c": '"', "\u201d": '"',
                        "\u201e": '"', "\u201f": '"', "\u2013": "-", "\u2014": "-", "\u2010": "-", "\u2011": "-", "\u2212": "-",
                        "\u017f": "s", "*": ""})
MARKS = re.compile(r"[^\w]", re.U)


class CannotCheck(Exception):
    pass


def norm(w):
    """How a word is compared: long s, ligatures and the shape of quotation marks and dashes do not count."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFKC", w.translate(QUOTES)).translate(QUOTES))


def letters(ws):
    return "".join(MARKS.sub("", norm(w)) for w in ws)


def pdf_words(pdf):
    """[(width, height, [(text, x0, y0, x1, y1)])] per page, in the order in which the OCR engine read them.

    pdftotext finds whole words best in its normal mode, but on a slightly tilted page it mixes neighbouring
    lines. In raw mode it keeps the engine's order but breaks words apart. So: words from one, order from the other."""
    def run(*mode):
        r = subprocess.run(["pdftotext", *mode, "-bbox", pdf, "-"], capture_output=True, timeout=600)
        if r.returncode:
            raise CannotCheck("the text of the PDF could not be read")
        out = []
        for part in r.stdout.decode("utf-8", "replace").split("<page ")[1:]:
            m = PAGE.match("<page " + part)
            ws = [(html.unescape(t).strip(), *(round(float(v), 2) for v in (a, b, c, d))) for a, b, c, d, t in WORD.findall(part)]
            out.append((float(m.group(1)), float(m.group(2)), [w for w in ws if w[0] and w[3] > w[1] and w[4] > w[2]]))
        return out
    out = []
    for (w, h, words), (_, _, raw) in zip(run(), run("-raw")):
        mids = [((r[1] + r[3]) / 2, (r[2] + r[4]) / 2) for r in raw]

        def rank(x):
            best = None
            for k, (mx, my) in enumerate(mids):
                if x[1] <= mx <= x[3] and x[2] <= my <= x[4]:
                    off = abs(my - (x[2] + x[4]) / 2)
                    if best is None or off < best[0] - 0.5:
                        best = (off, k)
            return best and best[1]
        ranks = [rank(x) for x in words]
        last, keyed = -1.0, []
        for k, r in enumerate(ranks):       # a word without a match stays behind the one before it
            last = r if r is not None else last + 0.001
            keyed.append((last, k))
        out.append((w, h, [words[k] for _, k in sorted(keyed)]))
    return out


def aid_words(text):
    """The reading aid's words. Marks for italics are kept in the word and ignored when comparing."""
    return [w for w in text.split() if norm(w)]


def similar(a, b):
    return difflib.SequenceMatcher(None, norm(a).lower(), norm(b).lower(), autojunk=False).ratio()


def pair(a, b):
    """Line up two short differing passages: [(i or None, j or None)] in order."""
    n, m = len(a), len(b)
    cost = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        for j in range(m + 1):
            if i or j:
                cost[i][j] = min(([cost[i - 1][j] + 0.55] if i else []) + ([cost[i][j - 1] + 0.55] if j else [])
                                 + ([cost[i - 1][j - 1] + 1 - similar(a[i - 1], b[j - 1])] if i and j else []))
    out, i, j = [], n, m
    while i or j:
        if i and j and abs(cost[i][j] - cost[i - 1][j - 1] - 1 + similar(a[i - 1], b[j - 1])) < 1e-9:
            i, j = i - 1, j - 1
            out.append((i, j))
        elif i and abs(cost[i][j] - cost[i - 1][j] - 0.55) < 1e-9:
            i -= 1
            out.append((i, None))
        else:
            j -= 1
            out.append((None, j))
    return out[::-1]


def differences(a, b):
    """[(i0, i1, j0, j1)]: the places where word lists a and b differ, as small as is useful."""
    out = []
    ka, kb = [norm(w) for w in a], [norm(w) for w in b]
    for op, i0, i1, j0, j1 in difflib.SequenceMatcher(None, ka, kb, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if (i1 - i0) * (j1 - j0) > 3600 or i0 == i1 or j0 == j1:
            out.append((i0, i1, j0, j1))
            continue
        # cut the passage between two words that are each clearly the same word read differently
        i, j, start, was = i0, j0, (i0, j0), False
        for x, y in pair(a[i0:i1], b[j0:j1]):
            close = x is not None and y is not None and similar(a[i0 + x], b[j0 + y]) >= 0.5
            if (i, j) != start and close and was:
                out.append((start[0], i, start[1], j))
                start = (i, j)
            i, j = i + (x is not None), j + (y is not None)
            if close and ka[i - 1] == kb[j - 1]:       # equal after all
                if start != (i - 1, j - 1):
                    out.append((start[0], i - 1, start[1], j - 1))
                start = (i, j)
            was = close
        if start != (i1, j1):
            out.append((start[0], i1, start[1], j1))
    # "inter-" + "pretation" against "interpretation": only the line break is different
    keep = []
    for i0, i1, j0, j1 in out:
        x, y = "".join(norm(w) for w in a[i0:i1]), "".join(norm(w) for w in b[j0:j1])
        if x == y or (x.replace("-", "") == y.replace("-", "") and (i1 - i0 != j1 - j0)):
            continue
        keep.append((i0, i1, j0, j1))
    return keep


def place(words, i0, i1, width):
    """Rectangle of words i0..i1, or of the spot between two words when there are none."""
    if i1 > i0:
        first = words[i0]
        line = [w for w in words[i0:i1] if w[2] < first[4] and w[4] > first[2]]      # its first line, if it runs over
        return [min(w[1] for w in line), min(w[2] for w in line), max(w[3] for w in line), max(w[4] for w in line)]
    before = words[i0 - 1] if i0 else None
    after = words[i0] if i0 < len(words) else None
    if before and after and before[2] < after[4] and before[4] > after[2] and after[1] > before[3]:
        return [before[3], min(before[2], after[2]), after[1], max(before[4], after[4])]
    if before:
        return [before[3], before[2], min(width, before[3] + 3 * (before[4] - before[2])), before[4]]
    if after:
        return [max(0, after[1] - 3 * (after[4] - after[2])), after[2], after[1], after[4]]
    return [0, 0, width, 20]


def store_path(book):
    return os.path.join(book, "check", "words.json")


LOCK = threading.RLock()
_seen = {}


def load(book):
    p = store_path(book)
    with LOCK:
        try:
            stamp = os.stat(p).st_mtime_ns
        except OSError:
            return None
        if _seen.get("at") != (p, stamp):
            _seen.update(at=(p, stamp), data=readaid.read_json(p))
        return _seen["data"]


def locked(f):
    @functools.wraps(f)
    def g(*a, **k):
        with LOCK:
            return f(*a, **k)
    return g


def file_sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def book_pdf(book):
    book = os.path.abspath(book)
    return os.path.join(book, os.path.basename(book) + ".pdf")


@locked
def compare(book):
    """Compare the two readings and keep the result, with earlier decisions where the place is the same."""
    import ocr
    book = os.path.abspath(book)
    pdf = book_pdf(book)
    if not os.path.exists(pdf):
        raise CannotCheck("make the PDF first")
    pages = ocr.page_files(book)
    st = readaid.status(book)
    if not st["folder"]:
        raise CannotCheck("start the reading aid first")
    old = load(book)
    sha = file_sha(pdf)
    now = pdf_words(pdf)
    # our own corrections are in this PDF (perhaps with a contents table saved since): keep reading A as it was
    ours = bool(old and old.get("pdf_after") and (sha == old["pdf_after"] or [[w[0] for w in p[2]] for p in now] == old.get("text_after")))
    if ours:
        words = [(p["width"], p["height"], [tuple(w) for w in p["a"]]) for p in old["pages"]]   # the text before our own corrections
        base = old["pdf_text"]
    else:
        words, base = now, sha
    if len(words) != len(pages):
        raise CannotCheck(f"the PDF has {len(words)} pages, but the book has {len(pages)}; make the PDF again")
    kept = {}
    for p in (old or {}).get("pages", []):
        for it in p["items"]:
            if it.get("choice"):
                kept.setdefault((p["name"], it["a"], it["b"], it["before"], it["after"]), it)
    out, carried = [], 0
    for path, (w, h, ws) in zip(pages, words):
        name = os.path.basename(path)
        got = readaid.load_page(st["folder"], path)
        rec = {"name": name, "width": w, "height": h, "a": ws, "b": None, "items": [], "note": None}
        out.append(rec)
        if got is None:
            rec["note"] = "not read by the reading aid yet"
            continue
        if got["status"] == "blank":
            rec["b"] = []
            if ws:
                rec["note"] = "blank for the reading aid"
            continue
        a, b = [x[0] for x in ws], aid_words(got["text"])
        rec["b"] = b
        rec["note"] = got.get("trouble")
        for i0, i1, j0, j1 in differences(a, b):
            ta, tb = " ".join(a[i0:i1]), " ".join(b[j0:j1])
            small = letters(a[i0:i1]) == letters(b[j0:j1])
            it = {"ai": [i0, i1], "bi": [j0, j1], "a": ta, "b": tb.replace("*", ""), "kind": "marks" if small else "only in B" if i0 == i1 else
                  "only in A" if j0 == j1 else "words", "before": " ".join(a[max(0, i0 - 5):i0]), "after": " ".join(a[i1:i1 + 5]),
                  "rect": [round(v, 1) for v in place(ws, i0, i1, w)], "choice": None, "text": None}
            k = kept.get((name, it["a"], it["b"], it["before"], it["after"]))
            if k:
                it.update(choice=k["choice"], text=k["text"], when=k.get("when"))
                carried += 1
            rec["items"].append(it)
    data = {"pdf_text": base, "pdf_after": old["pdf_after"] if ours else None, "applied": old.get("applied") if ours else None,
            "text_after": old.get("text_after") if ours else None,
            "reader": st["model"], "folder": os.path.relpath(st["folder"], book), "made": time.strftime("%Y-%m-%d %H:%M"), "pages": out}
    os.makedirs(os.path.dirname(store_path(book)), exist_ok=True)
    if old:      # decisions that no longer have a place are not thrown away
        lost = len(kept) - carried
        if lost > 0:
            shutil.copy(store_path(book), store_path(book)[:-5] + time.strftime("-%Y%m%d-%H%M%S.json"))
            data["lost"] = lost
    readaid.write_json(store_path(book), data)
    return data


def totals(data):
    items = [it for p in data["pages"] for it in p["items"]]
    return {"places": len(items), "words": sum(i["kind"] != "marks" for i in items), "marks": sum(i["kind"] == "marks" for i in items),
            "open": sum(not i["choice"] for i in items), "open_words": sum(not i["choice"] and i["kind"] != "marks" for i in items),
            "compared": sum(p["b"] is not None for p in data["pages"]), "pages": len(data["pages"]),
            "same": sum(len(p["a"]) for p in data["pages"] if p["b"] is not None) - sum(i["ai"][1] - i["ai"][0] for i in items),
            "reader": data["reader"], "applied": data.get("applied"), "lost": data.get("lost", 0)}


@locked
def choose(book, page, k, choice, text=None):
    """Record one decision: "a", "b", "typed" (with text; empty means nothing stands there) or None to undo."""
    data = load(book)
    if data is None or not 0 <= page < len(data["pages"]) or not 0 <= k < len(data["pages"][page]["items"]):
        raise CannotCheck("this place is no longer on the list; compare again")
    if choice not in ("a", "b", "typed", None):
        raise CannotCheck("unknown choice")
    it = data["pages"][page]["items"][k]
    it.update(choice=choice, text=" ".join(str(text or "").split()) if choice == "typed" else None, when=time.strftime("%Y-%m-%d %H:%M"))
    readaid.write_json(store_path(book), data)
    return totals(data)


@locked
def choose_page(book, page, choice):
    """The same decision for every open place of one page (the user asks for this; it never happens by itself)."""
    data = load(book)
    if data is None or not 0 <= page < len(data["pages"]) or choice not in ("a", "b"):
        raise CannotCheck("this page is no longer on the list; compare again")
    for it in data["pages"][page]["items"]:
        if not it["choice"]:
            it.update(choice=choice, text=None, when=time.strftime("%Y-%m-%d %H:%M"), whole_page=True)
    readaid.write_json(store_path(book), data)
    return totals(data)


def view(book, page):
    """What the Check text tab shows: the totals, open places per page, and one page with its places."""
    data = load(book)
    if data is None:
        return {"ready": False}
    page = max(0, min(page, len(data["pages"]) - 1))
    p = data["pages"][page]
    return {"ready": True, "totals": totals(data), "made": data["made"], "page": page, "name": p["name"], "note": p["note"],
            "read": p["b"] is not None, "items": p["items"],
            "pages": [[sum(not i["choice"] and i["kind"] != "marks" for i in q["items"]), sum(not i["choice"] and i["kind"] == "marks" for i in q["items"]),
                       q["b"] is not None] for q in data["pages"]]}


def decided(it):
    """The words that were decided on, or None while it is open."""
    return {"a": it["a"], "b": it["b"], "typed": it["text"]}.get(it["choice"]) if it["choice"] else None


def spread(ws, i0, i1, toks, width):
    """[(text, x0, y0, x1, y1)]: the words toks put where words i0..i1 of the page stood."""
    old = ws[i0:i1]
    if len(toks) == len(old):               # word for word: every word keeps its own place
        return [(t, *o[1:]) for t, o in zip(toks, old)]
    if not toks:
        return []
    out, spots = [], []                     # share the space of each line in proportion to the letters
    for o in old:
        if spots and o[2] < spots[-1][3] and o[4] > spots[-1][1]:
            s = spots[-1]
            spots[-1] = [min(s[0], o[1]), min(s[1], o[2]), max(s[2], o[3]), max(s[3], o[4])]
        else:
            spots.append(list(o[1:]))
    if not spots:
        spots = [place(ws, i0, i0, width)]
    room = sum(s[2] - s[0] for s in spots)
    size = sum(len(t) + 1 for t in toks)
    s, x = 0, spots[0][0]
    for t in toks:
        need = room * (len(t) + 1) / size
        if x + 0.5 * need > spots[s][2] and s + 1 < len(spots):
            s += 1
            x = spots[s][0]
        x1 = min(x + need * len(t) / (len(t) + 1), max(spots[s][2], x + 1))
        out.append((t, x, spots[s][1], max(x1, x + 1), spots[s][3]))
        x += need
    return out


def corrected(page):
    """[(text, x0, y0, x1, y1)] of a page with the decisions put in; open places keep reading A."""
    ws, out, at = [tuple(w) for w in page["a"]], [], 0
    for it in page["items"]:
        i0, i1 = it["ai"]
        out += ws[at:i0]
        at = i1
        new = decided(it)
        out += ws[i0:i1] if new is None or new == it["a"] else spread(ws, i0, i1, new.split(), page["width"])
    return out + ws[at:]


def strip_text(pdf, page):
    """Remove the invisible text of a page. Everything that can be seen stays."""
    import pikepdf

    def clean(obj, resources, depth=0):
        """(new instructions, changed) without invisible text objects."""
        out, mode, block, changed, stack = [], 0, None, False, []
        for ins in pikepdf.parse_content_stream(obj):
            op = str(ins.operator)
            if op == "q":
                stack.append(mode)
            elif op == "Q" and stack:
                mode = stack.pop()
            if op == "Tr":
                mode = int(ins.operands[0])
            if op == "BT":
                block, visible = [ins], False
                continue
            if block is not None:
                block.append(ins)
                if op in ("Tj", "TJ", "'", '"') and mode != 3:
                    visible = True
                if op == "ET":
                    if visible:
                        out += block
                    else:
                        changed = True
                    block = None
                continue
            if op == "Do" and depth < 3 and resources is not None:
                xo = resources.get("/XObject", {}).get(str(ins.operands[0]))
                if xo is not None and str(xo.get("/Subtype", "")) == "/Form":
                    inner, ch = clean(xo, xo.get("/Resources", resources), depth + 1)
                    if ch:
                        changed = True
                        if not any(str(i.operator) in ("Do", "f", "F", "f*", "S", "s", "B", "B*", "b", "b*", "sh", "BI", "INLINE IMAGE", "Tj", "TJ")
                                   for i in inner):
                            continue         # it held nothing but the invisible text
                        new = pdf.make_stream(pikepdf.unparse_content_stream(inner))
                        for key, v in xo.items():
                            if key not in ("/Length", "/Filter", "/DecodeParms"):
                                new[key] = v
                        name = page.add_resource(new, pikepdf.Name.XObject) if depth == 0 else None
                        if name is None:
                            raise CannotCheck("the text layer of this PDF is built in a way that cannot be changed safely")
                        ins = pikepdf.ContentStreamInstruction([name], pikepdf.Operator("Do"))
            out.append(ins)
        return out, changed
    new, changed = clean(page, page.obj.get("/Resources", None))
    if changed:
        page.obj["/Contents"] = pdf.make_stream(pikepdf.unparse_content_stream(new))
    return changed


def text_layer(sheets, out):
    """A PDF with nothing but invisible words: [(width, height, words)]."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    import ocr
    fp = ocr.find_font()
    if not fp:
        raise CannotCheck("the font DejaVu Sans is needed (Arch: sudo pacman -S ttf-dejavu)")
    pdfmetrics.registerFont(TTFont("OCRFont", fp))
    c = canvas.Canvas(out)
    for w, h, words in sheets:
        c.setPageSize((w, h))
        for text, x0, y0, x1, y1 in words:
            size = max(1.0, (y1 - y0) / 1.164)        # so that readers report the same height as before
            tw = pdfmetrics.stringWidth(text, "OCRFont", size) or 1.0
            t = c.beginText()
            t.setTextRenderMode(3)
            t.setFont("OCRFont", size)
            t.setHorizScale(100.0 * (x1 - x0) / tw)
            t.setTextOrigin(x0, h - y1 + 0.236 * size)
            t.textOut(text)
            c.drawText(t)
        c.showPage()
    c.save()


def picture_sums(pdf, pages, dpi=60):
    out = []
    for i in pages:
        r = subprocess.run(["pdftoppm", "-f", str(i + 1), "-l", str(i + 1), "-singlefile", "-r", str(dpi), pdf], capture_output=True, timeout=120)
        if r.returncode or not r.stdout:
            raise CannotCheck("a page could not be drawn for the check")
        out.append(hashlib.sha256(r.stdout).hexdigest())
    return out


BUSY = False


@locked
def apply(book):
    global BUSY
    BUSY = True
    try:
        return _apply(book)
    finally:
        BUSY = False


def _apply(book):
    """Put the decisions into the PDF's text layer. Only pages with a change are touched; pictures never change."""
    import pikepdf
    import toc
    book = os.path.abspath(book)
    data, pdf = load(book), book_pdf(book)
    if data is None:
        raise CannotCheck("compare the readings first")
    sha = file_sha(pdf)
    if sha not in (data["pdf_text"], data.get("pdf_after")):
        # a contents table saved in between changes the file but not its text
        now = pdf_words(pdf)
        want = [corrected(p) if data.get("pdf_after") and i in (data.get("applied") or {}).get("pages", []) else p["a"] for i, p in enumerate(data["pages"])]
        if [[w[0] for w in p[2]] for p in now] != [[w[0] for w in ws] for ws in want] and \
                [[w[0] for w in p[2]] for p in now] != data.get("text_after"):
            raise CannotCheck("the PDF was made again since the comparison; compare again (your decisions are kept)")
    before = (data.get("applied") or {}).get("pages", [])
    todo = [i for i, p in enumerate(data["pages"]) if i in before
            or any(decided(it) is not None and decided(it) != it["a"] for it in p["items"])]
    changes = sum(decided(it) is not None and decided(it) != it["a"] for p in data["pages"] for it in p["items"])
    if not todo:
        raise CannotCheck("no decision differs from the text that is in the PDF")
    tmp = pdf + ".words.tmp"
    keep = os.path.join(book, "check", "before-corrections.pdf")
    try:
        with tempfile.TemporaryDirectory() as td:
            layer = os.path.join(td, "t.pdf")
            sheets = [(data["pages"][i]["width"], data["pages"][i]["height"], corrected(data["pages"][i])) for i in todo]
            text_layer(sheets, layer)
            with pikepdf.open(pdf) as d, pikepdf.open(layer) as t:
                for k, i in enumerate(todo):
                    page = d.pages[i]
                    strip_text(d, page)
                    page.add_overlay(t.pages[k], pikepdf.Rectangle(*[float(v) for v in page.mediabox]))
                d.remove_unreferenced_resources()
                d.save(tmp)
        got = pdf_words(tmp)
        old = pdf_words(pdf)
        for i in range(len(old)):
            want = [w[0] for w in sheets[todo.index(i)][2]] if i in todo else [w[0] for w in old[i][2]]
            have = [w[0] for w in got[i][2]]
            if sorted("".join(want)) != sorted("".join(have)):
                raise CannotCheck(f"the check of the new text on page {i + 1} failed; the PDF was left as it was")
        if picture_sums(pdf, todo) != picture_sums(tmp, todo):
            raise CannotCheck("the check that the page pictures are unchanged failed; the PDF was left as it was")
        a, b = toc.page_prints(pdf), toc.page_prints(tmp)
        if any(x != y for i, (x, y) in enumerate(zip(a, b)) if i not in todo) or len(a) != len(b):
            raise CannotCheck("a page without corrections would have changed; the PDF was left as it was")
        if file_sha(pdf) != sha:
            raise CannotCheck("the PDF changed while this was being saved")
        if sha == data["pdf_text"] or not os.path.exists(keep):
            shutil.copy2(pdf, keep + ".part")
            os.replace(keep + ".part", keep)
        osdep.sync(tmp)
        after = file_sha(tmp)
        data.update(pdf_after=after, text_after=[[w[0] for w in p[2]] for p in got],
                    applied={"when": time.strftime("%Y-%m-%d %H:%M"), "changes": changes, "pages": todo})
        os.replace(tmp, pdf)
        readaid.write_json(store_path(book), data)
        toc.follow(pdf, sha, after)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    with open(os.path.join(book, os.path.basename(book) + ".corrected.txt"), "w") as f:
        for p in data["pages"]:
            last = None
            for t, x0, y0, x1, y1 in corrected(p):
                f.write(("" if last is None else " " if y0 < last[1] and y1 > last[0] else "\n") + t)
                last = (y0, y1)
            f.write("\n\f")
    return {"changes": changes, "pages": len(todo), "open": totals(data)["open"]}


def crop(book, page, k, margin=2.2):
    """JPEG of the place in the page picture, with a frame around it."""
    import cv2
    data = load(book)
    if data is None or not 0 <= page < len(data["pages"]) or not 0 <= k < len(data["pages"][page]["items"]):
        return None
    p = data["pages"][page]
    img = cv2.imread(os.path.join(book, "pages", os.path.basename(p["name"])), cv2.IMREAD_COLOR)
    if img is None:
        return None
    sx, sy = img.shape[1] / p["width"], img.shape[0] / p["height"]
    x0, y0, x1, y1 = p["items"][k]["rect"]
    h = max(6, y1 - y0)
    pad = 3
    cv2.rectangle(img, (int((x0 - pad) * sx), int((y0 - pad) * sy)), (int((x1 + pad) * sx), int((y1 + pad) * sy)), (20, 120, 230),
                  max(2, int(0.8 * sx)))
    mid = (x0 + x1) / 2
    half = max((x1 - x0) / 2 + 4 * h, 13 * h)
    a, b = max(0, int((mid - half) * sx)), min(img.shape[1], int((mid + half) * sx))
    c, d = max(0, int((y0 - margin * h) * sy)), min(img.shape[0], int((y1 + margin * h) * sy))
    part = img[c:d, a:b]
    if part.size == 0:
        return None
    if part.shape[1] > 1100:
        f = 1100 / part.shape[1]
        part = cv2.resize(part, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    return cv2.imencode(".jpg", part, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("book")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    try:
        if args.apply:
            r = apply(args.book)
            print(f"{r['changes']} corrections on {r['pages']} pages are in the PDF's text; {r['open']} places are still open")
        else:
            t = totals(compare(args.book))
            print(f"{t['compared']} of {t['pages']} pages compared: {t['same']} words are the same, {t['words']} places differ in words and "
                  f"{t['marks']} only in punctuation or spacing; {t['open']} open")
    except CannotCheck as e:
        sys.exit(str(e)[0].upper() + str(e)[1:] + ".")


if __name__ == "__main__":
    main()
