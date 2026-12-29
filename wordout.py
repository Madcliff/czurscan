#!/usr/bin/env python3
"""A Word file from a scanned book: running text, headings, italics, linked notes, original page numbers.

  python3 wordout.py BOOK                    # BOOK/BOOK.docx and "BOOK/BOOK - report.docx"
  python3 wordout.py --from-pdf FILE.pdf NEWBOOK   # make a book folder from a PDF that exists (the PDF is only read)

The text is the one in the book's PDF with the decisions from the Check text tab. Where the two readings differ and nothing
was decided, the reading aid's words are used (or the PDF's: --open pdf); each such place is highlighted, has a comment
with both readings, and is listed in the report. Italics and notes that rest on weak evidence are highlighted as well.
"""
import argparse
import collections
import difflib
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import doubt  # noqa: E402
import pagenum  # noqa: E402
import readaid  # noqa: E402

SUPS = str.maketrans("\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079", "0123456789")
SUP = "\u2070\u00b9\u00b2\u00b3\u2074-\u2079"
NOTES = re.compile(r"^(foot ?notes?|end ?notes?|notes|anmerkungen|fu(ss|\u00df)noten|endnoten|noten|notae|note)\b", re.I)
END = re.compile(r"[.!?:;\u2026][\"'\u201d\u2019\u00bb)\]]*(\d{1,3}|[" + SUP + r"]+)?[\"'\u201d\u2019)]*$")
DASH = "-\u00ac\u2010\u00ad"


class CannotExport(Exception):
    pass


class W:
    """One word: its text, place on the page, and what is uncertain about it."""
    __slots__ = ("t", "x0", "y0", "x1", "y1", "aid_it", "it", "doubt", "it_doubt", "mark", "glue", "real", "row", "brk", "sup")

    def __init__(self, t, x0, y0, x1, y1, aid_it=None, doubt=None):
        self.t, self.x0, self.y0, self.x1, self.y1, self.aid_it, self.doubt = t, x0, y0, x1, y1, aid_it, doubt
        self.it, self.it_doubt, self.mark, self.glue = False, None, None, False
        self.sup = None                                         # ("end" or "start", number or None): raised digits seen in the picture
        self.real, self.row, self.brk = True, None, False       # real: this very word was seen at this place


class Line:
    def __init__(self, ws):
        self.ws = ws
        real = [w for w in ws if w.real] or ws
        tall = [w for w in real if sum(c.isalnum() for c in w.t) >= 2] or real
        self.sure = any(w.real for w in ws)
        self.edge = any(w.real for w in ws[:2])      # its left end is known, not worked out
        self.size = statistics.median(w.y1 - w.y0 for w in tall)
        self.y0, self.y1 = statistics.median(w.y0 for w in tall), statistics.median(w.y1 for w in tall)
        per = statistics.median((w.x1 - w.x0) / len(w.t) for w in tall if w.t) if any(w.t for w in tall) else 0.0
        before = sum(len(w.t) + 1 for w in ws[:ws.index(real[0])])
        after = sum(len(w.t) + 1 for w in ws[ws.index(real[-1]) + 1:])
        self.x0, self.x1 = real[0].x0 - before * per, real[-1].x1 + after * per
        # the left edge of a curved line is what counts for its place under the line above
        self.top = statistics.median(w.y0 for w in real[:3])
        self.text = " ".join(w.t for w in ws if w.t)
        self.gap, self.left, self.brk = 0.0, 0.0, ws[0].brk


class Para:
    def __init__(self, kind, page, level=0):
        self.kind, self.level, self.page, self.ws, self.n, self.sure, self.group = kind, level, page, [], None, True, None


# ---------- words of a page ----------------------------------------------------------------

def italics(words):
    """The reading aid's words with *marks* taken out: [(text, italic)]."""
    text = " ".join(words)
    flags = [False] * len(text)
    gone = set()
    for m in re.finditer(r"\*([^\s*](?:[^*]{0,400}?[^\s*])?)\*", text):
        gone |= {m.start(), m.end() - 1}
        for i in range(m.start(), m.end()):
            flags[i] = True
    out, at = [], 0
    for w in words:
        keep = [i for i in range(at, at + len(w)) if i not in gone]
        at += len(w) + 1
        ls = [flags[i] for i in keep if text[i].isalnum()] or [flags[i] for i in keep]
        out.append(("".join(text[i] for i in keep), bool(ls) and sum(ls) * 2 > len(ls)))
    return out


def rows_of(a):
    """The number of its line for each word of the PDF's text layer (words are in the order in which they were read)."""
    out, cur = [], []
    n = 0
    for w in a:
        if cur:
            p = cur[-1]
            h = max(6.0, statistics.median(v[4] - v[2] for v in cur))
            down = abs((w[2] + w[4]) - (p[2] + p[4])) / 2
            if w[1] < p[1] - 0.5 or down > 1.3 * h or (down > 0.7 * h and w[1] - p[3] > 2.5 * h):
                n += 1
                cur = []
        cur.append(w)
        out.append(n)
    return out


