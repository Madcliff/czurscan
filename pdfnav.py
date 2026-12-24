#!/usr/bin/env python3
"""Bookmarks, links, page labels and document details, carried from an original PDF to its cleaned one.

Cleaning crops, straightens, splits and flattens pages, so every position is taken through the same
steps as the picture (class Geometry). What cannot be placed for certain is left out and listed,
never guessed. Only web and e-mail addresses and jumps inside the document are kept: anything that
starts a program, runs a script or opens another file is left out.
"""
import re

import cv2
import numpy as np

SAFE_URI = re.compile(r"^(https?://|mailto:)[^\s\x00-\x1f]+$", re.I)
MAX_ITEMS = 20000


# ---------- where a point of the original ends up ---------------------------------

def page_to_pixels(box, rotate, scale):
    """3x3 matrix from PDF points to pixels of the page as pdftoppm -cropbox draws it."""
    x0, y0, x1, y1 = box
    m = {0: [[1, 0, -x0], [0, -1, y1]],
         90: [[0, 1, -y0], [1, 0, -x0]],
         180: [[-1, 0, x1], [0, 1, -y0]],
         270: [[0, -1, y1], [-1, 0, x1]]}[rotate % 360]
    return np.vstack([np.array(m, np.float64) * scale, [0, 0, 1]])


