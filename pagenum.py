#!/usr/bin/env python3
"""Lines of recognised text with their positions, and the page numbers printed on the pages.

A single number is easily misread, so a number only counts when neighbouring pages agree with it:
if one page says 41 and the page three further on says 44, both are believed. Arabic numbers, roman
numerals and folios (12r, 12v, or 12 on every second page) are handled, and numbering that starts
again or jumps simply forms a new run.

Used by toc.py (contents entries -> pages) and by the missing-page check.
"""
import html
import re
import statistics
import subprocess
import unicodedata

WORD = re.compile(r'<word xMin="([\d.-]+)" yMin="([\d.-]+)" xMax="([\d.-]+)" yMax="([\d.-]+)">(.*?)</word>', re.S)
PAGE = re.compile(r'<page width="([\d.]+)" height="([\d.]+)">')


class Line:
    __slots__ = ("words", "x0", "y0", "x1", "y1", "size", "text")

    def __init__(self, words):
        self.words = words   # [(x0, y0, x1, y1, text)] from left to right, in points from the top left
        self.x0, self.x1 = words[0][0], max(w[2] for w in words)
        self.y0, self.y1 = min(w[1] for w in words), max(w[3] for w in words)
        self.size = statistics.median(w[3] - w[1] for w in words)
        self.text = " ".join(w[4] for w in words)

    @property
    def rect(self):
        return [self.x0, self.y0, self.x1, self.y1]


class Page:
    def __init__(self, width, height, lines):
        self.width, self.height, self.lines = width, height, lines
        self.extra = []     # [(token, rect, alone)] page numbers that reading the whole page missed


def group(words):
    """Words -> lines from top to bottom. Wide gaps stay in one line (contents pages have them)."""
    lines = []
    for w in sorted(words, key=lambda w: (w[1] + w[3]) / 2):
        mid, h = (w[1] + w[3]) / 2, w[3] - w[1]
        best = None
        for ln in lines[-6:]:
            m = statistics.fmean((v[1] + v[3]) / 2 for v in ln)
            hh = statistics.fmean(v[3] - v[1] for v in ln)
            if abs(mid - m) < 0.45 * min(max(h, 1), max(hh, 1)) + 1:
                best = ln
        if best is None:
            lines.append([w])
        else:
            best.append(w)
    return sorted((Line(sorted(ln)) for ln in lines), key=lambda ln: ln.y0 + ln.y1)


def read_pages(pdf):
    """[Page] from the PDF's text layer."""
    r = subprocess.run(["pdftotext", "-bbox", pdf, "-"], capture_output=True, timeout=600)
    if r.returncode:
        raise RuntimeError("the text of the PDF could not be read")
    out = []
    parts = r.stdout.decode("utf-8", "replace").split("<page ")[1:]
    for part in parts:
        m = PAGE.match("<page " + part)
        words = [(float(a), float(b), float(c), float(d), html.unescape(t).strip()) for a, b, c, d, t in WORD.findall(part)]
        words = [w for w in words if w[4] and w[2] > w[0] and w[3] > w[1]]
        out.append(Page(float(m.group(1)), float(m.group(2)), group(words)))
    return out


# ---------- one number ---------------------------------------------------------------

ROMAN = re.compile(r"m{0,3}(cm|cd|d?c{0,4})(xc|xl|l?x{0,4})(ix|iv|v?i{0,4})")
RV = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
AS_DIGIT = str.maketrans({"O": "0", "o": "0", "Q": "0", "D": "0", "l": "1", "I": "1", "i": "1", "|": "1", "!": "1",
                          "]": "1", "Z": "2", "z": "2", "S": "5", "s": "5", "B": "8", "g": "9", "q": "9"})
AS_ROMAN = str.maketrans({"1": "i", "!": "i", "|": "i", "j": "i", "y": "v", "u": "v"})
EDGE = " .,:;·•*'\"`~_-\u2013\u2014\u2018\u2019\u201c\u201d()[]{}<>|/\\"


def from_roman(s):
    if not s or not ROMAN.fullmatch(s):
        return None
    v = [RV[c] for c in s]
    return sum(-a if a < b else a for a, b in zip(v, v[1:] + [0]))