def stream(page, use, text=None):
    """The words of a page in reading order, with the decisions put in. use: "aid" or "pdf" for open places.
    Lines come from the reading aid when it kept the lines of the page, else from the places of the words."""
    a = [tuple(w) for w in page["a"]]
    ra = rows_of(a)
    if not page["b"]:
        out = []
        for w, n in zip(a, ra):
            out.append(W(*w))
            out[-1].row = n
        return out
    b = italics(page["b"])
    rb, breaks, blank = [], set(), False
    for ln in (text or "").split("\n"):
        k = len(doubt.aid_words(ln))
        if k:
            if blank and rb:
                breaks.add(len(rb))
            rb += [rb[-1] + 1 if rb else 0] * k
        blank = not k
    na, nb = len(set(ra)), len(set(rb))
    # does the reading aid begin its lines where the page does?
    hits = tries = 0
    if len(rb) == len(b):
        ka, kb = [doubt.norm(w[0]) for w in a], [doubt.norm(t) for t, _ in b]
        for m in difflib.SequenceMatcher(None, ka, kb, autojunk=False).get_matching_blocks():
            for k in range(1, m.size):
                if ra[m.a + k] != ra[m.a + k - 1]:
                    tries += 1
                    hits += rb[m.b + k] != rb[m.b + k - 1]
    by_aid = nb >= 3 and hits >= 0.75 * max(tries, 1) and nb >= 0.6 * na
    width = sorted(len(ln) for ln in (text or "").split("\n") if ln.strip())
    if nb >= 6 and not by_aid and len(rb) == len(b):       # lines of even length are lines of the page, also where the PDF's text is in tatters
        wide = width[int(0.9 * len(width))]
        by_aid = wide < 130 and sum(x > 0.7 * wide for x in width) >= 0.5 * len(width) and hits >= 0.45 * max(tries, 1)
    if len(rb) != len(b):
        breaks = set()
    elif not by_aid and nb < 0.6 * na:  # it wrote every paragraph on one line: each of its lines is a paragraph
        breaks = {k for k in range(1, len(rb)) if rb[k] != rb[k - 1]}
    if len(breaks) > 0.35 * nb and by_aid or len(breaks) > 0.5 * na:
        breaks = set()                  # an empty line after every line only copies the wide spacing
    out = []

    def add(w, it, i, j, real=True, note=None):
        x = W(*w, aid_it=it, doubt=note)
        x.real = real
        if by_aid:
            x.row = rb[j] if j is not None and j < len(rb) else out[-1].row if out else 0
        else:
            x.row = (ra[i] if i is not None and i < len(ra) else out[-1].row[0] if out else 0, rb[j] if breaks and j is not None else out[-1].row[1] if out else 0)
        x.brk = j in breaks
        out.append(x)

    def same(i0, i1, j0, j1):
        if i1 - i0 == j1 - j0:
            for k in range(i1 - i0):
                add(a[i0 + k], b[j0 + k][1], i0 + k, j0 + k)
            return
        sm = difflib.SequenceMatcher(None, [doubt.norm(w[0]) for w in a[i0:i1]], [doubt.norm(t) for t, _ in b[j0:j1]], autojunk=False)
        for op, x0, x1, y0, y1 in sm.get_opcodes():
            its = [it for _, it in b[j0 + y0:j0 + y1]]
            if op == "replace" and y1 - y0 < x1 - x0 and not a[i0 + x1 - 1][0].endswith("-"):
                # "justificatio n." is one word that the PDF's layout broke; the reading aid has it whole
                for k, w in enumerate(doubt.spread(a, i0 + x0, i0 + x1, [t for t, _ in b[j0 + y0:j0 + y1]], page["width"])):
                    add(w, its[k], i0 + x0, j0 + y0 + k)
                continue
            for k in range(x0, x1):
                j = j0 + y0 + (k - x0 if op == "equal" else min(k - x0, max(0, y1 - y0 - 1)))
                add(a[i0 + k], its[k - x0] if op == "equal" else (all(its) if its else None), i0 + k, j)
    i = j = 0
    for it in page["items"]:
        (i0, i1), (j0, j1) = it["ai"], it["bi"]
        same(i, i0, j, j0)
        i, j = i1, j1
        new = doubt.decided(it)
        note = None
        if new is None:
            new = it["b"] if use == "aid" else it["a"]
            if it["kind"] != "marks":
                note = {"a": it["a"], "b": it["b"], "used": use}
        its = [f for _, f in b[j0:j1]]
        placed = doubt.spread(a, i0, i1, new.split(), page["width"])
        if not placed:
            if note and out and not out[-1].doubt:
                out[-1].doubt = note
            elif note:                  # a mark of its own, so that no place is lost
                x = W("", *(a[i0][1:] if i0 < len(a) else (0, 0, 1, 1)), doubt=note)
                x.row, x.real = out[-1].row if out else 0 if by_aid else (0, 0), False
                out.append(x)
            continue
        n = len(placed)
        for k, w in enumerate(placed):
            add(w, its[k] if len(its) == n else (all(its) if its else None), i0 + k if i1 - i0 == n else (i0 if i1 > i0 else None),
                j0 + k * (j1 - j0) // n if j1 > j0 else None, i1 - i0 == n, note)
    same(i, len(a), j, len(b))
    return out


def lines_of(ws):
    lines, cur = [], []
    for w in ws:
        if cur and w.row != cur[-1].row:
            lines.append(Line(cur))
            cur = []
        cur.append(w)
    if cur:
        lines.append(Line(cur))
    # specks at the edge that were read as a line of their own
    return [ln for ln in lines if re.search(r"\w", ln.text) or any(w.doubt for w in ln.ws)]


def measure(lines, body):
    """Fill in gap (to the line above, in line heights) and left (indent, in letter heights), on a page that may be tilted."""
    long = [ln for ln in lines if len(ln.text) > 25 and ln.sure]
    if len(long) >= 4:
        ys, xs = [ln.y0 for ln in long], [ln.x0 for ln in long]
        slopes = [(xs[j] - xs[i]) / (ys[j] - ys[i]) for i in range(len(long)) for j in range(i + 1, len(long)) if ys[j] - ys[i] > 3 * body]
        k = statistics.median(slopes) if slopes else 0.0
        k = max(-0.06, min(0.06, k))
        base = sorted(x - k * y for x, y in zip(xs, ys))
        b0 = base[len(base) // 4]
        near = [v for v in base if abs(v - b0) < 0.6 * body]
        b0 = statistics.median(near) if near else b0
        edge = [ln.x1 for ln in long]
        right = sorted(edge)[int(len(edge) * 0.8)]
    else:
        k, b0 = 0.0, min((ln.x0 for ln in lines), default=0)
        right = max((ln.x1 for ln in lines), default=0)
    steps = [b.top - a.top for a, b in zip(lines, lines[1:]) if a.sure and b.sure and 0.6 * body < b.top - a.top < 4 * body]
    step = statistics.median(steps) if steps else 1.4 * body
    for a, b in zip([None] + lines[:-1], lines):
        b.gap = ((b.top - a.top) / step if a.sure and b.sure else 1.0) if a else 0.0
        b.left = (b.x0 - k * b.y0 - b0) / body if b.edge else 0.0
    return right, step


# ---------- italics from the picture -------------------------------------------------------

def slant(part):
    """Lean of the letters in degrees: the shear that makes the upright strokes stand upright. part: grey picture of a word."""
    import cv2
    import numpy as np
    ink = np.clip(np.percentile(part, 75) - part.astype(float), 0, 255).astype(np.uint8)
    h = ink.shape[0]
    pad = int(0.6 * h)
    ink = cv2.copyMakeBorder(ink, 0, 0, pad, pad, cv2.BORDER_CONSTANT, value=0)
    best = (-1, 0)
    for deg in range(-10, 27, 2):
        t = float(np.tan(np.radians(deg)))
        col = cv2.warpAffine(ink, np.float32([[1, t, -t * h / 2], [0, 1, 0]]), (ink.shape[1], h)).sum(0).astype(float)
        best = max(best, (float((np.diff(col) ** 2).sum()), deg))
    return best[1]


def underlined(ink, h):
    """Share of the word's width that one thin dark stroke runs along, from the foot of the letters down."""
    import numpy as np
    r, c = ink.shape
    if not c or not r:
        return 0.0
    L = np.zeros(r + 2, int)
    best = 0
    for k in range(c):
        n = np.zeros(r + 2, int)
        n[1:-1] = (np.maximum(np.maximum(L[:-2], L[2:]), L[1:-1]) + 1) * ink[:, k]
        L = n
        best = max(best, int(L.max()))
    return best / c


def look(path, page, ws, typed):
    """For each word True, False or None (cannot tell): underlined on typed pages, leaning letters on printed ones."""
    import cv2
    import numpy as np
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    out = [None] * len(ws)
    if img is None:
        return out
    f = 150 * page["width"] / 72 / img.shape[1] * 1.6          # about 240 dots per inch is plenty
    if f < 0.9:
        img = cv2.resize(img, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    sx, sy = img.shape[1] / page["width"], img.shape[0] / page["height"]
    dark = (img < min(150, cv2.threshold(img, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0] + 10)).astype(np.uint8)
    got = []
    for i, w in enumerate(ws):
        if not w.real or sum(c.isalpha() for c in w.t) < 2:
            continue
        x0, x1, y0, y1 = int(w.x0 * sx), int(w.x1 * sx) + 1, int(w.y0 * sy), int(w.y1 * sy) + 1
        h = y1 - y0
        if h < 6 or x1 - x0 < 8:
            continue
        if typed:
            v = underlined(dark[max(0, y0 + int(0.55 * h)):y1 + int(0.35 * h), max(0, x0):x1], h)
            out[i] = True if v >= 0.75 else False if v < 0.5 else None
        else:
            part = img[max(0, y0):y1, max(0, x0 - 2):x1 + 2]
            if part.size and dark[max(0, y0):y1, max(0, x0):x1].sum() > 20:
                got.append((i, slant(part), sum(c.isalpha() for c in w.t)))
    if got:
        up = [d for _, d, n in got if n >= 4]
        base = statistics.median(up) if len(up) >= 5 else 0
        for i, d, n in got:
            out[i] = True if d - base >= 6 else False if d - base <= 3 else None
    return out


def is_typed(pages):
    """A typewriter gives every letter the same width: words of narrow letters (i, l, t) are as wide as words of wide ones."""
    slim, wide = [], []
    for p in pages[:60]:
        for w in p["a"]:
            t = w[0].strip(".,;:")
            if len(t) >= 4 and t.isalpha() and t.islower():
                share = sum(c in "iljtfr" for c in t) / len(t)
                (slim if share >= 0.5 else wide if share <= 0.15 else []).append((w[3] - w[1]) / len(w[0]) / (w[4] - w[2]))
    return len(slim) >= 10 and len(wide) >= 10 and statistics.median(slim) > 0.88 * statistics.median(wide)


def runs(flags):
    out, i = [], 0
    while i < len(flags):
        if flags[i]:
            j = i
            while j + 1 < len(flags) and flags[j + 1]:
                j += 1
            out.append((i, j + 1))
            i = j
        i += 1
    return out


def set_italics(ws, seen, typed, aid_marks, second=True):
    """Weigh the reading aid's marks against the picture. Where only one of them sees italics, it is marked for review."""
    n = len(ws)
    aid = [bool(w.aid_it) for w in ws]
    pic = [False] * n
    for i in range(n):      # small words between two italic ones belong to them
        if seen[i] is None:
            a = next((seen[k] for k in range(i - 1, max(-1, i - 4), -1) if seen[k] is not None), None)
            b = next((seen[k] for k in range(i + 1, min(n, i + 4)) if seen[k] is not None), None)
            pic[i] = bool(a and b)
        else:
            pic[i] = seen[i]
    for a, b in runs(pic):          # one short word alone is too little
        if not any(aid[a:b]) and sum(c.isalpha() for w in ws[a:b] for c in w.t) < 4:
            pic[a:b] = [False] * (b - a)
    both = [x or y for x, y in zip(aid, pic)]
    for a, b in runs(both):
        votes = [seen[k] for k in range(a, b) if seen[k] is not None]
        in_aid, in_pic = any(aid[a:b]), sum(v is True for v in votes) * 2 >= max(1, len(votes)) and bool(votes)
        for w in ws[a:b]:
            w.it = True
        if in_aid and in_pic or (typed and in_pic and not aid_marks):
            continue
        why = ("only the reading aid sees italics here" if in_aid else
               (("underlined in the picture" if typed else "the letters lean in the picture") + (", but the reading aid did not mark italics" if second else ", and there is no second reading to compare")))
        for w in ws[a:b]:
            w.it_doubt = why


# ---------- notes ---------------------------------------------------------------------------

def raised(path, page, lines, body, typed=False):
    """Find small raised digits in the page picture and read each on its own: OCR of a whole page takes them for quotation marks."""
    import cv2
    import numpy as np
    img = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if img is None:
        return
    sx, sy = img.shape[1] / page["width"], img.shape[0] / page["height"]
    dark = (img < cv2.threshold(img, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0] + 12).astype(np.uint8)
    dark = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, np.ones((max(3, int(0.09 * body * sy)), 1), np.uint8))      # thin strokes of small digits break
    _, _, st, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    st = st[1:]
    st = st[(st[:, 4] >= 12) & (st[:, 3] < 3 * body * sy) & (st[:, 2] < 6 * body * sx)]
    todo = []
    for ln in lines:
        ws = [w for w in ln.ws if w.real and w.t]
        if len(ws) < 2:
            continue
        for k, w in enumerate(ws):
            h = (w.y1 - w.y0) * sy
            right = min(w.x1 * sx + 0.45 * h, ws[k + 1].x0 * sx - 1 if k + 1 < len(ws) else 1e9)
            near = st[(st[:, 0] + st[:, 2] > (w.x0 * sx - 6 * h)) & (st[:, 0] < w.x1 * sx + 6 * h) & (st[:, 1] + st[:, 3] / 2 > w.y0 * sy) & (st[:, 1] + st[:, 3] / 2 < w.y1 * sy)]
            if len(near) < 4:
                continue
            top = float(np.percentile(near[:, 3], 85))                           # height of the tall letters
            solid = near[near[:, 3] > 0.5 * top]
            foot = float(np.median(solid[:, 1] + solid[:, 3]))
            mine = near[(near[:, 0] + near[:, 2] / 2 >= w.x0 * sx - 0.1 * h) & (near[:, 0] + near[:, 2] / 2 <= right)]
            mine = mine[np.argsort(mine[:, 0])]
            up = [bool(0.42 * top < c[3] < 0.95 * top and foot - (c[1] + c[3]) > 0.24 * top and c[2] < 0.75 * top) for c in mine]
            if not up or all(up) and len(up) > 3:
                continue
            for side in ("end", "start") if k == 0 else ("end",):
                n = 0
                for u in (up[::-1] if side == "end" else up):
                    if not u:
                        break
                    n += 1
                if 1 <= n <= 3 and (n < len(up) or side == "end"):
                    c = mine[-n:] if side == "end" else mine[:n]
                    x0, y0 = c[:, 0].min(), c[:, 1].min()
                    x1, y1 = (c[:, 0] + c[:, 2]).max(), (c[:, 1] + c[:, 3]).max()
                    todo.append((w, side, n, img[max(0, y0 - 1):y1 + 1, max(0, x0 - 1):x1 + 1]))
                    break

    def digits(job):
        w, side, n, crop = job
        f = 48 / crop.shape[0]
        big = cv2.resize(crop, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
        big = cv2.copyMakeBorder(big, 30, 30, 40, 40, cv2.BORDER_CONSTANT, value=int(np.percentile(img, 80)))
        got = []
        for psm in ("8", "10" if n == 1 else "7"):
            p = subprocess.run(["tesseract", "-", "-", "--psm", psm, "--dpi", "300", "-c", "tessedit_char_whitelist=0123456789"], input=cv2.imencode(".png", big)[1].tobytes(),
                               capture_output=True, timeout=60, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
            t = p.stdout.decode("utf-8", "replace").strip()
            if re.fullmatch(r"[1-9]\d{0,2}", t) and len(t) <= n:
                got.append(int(t))
        return max(set(got), key=got.count) if got else None
    if typed:       # a typewriter raises digits of full size, which OCR can read; without a digit in the text the raised spot is a flaw of the page
        todo = [q for q in todo if (q[0].t[-1] if q[1] == "end" else q[0].t[0]) in "0123456789"]
    if len(todo) > 60:              # not note numbers: accents, stains, a font of its own
        return
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(4) as ex:
        for (w, side, n, _), v in zip(todo, ex.map(digits, todo)):
            w.sup = (side, v, n)


JUNK = "'\"`\u00b4\u2018\u2019\u201c\u201d*!\u00b0^~?|\u00bb\u00ab\u00ae\u00a9\u2122\u00ba\u00aa"
GLUED = re.compile(r"^(.*?(?:[^\W\d_]{2}[.,;:!?\"'\u201c\u201d\u2018\u2019)\]\u00bb]*|[.,;:!?][\"'\u201d\u2019)\]\u00bb]+))(\d{1,3})([.,;:!?\"'\u201d\u2019)\]]*)$")
RAISED = re.compile(r"^(.*?)([" + SUP + r"]{1,3})(.*)$")
START = re.compile(r"^\W{0,1}(?:([" + SUP + r"]{1,3})|(\d{1,3}))([.)\]]?)(.*)$")


def note_mark(w, line):
    """(text before, number, text after, strong) when the word seems to end in a note number."""
    m = RAISED.match(w.t)
    if m:
        return m.group(1), int(m.group(2).translate(SUPS)), m.group(3), True
    if re.fullmatch(r"\d{1,3}[.,;]?", w.t) and w is not line.ws[0] and (w.y1 - w.y0) < 0.8 * line.size and w.y1 < line.y1 - 0.15 * line.size:
        return "", int(re.sub(r"\D", "", w.t)), "", True
    if w.sup and w.sup[0] == "end" and not re.search(r"\d\W*$", w.t):
        t, k = w.t, w.sup[2]
        while k and t and t[-1] in JUNK and len(t) > 1:
            t, k = t[:-1], k - 1
        if w.sup[1] is not None or t != w.t:
            return t, w.sup[1], "", True
    m = GLUED.match(w.t)
    if m and not re.match(r"^(no|nr|vol|pp?|ch|cap|art|sec|fig|fol|ff?|nn?)\.?$", m.group(1), re.I):
        return m.group(1), int(m.group(2)), m.group(3), bool(w.sup and w.sup[0] == "end")
    return None


def odd_start(line):
    """A note in small type whose raised number was read as a quotation mark or a star ('Cf. ...)."""
    w = line.ws[0]
    return bool((w.sup and w.sup[0] == "start") or re.match(r"^['\u2018\u2019\u201c\u201d\"*^\u00b0!?~|]{1,2}[A-Z]|^[Il|][A-Z][a-z]", w.t))


def note_start(line):
    """(number, strong) when a line begins like a note."""
    w = line.ws[0]
    m = START.match(w.t)
    if w.sup and w.sup[0] == "start" and w.sup[1] and not (m and int((m.group(1) or m.group(2)).translate(SUPS))):
        return w.sup[1], True
    if not m:
        return None
    n = int((m.group(1) or m.group(2)).translate(SUPS))
    if not n:
        return None
    rest = m.group(4)
    if m.group(1):
        return n, True
    first = line.ws[0]
    raised = (first.y1 - first.y0) < 0.8 * line.size and first.y1 < line.y1 - 0.15 * line.size
    if rest and not re.match(r"[^\W\d_a-z]|[\"'\u201c(]|(ibid|op|cf|see|vgl|loc|id|idem|siehe|voir|s)\b", rest):
        return None                     # 1980s, 2nd, 3,5
    if len(line.ws) < 2 and not rest:
        return None
    return n, raised or bool(rest) or bool(w.sup and w.sup[0] == "start")


def cut_start(w):
    """Take the note number off the first word of a note."""
    m = START.match(w.t)
    if m:
        w.t = m.group(4)
    else:
        w.t = re.sub(r"^\W?[1Iil|]?\W?(?=[A-Z])|^\W+", "", w.t)


# ---------- the whole book ------------------------------------------------------------------

def headings(book):
    """Reviewed bookmarks of the PDF: {page: [(plain title, level, title)]}."""
    import pikepdf
    import toc
    out = collections.defaultdict(list)
    with pikepdf.open(doubt.book_pdf(book)) as d:
        where = {p.obj.objgen: i for i, p in enumerate(d.pages)}

        def walk(items, level):
            for it in items:
                dest = it.destination
                if dest is None and it.action is not None:
                    dest = it.action.get("/D")
                try:
                    if isinstance(dest, (pikepdf.String, pikepdf.Name)):
                        dest = None
                    i = where.get(dest[0].objgen) if dest is not None else None
                except Exception:
                    i = None
                if i is not None:
                    out[i].append((toc.plain(it.title), level, it.title))
                walk(it.children, level + 1)
        with d.open_outline() as o:
            walk(o.root, 1)
    return out


def caps(t):
    ls = [c for c in t if c.isalpha()]
    return len(ls) >= 5 and sum(c.isupper() for c in ls) >= 0.9 * len(ls)


def ask_spelling(words, langs):
    """The words that none of the dictionaries knows, or None when hunspell or the dictionaries are missing."""
    if not shutil.which("hunspell") or not langs:
        return None
    unknown = set(words)
    used = []
    for lg in langs:
        r = subprocess.run(["hunspell", "-l", "-i", "utf-8", "-d", lg], input="\n".join(sorted(unknown)), capture_output=True, text=True,
                           env={**os.environ, "LC_ALL": "C.UTF-8"}, timeout=300)
        if r.returncode == 0 and "Can't open" not in r.stderr:
            used.append(lg)
            unknown &= set(r.stdout.split("\n"))
    return (unknown, used) if used else None


DICTS = {"eng": ["en_US", "en_GB"], "deu": ["de_DE"], "fra": ["fr_FR", "fr"], "lat": ["la"], "afr": ["af_ZA"], "spa": ["es_ES"], "ita": ["it_IT"],
         "nld": ["nl_NL", "nl"], "grc": [], "ell": ["el_GR"], "por": ["pt_PT"]}


def build(book, use="aid", typed=None, langs="eng"):
    """Read the book and work out its structure: (paragraphs, facts for the report)."""
    import toc
    book = os.path.abspath(book)
    pdf = doubt.book_pdf(book)
    if not os.path.exists(pdf):
        raise CannotExport("make the PDF first")
    data = None
    try:
        data = doubt.compare(book) if readaid.status(book)["folder"] else None
    except doubt.CannotCheck as e:
        raise CannotExport(str(e))
    if data is None:
        pages = readaid.page_files(book)
        words = doubt.pdf_words(pdf)
        if len(pages) != len(words):
            raise CannotExport(f"the PDF has {len(words)} pages, but the book has {len(pages)}; make the PDF again")
        data = {"reader": None, "pages": [{"name": os.path.basename(f), "width": w, "height": h, "a": ws, "b": None, "items": []}
                                          for f, (w, h, ws) in zip(pages, words)]}
    P = data["pages"]
    auto = typed is None
    typed = is_typed(P) if auto else typed
    layout = pagenum.read_pages(pdf)
    pagenum.read_spots(pdf, layout)
    numbers, _, _ = pagenum.printed(layout)
    hits = sum(bool(n and n.source == "read" and n.support >= 2) for n in numbers)
    if hits < 2 and len(P) > 1:
        numbers = [None] * len(P)            # one number alone proves nothing
    labels = [n.label if n else None for n in numbers]
    book_heads = headings(book)
    facts = {"typed": typed, "auto": auto, "reader": data["reader"], "pages": len(P), "labels": labels, "use": use, "dropped": [], "notes": [], "hyphens": [],
             "heads": [], "unread": sum(p["b"] is None for p in P) if data["reader"] else 0, "warnings": []}
    try:
        import pagecheck
        facts["warnings"] = pagecheck.check(layout, labels)[0]
    except Exception as e:
        facts["warnings"] = [{"sure": "check", "text": f"The check for missing pages did not run ({e})."}]

    folder = os.path.join(book, data["folder"]) if data["reader"] else None
    texts = [(readaid.load_page(folder, os.path.join(book, "pages", p["name"])) or {}).get("text") if folder else None for p in P]
    # a reading that ran on or repeated itself is no good as text: such pages keep the PDF's words
    facts["troubled"] = [i for i, p in enumerate(P) if p["b"] and p.get("note")]
    all_lines = [lines_of(stream(p, "pdf" if i in facts["troubled"] else use, None if i in facts["troubled"] else t)) for i, (p, t) in enumerate(zip(P, texts))]
    facts["open"] = [(i, d["a"], d["b"]) for i, ls in enumerate(all_lines) for d in {id(w.doubt): w.doubt for ln in ls for w in ln.ws if w.doubt}.values()]
    said = {}                                # "PAGE 52" says what it is
    for i, ls in enumerate(all_lines):
        for ln in ls[:3] + ls[-2:]:
            m = re.search(r"\b(?:page|seite)\W{0,2}(\d{1,4})\W*$", ln.text, re.I)
            if m and len(ln.ws) <= 8:
                said[i] = int(m.group(1))
    near = {i: n for i, n in said.items() if any(j != i and abs(j - i) <= 5 and m - n == j - i for j, m in said.items())}
    for i, n in near.items():
        labels[i] = str(n)
    for i in range(len(P)):
        a, b = max((j for j in near if j < i), default=None), min((j for j in near if j > i), default=None)
        if i not in near and a is not None and b is not None and near[b] - near[a] == b - a:
            labels[i] = str(near[a] + i - a)
        elif labels[i] is None and i in said:
            labels[i] = str(said[i])
    for i in range(1, len(P)):               # what pagecheck.py cannot see when the PDF's own text has these numbers wrong
        a, b = labels[i - 1], labels[i]
        if (i in near or i - 1 in near) and a and b and a.isdigit() and b.isdigit() and int(b) - int(a) != 1:
            t = f"the printed page numbers go from {a} to {b}"
            if int(b) - int(a) > 1:
                t += f": {int(b) - int(a) - 1} pages may be missing"
            facts["warnings"].append({"sure": "check", "text": t})
    sizes = [ln.size for ls in all_lines for ln in ls if len(ln.text) > 25]
    body = statistics.median(sizes) if sizes else 10.0
    aid_marks = any(w.aid_it for ls in all_lines for ln in ls for w in ln.ws)

    # running heads and page numbers
    def key(ln):
        return re.sub(r"[\W\d_]+", "", re.sub(r"\b[ivxlc]+\b", "", ln.text.lower()))
    edge = [[key(ln) for ln in ls[:2] + ls[-1:]] for ls in all_lines]
    seen = collections.Counter(k for ks in edge for k in set(ks) if len(k) >= 4)
    in_notes = None
    kept = []
    for i, ls in enumerate(all_lines):
        drop = set()
        r = numbers[i].rect if numbers[i] else None
        for k, ln in enumerate(ls):
            if not (k < 3 or k >= len(ls) - 2):
                continue
            if r and ln.y0 - 2 < (r[1] + r[3]) / 2 < ln.y1 + 2 and len(ln.ws) <= 10 and any(abs(w.x0 - r[0]) < 0.8 * body for w in ln.ws):
                drop.add(k)
            elif r and k < 2 and ln.sure and len(ln.ws) <= 10 and abs((ln.y0 + ln.y1) - (r[1] + r[3])) < 0.8 * body and (ln.x1 < r[0] or ln.x0 > r[2]):
                drop.add(k)             # the running head beside the page number
            elif re.fullmatch(r"\W*(page|p|seite|s)?\W*(\d{1,4}|[ivxlc]{1,7})\W*", ln.text, re.I) and labels[i] and \
                    re.sub(r"\W|page|seite", "", ln.text.lower()) == labels[i].lower():
                drop.add(k)
            elif re.fullmatch(r"\W*(page|seite)\W*\S{0,4}", ln.text, re.I):
                drop.add(k)
        for k, ln in enumerate(ls):
            if k in drop or not (k == 0 or k == 1 and 0 in drop or k == len(ls) - 1):
                continue
            q = key(ln)
            if len(q) >= 4 and len(ln.ws) <= 14 and ln.size < 1.3 * body and (
                    seen[q] >= 3 or any(toc.alike(q, z) > 0.85 for j in (i - 2, i - 1, i + 1, i + 2) if 0 <= j < len(edge) for z in edge[j] if len(z) >= 6)):
                drop.add(k)
        for k, ln in enumerate(ls[:3]):
            if k not in drop and len(ln.ws) > 2 and re.fullmatch(r"\W*(page|seite)\W*", ln.ws[-2].t, re.I) and re.fullmatch(r"\W*\d{1,4}\W*", ln.ws[-1].t):
                facts["dropped"].append((i, " ".join(w.t for w in ln.ws[-2:])))
                del ln.ws[-2:]
                ln.text = " ".join(w.t for w in ln.ws if w.t)
        for k in sorted(drop):
            t = re.sub(r"\W*\b(page|seite)?\s*\d+\W*$", "", ls[k].text, flags=re.I)
            if NOTES.match(t) and in_notes != key(ls[k]):
                in_notes = key(ls[k])
                drop.discard(k)         # the first of a run of "Notes to chapter 3" is the title
                num = [w for w in ls[k].ws if re.fullmatch(r"(page|seite|\d+)", w.t, re.I)]
                for w in num:
                    ls[k].ws.remove(w)
                ls[k].text = " ".join(w.t for w in ls[k].ws)
            else:
                facts["dropped"].append((i, ls[k].text))
        kept.append([ln for k, ln in enumerate(ls) if k not in drop])

    for p, ls in zip(P, kept):
        raised(os.path.join(book, "pages", p["name"]), p, ls, body, typed)

    # marks for notes in the text, and where notes stand
    paras = []
    collected = any(NOTES.match(ln.text) and len(ln.ws) <= 8 for ls in kept for ln in ls[:max(3, len(ls) // 2)])
    section = None          # the open list of collected notes
    groups = []             # [(title, page, {n: para})]
    foot = {}               # (page, n) -> para
    last_foot = None
    indents = 0
    prev_right_end = True
    for i, ls in enumerate(kept):
        ws = [w for ln in ls for w in ln.ws]
        seen_it = look(os.path.join(book, "pages", P[i]["name"]), P[i], ws, typed) if ws else []
        set_italics(ws, seen_it, typed, aid_marks, P[i]["b"] is not None)
        right, step = measure(ls, body)
        width = max(1.0, right - min((ln.x0 for ln in ls), default=0))
        marks = {m[1]: m[3] for ln in ls for w in ln.ws for m in [note_mark(w, ln)] if m and m[1]}
        # notes at the foot of the page
        zone = None
        opens = any(NOTES.match(ln.text) and len(ln.ws) <= 8 for ln in ls[:max(3, len(ls) // 2)])
        if section is None and not opens and not (typed and collected):
            for k in range(1, len(ls)):
                s = note_start(ls[k])
                small = ls[k].size <= 0.92 * body and all(x.size <= 0.97 * body for x in ls[k:] if len(x.text) > 25)
                if s and ls[k].y0 > 0.25 * P[i]["height"] and ((small and (s[0] in marks or s[1] or s[0] == 1 or (last_foot and s[0] == last_foot.n + 1)))
                                                               or (s[0] in marks and (s[1] or ls[k].gap >= 1.25) and s[0] <= min(marks) + 2)):
                    zone = k
                    break
            k = len(ls)                 # small type down to the foot of the page
            while k > 1 and not typed and (ls[k - 1].size <= 0.9 * body or (ls[k - 1].size <= 1.25 * body and (note_start(ls[k - 1]) or odd_start(ls[k - 1])) and (k == len(ls) or ls[k].size <= 0.9 * body))
                             or (len(ls[k - 1].text) < 25 and (k == len(ls) or ls[k - 1].top > ls[k - 2].top) and k > 2 and ls[k - 2].size <= 0.9 * body)):
                k -= 1
            if 0 < k < len(ls) and (zone is None or k < zone) and sum(x.size <= 0.9 * body for x in ls[k:]) * 2 >= len(ls) - k:
                first = note_start(ls[k]) or odd_start(ls[k])
                if first or (ls[k].gap >= 1.2 and last_foot is not None):
                    zone = k
        upper, lower = (ls, []) if zone is None else (ls[:zone], ls[zone:])
        new_page = True
        shown = labels[i] or f"scan {i + 1}"
        heads = list(book_heads.get(i, []))
        k = 0
        prev = None
        hanging = sum(1.2 < x.left < 9 for x in upper) >= 0.35 * len(upper) and sum(x.edge and x.left < 0.7 for x in upper) >= 3
        while k < len(upper):
            ln = upper[k]
            # a heading: known from the bookmarks, else by its look
            hit = None
            for n in (3, 2, 1):
                t = " ".join(x.text for x in upper[k:k + n])
                h = next((h for h in heads if len(upper[k:k + n]) == n and (toc.alike(toc.plain(t), h[0]) > 0.82 or toc.alike(toc.plain(toc.strip_number(t)), toc.plain(toc.strip_number(h[2]))) > 0.88)), None)
                if h:
                    hit = (n, h[1], True)
                    heads.remove(h)
                    break
            nxt = upper[k + 1] if k + 1 < len(upper) else None
            if hit is None and len(ln.text) >= 4 and len(ln.ws) <= 12 and not re.search(r"[,;:]$|[a-z]\.$", ln.text) and re.search(r"[^\W\d_]{3}", ln.text):
                mid = (ln.x0 + ln.x1) / 2 - (right - width / 2)
                starts = not re.match(r"\W*[a-z]", ln.text)
                centred = starts and abs(mid) < 0.06 * width and ln.x1 - ln.x0 < 0.75 * width and ln.left > 2.5
                alone = (prev is None or ln.gap >= 1.3) and (nxt is None or nxt.gap >= 1.3 or nxt.left > ln.left + 1 or ln.size > 1.15 * body)
                if NOTES.match(ln.text) and len(ln.ws) <= 6 and (caps(ln.text) or alone):
                    hit = (1, 1, True)
                elif not typed and ln.size >= 1.25 * body and ln.sure and starts and (prev is None or last_ended(paras, new_page) or ln.gap >= 1.5):
                    n = 1
                    while k + n < len(upper) and n < 4 and upper[k + n].size >= 1.2 * body and abs(upper[k + n].size - ln.size) < 0.12 * ln.size:
                        n += 1
                    hit = (n, 1 if ln.size >= 1.5 * body else 2, False)
                elif (alone and (caps(ln.text) or centred) or centred and caps(ln.text)) and not note_start(ln):
                    hit = (1, 2, False)
                elif section is None and ln.x1 < right - 0.1 * width and last_ended(paras, new_page) and (nxt is None or nxt.gap >= 1.3 or nxt.left > 0.9 or centred):
                    ls_ = [w for w in ln.ws if sum(c.isalpha() for c in w.t) >= 3]
                    marked = ls_ and sum(w.it for w in ls_) >= 0.75 * len(ls_)      # all of it underlined or in italics
                    counted = re.match(r"([A-Z]|[IVX]{1,5}|\d{1,2}|[a-h])[.)]\s+\W?[A-Z]", ln.text)
                    if marked and counted or centred and (marked or counted):
                        hit = (1, 2 if centred else 3, False)
            if hit:
                n, level, known = hit
                p = Para("h", i, min(level, 4))
                p.sure = known
                for x in upper[k:k + n]:
                    p.ws += x.ws
                text = " ".join(w.t for w in p.ws)
                if NOTES.match(text):
                    section = p
                    groups.append((text, i, {}))
                    p.group = len(groups) - 1
                elif section is not None:       # a title inside the notes: the next list, or the end of the notes
                    after = [note_start(x) for x in upper[k + n:k + n + 1]]
                    if not after or (after[0] and after[0][0] <= 2):
                        groups.append((text, i, {}))
                    else:
                        section = None
                if not known:
                    facts["heads"].append((i, text))
                if new_page:
                    p.ws.insert(0, W(f"[p. {shown}]" if labels[i] else f"[{shown}]", 0, 0, 0, 0))
                    p.ws[0].mark = ("page", i)
                    new_page = False
                paras.append(p)
                prev = upper[k + n - 1]
                k += n
                continue
            last = next((p for p in reversed(paras)), None)
            deep = ln.edge and ln.left > 1.1 and nxt is not None and nxt.edge and nxt.left > 1.1 and abs(nxt.left - ln.left) < 0.7 and nxt.gap < 1.25
            fresh, kind, num = False, "q" if (deep or ln.left > 2.2) and prev is not None else "p", None
            if section is not None and prev is None and paras and paras[-1].kind == "h" and not groups[-1][2] and not note_start(ln):
                section = None                  # the title at the foot of the last page did not begin a list
            if section is not None:
                kind = "n"
                g = groups[-1][2]
                s = note_start(ln)
                top = max(g, default=0)
                if s and (s[0] == top + 1 or (s[1] and top < s[0] <= top + 4) or (s[1] and top < s[0] and not g)):
                    fresh, num = True, s[0]
                elif s and s[0] == 1 and top >= 2 and (s[1] or (prev is not None and END.search(prev.text))):         # numbering starts again without a title
                    groups.append((groups[-1][0], i, {}))
                    fresh, num = True, 1
                elif last is None or last.kind == "h":
                    fresh = True
                elif prev is not None and ln.edge and END.search(prev.text) and ln.left > 0.9 and prev.left < ln.left - 0.7:
                    fresh = True                # a second paragraph of the same note
            elif last is None or last.kind == "h":
                fresh = True
            elif prev is None:                       # the first line of a page
                before_end = END.search(last.ws[-1].t) if last.ws else True
                fresh = bool(ln.left > 0.9 or (before_end and prev_right_end))
                if fresh and deep:
                    kind = "q"
                elif not fresh:
                    kind = last.kind
                else:
                    kind = "p"
            else:
                a, b = prev.left, ln.left
                short = prev.x1 < right - 0.12 * width
                ends = END.search(prev.text)
                hang = hanging and b < 0.7 and ln.edge and (ends or short)     # bibliographies: first line out, the rest in
                ends = ends or prev.text.endswith((")", '"', "\u201d", "]", "*")) and short
                if ln.brk and (ends or not ln.edge or len(ln.text) > 150):
                    fresh = True
                elif last.kind == "q":
                    fresh = ln.edge and (ln.gap >= 1.3 or (b < last.level / 10 - 0.6 and (ends or ln.gap > 1.15)) or (b > last.level / 10 + 0.8 and ends))
                    kind = "q" if deep else "p"
                elif ln.gap >= 1.6 or (ln.gap >= 1.25 and (ends or b > 0.9)):
                    fresh = True
                elif ends and b > 0.9 and a < b - 0.7:
                    fresh = last.kind != "b"
                elif b > 2 and a < 0.7 and ln.edge and prev.x1 < right - 0.06 * width:
                    fresh = last.kind != "b"
                elif short and ends and b < 0.9 and ln.edge:
                    fresh = True
                elif hang and last.kind == "b":
                    fresh = True
                if fresh and kind == "q" and not (nxt and abs(nxt.left - b) < 0.7 and nxt.gap < 1.3):
                    kind = "p"               # one indented line alone begins a paragraph
                if fresh and hang:
                    kind = "b"
                if not fresh:
                    kind = last.kind
            if fresh:
                p = Para(kind, i, round(ln.left * 10) if kind == "q" else 0)
                if kind == "n":
                    p.n, p.group = num, len(groups) - 1
                    if num:
                        groups[-1][2][num] = p
                        cut_start(ln.ws[0])
                paras.append(p)
                last = p
                indents += 0.9 < ln.left < 5
            if new_page:
                w = W(f"[p. {shown}]" if labels[i] else f"[{shown}]", 0, 0, 0, 0)
                w.mark = ("page", i)
                last.ws.append(w)
                new_page = False
            join(last, ln, facts, i)
            prev = ln
            k += 1
        prev_right_end = prev is not None and (prev.x1 < right - 0.12 * width or not indents)
        if new_page and paras:
            w = W(f"[p. {shown}]" if labels[i] else f"[{shown}]", 0, 0, 0, 0)
            w.mark = ("page", i)
            (paras[-1].ws.append(w) if paras[-1].kind != "h" else paras.append(Para("p", i)) or paras[-1].ws.append(w))
        if lower:
            foot_notes(i, upper, lower, foot, last_foot, facts, labels, body)
            here = [p for (pg, _), p in foot.items() if pg == i]
            last_foot = here[-1] if here else last_foot

    link_notes(paras, groups, foot, facts, kept)
    texts = [p for p in paras] + list(foot.values())
    join_words(texts, facts)
    spell(texts, facts, langs, labels)
    facts["quotes"] = quotes(paras)
    facts["counts"] = {"words": sum(bool(w.t) and not (w.mark and w.mark[0] == "page") for p in texts for w in p.ws),
                       "open": len(facts["open"]),
                       "italic": sum(w.it for p in texts for w in p.ws), "foot": len(foot), "collected": sum(len(g[2]) for g in groups)}
    facts["foot"], facts["groups"] = foot, groups
    return paras, facts


def last_ended(paras, new_page):
    p = next((p for p in reversed(paras) if p.ws), None)
    return p is None or p.kind == "h" or bool(END.search(p.ws[-1].t))


def foot_notes(i, upper, lower, foot, before, facts, labels, body):
    """Divide the foot of a page into notes. Each note begins with a number, or with what OCR made of a raised one."""
    above = []
    for ln in upper:
        for w in ln.ws:
            m = note_mark(w, ln)
            if m and m[1] and (m[3] or not above or m[1] == above[-1] + 1):
                above.append(m[1])
            elif m and m[1] is None:
                above.append(above[-1] + 1 if above else 1)
    steps = [b.top - a.top for a, b in zip(lower, lower[1:]) if b.top > a.top]
    blocks = []                  # [lines, number or None, seen clearly]
    top = 0
    for ln in lower:
        s = note_start(ln)
        expect = {top + 1} | ({above[len(blocks)]} if len(blocks) < len(above) else set())
        if s and (s[0] in expect or (s[1] and s[0] in above) or (not blocks and (s[1] or s[0] in above or (before and s[0] == before.n + 1)))
                  or (s[1] and top and top < s[0] <= top + 3)):
            if s[0] > top or not blocks:
                blocks.append([[ln], s[0], True])
                top = s[0]
                cut_start(ln.ws[0])
                continue
        if odd_start(ln):
            blocks.append([[ln], None, False])
            top += 1
            cut_start(ln.ws[0])
            continue
        if not blocks:
            blocks.append([[], 0, True])      # goes on from the page before
        blocks[-1][0].append(ln)
    notes = [b for b in blocks if b[1] != 0]
    # a number that could not be read follows from its place, if the numbers in the text say the same
    agree = len(notes) == len(above) and all(b[1] in (None, n) for b, n in zip(notes, above)) and above == list(range(above[0], above[0] + len(above))) if above else False
    for k, b in enumerate(notes):
        if b[1] is None:
            if agree:
                b[1], b[2] = above[k], True
            else:
                prev = notes[k - 1][1] if k else (above[0] - 1 if above else (before.n if before and not notes[1:] else 0))
                b[1] = prev + 1
                facts["notes"].append((i, b[1], "The number at the start of the note could not be read. It was counted from the notes before it."))
    for ls, n, sure in blocks:
        if n == 0:
            if before is None:
                before = Para("f", i)
                before.n = 0
                foot[(i, 0)] = before
            facts["notes"].append((i, "", "Small text at the foot of the page has no note number. It was added to the end of the note before"
                                   + (f", note {before.n} on page {labels[before.page] or 'scan ' + str(before.page + 1)}." if before.n else ".")))
            before.sure = False
            cur = before
        else:
            while (i, n) in foot:
                n += 1
            cur = Para("f", i)
            cur.n, cur.sure = n, sure
            foot[(i, n)] = cur
        for ln in ls:
            join(cur, ln, facts, i)


def join(p, ln, facts, i):
    """Add a line to a paragraph."""
    if p.ws and ln.ws:
        last = next((w for w in reversed(p.ws) if not (w.mark and w.mark[0] == "page")), None)
        if last and len(last.t) > 1 and last.t[-1] in DASH and last.t[-2].isalpha() and ln.ws[0].t[:1].isalpha():
            last.glue = (i, ln.ws[0])
    p.ws += ln.ws


def join_words(paras, facts):
    """Words divided at the end of a line. The rest of the book decides whether the hyphen belongs to the word."""
    whole = collections.Counter(re.sub(r"^\W+|\W+$", "", w.t).lower() for p in paras for w in p.ws if not w.glue)
    ask = []
    for p in paras:
        k = 0
        while k < len(p.ws):
            w = p.ws[k]
            if w.glue:
                i, nxt = w.glue
                w.glue = False
                at = next((j for j in range(k + 1, min(k + 3, len(p.ws))) if p.ws[j] is nxt), None)
                if at is not None:
                    a, b = re.sub(r"^\W+", "", w.t[:-1]).lower(), re.sub(r"\W+$", "", nxt.t).lower()
                    solid, hyph = whole[a + b], whole[a + "-" + b]
                    keep = w.t[-1] == "-" and (hyph > solid or (nxt.t[:1].isupper() and not w.t[:-1].isupper()))
                    w.t = w.t[:-1] + ("-" if keep else "") + nxt.t
                    w.doubt = w.doubt or nxt.doubt
                    w.it, w.it_doubt = w.it or nxt.it, w.it_doubt or nxt.it_doubt
                    w.mark = nxt.mark or w.mark
                    del p.ws[at]
                    if not solid and not hyph and not keep:
                        ask.append((i, w, a, b))
            k += 1
    facts["hyphens"] = ask


def link_notes(paras, groups, foot, facts, kept):
    """Find the note numbers in the text and tie them to their notes. What does not fit is reported, never forced."""
    labels = facts["labels"]
    where = {}
    for i, ls in enumerate(kept):
        for ln in ls:
            for w in ln.ws:
                where[id(w)] = (i, ln)
    cands = []
    for p in paras:
        if p.kind in ("n", "b") or p.group is not None:
            continue
        for w in p.ws:
            if w.mark or id(w) not in where:
                continue
            i, ln = where[id(w)]
            m = note_mark(w, ln)
            if m:
                cands.append((i, w, m))

    def put(w, m, target, sure=True, why=None):
        w.t, w.mark = m[0], ("note", m[1], m[2], target, sure, why)
    used = set()
    rest = []
    foot_pages = {i for i, _ in foot}
    for i, w, m in cands:
        if (i, m[1]) in foot and (i, m[1]) not in used:
            used.add((i, m[1]))
            p = foot[(i, m[1])]
            put(w, m, p, p.sure or p.page == i and not any(v[0] == i and v[1] == m[1] for v in facts["notes"]), None if p.sure else "the number of the note was not clear")
        else:
            rest.append((i, w, m))
    for (i, n), p in foot.items():
        if (i, n) not in used:
            p.sure = False
            facts["notes"].append((i, n, "The note stands at the foot of the page, but its number was not found in the text above. It is linked at the end of the page's text."))
    # notes collected in lists: the numbers in the text run upwards and start again with each list
    seqs, cur = [], []
    chapter, k = {}, 0              # how many headings come before each word
    for p in paras:
        k += p.kind == "h" and p.level <= 2
        for w in p.ws:
            chapter[id(w)] = k
    if groups:
        left = []
        for i, w, m in rest:
            top = cur[-1][2][1] if cur else 0
            n = m[1]
            new = bool(cur) and chapter[id(w)] > chapter[id(cur[-1][1])]
            if n is None:
                n = 1 if new else top + 1
                m = (m[0], n, m[2], m[3])
            if n == 1 and new and m[3]:
                seqs.append(cur)
                cur = [(i, w, m)]
            elif n == top + 1 or (top < n <= top + (6 if m[3] else 4)):
                cur.append((i, w, m))
            elif n <= 2 and top >= 3:
                seqs.append(cur)
                cur = [(i, w, m)]
            else:
                left.append((i, w, m, len(seqs)))
        if cur:
            seqs.append(cur)
        # lists and runs of numbers in the same order, with the best agreement
        S, G = [{c[2][1] for c in s} for s in seqs], [set(g[2]) for g in groups]
        n, k = len(S), len(G)
        D = [[(0, None)] * (k + 1) for _ in range(n + 1)]
        for a in range(n + 1):
            for b in range(k + 1):
                if a or b:
                    o = []
                    if a:
                        o.append((D[a - 1][b][0] + len(S[a - 1]), "s"))
                    if b:
                        o.append((D[a][b - 1][0] + len(G[b - 1]), "g"))
                    if a and b:
                        o.append((D[a - 1][b - 1][0] + len(S[a - 1] ^ G[b - 1]), "m"))
                    D[a][b] = min(o, key=lambda v: v[0])
        a, b, pair = n, k, {}
        while a or b:
            how = D[a][b][1]
            if how == "m":
                pair[a - 1] = b - 1
            a, b = a - (how in "sm"), b - (how in "gm")
        for si, s in enumerate(seqs):
            g = groups[pair[si]] if si in pair else None
            for i, w, m in s:
                if g and m[1] in g[2]:
                    put(w, m, g[2][m[1]])
                elif m[3] or g:
                    put(w, m, None, False, "no note with this number was found")
                    facts["notes"].append((i, m[1], "Number in the text, but no note with this number was found."))
            if g:
                have = {c[2][1] for c in s}
                for x in sorted(set(g[2]) - have):
                    near = [c for c in s if c[2][1] < x]
                    facts["notes"].append((near[-1][0] if near else s[0][0], x, f"Listed under \u201c{g[0]}\u201d, but its number was not found in the text" +
                                           (f" (expected after note {near[-1][2][1]})." if near else ".")))
                full = set(range(1, max(g[2], default=0) + 1)) - set(g[2])
                for x in sorted(full):
                    facts["notes"].append((g[1], x, f"Missing from the list \u201c{g[0]}\u201d."))
        for gi, g in enumerate(groups):
            if gi not in pair.values() and g[2]:
                facts["notes"].append((g[1], "", f"No numbers in the text were found for the list \u201c{g[0]}\u201d ({len(g[2])} notes)."))
        for i, w, m, si in left:
            g = groups[pair[si]] if si in pair else None
            if m[3] or (g and m[1] in g[2]):
                put(w, m, g[2].get(m[1]) if g else None, False, "the number is out of order")
                facts["notes"].append((i, m[1], "Number out of order, or used twice."))
    else:
        for i, w, m in rest:
            if m[3]:
                put(w, m if m[1] else (m[0], "?", m[2], m[3]), None, False, "no note with this number was found")
                facts["notes"].append((i, m[1] or "?", "Number in the text, but no note with this number was found" + (" on the page." if foot_pages else ".")))
            elif i in foot_pages or len(foot_pages) > 2:
                w.mark = ("ask", "a number stands against this word; it may be a note number")
                facts["notes"].append((i, m[1], f"\u201c{w.t}\u201d may end in a note number; it was left as it is."))
    # notes whose number was not found hang on the last word of their page
    for (i, n), p in foot.items():
        if (i, n) not in used:
            ws = [w for q in paras for w in q.ws if id(w) in where and where[id(w)][0] == i and not w.mark and w.t]
            if ws:
                put(ws[-1], (ws[-1].t, n, ""), p, False, "the number was not found in the text; its real place is somewhere on this page")
    order = collections.Counter((i, n) for i, n, _ in facts["notes"])
    facts["notes"] = sorted(dict.fromkeys(facts["notes"]), key=lambda v: (v[0], str(v[1]).zfill(4)))
    return order


def quotes(paras):
    """Paragraphs in which double quotation marks do not come in pairs."""
    out = []
    for p in paras:
        if p.kind not in ("p", "q"):
            continue
        t = " ".join(w.t for w in p.ws if not (w.mark and w.mark[0] == "page"))
        n = t.count('"')
        if n % 2 or t.count("\u201c") != t.count("\u201d") and "\u201e" not in t:
            k = max(t.rfind('"'), t.rfind("\u201c"), t.rfind("\u201d"))
            out.append((p.page, t[max(0, k - 45):k + 45].strip()))
    return out


def spell(paras, facts, langs, labels):
    """Words that no dictionary knows, once each, with a frequent look-alike from the same book if there is one."""
    names = [d for lg in langs.split("+") for d in DICTS.get(lg, [])]
    have = collections.defaultdict(list)
    for p in paras:
        page = p.page
        for w in p.ws:
            if w.mark and w.mark[0] == "page":
                page = w.mark[1]
                continue
            for t in re.findall(r"[^\W\d_]+(?:['\u2019][^\W\d_]+)*", w.t):
                if len(t) >= 4:
                    have[t.replace("\u2019", "'")].append(page)
    got = ask_spelling([t.replace("\u017f", "s") for t in have], names)
    facts["spelling"], facts["dicts"] = [], got[1] if got else []
    if not got:
        return
    unknown = got[0]
    common = [t for t, v in have.items() if len(v) >= 2 or t not in unknown]
    for t, v in have.items():
        if t.replace("\u017f", "s") in unknown and len(v) <= 3:
            near = [c for c in difflib.get_close_matches(t, common, 3, 0.86) if c != t and c.lower() not in (t.lower(), t.lower() + "s") and abs(len(c) - len(t)) <= 2
                    and (c not in unknown or len(have[c]) >= 3 * len(v))]
            facts["spelling"].append((v[0], t, sorted(set(v)), near[0] if near else ""))
    facts["spelling"].sort(key=lambda s: (s[0], s[1]))


# ---------- files ---------------------------------------------------------------------------

def free_name(book, name, state):
    """Never write over a file the user may have changed in Word."""
    path = os.path.join(book, name)
    k = 1
    while os.path.exists(path) and state.get(os.path.basename(path)) != doubt.file_sha(path):
        k += 1
        base, ext = os.path.splitext(name)
        path = os.path.join(book, f"{base} ({k}){ext}")
    return path


def export(book, use="aid", typed=None, langs="eng", say=lambda s: None):
    import docxout
    book = os.path.abspath(book)
    say("reading the pages")
    paras, facts = build(book, use, typed, langs)
    if not paras:
        raise CannotExport("no text was found in the book")
    import refs
    name = os.path.basename(book)
    meta = refs.load(book) if os.path.exists(refs.path(book)) else {}
    title = refs.display_title(meta) or name
    facts["title"] = title
    say("writing the Word files")
    at = os.path.join(book, "check", "word.json")
    os.makedirs(os.path.dirname(at), exist_ok=True)
    state = (readaid.read_json(at) or {}).get("files", {})
    out = {}
    with tempfile.TemporaryDirectory(dir=os.path.join(book, "check")) as td:
        for kind, fname, make in (("text", f"{name}.docx", lambda p: docxout.text(paras, facts, p, meta)),
                                  ("report", f"{name} - report.docx", lambda p: docxout.report(paras, facts, p, os.path.basename(out.get("text", ""))))):
            tmp = os.path.join(td, "x.docx")
            make(tmp)
            path = free_name(book, fname, state)
            state[os.path.basename(path)] = doubt.file_sha(tmp)
            os.replace(tmp, path)
            out[kind] = path
    ital = italic_places(paras, facts)
    c = facts["counts"]
    res = {"text": os.path.basename(out["text"]), "report": os.path.basename(out["report"]), "made": time.strftime("%Y-%m-%d %H:%M"), "words": c["words"],
           "open": c["open"], "notes": c["foot"] + c["collected"], "notes_check": len(facts["notes"]), "italics_check": len(ital), "typed": facts["typed"],
           "headings_check": len(facts["heads"])}
    readaid.write_json(at, {"files": state, "last": res})
    return res


def italic_places(paras, facts):
    """[(page, words, reason)]"""
    out = []
    for p in paras + list(facts["foot"].values()):
        page, cur = p.page, None
        for w in p.ws:
            if w.mark and w.mark[0] == "page":
                page = w.mark[1]
                continue
            if w.it_doubt and cur and cur[2] == w.it_doubt:
                cur[1].append(w.t)
            elif w.it_doubt:
                cur = [page, [w.t], w.it_doubt]
                out.append(cur)
            else:
                cur = None
    return sorted(((a, " ".join(b), c) for a, b, c in out), key=lambda v: v[0])


def from_pdf(src, book, say=lambda s: None):
    """A new book folder from a PDF: page pictures and a copy of the PDF. The PDF itself is only read."""
    src, book = os.path.abspath(os.path.expanduser(src)), os.path.abspath(os.path.expanduser(book))
    if not os.path.isfile(src):
        raise CannotExport("there is no such PDF")
    if os.path.isdir(book) and os.listdir(book):
        raise CannotExport("that folder is not empty; give a new one")
    try:
        words = doubt.pdf_words(src)
    except doubt.CannotCheck as e:
        raise CannotExport(str(e))
    if not words:
        raise CannotExport("the PDF has no pages")
    need = 1.5e6 * len(words) + os.path.getsize(src)
    parent = os.path.dirname(book)
    while not os.path.isdir(parent):
        parent = os.path.dirname(parent)
    if shutil.disk_usage(parent).free < need + 1e9:
        raise CannotExport("there is not enough room on the disk")
    os.makedirs(os.path.join(book, "pages"), exist_ok=True)
    for i, (w, h, _) in enumerate(words):
        say(f"page {i + 1} of {len(words)}")
        dpi = min(300, int(5000 * 72 / max(w, h)))
        base = os.path.join(book, "pages", f"{i + 1:04d}_1")
        r = subprocess.run(["pdftoppm", "-f", str(i + 1), "-l", str(i + 1), "-singlefile", "-r", str(dpi), "-jpeg", "-jpegopt", "quality=88", src, base],
                           capture_output=True, timeout=300)
        if r.returncode or not os.path.exists(base + ".jpg"):
            raise CannotExport(f"page {i + 1} could not be drawn")
    has = sum(len(w[2]) for w in words) >= 5 * len(words)
    if has:
        tmp = doubt.book_pdf(book) + ".part"
        shutil.copyfile(src, tmp)
        os.replace(tmp, doubt.book_pdf(book))
    readaid.write_json(os.path.join(book, "from-pdf.json"), {"source": src, "sha256": doubt.file_sha(src), "when": time.strftime("%Y-%m-%d %H:%M"), "text": has})
    return {"pages": len(words), "text": has, "book": book}


# One job at a time for the app: a Word file, or a book folder from a PDF or from photos
JOB = {"kind": None, "state": "idle", "message": "", "book": None, "result": None}
_LOCK = threading.Lock()


def start(kind, book, work):
    with _LOCK:
        if JOB["state"] == "running":
            raise CannotExport("another job of this kind is still running")
        JOB.update(kind=kind, state="running", message="Starting", book=book, result=None)

    def say(t):
        JOB["message"] = t[0].upper() + t[1:]

    def go():
        try:
            res = work(say)
            JOB.update(result=res, message="", state="done")
        except (CannotExport, doubt.CannotCheck) as e:
            JOB.update(state="error", message=str(e)[0].upper() + str(e)[1:] + ".")
        except Exception as e:
            JOB.update(state="error", message=f"It stopped because of a mistake in the program: {type(e).__name__}: {e}")
    threading.Thread(target=go, daemon=True).start()


def last(book):
    """The Word files made last for this book, if they are still there."""
    got = (readaid.read_json(os.path.join(book, "check", "word.json")) or {}).get("last")
    return got if got and all(os.path.exists(os.path.join(book, got[k])) for k in ("text", "report")) else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("book")
    ap.add_argument("--from-pdf", metavar="FILE")
    ap.add_argument("--open", choices=("aid", "pdf"), default="aid", help="text for places that are not decided yet")
    ap.add_argument("--underline", choices=("auto", "italics", "ignore"), default="auto", help="typewritten books: underlining stands for italics")
    ap.add_argument("--lang", default="eng", help="for the spelling list, e.g. eng+deu")
    a = ap.parse_args()
    try:
        if a.from_pdf:
            print(json.dumps(from_pdf(a.from_pdf, a.book, print)))
        else:
            print(json.dumps(export(a.book, a.open, {"auto": None, "italics": True, "ignore": False}[a.underline], a.lang, print), indent=1))
    except (CannotExport, doubt.CannotCheck) as e:
        sys.exit(str(e)[0].upper() + str(e)[1:] + ".")


if __name__ == "__main__":
    main()
