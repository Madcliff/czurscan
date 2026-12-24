#!/usr/bin/env python3
"""A clickable table of contents for a PDF that has text but no bookmarks.

  python3 toc.py propose FILE.pdf              # print what it finds; changes nothing

Entries come from the printed contents page when there is one, otherwise from headings in the text.
Every entry is text found on a page: nothing is made up. Each one says how sure it is:
  high   the title was found as a heading on the page its number points to
  check  only one of the two agrees, or part of it was hard to read
  low    no page could be found, or it may not be a heading; not ticked in the review
Nothing is saved until it has been reviewed in czurscan (see save()). Saving adds bookmarks and links
only; it checks that every page's picture and text is exactly what it was.
"""
import argparse
import csv
import difflib
import glob
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pagecheck  # noqa: E402
import osdep  # noqa: E402
import pagenum  # noqa: E402
from pagenum import plain  # noqa: E402

CONTENTS = ["contents", "tableofcontents", "thecontents", "inhalt", "inhaltsverzeichnis", "inhaltsubersicht",
            "tabledesmatieres", "sommaire", "indice", "indicegeneral", "indexcapitum", "inhoud", "sumario", "contenido"]
NOT_CONTENTS = ["index", "bibliography", "illustrations", "listofillustrations", "abbreviations", "plates", "maps"]
COUNT = (r"[ivxlcdm]+|\d+|[a-h]|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
         r"first|second|third|fourth|fifth|sixth|eins|zwei|drei|vier|f[uü]nf|sechs|sieben|acht|neun|zehn|"
         r"premi[eè]re?|deuxi[eè]me|troisi[eè]me|quatri[eè]me|cinqui[eè]me|un|deux|trois|quatre|cinq|"
         r"primus|secundus|tertius|quartus|prima|secunda|tertia|quarta|primo|secondo|terzo")
KIND = re.compile(r"^(part|book|volume|section|chapter|teil|buch|kapitel|abschnitt|partie|livre|chapitre|"
                  r"liber|caput|pars|parte|libro|cap[ií]tulo|appendix|anhang|appendice)\b\.?(?:\s*(" + COUNT + r")\b)?", re.I)
TOP_KIND = {"part", "book", "volume", "teil", "buch", "partie", "livre", "liber", "pars", "parte", "libro"}
ALONE = {plain(w) for w in ("Introduction Preface Foreword Prologue Epilogue Conclusion Conclusions Bibliography Index "
                            "Acknowledgements Acknowledgments Notes Appendix Abbreviations Einleitung Vorwort Schluss "
                            "Literaturverzeichnis Nachwort Avant-propos Préface Bibliographie Praefatio Prooemium").split()}
NUMBERED = re.compile(r"^\(?(?:\d{1,2}(\.\d{1,2}){0,3}[.):]?|[ivxlcIVXLC]{1,7}[.):]|[A-Ha-h][.):]|[IVX]{2,7})\s*(?=[^\W\d])")
LEADER = re.compile(r"[.\u2026\u00b7_\-\u2013\u2014,:;~*•]+")
STATE = os.path.join(osdep.STATE, "toc")


def alike(a, b):
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if min(len(a), len(b)) < 0.6 * max(len(a), len(b)):
        return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def strip_number(title):
    """The title without "Chapter 3" or "2.1" in front."""
    t = KIND.sub("", title, 1) if KIND.match(title) and KIND.match(title).group(2) else title
    t = t.lstrip(" .:-\u2013\u2014")
    s = NUMBERED.sub("", t, 1)
    return s if len(plain(s)) >= 3 else (t if len(plain(t)) >= 3 else title)


# ---------- the printed contents page ----------------------------------------------------

def leader_token(t):
    """Dots between title and number, and the "cee", "...ee" that OCR makes of them."""
    if LEADER.fullmatch(t):
        return True
    s = t.strip(".,\u2026·_-")
    return len(s) >= 2 and len(set(s.lower())) <= 2 and set(s.lower()) <= set("ceosn") \
        and s.lower() not in ("so", "no", "on", "one", "see", "son", "soon")


def page_number(token):
    """What a word at the end of a contents line can mean, also "Ir" for 1r and "Br" for 3r or 8r."""
    got = pagenum.readings(token)
    m = re.fullmatch(r"([\dlIiOoSsBZzgq|!\]]{1,3})([rvyV])", token.strip(pagenum.EDGE.replace("|", "").replace("]", "")))
    if not got and m:
        for fixed in {m.group(1).translate(pagenum.AS_DIGIT), m.group(1).replace("B", "3").translate(pagenum.AS_DIGIT)}:
            if fixed.isdigit() and int(fixed):
                got.append(("a", int(fixed), "r" if m.group(2) == "r" else "v", True))
    return got


def entry_line(line):
    """(title words, number word or None) of a line on a contents page."""
    ws = [w for w in line.words]
    while ws and LEADER.fullmatch(ws[-1][4]):
        ws.pop()
    if not ws:
        return [], None
    num = None
    last = ws[-1]
    m = re.fullmatch(r"(.*?[.\u2026·_]{2,})\s*(\w{1,6})", last[4])   # "Title.....12" read as one word
    token = m.group(2) if m else last[4]
    got = page_number(token)
    if got and (len(ws) > 1 or m):
        kinds = {k for k, *_ in got}
        gap = last[0] - ws[-2][2] if len(ws) > 1 else 99
        dotted = bool(m) or (len(ws) > 1 and leader_token(ws[-2][4])) or bool(re.search(r"[.\u2026]{2,}$", ws[-2][4]))
        sure = any(k == "a" and not f for k, _, _, f in got)
        # a roman or repaired number needs a gap or dots before it: "Book I" is not a page number
        if sure or dotted or gap > 1.2 * line.size:
            if not ("r" in kinds and not dotted and gap <= 1.2 * line.size):
                num = (last[0], last[1], last[2], last[3], token)
                ws = ws[:-1] + ([(last[0], last[1], last[2], last[3], m.group(1))] if m else [])
    keep = [w for w in ws]
    while keep and leader_token(keep[-1][4]):
        keep.pop()
    out = []
    for i, w in enumerate(keep):
        t = re.sub(r"[.\u2026·_]{2,}.*$", "", w[4]) if i >= len(keep) - 2 else w[4]
        if t and not LEADER.fullmatch(t):
            out.append((*w[:4], t))
        elif t in ("-", "\u2013", "\u2014", "&"):
            out.append((*w[:4], t))
    return out, num