def to_roman(n):
    out = ""
    for v, s in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"),
                 (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while n >= v:
            out += s
            n -= v
    return out


def readings(token):
    """[(kind, value, side, repaired)] a printed number could mean. Kinds: a (arabic), r (roman)."""
    t = token.strip(EDGE)
    m = re.fullmatch(r"(?:f|ff|fol|p|pp|s|page|seite)\.?\s*(\S+)", t, re.I)
    if m and re.search(r"\d", m.group(1)):
        t = m.group(1)
    if not t or len(t) > 9:
        return []
    out = []
    m = re.fullmatch(r"(\d{1,4})\s?([rv]?)", t)
    if m:
        return [("a", int(m.group(1)), m.group(2), False)]
    if len(t) <= 5 and re.search(r"\d", t):
        side = {"r": "r", "v": "v", "y": "v", "V": "v"}.get(t[-1], "") if len(t) > 1 else ""
        fixed = (t[:-1] if side else t).translate(AS_DIGIT)
        if fixed.isdigit() and len(fixed) <= 4:
            out.append(("a", int(fixed), side, True))
    low = t.lower()
    v = from_roman(low)
    if v:
        out.append(("r", v, "", False))
    else:
        for f in (low.translate(AS_ROMAN), low.translate(AS_ROMAN).replace("l", "i"),
                  re.sub(r"(?<=[ivx])l|l(?=i)", "i", low.translate(AS_ROMAN))):
            v = from_roman(f)
            if v:
                out.append(("r", v, "", True))
                break
    if len(t) <= 3 and not out and re.fullmatch(r"[lIiOoSsBZzgq|!]+", t):   # e.g. "ll" for 11
        fixed = t.translate(AS_DIGIT)
        if fixed.isdigit():
            out.append(("a", int(fixed), "", True))
    return out


def spots(img):
    """[(x0, y0, x1, y1)] in pixels of small separate marks where a page number can stand."""
    import cv2
    H, W = img.shape
    out = []
    for top in (True, False):
        y = 0 if top else int(0.86 * H)
        strip = img[:int(0.14 * H)] if top else img[y:]
        if strip.std() < 2:
            continue
        smooth = cv2.medianBlur(strip, 3)
        t, bw = cv2.threshold(smooth, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        if bw.mean() > 60:      # not dark print on light paper
            continue
        n, _, st, _ = cv2.connectedComponentsWithStats(bw)
        marks = [tuple(int(v) for v in st[i][:4]) for i in range(1, n) if 0.006 * H < st[i][3] < 0.03 * H and st[i][2] < 0.05 * W]
        marks = [m for m in marks if m[0] > 0.01 * W and m[0] + m[2] < 0.99 * W]
        rows = []
        for m in sorted(marks, key=lambda m: m[1] + m[3] / 2):
            if rows and abs(m[1] + m[3] / 2 - sum(k[1] + k[3] / 2 for k in rows[-1]) / len(rows[-1])) < 0.6 * m[3]:
                rows[-1].append(m)
            else:
                rows.append([m])
        for row in rows[:2] if top else rows[-2:]:
            row.sort()
            size = max(m[3] for m in row)
            blobs = [[row[0]]]
            for m in row[1:]:
                last = max(k[0] + k[2] for k in blobs[-1])
                if m[0] - last > 1.3 * size:
                    blobs.append([])
                blobs[-1].append(m)
            for b in {0, len(blobs) - 1}:
                x0, x1 = min(k[0] for k in blobs[b]), max(k[0] + k[2] for k in blobs[b])
                if x1 - x0 < 0.12 * W:
                    out.append((x0, y + min(k[1] for k in blobs[b]), x1, y + max(k[1] + k[3] for k in blobs[b])))
    return out


def read_spots(pdf, pages, dpi=300):
    """Look again, closer, at the pages on which no number was read: OCR of a whole page often drops a single
    digit standing alone. Fills page.extra; the PDF is not changed."""
    import concurrent.futures
    import os

    import cv2
    import numpy as np

    def one(i):
        p = pages[i]
        r = subprocess.run(["pdftoppm", "-f", str(i + 1), "-l", str(i + 1), "-singlefile", "-r", str(dpi), "-gray", pdf],
                           capture_output=True, timeout=120)
        img = cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_GRAYSCALE) if r.returncode == 0 and r.stdout else None
        if img is None:
            return
        k = 72 / dpi
        for x0, y0, x1, y1 in spots(img)[:6]:
            mx, my = (x0 + x1) / 2 * k, (y0 + y1) / 2 * k
            if any(w[0] <= mx <= w[2] and w[1] <= my <= w[3] and len(ln.words) > 1 for ln in p.lines for w in ln.words):
                continue        # part of a line that was read, such as the 3 of "3. A Quarrel over the Mill"
            crop = img[max(0, y0 - 6):y1 + 6, max(0, x0 - 6):x1 + 6]
            crop = cv2.copyMakeBorder(crop, 30, 30, 40, 40, cv2.BORDER_CONSTANT, value=int(np.percentile(crop, 90)))
            t = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "7", "--dpi", str(dpi),
                                "-c", "tessedit_char_whitelist=0123456789ivxlcrv"], input=cv2.imencode(".png", crop)[1].tobytes(),
                               capture_output=True, timeout=60, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
            tok = "".join(t.stdout.decode("utf-8", "replace").split())
            if tok and readings(tok):
                p.extra.append((tok, [x0 * k, y0 * k, x1 * k, y1 * k], 1.0))
    todo = [i for i, p in enumerate(pages) if not any(alone and readings(tok) for tok, _, alone in edge_tokens(p))]
    try:
        with concurrent.futures.ThreadPoolExecutor(max(1, (os.cpu_count() or 2) - 1)) as ex:
            list(ex.map(one, todo))
    except (OSError, subprocess.TimeoutExpired):
        pass        # without Tesseract only the PDF's own text is used
    return len(todo)


