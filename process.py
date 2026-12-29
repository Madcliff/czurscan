#!/usr/bin/env python3
"""Turn raw CZUR shots into clean single pages, hands-off.

For each RAW/page_NNNN.jpg (and RAW/laser_NNNN.jpg from the Aura, if present):
  1. flatten the curve: laser lines (Aura) or a learned model per page (any scanner)
  2. find the book on the dark mat, split the spread at the gutter
  3. remove fingers in the outer margins
  4. straighten (deskew) and even out the lighting
  5. save PAGES/NNNN_1.jpg, NNNN_2.jpg ... with DPI set, ready for ocr.py

UNTESTED ON REAL SCANS: tested only on synthetic spreads (tests/make_synthetic.py).

  python3 process.py run   BOOKDIR             # process everything in BOOKDIR/raw
  python3 process.py watch BOOKDIR             # keep processing new shots while you scan
  python3 process.py calibrate-laser --help    # once per Aura, for laser flattening

Common options: --dewarp auto|laser|model|none, --mode book|single|auto,
--colour colour|grey|bw, --model models/aadd_full.onnx
"""
import argparse
import json
import os
import re
import sys
import time

import cv2
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import laser  # noqa: E402
import models  # noqa: E402
import osdep  # noqa: E402
import photos  # noqa: E402

# Calibration is per user: the installed app folder is not writable. A file beside the scripts still counts.
CONFIG = os.path.join(osdep.CONFIG, "scanner_config.json")
OLD_CONFIG = os.path.join(HERE, "scanner_config.json")


# ---------- helpers ----------------------------------------------------------

def jpeg_complete(path, settle=1.0):
    try:
        if time.time() - os.path.getmtime(path) < settle:
            return False
        with open(path, "rb") as f:
            f.seek(-2, os.SEEK_END)
            return f.read(2) == b"\xff\xd9"
    except OSError:
        return False


def load_config():
    for p in (CONFIG, OLD_CONFIG):
        if os.path.exists(p):
            with open(p) as f:
                return json.load(f)
    return {}


def to_gray(img):
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img


def bright_box(img, min_frac=0.05):
    """Bounding box of the largest bright region (paper) on the dark mat."""
    g = to_gray(img)
    s = 1000.0 / max(g.shape)
    small = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (5, 5), 0)
    _, m = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m)
    if n <= 1:
        return 0, 0, g.shape[1], g.shape[0]
    i = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    x, y, w, h, area = stats[i]
    if area < min_frac * m.size or area > 0.97 * m.size:
        return 0, 0, g.shape[1], g.shape[0]
    pad = 4
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(m.shape[1], x + w + pad), min(m.shape[0], y + h + pad)
    return int(x0 / s), int(y0 / s), int(x1 / s), int(y1 / s)