def erase_leaders(img):
    """(picture without the rows of dots between titles and numbers, how many such rows there were)."""
    import cv2
    import numpy as np
    _, bw = cv2.threshold(cv2.GaussianBlur(img, (3, 3), 0), 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    n, _, st, mid = cv2.connectedComponentsWithStats(bw)
    if n < 20:
        return img, 0
    w, h = st[:, cv2.CC_STAT_WIDTH], st[:, cv2.CC_STAT_HEIGHT]
    tall = h[1:][(h[1:] > 6) & (h[1:] < img.shape[0] / 12) & (w[1:] < img.shape[1] / 6)]
    if not len(tall):
        return img, 0
    # about the height of small letters; the dots themselves can outnumber the letters, so leave them out
    size = float(np.median(tall[tall > 0.45 * np.percentile(tall, 95)]))
    dots = [i for i in range(1, n) if 2 <= h[i] <= 0.5 * size and 2 <= w[i] <= 0.6 * size]
    dots.sort(key=lambda i: mid[i][1])
    rows, cur = [], []
    for i in dots:
        if cur and mid[i][1] - mid[cur[-1]][1] > 0.2 * size:
            rows.append(cur)
            cur = []
        cur.append(i)
    rows.append(cur)
    out, count = img.copy(), 0
    paper = int(np.median(img))
    for row in rows:
        row.sort(key=lambda i: mid[i][0])
        run, found = [], False
        for i in row + [None]:
            if i is not None and (not run or mid[i][0] - mid[run[-1]][0] < 2.2 * size):
                run.append(i)
                continue
            if len(run) >= 5:
                found = True
                for k in run:
                    x, y = st[k][0], st[k][1]
                    out[max(0, y - 2):y + h[k] + 2, max(0, x - 2):x + w[k] + 2] = paper
            run = [i] if i is not None else []
        count += found
    return out, count


def picture(pdf, i, dpi):
    import cv2
    import numpy as np
    r = subprocess.run(["pdftoppm", "-f", str(i + 1), "-l", str(i + 1), "-singlefile", "-r", str(dpi), "-gray", pdf],
                       capture_output=True, timeout=120)
    return cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_GRAYSCALE) if r.returncode == 0 and r.stdout else None