# ---------- the numbers of a whole book --------------------------------------------------

class Number:
    """The number of one page. source: read, repaired (a likely misreading), counted (from its neighbours)."""
    __slots__ = ("kind", "value", "side", "source", "seen", "rect", "support")

    def __init__(self, kind, value, side, source, seen="", rect=None, support=0):
        self.kind, self.value, self.side, self.source = kind, value, side, source
        self.seen, self.rect, self.support = seen, rect, support

    @property
    def label(self):
        return (to_roman(self.value) if self.kind == "r" else str(self.value)) + self.side


CHAPTER = re.compile(r"(part|book|volume|vol|section|chapter|chap|teil|buch|band|kapitel|abschnitt|partie|livre|tome|chapitre|"
                     r"liber|lib|caput|cap|pars|parte|libro|cap[ií]tulo|appendix|anhang|no|nr)\.?$", re.I)


def edge_tokens(page):
    """[(token, rect, alone)] where a page number can stand: at the ends of the top and bottom lines.
    alone: 1 for a number on its own, 0.8 beside a running head, 0 for the end of any other line."""
    lines = [ln for ln in page.lines if re.search(r"\w", ln.text)]
    if not lines:
        return list(page.extra)
    out, seen = list(page.extra), set()
    for zone, part in (("top", lines[:2]), ("foot", lines[-2:])):
        for ln in part:
            if id(ln) in seen:
                continue
            seen.add(id(ln))
            mid = (ln.y0 + ln.y1) / 2 / page.height
            if (zone == "top" and mid > 0.22) or (zone == "foot" and mid < 0.75):
                continue
            ws = [w for w in ln.words if re.search(r"\w", w[4])]
            alone = len(ws) == 1 or (len(ws) == 2 and re.fullmatch(r"(p|pp|page|seite|f|fol|ff)\.?", ws[0][4].strip(EDGE), re.I))
            if len(ws) > 1 and CHAPTER.match(ws[-2][4]):
                ws = ws[:-1]        # the 4 of CHAPTER 4 is not a page number
            for w in ([ws[-1]] if alone else [ws[0], ws[-1]] if ws else []):
                # bare digits at the end of a running head are nearly as sure as a number standing alone
                headline = len(ws) <= 9 and ln is part[0 if zone == "top" else -1] and re.fullmatch(r"\d{1,4}[rv]?", w[4])
                out.append((w[4], list(w[:4]), 1.0 if alone else 0.8 if headline else 0.0))
    return out