def find_gutter(img, min_depth=10.0):
    """x of the gutter (dark fold) in a spread, or None for a single page."""
    g = to_gray(img).astype(np.float32)
    H, W = g.shape
    if W < 0.9 * H:   # upright, so one page: a gap or rule between columns is not a gutter
        return None
    prof = g[int(H * 0.1):int(H * 0.9)].mean(axis=0)
    k = max(3, (W // 100) | 1)
    prof = cv2.GaussianBlur(prof.reshape(1, -1), (k, 1), 0).ravel()
    lo, hi = int(W * 0.35), int(W * 0.65)
    x = lo + int(np.argmin(prof[lo:hi]))
    depth = float(np.median(prof[int(W * 0.15):int(W * 0.85)]) - prof[x])
    return x if depth >= min_depth else None


def deskew_angle(img, max_angle=4.0):
    g = to_gray(img)
    s = 1200.0 / g.shape[1]
    small = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    bw = cv2.adaptiveThreshold(small, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    h, w = bw.shape
    c = (w / 2, h / 2)

    def score(a):
        M = cv2.getRotationMatrix2D(c, a, 1.0)
        r = cv2.warpAffine(bw, M, (w, h), flags=cv2.INTER_NEAREST)
        p = r.sum(axis=1).astype(np.float64)
        return float(np.sum(np.diff(p) ** 2))

    best = max(np.arange(-max_angle, max_angle + 1e-6, 0.5), key=score)
    best = max(np.arange(best - 0.5, best + 0.5 + 1e-6, 0.05), key=score)
    return float(best)


def rotate(img, angle):
    if abs(angle) < 0.05:
        return img
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def background(img):
    """Smooth estimate of the paper colour under the text (per channel)."""
    h, w = img.shape[:2]
    s = 600.0 / max(h, w)
    small = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    k = max(9, int(min(small.shape[:2]) / 25) | 1)
    bg = cv2.morphologyEx(small, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    bg = cv2.GaussianBlur(bg, (0, 0), k / 2)
    return cv2.resize(bg, (w, h), interpolation=cv2.INTER_LINEAR)


def finger_mask(img, band=0.2):
    """Skin-coloured blobs that enter from a page edge and sit mostly in the outer margins."""
    h, w = img.shape[:2]
    ycc = cv2.cvtColor(img, cv2.COLOR_BGR2YCrCb)
    _, cr, cb = cv2.split(ycc)
    skin = ((cr >= 140) & (cr <= 180) & (cb >= 77) & (cb <= 127)).astype(np.uint8) * 255
    skin = cv2.morphologyEx(skin, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(skin)
    margins = np.zeros((h, w), bool)
    bx, by = int(w * band), int(h * band)
    margins[:, :bx] = margins[:, w - bx:] = True
    margins[h - by:, :] = margins[:by, :] = True
    mask = np.zeros((h, w), np.uint8)
    for i in range(1, n):
        x, y, cw, ch, area = stats[i]
        if area < 0.001 * h * w:
            continue
        tx, ty = 0.03 * w, 0.03 * h   # starts at (or just inside) a page edge
        touches = x <= tx or y <= ty or x + cw >= w - tx or y + ch >= h - ty
        comp = lab == i
        if touches and margins[comp].mean() >= 0.7:
            mask[comp] = 255
    if mask.any():
        mask = cv2.dilate(mask, np.ones((25, 25), np.uint8))
    return mask


def paper_mask(img):
    """True where the page itself is (not the mat showing round curved edges)."""
    g = to_gray(img)
    s = 800.0 / max(g.shape)
    small = cv2.GaussianBlur(cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA), (5, 5), 0)
    _, m = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m)
    if n <= 1:
        return np.ones(g.shape, bool)
    i = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    m = (lab == i).astype(np.uint8) * 255
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    m = np.zeros_like(m)
    cv2.drawContours(m, cnts, -1, 255, -1)          # fill holes (dark pictures, ink)
    m = cv2.erode(m, np.ones((3, 3), np.uint8))
    return cv2.resize(m, (g.shape[1], g.shape[0]), interpolation=cv2.INTER_NEAREST) > 0


def normalise(img, bg, mode):
    f = img.astype(np.float32) / np.maximum(bg.astype(np.float32), 1.0)
    out = np.clip(f * 245.0, 0, 255).astype(np.uint8)
    if mode == "grey":
        return to_gray(out)
    if mode == "bw":
        g = to_gray(out)
        return cv2.adaptiveThreshold(g, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 51, 12)
    return out


# ---------- one shot ---------------------------------------------------------

def process_shot(page_path, laser_path, out_dir, args, cfg, log):
    stem = re.search(r"(\d+)", os.path.basename(page_path)).group(1)
    img = cv2.imread(page_path, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("cannot read " + page_path)
    raw_w = img.shape[1]
    # How wide a camera's view was is known for a scanner, not for a phone photo (photos.py).
    page_mm = photos.page_height(args.book, stem)
    dpi = args.dpi or (300 if page_mm is not None else int(round(raw_w / (args.field_width_mm / 25.4))))
    info = {"shot": os.path.basename(page_path), "dpi": dpi}

    box = bright_box(img)
    flattened_by = None
    method = args.dewarp
    if method in ("auto", "laser") and laser_path and os.path.exists(laser_path):
        try:
            lz = cv2.imread(laser_path, cv2.IMREAD_COLOR)
            px_per_mm = raw_w / args.field_width_mm
            base = cfg.get("laser_baseline")
            img, _ = laser.laser_flatten(
                img, lz, box,
                laser_gain=cfg.get("laser_gain", args.laser_gain),
                camera_height=cfg.get("camera_height_mm", args.camera_height_mm) * px_per_mm,
                baseline=np.array(base, np.float32) if base else None)
            flattened_by = "laser"
            box = bright_box(img)
        except Exception as e:  # noqa
            info["laser_error"] = str(e)
            if method == "laser":
                raise

    x0, y0, x1, y1 = box
    spread = img[y0:y1, x0:x1]
    gutter = None if args.mode == "single" else find_gutter(spread)
    if args.mode == "book" and gutter is None:
        gutter = spread.shape[1] // 2
    halves = [spread] if gutter is None else [spread[:, :gutter], spread[:, gutter:]]
    info["split_at"] = None if gutter is None else int(gutter + x0)

    outputs = []
    use_model = (flattened_by is None and method in ("auto", "model")
                 and args.model and os.path.exists(args.model))
    for n, half in enumerate(halves, 1):
        px0, py0, px1, py1 = bright_box(half, min_frac=0.2)
        page = half[py0:py1, px0:px1]
        if use_model:
            import learned_dewarp
            page = learned_dewarp.dewarp(page, args.model)
            flattened_by = "model"
        if page_mm and not args.dpi:
            dpi = info["dpi"] = max(72, int(round(page.shape[0] / (page_mm / 25.4))))
        angle = deskew_angle(page)
        page = rotate(page, angle)
        fm = finger_mask(page) if args.fingers else np.zeros(page.shape[:2], np.uint8)
        pm = paper_mask(np.where(fm[..., None] > 0, 0, page).astype(np.uint8))
        bg = background(page)
        if fm.any():
            page = np.where(fm[..., None] > 0, bg, page).astype(np.uint8)
            info.setdefault("fingers_removed", []).append(n)
        page = normalise(page, bg, args.colour)
        if pm.mean() > 0.5:
            page[~pm] = 255                              # mat round the page edge -> white
        name = f"{stem}_{n}.png" if args.colour == "bw" else f"{stem}_{n}.jpg"
        path = os.path.join(out_dir, name)
        im = Image.fromarray(page if page.ndim == 2 else cv2.cvtColor(page, cv2.COLOR_BGR2RGB))
        if args.colour == "bw":
            im = im.convert("1")
            im.save(path + ".part.png", dpi=(dpi, dpi))
            os.replace(path + ".part.png", path)
        else:
            im.save(path + ".part.jpg", quality=args.quality, dpi=(dpi, dpi))
            os.replace(path + ".part.jpg", path)
        outputs.append(name)
        info.setdefault("deskew_deg", []).append(round(angle, 2))
    info["flattened_by"] = flattened_by
    info["pages"] = outputs
    log.write(json.dumps(info) + "\n")
    log.flush()
    return outputs


def pending_shots(raw, pages, force=False):
    done = set()
    if not force and os.path.isdir(pages):
        done = {f.split("_")[0] for f in os.listdir(pages) if re.match(r"\d+_\d+\.(jpg|png)$", f)}
    for f in sorted(os.listdir(raw)):
        m = re.match(r"page_(\d+)\.jpg$", f)
        if not m or m.group(1) in done:
            continue
        p = os.path.join(raw, f)
        lp = os.path.join(raw, f"laser_{m.group(1)}.jpg")
        yield p, (lp if os.path.exists(lp) else None)


def run(args, watch=False):
    raw = os.path.join(args.book, "raw")
    pages = os.path.join(args.book, "pages")
    os.makedirs(pages, exist_ok=True)
    cfg = load_config()
    with open(os.path.join(args.book, "process_log.jsonl"), "a") as log:
        while True:
            did = 0
            for p, lp in pending_shots(raw, pages, args.force and not watch):
                settle = 1.0 if watch else 0.0
                if not jpeg_complete(p, settle) or (lp and not jpeg_complete(lp, settle)):
                    continue
                try:
                    outs = process_shot(p, lp, pages, args, cfg, log)
                    print(os.path.basename(p), "->", ", ".join(outs), flush=True)
                except Exception as e:  # noqa
                    print(os.path.basename(p), "FAILED:", e, flush=True)
                    log.write(json.dumps({"shot": os.path.basename(p), "error": str(e)}) + "\n")
                did += 1
            if not watch:
                break
            if not did:
                time.sleep(1.0)


def calibrate(args):
    """Baseline (empty mat) and gain (flat object of known height)."""
    cfg = load_config()
    if args.empty_mat:
        lz = cv2.imread(args.empty_mat)
        lines = laser.trace_lines(lz)
        base = []
        xs = np.arange(lines.shape[1])
        for y in lines:
            ok = ~np.isnan(y)
            coef = np.polyfit(xs[ok], y[ok], 2)
            base.append(np.polyval(coef, xs).tolist())
        cfg["laser_baseline"] = base
        print("saved baseline of", len(base), "lines")
    if args.object_shot:
        if "laser_baseline" not in cfg:
            sys.exit("calibrate with --empty-mat first (or in the same command)")
        lz = cv2.imread(args.object_shot)
        lines = laser.trace_lines(lz)
        base = np.array(cfg["laser_baseline"], np.float32)
        shift = np.abs(lines - base)
        s = shift[~np.isnan(shift)]
        top = np.median(s[s > 0.5 * np.percentile(s, 98)])
        scale = args.page_width_px / lz.shape[1]
        height_page_px = args.object_height_mm * args.page_width_px / args.field_width_mm
        cfg["laser_gain"] = float(height_page_px / (top * scale))
        print(f"line shift {top:.1f} px (laser image) -> laser_gain {cfg['laser_gain']:.3f}")
    if args.camera_height_mm:
        cfg["camera_height_mm"] = args.camera_height_mm
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    with open(CONFIG, "w") as f:
        json.dump(cfg, f)
    print("written", CONFIG)


def build_parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "watch"):
        p = sub.add_parser(name)
        p.add_argument("book", help="folder with raw/ inside; pages/ is written next to it")
        p.add_argument("--dewarp", choices=["auto", "laser", "model", "none"], default="auto")
        p.add_argument("--model", default=models.path("aadd"))
        p.add_argument("--mode", choices=["auto", "book", "single"], default="auto")
        p.add_argument("--colour", choices=["colour", "grey", "bw"], default="colour")
        p.add_argument("--no-fingers", dest="fingers", action="store_false")
        p.add_argument("--quality", type=int, default=90)
        p.add_argument("--dpi", type=int, default=0, help="default: from --field-width-mm; 300 for photos")
        p.add_argument("--field-width-mm", type=float, default=420.0,
                       help="width of the camera's view on the mat (A3 landscape is about 420)")
        p.add_argument("--laser-gain", type=float, default=1.5, help="until calibrated")
        p.add_argument("--camera-height-mm", type=float, default=400.0, help="until calibrated")
        p.add_argument("--force", action="store_true", help="redo shots already processed")
    c = sub.add_parser("calibrate-laser", help="Aura only")
    c.add_argument("--empty-mat", help="laser_NNNN.jpg taken of the empty mat")
    c.add_argument("--object-shot", help="laser_NNNN.jpg of a flat box/closed book of known height")
    c.add_argument("--object-height-mm", type=float, default=0)
    c.add_argument("--page-width-px", type=int, default=4320)
    c.add_argument("--field-width-mm", type=float, default=420.0)
    c.add_argument("--camera-height-mm", type=float, default=0)
    return ap


def make_args(book, *extra):
    """Options for process_shot() as `process.py run BOOK [extra...]` would set them."""
    return build_parser().parse_args(["run", book, *extra])


def main():
    args = build_parser().parse_args()
    if args.cmd == "calibrate-laser":
        calibrate(args)
    else:
        run(args, watch=(args.cmd == "watch"))


if __name__ == "__main__":
    main()