def reread(pdf, i, page, lang, dpi=300):
    """The page read again from a temporary picture without dot leaders, which spoil whole lines for OCR.
    Only used here: the PDF's own text is not changed. None if there are no leaders or no Tesseract."""
    import cv2
    import numpy as np
    img = picture(pdf, i, dpi)
    if img is None:
        return None
    rough = float(np.median(np.abs(img[::2, 1::2][:, :-1].astype(np.int16) - img[::2, ::2][:, :img[::2, 1::2].shape[1] - 1])))
    if rough > 3:
        img = cv2.GaussianBlur(cv2.medianBlur(img, 5), (0, 0), 1.2)
    img, rows = erase_leaders(img)
    if rows < 2 and rough <= 3:
        return None
    try:
        r = subprocess.run(["tesseract", "stdin", "stdout", "-l", lang, "--psm", "6", "--dpi", str(dpi), "tsv"],
                           input=cv2.imencode(".png", img)[1].tobytes(), capture_output=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode:
        return None
    k = 72 / dpi
    words, heights = [], {}
    for row in csv.DictReader(r.stdout.decode("utf-8", "replace").splitlines(), delimiter="\t", quoting=csv.QUOTE_NONE):
        if row["level"] == "5" and (row["text"] or "").strip() and float(row["conf"]) > 5:
            x, y, w, h = (int(row[c]) * k for c in ("left", "top", "width", "height"))
            words.append((x, y, x + w, y + h, row["text"].strip(), (row["block_num"], row["par_num"], row["line_num"])))
    lines = {}
    for w in words:
        lines.setdefault(w[5], []).append(w)
    out = []
    for ws in lines.values():      # one height per line, as in the PDF's text layer
        y0, y1 = min(w[1] for w in ws), max(w[3] for w in ws)
        out += [(w[0], y0, w[2], y1, w[4]) for w in ws]
    return pagenum.Page(page.width, page.height, pagenum.group(out)) if out else None


def look_for_contents(pdf, pages, lang):
    """(indexes of the contents pages, the pages with those read again)."""
    pages = list(pages)
    n = len(pages)
    where = find_contents(pages)
    tried = set()

    def again(i):
        tried.add(i)
        p = reread(pdf, i, pages[i], lang)
        if p:
            pages[i] = p
        return p is not None
    if not where:       # its heading or lines may be too damaged: look for the rows of dots themselves
        front, back = list(range(min(n, 20))), list(range(max(0, n - 8), n))
        for i in dict.fromkeys(front + back):
            img = picture(pdf, i, 150)
            if img is not None and erase_leaders(img)[1] >= 4:
                again(i)
        where = find_contents(pages)
    for _ in range(12):
        todo = [i for i in where + [where[-1] + 1] if i < n and i not in tried] if where else []
        if not todo:
            break
        for i in todo:
            again(i)
        where = find_contents(pages) or where
    return where, pages


def find_contents(pages):
    """Indexes of the printed contents page(s)."""
    n = len(pages)

    def head(p):
        """Position of a "Contents" heading among the first lines, or None."""
        for k, ln in enumerate(p.lines[:4]):
            t = plain(re.sub(r"[\d\W]+", " ", ln.text))
            if any(alike(t, c) >= 0.86 for c in CONTENTS):
                return k
        return None

    def numbered(p):
        vals, tot = [], 0
        for ln in p.lines:
            if not re.search(r"\w{2}", ln.text):
                continue
            tot += 1
            words, num = entry_line(ln)
            if num and sum(c.isalpha() for w in words for c in w[4]) >= 3:
                k = page_number(num[4])
                vals.append(k[0][1] + (0 if k[0][0] == "a" else -1000))
        up = sum(b >= a for a, b in zip(vals, vals[1:]))
        return len(vals), tot, (up / (len(vals) - 1) if len(vals) > 1 else 0)
    found = []
    order = list(range(min(n, max(30, n // 6)))) + list(range(max(0, n - max(12, n // 20)), n))
    for i in dict.fromkeys(order):
        if head(pages[i]) is None:
            continue
        k, tot, up = numbered(pages[i])
        if k >= 2 and k >= 0.3 * tot and up >= 0.6:
            found = [i]
            break
    if not found:      # no readable heading: only a page that is unmistakably a list of titles and numbers
        for i in order[:min(n, max(30, n // 6))]:
            k, tot, up = numbered(pages[i])
            if k >= 6 and k >= 0.6 * tot and up >= 0.9 and not any(
                    plain(ln.text) in NOT_CONTENTS for ln in pages[i].lines[:3]):
                found = [i]
                break
    while found and found[-1] + 1 < n and len(found) < 12:
        p = pages[found[-1] + 1]
        k, tot, up = numbered(p)
        if k >= 2 and k >= 0.5 * tot and up >= 0.7 and not any(plain(ln.text) in NOT_CONTENTS for ln in p.lines[:3]):
            found.append(found[-1] + 1)
        else:
            break
    return found


def contents_entries(pages, where):
    """[{"title", "x", "number", "rects": [(page, rect)], "bold"}] in reading order."""
    raw = []
    for i in where:
        p = pages[i]
        body = [ln for ln in p.lines if re.search(r"\w", ln.text)]
        gaps = [b.y0 - a.y0 for a, b in zip(body, body[1:]) if b.y0 > a.y0]
        usual = statistics.median(gaps) if gaps else 0
        for k, ln in enumerate(body):
            t = plain(re.sub(r"[\d\W]+", " ", ln.text))
            if k < 4 and any(alike(t, c) >= 0.86 for c in CONTENTS):
                raw = [r for r in raw if r["page"] != i]     # what stood above the heading is a running head
                continue
            if k in (0, len(body) - 1) and len(ln.words) <= 2 and pagenum.readings(ln.words[-1][4]):
                continue     # the page's own number
            if t in ("page", "seite", "pages", "folio"):
                continue
            words, num = entry_line(ln)
            title = " ".join(w[4] for w in words).strip(" .,·…_-")
            if len(plain(title)) < 2:
                if num and raw and raw[-1]["number"] is None and raw[-1]["page"] == i:
                    raw[-1]["number"] = num[4]      # the number fell on a line of its own
                continue
            raw.append({"page": i, "title": title, "x": words[0][0] - min(b.x0 for b in body), "number": num and num[4],
                        "rects": [(i, [ln.x0, ln.y0, ln.x1, ln.y1])], "y": ln.y0, "size": ln.size, "usual": usual,
                        "end": (words[-1][2] - min(b.x0 for b in body)) / max(1, max(b.x1 for b in body) - min(b.x0 for b in body))})
    out = []
    for e in raw:
        prev = out[-1] if out else None
        # a title that runs over two lines: the first has no number, and the second is set as its continuation
        if prev and prev["number"] is None and prev["page"] == e["page"]:
            near = e["y"] - prev["y"] <= 1.25 * e["usual"]
            goes_on = e["title"][:1].islower() or prev["title"][-1:] in "-,:&" or \
                re.search(r"\b(of|the|and|in|on|to|for|a|an|von|der|die|das|und|de|la|le|les|des|du|et|with|from)$", prev["title"], re.I)
            # only a line that was full can run over; a short one is an entry that lost its number
            hanging = e["x"] > prev["x"] + 0.5 * e["size"] and prev["end"] > 0.55
            header = KIND.match(prev["title"]) and len(prev["title"].split()) <= 3
            if near and not header and (goes_on or (hanging and e["number"])):
                prev["title"] = (prev["title"][:-1] + e["title"]) if prev["title"].endswith("-") and e["title"][:1].islower() \
                    else prev["title"] + " " + e["title"]
                prev["number"] = e["number"]
                prev["rects"] += e["rects"]
                prev["y"], prev["end"] = e["y"], e["end"]
                continue
        out.append(e)
    return out


def levels(entries):
    """Level 1.. of each contents entry, from how it is numbered and how far it is indented."""
    xs = sorted({round(e["x"], 1) for e in entries})
    steps = []
    size = statistics.median(e["size"] for e in entries)
    for x in xs:
        if not steps or x - steps[-1][-1] > 0.7 * size:
            steps.append([x])
        else:
            steps[-1].append(x)

    def indent(x):
        return next(k for k, s in enumerate(steps) if s[0] - 0.05 <= x <= s[-1] + 0.05)
    lv = [indent(round(e["x"], 1)) for e in entries]
    kinds = [(KIND.match(e["title"]) or [None, ""])[1].lower() for e in entries]
    parts = [k in TOP_KIND and k != "" for k in kinds]
    if any(parts) and not all(parts):       # parts above chapters, even when parts are centred
        rest = [v for v, p in zip(lv, parts) if not p]
        low = min(rest)
        started = False
        out = []
        for v, p in zip(lv, parts):
            started = started or p
            out.append(0 if p else v - low + (1 if started else 0))
        lv = out
    dec = [re.match(r"^\d{1,2}((\.\d{1,2})+)", e["title"]) for e in entries]
    if any(dec) and len(set(lv)) == 1:      # 1, 1.1, 1.1.1 without indents
        lv = [v + (len(m.group(1)) // 2 if m else 0) for v, m in zip(lv, dec)]
    out, prev = [], 0                       # no level may be skipped
    base = min(lv, default=0)
    for v in lv:
        prev = min(v - base + 1, prev + 1, 6)
        out.append(prev)
    return out


# ---------- headings in the text -------------------------------------------------------

def segments(line):
    """A line cut at wide gaps, so columns and side notes do not run together."""
    cur, out = [line.words[0]], []
    for w in line.words[1:]:
        if w[0] - cur[-1][2] > 3 * line.size:
            out.append(pagenum.Line(cur))
            cur = []
        cur.append(w)
    return out + [pagenum.Line(cur)]


class Book:
    """The pages with what is needed to judge headings: body size, line distance, running heads."""

    def __init__(self, pages):
        self.pages = pages
        sizes = [(ln.size, len(ln.text)) for p in pages for ln in p.lines]
        sizes.sort()
        half, acc, self.body = sum(c for _, c in sizes) / 2, 0, 10.0
        for s, c in sizes:
            acc += c
            if acc >= half:
                self.body = s
                break
        gaps = [b.y0 - a.y0 for p in pages for a, b in zip(p.lines, p.lines[1:]) if b.y0 > a.y0]
        self.pitch = statistics.median(gaps) if gaps else 1.4 * self.body
        lefts = [ln.x0 for p in pages for ln in p.lines if len(ln.words) > 5]
        rights = [ln.x1 for p in pages for ln in p.lines if len(ln.words) > 5]
        self.left = statistics.median(lefts) if lefts else 0
        self.right = statistics.median(rights) if rights else 1
        self.numbers, self.step, self.stray = pagenum.printed(pages)
        self.running = self._running()
        self.heads = [self._heads(i) for i in range(len(pages))]

    def top(self, i, count=2):
        """The lines at the very top that can be a running head."""
        return [ln for ln in self.pages[i].lines if re.search(r"\w", ln.text)][:count]

    def _running(self):
        """ids of lines that are running heads: the same words (numbers aside) at the top of other pages."""
        def key(ln):
            if KIND.match(ln.text.strip()) and len(ln.words) <= 4:     # CHAPTER 2 is not a copy of CHAPTER 3
                return plain(ln.text)
            return plain(re.sub(r"\b[\divxlIVXL]+\b", " ", ln.text))
        tops = [[(key(ln), ln) for ln in self.top(i)] for i in range(len(self.pages))]
        out = set()
        for i, ts in enumerate(tops):
            for k, ln in ts:
                if len(k) < 3:
                    if not k:
                        out.add(id(ln))
                    continue
                same = 0
                for j in range(max(0, i - 12), min(len(tops), i + 13)):
                    if j != i and any((k == k2 if KIND.match(ln.text.strip()) else alike(k, k2) >= 0.85) and abs(l2.y0 - ln.y0) < 1.5 * self.body
                                      and l2.size < 1.25 * max(ln.size, 1) and ln.size < 1.25 * l2.size for k2, l2 in tops[j]):
                        same += 1
                if same >= 2 or (same == 1 and ln.size < 1.1 * self.body):
                    out.add(id(ln))
                elif ts[0][1] is ln and ln.size < self.body:      # small, at the top, and it repeats a heading before it
                    if any(alike(k, key(o)) >= 0.85 and o.size > 1.2 * ln.size
                           for j in range(max(0, i - 12), i) for o in self.pages[j].lines[:5]):
                        out.add(id(ln))
        return out

    def _heads(self, i):
        """[(text, line rect, score, size)] of what looks like a heading on a page."""
        p = self.pages[i]
        lines = [ln for ln in p.lines if re.search(r"\w", ln.text) and id(ln) not in self.running]
        out = []
        for k, ln in enumerate(lines):
            for seg in (segments(ln) if len(ln.words) > 1 else [ln]):
                t = re.sub(r"^[^\w(\[\u00ab\u201c\"']+", "", seg.text.strip()).strip()
                letters = sum(c.isalpha() for c in t)
                m = KIND.match(t)
                if letters < 3 and not m:
                    continue
                if len(t.split()) > 16 or letters < 0.5 * len(t.replace(" ", "")):
                    continue
                before = ln.y0 - lines[k - 1].y0 if k else 99
                after = lines[k + 1].y0 - ln.y0 if k + 1 < len(lines) else 99
                big = seg.size / self.body
                caps = t.upper() == t and letters >= 4
                short = seg.x1 - seg.x0 < 0.8 * (self.right - self.left)
                centred = abs((seg.x0 + seg.x1) / 2 - (self.left + self.right) / 2) < 0.06 * (self.right - self.left) \
                    and seg.x0 > self.left + 2 * self.body
                known = plain(t) in ALONE
                numbered = bool(NUMBERED.match(t))
                s = 0.0
                apart = before > 1.6 * self.pitch and after > 1.15 * self.pitch and short
                s += 3 if big >= 1.35 else 2 if big >= 1.18 else 1 if big >= 1.1 and apart else 0
                s += 2 if m and m.group(2) and len(t.split()) <= 12 else 0
                s += 2 if known else 0
                s += 1 if caps and short else 0
                s += 1 if centred else 0
                s += 1 if numbered and short else 0
                s += 1 if apart else 0
                s += 1 if apart and big >= 1.1 and t[:1].isupper() else 0
                s -= 2 if re.search(r"[.,;:]$", t) and not (m or numbered) and big < 1.18 else 0
                s -= 2 if t[:1].islower() else 0
                s -= 2 if not short and len(t.split()) > 6 and not (m and m.group(2)) else 0
                s -= 2 if len(t.split()) > 6 and big < 1.8 and not apart and not (m and m.group(2)) else 0
                s -= 1 if big < 0.85 else 0
                out.append((t, seg.rect, s, seg.size))
        return out

    def find(self, title, i, everywhere=False):
        """(how alike 0..1, rect, is a heading) of the best match for a title on one page."""
        want = {plain(title), plain(strip_number(title))} - {""}
        best = (0.0, None, False)
        lines = [(ln, id(ln) in self.running) for ln in self.pages[i].lines if re.search(r"\w", ln.text)]
        look = {tuple(h[1]): h[2] for h in self.heads[i]}
        for a in range(len(lines)):
            if everywhere and look.get(tuple(lines[a][0].rect), 0) < 2:
                continue
            text = ""
            for b in range(a, min(a + 4, len(lines))):
                text = (text[:-1] if text.endswith("-") else text + " ") + lines[b][0].text
                if len(plain(text)) > 1.8 * max(len(w) for w in want) + 12:
                    break
                got = {plain(text), plain(strip_number(text.strip()))} - {""}
                r = max((alike(x, y) for x in want for y in got), default=0)
                run = lines[a][1]
                good = (r, not run)
                if good > (best[0], best[2]) if abs(r - best[0]) < 0.03 else r > best[0]:
                    best = (r, lines[a][0].rect, not run and look.get(tuple(lines[a][0].rect), 0) >= 1)
        return best


# ---------- proposals ------------------------------------------------------------------

def from_contents(book, where, labels, pages):
    entries = contents_entries(pages, where)
    if not entries:
        return []
    lv = levels(entries)
    n = len(book.pages)
    skip = set(where)
    by_label = {}
    for i, lab in enumerate(labels or []):
        for kind, value, side, fixed in pagenum.readings(lab.split()[-1] if lab.split() else ""):
            if not fixed:
                by_label.setdefault((kind, value, side), i)
    last = -1
    out = []
    for e, level in zip(entries, lv):
        spots = []
        if e["number"]:
            for kind, value, side, fixed in page_number(e["number"]):
                i = by_label.get((kind, value, side), by_label.get((kind, value, "r")) if not side else None)
                if i is not None and i not in skip:
                    spots.append((i, not fixed))
            spots += [s for s in pagenum.lookup(book.numbers, e["number"]) if s[0] not in skip]
        cand = []
        for i, exact in spots:
            r, rect, head = book.find(e["title"], i)
            cand.append((r + 0.1 * head, i, rect if r >= 0.7 else None, r, exact, True))
        best = max(cand, key=lambda c: c[0], default=None)
        # The number may be misread, or count differently: look for the title itself as a heading.
        if best is None or best[3] < 0.75:
            if best:
                near = [i for i in range(max(0, best[1] - 2), min(n, best[1] + 3)) if i != best[1] and i not in skip]
                for i in near:
                    r, rect, head = book.find(e["title"], i, everywhere=True)
                    if r >= 0.82 and head:
                        cand.append((r + 0.05, i, rect, r, False, False))
            if len(plain(strip_number(e["title"]))) >= 4 or len(plain(e["title"])) >= 6:
                for i in range(max(0, last), n):
                    if i in skip:
                        continue
                    r, rect, head = book.find(e["title"], i, everywhere=True)
                    if r >= 0.85 and head:
                        cand.append((r - 0.02 * (i < last), i, rect, r, False, False))
                        if r >= 0.95:
                            break
            best = max(cand, key=lambda c: c[0], default=None)
        item = {"title": e["title"], "level": level, "page": None, "y": None, "from": "contents page", "number": e["number"],
                "lines": e["rects"]}
        if best is None:
            item.update(sure="low", why="no page found" + ("" if e["number"] else "; the contents page gives no number"))
        else:
            _, i, rect, r, exact, by_number = best
            item.update(page=i, y=rect and rect[1])
            if by_number and exact and r >= 0.8 and i >= last:
                item.update(sure="high", why=f'title found on page {e["number"]}')
            elif by_number and r >= 0.8:
                item.update(sure="check" if i < last else "high", why="title found; the number was hard to read"
                            if not exact else "title found, but the page is before the one above")
            elif by_number:
                item.update(sure="check", why=f'the number {e["number"]} fits, but the title was not found on that page')
            else:
                item.update(sure="check", why="title found as a heading, " + (
                    f'but the number {e["number"]} points elsewhere' if e["number"] else "no number on the contents page"))
            if i >= last or by_number and exact:
                last = max(last, i)
        out.append(item)
    def value(o):
        got = [v for k, v, side, fixed in page_number(o["number"] or "") if k == "a" and not side]
        return got[0] if len(got) == 1 else None
    shift = {}
    for o in out:
        if o["page"] is not None and o["y"] is not None and value(o) is not None:
            shift.setdefault(o["page"] - value(o), []).append(o)
    best = max(shift.values(), key=len, default=[])
    if len(best) >= 3 and len(best) > sum(map(len, shift.values())) / 2:
        d = best[0]["page"] - value(best[0])
        for k, o in enumerate(out):
            v = value(o)
            if o["page"] is None and v is not None and 0 <= v + d < n and v + d not in skip:
                lo = max((x["page"] for x in out[:k] if x["page"] is not None), default=0)
                hi = min((x["page"] for x in out[k + 1:] if x["page"] is not None), default=n)
                if lo <= v + d <= hi:
                    o.update(page=v + d, sure="check", why=f"counted from {len(best)} other entries; the title was not found on that page")
    # "PART ONE" without a number of its own: if it was not found, it opens where its first chapter does
    for k, item in enumerate(out):
        if item["page"] is None and item["number"] is None:
            nxt = next((o for o in out[k + 1:] if o["page"] is not None), None)
            if nxt and nxt["level"] > item["level"]:
                item.update(page=nxt["page"], sure="check", why="not found; it is set to the page of the next entry")
    return out


def from_headings(book, skip=()):
    raw = []
    for i, hs in enumerate(book.heads):
        if i in skip:
            continue
        hs = [h for h in hs if h[2] >= 2]
        k = 0
        while k < len(hs):
            t, rect, s, size = hs[k]
            y1, last = rect[3], rect
            j = k + 1
            while j < len(hs) and hs[j][1][1] - last[1] < 2.6 * max(size, hs[j][3]) and len(t.split()) + len(hs[j][0].split()) <= 24 \
                    and (abs(hs[j][3] - size) < 0.2 * size or KIND.match(t)):
                t = t[:-1] + hs[j][0] if t.endswith("-") else t + " " + hs[j][0]
                s, size, last = max(s, hs[j][2]) + 0.5, max(size, hs[j][3]), hs[j][1]
                j += 1
            raw.append({"title": t.strip(" .·-"), "page": i, "y": rect[1], "score": s, "size": size})
            k = j
    seen, keep = [], []
    for r in raw:
        t = plain(r["title"])
        words = r["title"].split()
        odd = sum(bool(re.search(r"\w[^\w\s'\u2019.,:;()\u2013\u2014-]+\w|\w{22,}", w)) for w in words)
        if odd > 0.2 * len(words):
            continue        # not words but spoilt print
        first = not any(id(ln) not in book.running and ln.y0 < r["y"] - 1 and len(plain(ln.text)) > 3 for ln in book.pages[r["page"]].lines)
        if first and any(r["page"] - 12 <= p < r["page"] and (alike(t, o) >= 0.8 or alike(plain(strip_number(r["title"])), o2) >= 0.8)
                         for p, o, o2 in seen):
            continue        # a running head that repeats the heading
        seen.append((r["page"], t, plain(strip_number(r["title"]))))
        keep.append(r)
    raw = keep
    if not raw:
        return []
    # the title page sets a book's largest type; it is not a chapter
    crowded = [i for i in {r["page"] for r in raw} if len(book.pages[i].lines) <= 12
               and sum(len(ln.words) for ln in book.pages[i].lines) < 60 and i <= 4
               and not any(KIND.match(r["title"]) or plain(r["title"]) in ALONE for r in raw if r["page"] == i)]
    raw = [r for r in raw if r["page"] not in crowded]
    sizes = []
    for s in sorted({r["size"] for r in raw}, reverse=True):
        if not sizes or sizes[-1][-1] - s > 0.1 * book.body:
            sizes.append([s])
        else:
            sizes[-1].append(s)
    out, prev = [], 0
    chapters = sum(bool(KIND.match(r["title"]) and KIND.match(r["title"]).group(2)) for r in raw)
    tops = any((KIND.match(r["title"]) or [None, ""])[1].lower() in TOP_KIND for r in raw)
    for r in raw:
        k = next(a for a, s in enumerate(sizes) if s[-1] <= r["size"] <= s[0])
        word = (KIND.match(r["title"]) or [None, ""])[1].lower()
        dec = re.match(r"^\d{1,2}((\.\d{1,2})+)", r["title"])
        lv = 1 if word in TOP_KIND else (2 if tops else 1) if word else k + 1 + (1 if tops and k == 0 and prev else 0)
        if chapters and not word and not dec and plain(r["title"]) not in ALONE:
            lv = max(lv, 3 if tops else 2)      # below the chapters, whatever its size
        if dec:
            lv = max(lv, 1 + len(dec.group(1)) // 2)
        prev = min(lv, prev + 1, 6)
        sure = "check" if r["score"] >= 3 else "low"
        out.append({"title": r["title"], "level": prev, "page": r["page"], "y": r["y"], "from": "heading", "number": None,
                    "lines": [], "sure": "high" if r["score"] >= 4.5 and (word or plain(r["title"]) in ALONE) else sure,
                    "why": "large or separate line that reads like a heading" if r["score"] >= 3 else "may be a heading"})
    per_page = len(out) / max(1, len(book.pages))
    if per_page > 1.5:      # headings everywhere means the signs do not work for this book
        for o in out:
            o.update(sure="low", why="so many lines look like headings that none is certain")
    return out


# ---------- web addresses ---------------------------------------------------------------

DOI = re.compile(r"(?:https?://(?:dx\.)?doi\.org/|doi:?\s*)?(10\.\d{4,9}/[^\s\"<>|\\^`{}\u201c\u201d]+)", re.I)
URL = re.compile(r"(?:https?://|www\.)[^\s\"<>|\\^`{}\u201c\u201d]+", re.I)
HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,18}", re.I)


def tidy(u):
    while u and (u[-1] in ".,;:!?'\"\u2019*" or (u[-1] == ")" and u.count(")") > u.count("("))
                 or (u[-1] == "]" and u.count("]") > u.count("["))):
        u = u[:-1]
    return u


def web_links(pages, taken):
    """Addresses and DOIs in the text that are well formed. They are not opened or looked up."""
    out = []
    for i, p in enumerate(pages):
        for ln in p.lines:
            for k, w in enumerate(ln.words):
                t = w[4].lstrip("(<[\"'\u2018\u201c")
                uri = None
                m = URL.search(t)
                d = DOI.search(t)
                if d and (not m or "doi.org/" in t.lower()):
                    doi = tidy(d.group(1))
                    if len(doi.split("/", 1)[1]) >= 2:
                        uri, shown = "https://doi.org/" + doi, doi
                elif m:
                    shown = tidy(m.group(0))
                    host = re.sub(r"^https?://", "", shown, flags=re.I).split("/")[0].split(":")[0]
                    if HOST.fullmatch(host) and (not host.lower().startswith("www.") or host.count(".") >= 2):
                        uri = shown if shown.lower().startswith("http") else "https://" + shown
                if not uri:
                    continue
                rect = list(w[:4])
                if any(a == i and r[0] < (rect[0] + rect[2]) / 2 < r[2] and r[1] < (rect[1] + rect[3]) / 2 < r[3] for a, r in taken):
                    continue
                at_end = k == len(ln.words) - 1 and (uri[-1] in "/-_=." or ln.x1 > 0.8 * p.width)
                odd = not uri.isascii()
                out.append({"page": i, "rect": rect, "uri": uri, "sure": "check" if at_end or odd else "high",
                            "why": "it ends at the end of a line, so part of it may be on the next" if at_end
                            else "it has unusual characters" if odd else "well formed"})
    return out


def propose(pdf, lang="eng"):
    """Everything to review for one PDF. Changes nothing."""
    import pikepdf
    taken = []
    with pikepdf.open(pdf) as d:
        ol = d.Root.get("/Outlines", None)
        has = ol is not None and ol.get("/First", None) is not None
        labels = [p.label for p in d.pages] if "/PageLabels" in d.Root else None
        for i, p in enumerate(d.pages):
            H = float(p.mediabox[3])
            for a in p.obj.get("/Annots", None) or []:
                if str(a.get("/Subtype", "")) == "/Link" and not str(a.get("/NM", "")).startswith(TAG):
                    x0, y0, x1, y1 = (float(v) for v in a.Rect)
                    taken.append((i, [x0, H - y1, x1, H - y0]))
        if has and str(ol.get("/CzurscanMade", "")):
            has = False
    pages = pagenum.read_pages(pdf)
    entries, where, how = [], [], "none"
    pagenum.read_spots(pdf, pages)
    warnings, numbering = pagecheck.check(pages, labels)
    if not has and pages:
        book = Book(pages)
        where, better = look_for_contents(pdf, pages, lang)
        if where:
            entries, how = from_contents(book, where, labels, better), "contents page"
        if len([e for e in entries if e["page"] is not None]) < 2:
            hs = from_headings(book, set(where))
            if len(hs) > len(entries):
                entries, how = hs, "headings"
        if not entries:
            how = "none"
    return {"has_bookmarks": has, "how": how, "contents_pages": where, "pages": len(pages), "labels": labels, "sizes": [[p.width, p.height] for p in pages],
            "entries": entries, "links": web_links(pages, taken), "warnings": warnings, "numbering": numbering}


# ---------- saving --------------------------------------------------------------------

TAG = "czurscan-toc-"


class CannotSave(Exception):
    pass


def page_prints(path):
    """One checksum per page over everything that is drawn on it: contents, pictures, fonts, boxes."""
    import pikepdf
    out = []
    with pikepdf.open(path) as pdf:
        cache = {}

        def walk(o, h, seen):
            if isinstance(o, (pikepdf.Dictionary, pikepdf.Array, pikepdf.Stream)):
                if o.is_indirect:
                    if o.objgen in seen:
                        return
                    seen.add(o.objgen)
                if isinstance(o, pikepdf.Array):
                    h.update(b"[")
                    for x in o:
                        walk(x, h, seen)
                    return
                if isinstance(o, pikepdf.Stream):
                    if o.objgen not in cache:
                        cache[o.objgen] = hashlib.sha256(o.read_raw_bytes()).digest()
                    h.update(cache[o.objgen])
                for k in sorted(o.keys()):
                    if k not in ("/Parent", "/P", "/Length"):
                        h.update(k.encode())
                        walk(o[k], h, seen)
            else:
                h.update(repr(o).encode())
        for p in pdf.pages:
            h = hashlib.sha256()
            for k in ("/Contents", "/Resources", "/MediaBox", "/CropBox", "/Rotate"):
                if k in p.obj:
                    h.update(k.encode())
                    walk(p.obj[k], h, set())
            out.append(h.hexdigest())
    return out


def text_print(path):
    r = subprocess.run(["pdftotext", "-bbox", path, "-"], capture_output=True, timeout=600)
    return hashlib.sha256(re.sub(rb"<meta[^>]*>|<title>.*?</title>", b"", r.stdout)).hexdigest()


def write(src, dst, entries, links):
    """Write src with bookmarks and links added to dst, and check that the pages are unchanged."""
    import pikepdf
    from pikepdf import Array, Dictionary, Name, String
    import pdfnav
    with pikepdf.open(src) as pdf:
        n = len(pdf.pages)
        H = [float(p.mediabox[3]) for p in pdf.pages]
        old = pdf.Root.get("/Outlines", None)
        if old is not None and old.get("/First", None) is not None and not str(old.get("/CzurscanMade", "")):
            if entries:
                raise CannotSave("the PDF already has its own bookmarks")
        elif old is not None:
            del pdf.Root["/Outlines"]
        for p in pdf.pages:     # links from an earlier save of this same step
            if "/Annots" in p.obj:
                keep = [a for a in p.obj.Annots if not str(a.get("/NM", "")).startswith(TAG)]
                if len(keep) != len(p.obj.Annots):
                    p.obj["/Annots"] = Array(keep)

        def dest(e):
            i = int(e["page"])
            if not 0 <= i < n:
                raise CannotSave(f'"{e["title"]}" points to page {i + 1}, which does not exist')
            y = e.get("y")
            top = H[i] if y is None else min(H[i], H[i] - float(y) + 12)
            return Array([pdf.pages[i].obj, Name.XYZ, None, round(top, 2), None])
        if entries:
            root = pdf.make_indirect(Dictionary(Type=Name.Outlines, CzurscanMade=String("contents")))
            stack, prev_level = [(0, root)], 0
            kids = {}
            for e in entries:
                title = " ".join(str(e["title"]).split())[:500]
                if not title:
                    raise CannotSave("an entry has no title")
                level = max(1, min(int(e["level"]), prev_level + 1))
                prev_level = level
                while stack[-1][0] >= level:
                    stack.pop()
                parent = stack[-1][1]
                o = pdf.make_indirect(Dictionary(Title=String(title), Parent=parent, Dest=dest(e)))
                sib = kids.setdefault(parent.objgen, [])
                if sib:
                    sib[-1]["/Next"], o["/Prev"] = o, sib[-1]
                else:
                    parent["/First"] = o
                parent["/Last"] = o
                sib.append(o)
                stack.append((level, o))

            def count(o):
                c = kids.get(o.objgen, [])
                t = len(c) + sum(count(x) for x in c)
                if c:
                    o["/Count"] = t
                return t
            count(root)
            pdf.Root["/Outlines"] = root
        k = 0
        for e in entries:
            for i, r in e.get("lines") or []:
                pdfnav.add_link(pdf, i, (r[0], H[i] - r[3], r[2], H[i] - r[1]),
                                lambda d, e=e: d.__setitem__("/Dest", dest(e)), f"{TAG}{k}")
                k += 1
        for ln in links:
            if not pdfnav.SAFE_URI.match(ln["uri"]):
                raise CannotSave("not a web address: " + ln["uri"][:80])
            i, r = int(ln["page"]), ln["rect"]
            pdfnav.add_link(pdf, i, (r[0], H[i] - r[3], r[2], H[i] - r[1]),
                            lambda d, u=ln["uri"]: d.__setitem__("/A", Dictionary(S=Name.URI, URI=String(u))), f"{TAG}{k}")
            k += 1
        pdf.save(dst)
    if page_prints(src) != page_prints(dst) or text_print(src) != text_print(dst):
        raise CannotSave("the check that pictures and text are unchanged failed; the PDF was left as it was")


# ---------- the list of PDFs that wait for a review -----------------------------------------

def item_path(key):
    if not re.fullmatch(r"[0-9a-f]{16}", key):
        raise CannotSave("unknown item")
    return os.path.join(STATE, key + ".json")


def store(item):
    os.makedirs(STATE, exist_ok=True)
    p = item_path(item["key"])
    with open(p + ".part", "w") as f:
        json.dump(item, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(p + ".part", p)


def queue(pdf, mode, backup=None, rel=None, lang="eng", zotero_db=None):
    """Find what can be added to a finished PDF and put it on the review list. Returns the item or None."""
    import zotero_clean as z
    pdf = os.path.abspath(pdf)
    key = hashlib.sha256(pdf.encode()).hexdigest()[:16]
    digest = z.sha256(pdf)
    got = propose(pdf, lang)
    for x in got["entries"]:
        x["on"] = x["sure"] != "low" and x["page"] is not None
    for x in got["links"]:
        x["on"] = x["sure"] == "high"
    if not got["entries"] and not got["links"] and not got["warnings"]:
        if os.path.exists(item_path(key)):      # an older result for a PDF that has been made again
            os.remove(item_path(key))
        return None
    item = {"key": key, "pdf": pdf, "sha256": digest, "mode": mode, "lang": lang, "zotero_db": zotero_db,
            "backup": backup and os.path.abspath(backup), "rel": rel, "made": time.strftime("%Y-%m-%d %H:%M"),
            "saved": None, **got}
    store(item)
    return item


def load(key):
    try:
        with open(item_path(key)) as f:
            return json.load(f)
    except (OSError, ValueError):
        raise CannotSave("this item is no longer on the list") from None


def listing():
    out = []
    for p in glob.glob(os.path.join(STATE, "*.json")):
        try:
            with open(p) as f:
                it = json.load(f)
            out.append({"key": it["key"], "name": os.path.basename(it["pdf"]), "pdf": it["pdf"], "mode": it["mode"],
                        "made": it["made"], "saved": it["saved"], "how": it["how"], "entries": len(it["entries"]),
                        "links": len(it["links"]), "warnings": sum(w["sure"] != "low" for w in it.get("warnings", [])),
                        "hints": sum(w["sure"] == "low" for w in it.get("warnings", [])), "there": os.path.exists(it["pdf"])})
        except (OSError, ValueError, KeyError):
            continue
    return sorted(out, key=lambda i: (bool(i["saved"]), i["made"], i["name"]))


def found(it):
    """One line about what waits for review."""
    if not it:
        return "No contents page or headings were found, and the page numbers gave no warnings."
    n = sum(w["sure"] != "low" for w in it["warnings"])
    return (f"To review: {len(it['entries'])} contents entries, {len(it['links'])} web links"
            + (f", {n} warning{'s' if n != 1 else ''} about missing or misplaced pages" if n else "") + ".")


def again(key):
    """Look at the PDF again, dropping what was changed in the review."""
    it = load(key)
    if not os.path.exists(it["pdf"]):
        raise CannotSave("the PDF is no longer there")
    return queue(it["pdf"], it["mode"], it["backup"], it["rel"], it.get("lang", "eng"), it.get("zotero_db"))


def follow(pdf, before, after):
    """czurscan itself changed the text of this PDF: its place on the review list stays valid."""
    p = item_path(hashlib.sha256(os.path.abspath(pdf).encode()).hexdigest()[:16])
    if os.path.exists(p):
        with open(p) as f:
            it = json.load(f)
        if it["sha256"] == before:
            it["sha256"] = after
            store(it)


def dismiss(key):
    os.remove(item_path(key))


def reviewed(item, entries, links):
    """The stored entries and links with the user's changes. Positions always come from the stored item."""
    n = item["pages"]
    out = []
    for e in entries:
        k = e.get("i")
        old = item["entries"][k] if isinstance(k, int) and 0 <= k < len(item["entries"]) else None
        title = " ".join(str(e.get("title") or "").split())
        page = e.get("page")
        on = bool(e.get("on"))
        if on and not title:
            raise CannotSave("an entry that is ticked has no title")
        if on and not (isinstance(page, int) and 0 <= page < n):
            raise CannotSave(f'"{title}" is ticked but has no page between 1 and {n}')
        page = page if isinstance(page, int) and 0 <= page < n else None
        new = dict(old) if old else {"from": "added by you", "number": None, "lines": [], "sure": "high", "why": "added by you", "y": None}
        if old and page != old["page"]:
            new.update(y=None, sure="high", why="page chosen by you")
        new.update(title=title, level=max(1, min(6, int(e.get("level") or 1))), page=page, on=on)
        out.append(new)
    chosen = {k for k in links if isinstance(k, int)}
    return out, [dict(ln, on=i in chosen) for i, ln in enumerate(item["links"])]


SAVING = threading.Lock()


def save(key, entries, links):
    """Put the reviewed entries and links into the PDF. Replaced originals get the same protection as Replace."""
    import zotero_clean as z
    with SAVING:
        item = load(key)
        pdf = item["pdf"]
        if not os.path.exists(pdf):
            raise CannotSave("the PDF is no longer there")
        if z.sha256(pdf) != item["sha256"]:
            raise CannotSave("the PDF has changed since it was read; use Look again first")
        entries, links = reviewed(item, entries, links)
        use, use_links = [e for e in entries if e["on"]], [ln for ln in links if ln["on"]]
        if not use and not use_links and not item["saved"]:
            raise CannotSave("nothing is ticked")
        tmp = pdf + ".toc.tmp"
        backup = None
        try:
            write(pdf, tmp, use, use_links)
            try:
                if item["mode"] == "replace":
                    backup = z.replace_original(pdf, tmp, item["sha256"], item["backup"], item["rel"],
                                                z.ZoteroNotes(item.get("zotero_db")), argparse.Namespace(include_annotated=False))
                else:
                    z.sync(tmp)
                    if z.sha256(pdf) != item["sha256"]:
                        raise CannotSave("the PDF changed while this was being saved")
                    os.replace(tmp, pdf)
                    z.sync(os.path.dirname(pdf))
            except z.CannotCheck as e:
                why = {"Zotero was opened during the run": "Zotero is open; close it and save again",
                       "it was annotated in Zotero during the run": "it has annotations in Zotero"}.get(str(e), str(e))
                raise CannotSave(why + "; the PDF was left as it was") from None
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        item.update(sha256=z.sha256(pdf), saved=time.strftime("%Y-%m-%d %H:%M"), entries=entries, links=links)
        store(item)
        return {"entries": len(use), "links": len(use_links), "backup": backup}


def page_picture(key, page, width=520):
    item = load(key)
    r = subprocess.run(["pdftoppm", "-f", str(page + 1), "-l", str(page + 1), "-singlefile", "-jpeg", "-scale-to-x", str(width),
                        "-scale-to-y", "-1", item["pdf"]], capture_output=True, timeout=60)
    return r.stdout if r.returncode == 0 and r.stdout else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose")
    p.add_argument("pdf")
    p.add_argument("--json", action="store_true")
    p.add_argument("--lang", default="eng", help="Tesseract languages for reading a contents page again")
    q = sub.add_parser("queue", help="put a finished PDF on the review list of czurscan")
    q.add_argument("pdf")
    q.add_argument("--lang", default="eng")
    args = ap.parse_args()
    if args.cmd == "queue":
        it = queue(args.pdf, "copy", lang=args.lang)
        print(found(it))
        return
    got = propose(args.pdf, args.lang)
    if args.json:
        print(json.dumps(got, ensure_ascii=False, indent=1))
        return
    print(f"{got['pages']} pages, from: {got['how']}" + (", keeps its own bookmarks" if got["has_bookmarks"] else ""))
    w = csv.writer(sys.stdout, delimiter="\t")
    for e in got["entries"]:
        w.writerow(["  " * (e["level"] - 1) + e["title"], "page " + str(e["page"] + 1) if e["page"] is not None else "no page",
                    e["sure"], e["why"]])
    for ln in got["links"]:
        w.writerow(["link on page " + str(ln["page"] + 1), ln["uri"], ln["sure"], ln["why"]])


if __name__ == "__main__":
    main()