def printed(pages, detail=None):
    """(one Number or None per page, step, numbers that were read but do not fit [(page, text, rect)]).

    step: how much the number grows per page: 1, 0.5 (folios, or numbers on every second page) or 2 (spreads).
    """
    n = len(pages)
    cands = []
    for p in pages:
        c = {}
        for tok, rect, alone in edge_tokens(p):
            for kind, value, side, fixed in readings(tok):
                if value and (kind, value, side) not in c:
                    c[(kind, value, side)] = (tok, rect, alone, fixed)
        cands.append(c)
    folio = sum(any(s for _, _, s in c) for c in cands) >= max(2, 0.1 * n)

    def place(kind, value, side, step):
        """Position on a scale where consecutive pages differ by exactly 1."""
        if folio and kind == "a":
            return 2 * value + (side == "v")
        return value / step

    def weight(tok, rect, alone, fixed):
        return alone if alone and not fixed else 0.5 if alone else 0.25

    def course(step):
        """The course of numbering with the fewest breaks. A break costs as much as nearly two clearly read
        numbers that do not fit, so one misread number, or one page out of place, does not move it.
        Returns (cost, [(kind, offset) per page])."""
        at = [{} for _ in range(n)]      # page -> (kind, offset) -> cost when the page follows it
        off = []
        for i, c in enumerate(cands):
            solo = any(v[2] == 1 and not v[3] for v in c.values())
            for key, v in c.items():
                k = (key[0], round(place(*key, step) - i, 2))
                # a number inside a line counts less when another one stands alone on the page
                at[i][k] = min(at[i].get(k, 9), (0.1 if v[3] else 0.0) + (0.6 if solo and v[2] < 1 else 0.0))
            off.append(max((weight(*v) for v in c.values()), default=0.0))
        states = sorted({k for d in at for k in d})
        if not states:
            return 0.0, [None] * n
        cost = {k: at[0].get(k, off[0]) for k in states}
        back = []
        for i in range(1, n):
            cheap = {kind: min(((c, k) for k, c in cost.items() if k[0] == kind), default=None) for kind in "ar"}
            new, came = {}, {}
            for k in states:
                best, src = cost[k], k
                for kind, got in cheap.items():
                    if got and got[1] != k and got[0] + (1.0 if kind == "r" and k[0] == "a" else 1.8) < best:
                        best, src = got[0] + (1.0 if kind == "r" and k[0] == "a" else 1.8), got[1]
                new[k], came[k] = best + at[i].get(k, off[i]), src
            cost = new
            back.append(came)
        k = min(cost, key=cost.get)
        total, path = cost[k], [k]
        for came in reversed(back):
            k = came[k]
            path.append(k)
        return total, path[::-1]
    options = []
    for step in ((0.5,) if folio else (1, 0.5, 2)):
        total, path = course(step)
        hits = [i for i in range(n) if path[i] and any((k[0], round(place(*k, step) - i, 2)) == path[i] for k in cands[i])]
        options.append((total, -len(hits), step, path, hits))
    options.sort(key=lambda o: (round(o[0] + 0.5 * (o[2] != 1 and not folio), 2), o[1]))
    _, _, step, path, hits = options[0]
    need = 2 if n >= 8 else 1
    out = [None] * n
    stray = []
    for i in hits:
        same = sum(1 for j in hits if path[j] == path[i])
        if same < need:
            continue
        key = min((k for k in cands[i] if (k[0], round(place(*k, step) - i, 2)) == path[i]), key=lambda k: (cands[i][k][3], not cands[i][k][2]))
        tok, rect, alone, fixed = cands[i][key]
        out[i] = Number(*key, "repaired" if fixed else "read", tok, rect, same)
    pos = {i: place(o.kind, o.value, o.side, step) for i, o in enumerate(out) if o}
    if detail is not None:      # for pagecheck.py: what was read, before the pages in between are counted
        detail.update(pos=pos, place=place, cands=cands, folio=folio, step=step, read=list(out))

    def counted(kind, where, like):
        if where != int(where):
            return None
        if folio and kind == "a":
            return Number("a", int(where) // 2, "v" if int(where) % 2 else "r", "counted")
        v = where * step
        side = ""
        if step == 0.5 and v != int(v):
            v, side = int(v), "v"
        return Number(kind, int(v), side, "counted") if v >= 1 else None
    if detail is not None:
        detail["name"] = counted
    known = sorted(pos)
    for a, b in zip(known, known[1:]):      # between two pages that agree
        if b - a > 1 and out[a].kind == out[b].kind and pos[b] - pos[a] == b - a:
            for i in range(a + 1, b):
                out[i] = counted(out[a].kind, pos[a] + i - a, out[a])
    if known:                                # before the first and after the last of each run
        for i in range(n - 1, -1, -1):
            if out[i] is None and i + 1 < n and out[i + 1]:
                nx = out[i + 1]
                w = place(nx.kind, nx.value, nx.side, step) - 1
                if (w * step >= 1 if not folio else w >= 2):
                    out[i] = counted(nx.kind, w, nx)
        for i in range(1, n):
            if out[i] is None and out[i - 1]:
                pv = out[i - 1]
                later = next((o for o in out[i:] if o), None)
                if later is None:
                    out[i] = counted(pv.kind, place(pv.kind, pv.value, pv.side, step) + 1, pv)
    for i, c in enumerate(cands):
        for key, (tok, rect, alone, fixed) in c.items():
            if alone and not fixed and (out[i] is None or (key[0], key[1]) != (out[i].kind, out[i].value)) \
                    and re.search(r"\d", tok):
                stray.append((i, tok, rect))
    return out, step, stray


def lookup(numbers, token):
    """[(page index, exact)] for a number as a contents page prints it, best reading first."""
    out = []
    for kind, value, side, fixed in readings(token):
        for i, o in enumerate(numbers):
            if o and o.kind == kind and o.value == value and (not side or not o.side or o.side == side):
                if side == "" and o.side == "v":   # a bare folio number means its front
                    continue
                if i not in [k for k, _ in out]:
                    out.append((i, not fixed))
    return out


def plain(s):
    """Letters and digits only, without accents or case, for comparing titles."""
    s = unicodedata.normalize("NFKD", s.replace("ſ", "s")).lower()
    return "".join(c for c in s if c.isalnum())