def apply_h(m, pts):
    p = np.c_[np.asarray(pts, np.float64).reshape(-1, 2), np.ones(np.size(pts) // 2)] @ np.asarray(m, np.float64).T
    w = p[:, 2:]
    if (np.abs(w) < 1e-9).any():
        return np.full((len(p), 2), np.nan)
    return p[:, :2] / w


def shift(dx, dy):
    return np.array([[1, 0, dx], [0, 1, dy], [0, 0, 1]], np.float64)


class Geometry:
    """The steps from one rendered page picture to one cleaned page picture."""

    def __init__(self, before=None, half=None, grid=None, after=None, size=None):
        self.before = np.eye(3) if before is None else before   # rendered pixels -> squared-up page
        self.half = half                                         # (x0, x1, h): the part of it that became this page
        self.grid = grid                                         # flattening: (map_x, map_y), new pixel -> old pixel
        self.after = np.eye(3) if after is None else after       # deskew
        self.size = size                                         # (w, h) of the cleaned picture

    def in_half(self, pts):
        """Rendered pixels -> pixels of this page before flattening and deskew."""
        return apply_h(self.before, pts) - [self.half[0], 0]

    def unbend(self, pts):
        """Undo the page curve: find which new pixel shows each old point."""
        if self.grid is None:
            return pts
        gx, gy = self.grid
        gh, gw = gx.shape
        w, h = self.half[1] - self.half[0], self.half[2]
        out = []
        for x, y in pts:
            r, c = np.unravel_index(np.argmin((gx - x) ** 2 + (gy - y) ** 2), gx.shape)
            u = np.array([c, r], np.float64)
            for _ in range(12):   # refine between grid points
                c0, r0 = int(np.clip(u[0], 0, gw - 1.001)), int(np.clip(u[1], 0, gh - 1.001))
                a, b = u[0] - c0, u[1] - r0

                def at(g):
                    p, q, s, t = g[r0, c0], g[r0, c0 + 1], g[r0 + 1, c0], g[r0 + 1, c0 + 1]
                    return ((1 - a) * (1 - b) * p + a * (1 - b) * q + (1 - a) * b * s + a * b * t,
                            (1 - b) * (q - p) + b * (t - s), (1 - a) * (s - p) + a * (t - q))
                (vx, xa, xb), (vy, ya, yb) = at(gx), at(gy)
                e = np.array([x - vx, y - vy])
                if np.abs(e).max() < 0.05:
                    break
                try:
                    u = u + np.clip(np.linalg.solve([[xa, xb], [ya, yb]], e), -2, 2)
                except np.linalg.LinAlgError:
                    break
                u = np.clip(u, 0, [gw - 1, gh - 1])
            ok = np.abs(e).max() < 0.004 * max(w, h)
            out.append([u[0] * (w - 1) / (gw - 1), u[1] * (h - 1) / (gh - 1)] if ok else [np.nan, np.nan])
        return np.array(out)

    def forward(self, pts):
        """Rendered pixels -> cleaned pixels (NaN where the flattening does not reach)."""
        return apply_h(self.after, self.unbend(self.in_half(pts)))


class PageMap:
    """One page of the original: its box, turn and render scale, and the cleaned pages made from it."""

    def __init__(self, box, rotate, scale):
        self.m = page_to_pixels(box, rotate, scale)
        self.geoms = []      # filled in while cleaning
        self.out = []        # index in the cleaned PDF of each

    def pixels(self, pts):
        return apply_h(self.m, pts)

    def scaled(self, fx, fy):
        self.m = np.diag([fx, fy, 1.0]) @ self.m

    def pick(self, px):
        """Which cleaned page shows this rendered pixel, by its side of the split. None if neither."""
        if len(self.geoms) == 1:
            return 0
        for k, g in enumerate(self.geoms):
            x = g.in_half([px])[0][0]
            if 0 <= x < g.half[1] - g.half[0]:
                return k
        return None


def inherited(page, key, default=None):
    node = page.obj
    for _ in range(50):
        if node is None:
            return default
        if key in node:
            return node[key]
        node = node.get("/Parent", None)
    return default


def page_box(page):
    """The visible part of the page: crop box within the media box, as viewers show it."""
    m, c = ([float(v) for v in b] for b in (page.mediabox, page.cropbox))
    m, c = ([min(b[0], b[2]), min(b[1], b[3]), max(b[0], b[2]), max(b[1], b[3])] for b in (m, c))
    b = [max(m[0], c[0]), max(m[1], c[1]), min(m[2], c[2]), min(m[3], c[3])]
    return b if b[2] > b[0] and b[3] > b[1] else m


# ---------- reading the original -------------------------------------------------

class Nav:
    """Plain copy of what an original has, so nothing of the old file is written into the new one."""

    def __init__(self):
        self.outline = []     # nested: {"title", "target", "closed", "kids"}
        self.links = []       # {"page", "rect", "target"}
        self.labels = None    # one string per page, or None if the PDF has no page labels
        self.info = {}
        self.lang = None
        self.lost = []        # (page or None, what, reason)
        self.boxes = []       # (box, rotate) per page

    def count(self, items=None):
        items = self.outline if items is None else items
        return sum(1 + self.count(i["kids"]) for i in items)


def _text(v):
    s = str(v).replace("\x00", "")
    return " ".join(s.split())


class _Reader:
    def __init__(self, pdf):
        import pikepdf
        self.pk = pikepdf
        self.pdf = pdf
        self.index = {p.obj.objgen: i for i, p in enumerate(pdf.pages)}
        self.named = None

    def names(self):
        if self.named is None:
            self.named = {}
            root = self.pdf.Root
            old = root.get("/Dests", None)
            if isinstance(old, self.pk.Dictionary):
                self.named.update({k: v for k, v in old.items()})
            tree = root.get("/Names", None)
            tree = tree.get("/Dests", None) if isinstance(tree, self.pk.Dictionary) else None
            stack, seen = [tree] if tree is not None else [], 0
            while stack and seen < MAX_ITEMS:
                node = stack.pop()
                seen += 1
                stack += list(node.get("/Kids", []))
                flat = list(node.get("/Names", []))
                for k, v in zip(flat[::2], flat[1::2]):
                    self.named[str(k)] = v
        return self.named

    def dest(self, d, depth=0):
        """("page", index, left, top) with None for an unknown position, or None if it leads nowhere."""
        pk = self.pk
        if depth > 5 or d is None:
            return None
        if isinstance(d, (pk.String, pk.Name, str)):
            return self.dest(self.names().get(str(d)), depth + 1)
        if isinstance(d, pk.Dictionary):
            return self.dest(d.get("/D", None), depth + 1)
        if not isinstance(d, pk.Array) or len(d) == 0:
            return None
        first = d[0]
        if isinstance(first, pk.Dictionary):
            i = self.index.get(first.objgen)
        else:
            try:
                i = int(first)
            except (TypeError, ValueError):
                i = None
        if i is None or not 0 <= i < len(self.pdf.pages):
            return None
        kind = str(d[1]) if len(d) > 1 else "/Fit"

        def num(k):
            try:
                return float(d[k])
            except (TypeError, ValueError, IndexError):
                return None
        left = top = None
        if kind == "/XYZ":
            left, top = num(2), num(3)
        elif kind in ("/FitH", "/FitBH"):
            top = num(2)
        elif kind in ("/FitV", "/FitBV"):
            left = num(2)
        elif kind == "/FitR":
            left, top = num(2), num(5)
        return ("page", i, left, top)

    def target(self, action, dest):
        """(target, None) or (None, reason it is left out)."""
        if action is not None and isinstance(action, self.pk.Dictionary):
            s = str(action.get("/S", ""))
            if s == "/GoTo":
                dest = action.get("/D", None)
            elif s == "/URI":
                uri = str(action.get("/URI", "")).strip()
                if SAFE_URI.match(uri):
                    return ("uri", uri), None
                return None, "not a web or e-mail address: " + _text(uri)[:80]
            else:
                what = {"/Launch": "it starts a program or opens a file", "/JavaScript": "it runs a script",
                        "/GoToR": "it opens another file", "/GoToE": "it opens an attached file",
                        "/SubmitForm": "it sends a form", "/ImportData": "it imports data"}
                return None, what.get(s, "action not carried over: " + (s.strip("/") or "unknown"))
        t = self.dest(dest)
        return (t, None) if t else (None, "it leads to no page")


def read(path):
    """Nav of a PDF. Raises if it cannot be read."""
    import pikepdf
    nav = Nav()
    with pikepdf.open(path) as pdf:
        r = _Reader(pdf)
        for page in pdf.pages:
            try:
                rot = int(inherited(page, "/Rotate", 0)) % 360
            except (TypeError, ValueError):
                rot = 0
            nav.boxes.append((page_box(page), rot if rot % 90 == 0 else 0))

        # bookmarks, straight from the PDF's own chain so that one bad entry does not lose the rest
        seen = set()

        def walk(node, depth):
            out = []
            while isinstance(node, pikepdf.Dictionary) and len(seen) < MAX_ITEMS:
                if node.is_indirect:
                    if node.objgen in seen:
                        break
                    seen.add(node.objgen)
                title = _text(node.get("/Title", "")) or "(untitled)"
                target, why = None, None
                if "/A" in node or "/Dest" in node:
                    target, why = r.target(node.get("/A", None), node.get("/Dest", None))
                if why:
                    nav.lost.append((None, f'target of bookmark "{title[:60]}"', why))
                try:
                    closed = int(node.get("/Count", 0)) < 0
                except (TypeError, ValueError):
                    closed = False
                kids = walk(node.get("/First", None), depth + 1) if depth < 50 else []
                out.append({"title": title, "target": target, "closed": closed, "kids": kids})
                node = node.get("/Next", None)
            return out
        ol = pdf.Root.get("/Outlines", None)
        if isinstance(ol, pikepdf.Dictionary):
            nav.outline = walk(ol.get("/First", None), 0)

        fields = 0
        for i, page in enumerate(pdf.pages):
            for a in page.obj.get("/Annots", None) or []:
                if not isinstance(a, pikepdf.Dictionary):
                    continue
                sub = str(a.get("/Subtype", ""))
                fields += sub == "/Widget"
                if sub != "/Link":
                    continue
                target, why = r.target(a.get("/A", None), a.get("/Dest", None))
                if why:
                    nav.lost.append((i + 1, "link", why))
                    continue
                try:
                    x0, y0, x1, y1 = (float(v) for v in a["/Rect"])
                except (KeyError, TypeError, ValueError):
                    nav.lost.append((i + 1, "link", "it has no usable position"))
                    continue
                nav.links.append({"page": i, "rect": (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)),
                                  "target": target})
        if fields:
            nav.lost.append((None, f"{fields} form field{'' if fields == 1 else 's'}", "forms are not kept"))
        names = pdf.Root.get("/Names", None)
        if isinstance(names, pikepdf.Dictionary) and "/EmbeddedFiles" in names and len(pdf.attachments):
            nav.lost.append((None, f"{len(pdf.attachments)} attached file(s)", "attachments are not kept"))

        if "/PageLabels" in pdf.Root:
            nav.labels = [p.label for p in pdf.pages]
        for k in ("/Title", "/Author", "/Subject", "/Keywords"):
            if k in pdf.docinfo and _text(pdf.docinfo[k]):
                nav.info[k] = _text(pdf.docinfo[k])
        try:   # some PDFs hold these only in their XMP record
            with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as xmp:
                for k, x in (("/Title", "dc:title"), ("/Author", "dc:creator"), ("/Subject", "dc:description"),
                             ("/Keywords", "pdf:Keywords")):
                    if k not in nav.info and xmp.get(x):
                        v = xmp[x]
                        nav.info[k] = _text(v if isinstance(v, str) else "; ".join(v))
        except Exception:  # noqa  a broken XMP record is not worth failing for; the title above still counts
            pass
        lang = pdf.Root.get("/Lang", None)
        if isinstance(lang, pikepdf.String) and re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*", str(lang)):
            nav.lang = str(lang)
    return nav


def summary(lost):
    """["2 links (it runs a script)", ...] from (page, what, reason) rows."""
    n = {}
    for _, what, why in lost:
        n[(what, why)] = n.get((what, why), 0) + 1
    out = []
    for (what, why), k in n.items():
        if what == "link":
            what = "1 link" if k == 1 else f"{k} links"
        out.append(f"{what} ({why})")
    return out if len(out) <= 6 else out[:5] + [f"and {len(out) - 5} other kinds"]


# ---------- writing into the cleaned PDF ----------------------------------------------

def split_labels(label, n):
    """Labels for the n cleaned pages made from one page."""
    if n == 1:
        return [label]
    m = re.fullmatch(r"(.*?)(\d+[rv]?|[ivxlcdm]+)\s*[-\u2013/]\s*(\d+[rv]?|[ivxlcdm]+)", label, re.I)
    if m and n == 2:   # a spread labelled 12-13
        return [m.group(1) + m.group(2), m.group(1) + m.group(3)]
    return [f"{label} {side}" for side in (("left", "right") if n == 2 else range(1, n + 1))]


def map_rect(pm, rect):
    """(which cleaned page, x0, y0, x1, y1 in its pixels) or (None, reason)."""
    x0, y0, x1, y1 = rect
    px = pm.pixels([[x0, y0], [x1, y1]])
    (ax, bx), (ay, by) = sorted(px[:, 0]), sorted(px[:, 1])
    if bx - ax < 1 or by - ay < 1:
        return None, "it has no size"
    mid = [[(ax + bx) / 2, (ay + by) / 2]]
    k = pm.pick(mid[0])
    if k is None:
        return None, "it lies outside the cleaned page"
    g = pm.geoms[k]
    corners = [[ax, ay], [bx, ay], [bx, by], [ax, by]]
    if len(pm.geoms) > 1:
        x = g.in_half(corners)[:, 0]
        w = g.half[1] - g.half[0]
        if min(x.max(), w) - max(x.min(), 0) < 0.9 * (x.max() - x.min()):
            return None, "it runs across the split between two pages"
    # The middle, and the middle of each side: the text under a skewed link comes out level, so the new
    # box is level too, with the same middle and size, and does not grow over its neighbours.
    p = g.forward([mid[0], [ax, mid[0][1]], [bx, mid[0][1]], [mid[0][0], ay], [mid[0][0], by]])
    if not np.isfinite(p).all():
        return None, "its place on the flattened page is not certain"
    (cx, cy), lf, rt, tp, bt = p
    w, h = np.hypot(*(rt - lf)), np.hypot(*(bt - tp))
    if abs(np.degrees(np.arctan2(rt[1] - lf[1], rt[0] - lf[0]))) > 8 or rt[0] <= lf[0] or bt[1] <= tp[1]:
        return None, "the page was bent or turned too much there to place it for certain"
    if g.grid is not None:   # on a curve the sides must agree with the middle
        if np.hypot(*((lf + rt) / 2 - [cx, cy])) > 0.35 * h:
            return None, "its place on the flattened page is not certain"
    W, H = g.size
    box = [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2]
    cut = [max(0, box[0]), max(0, box[1]), min(W, box[2]), min(H, box[3])]
    if cut[2] <= cut[0] or cut[3] <= cut[1] or \
            (cut[2] - cut[0]) * (cut[3] - cut[1]) < 0.7 * w * h:
        return None, "it lies in a part that was cropped off"
    return (k, *cut), None


def map_dest(pm, left, top):
    """(which cleaned page, pixel row or None for the top of the page, True if the side of a split is a guess)."""
    n = len(pm.geoms)
    box, rot = pm.box
    if top is None and left is None:
        return 0, None, n > 1
    # In a turned page "left" and "top" swap roles; without both, only the page is certain.
    if rot in (90, 270) and (top is None or left is None):
        return 0, None, n > 1
    side_known = left is not None and (left > box[0] + 1 or rot)
    x = left if left is not None else (box[0] + box[2]) / 2 if n == 1 else box[0] + 1
    y = top if top is not None else (box[1] if rot == 180 else box[3])
    x = min(max(x, box[0] + 1), box[2] - 1)
    y = min(max(y, box[1]), box[3])
    px = pm.pixels([[x, y]])[0]
    k = pm.pick(px)
    if k is None:
        return 0, None, n > 1
    if top is None:
        return k, None, n > 1 and not side_known
    g = pm.geoms[k]
    q = g.forward([px])[0]
    if not np.isfinite(q).all():   # beside the text on a flattened page: use the middle of the row
        mid = apply_h(np.linalg.inv(g.before), [[(g.half[0] + g.half[1]) / 2, apply_h(g.before, [px])[0][1]]])
        q = g.forward(mid)[0]
    if not np.isfinite(q).all():
        return k, None, n > 1 and not side_known
    H = g.size[1]
    return k, (float(q[1]) if 0 < q[1] < H else None), n > 1 and not side_known


def write(path, nav, maps):
    """Add what `nav` holds to the cleaned PDF at `path`. Returns (carried, lost, notes).

    maps: one PageMap per page of the original, with geoms and out filled in.
    """
    import pikepdf
    from pikepdf import Array, Dictionary, Name, String
    lost = list(nav.lost)
    guessed = 0
    for pm, box in zip(maps, nav.boxes):
        pm.box = box
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        boxes = [[float(v) for v in p.mediabox] for p in pdf.pages]

        def points(k_out, g, x, y):
            b = boxes[k_out]
            return b[0] + x * (b[2] - b[0]) / g.size[0], b[3] - y * (b[3] - b[1]) / g.size[1]

        def dest(t):
            nonlocal guessed
            pm = maps[t[1]]
            k, y, guess = map_dest(pm, t[2], t[3])
            guessed += guess
            i = pm.out[k]
            top = points(i, pm.geoms[k], 0, y)[1] if y is not None else boxes[i][3]
            return Array([pdf.pages[i].obj, Name.XYZ, None, round(top, 2), None])

        def add(target, d):
            if target[0] == "uri":
                d["/A"] = Dictionary(S=Name.URI, URI=String(target[1]))
            else:
                d["/Dest"] = dest(target)

        if nav.outline:
            def build(items, parent):
                objs = [pdf.make_indirect(Dictionary(Title=String(i["title"]), Parent=parent)) for i in items]
                shown = 0
                for j, (i, o) in enumerate(zip(items, objs)):
                    if j:
                        o["/Prev"] = objs[j - 1]
                    if j + 1 < len(objs):
                        o["/Next"] = objs[j + 1]
                    if i["target"]:
                        add(i["target"], o)
                    shown += 1
                    if i["kids"]:
                        n = build(i["kids"], o)
                        o["/Count"] = -n if i["closed"] else n
                        shown += 0 if i["closed"] else n
                parent["/First"], parent["/Last"] = objs[0], objs[-1]
                return shown
            root = pdf.make_indirect(Dictionary(Type=Name.Outlines))
            root["/Count"] = build(nav.outline, root)
            pdf.Root["/Outlines"] = root

        kept = 0
        for ln in nav.links:
            pm = maps[ln["page"]]
            got, why = map_rect(pm, ln["rect"])
            if got is None:
                lost.append((ln["page"] + 1, "link", why))
                continue
            k, x0, y0, x1, y1 = got
            i, g = pm.out[k], pm.geoms[k]
            (ax, ay), (bx, by) = points(i, g, x0, y1), points(i, g, x1, y0)
            add_link(pdf, i, (ax, ay, bx, by), lambda d, t=ln["target"]: add(t, d))
            kept += 1

        if nav.labels:
            nums = []
            for pm, label in zip(maps, nav.labels):
                for i, lab in zip(pm.out, split_labels(label, len(pm.out))):
                    nums += [i, Dictionary(P=String(lab))]
            pdf.Root["/PageLabels"] = pdf.make_indirect(Dictionary(Nums=Array(nums)))
        if nav.lang:
            pdf.Root["/Lang"] = String(nav.lang)
        with pdf.open_metadata() as xmp:   # through XMP, so PDF/A stays valid
            for k, x in (("/Title", "dc:title"), ("/Author", "dc:creator"), ("/Subject", "dc:description"),
                         ("/Keywords", "pdf:Keywords")):
                if k in nav.info:
                    xmp[x] = [nav.info[k]] if k == "/Author" else nav.info[k]
        pdf.save(path)
    carried = []
    for n, word in ((nav.count(), "bookmark"), (kept, "link")):
        if n:
            carried.append(f"{n} {word}{'' if n == 1 else 's'}")
    if nav.labels:
        carried.append("page labels")
    notes = []
    if guessed:
        notes.append(f"{guessed} jump(s) to a split page did not say which side, so they go to the left one")
    return carried, lost, notes


def add_link(pdf, page_index, rect, fill, tag=None):
    """A link without a border on one page; fill(d) adds where it leads. Tagged ones can be found again."""
    from pikepdf import Array, Dictionary, Name, String
    d = Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=Array([round(float(v), 2) for v in rect]),
                   Border=Array([0, 0, 0]), F=4)
    if tag:
        d["/NM"] = String(tag)
    fill(d)
    page = pdf.pages[page_index].obj
    if "/Annots" not in page:
        page["/Annots"] = Array([])
    page["/Annots"].append(pdf.make_indirect(d))


def flatten_grid(grid, w, h):
    """The model's coarse grid as (map_x, map_y) in pixels, fine enough to search."""
    gh, gw = grid.shape[1:]
    k = max(1, int(np.ceil(200 / min(gh, gw))))
    H, W = (gh - 1) * k + 1, (gw - 1) * k + 1
    mx, my = np.meshgrid(np.linspace(0, gw - 1, W, dtype=np.float32), np.linspace(0, gh - 1, H, dtype=np.float32))
    gx, gy = (cv2.remap(g.astype(np.float32), mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE) for g in grid)
    return ((gx + 1) * 0.5 * (w - 1)).astype(np.float64), ((gy + 1) * 0.5 * (h - 1)).astype(np.float64)
