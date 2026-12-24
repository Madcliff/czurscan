"""Flatten a curved book spread from the Aura's laser picture.

UNTESTED ON REAL SCANS. Tested only on synthetic spreads made by
tests/make_synthetic.py. This is our own code (classic laser triangulation),
not CZUR's algorithm.

Idea:
  1. Find the three red laser lines in the laser picture and trace each across
     the frame.
  2. Where a line lies on the flat mat it is straight. Fit that straight line,
     and read the line's shift above it as surface height (shift / tan(angle)).
  3. Interpolate height between the three lines to a height map z(x, y).
  4. Undo the camera's perspective on the raised paper, and unroll each row by
     its arc length, so the gutter is stretched back out and text lines go
     straight.

Two numbers depend on your scanner and should be calibrated once
(see `python3 process.py calibrate-laser --help`):
  laser_gain    height (px) per px of line shift; 1/tan(laser angle)
  camera_height camera height above the mat, in page-image pixels
"""
import numpy as np
import cv2


def redness(laser_bgr):
    b, g, r = [c.astype(np.float32) for c in cv2.split(laser_bgr)]
    red = r - np.maximum(g, b)
    red = cv2.GaussianBlur(red, (0, 0), 1.5)
    return np.clip(red, 0, None)


def _find_peaks_1d(profile, n, min_dist):
    p = profile.copy()
    peaks = []
    for _ in range(n):
        i = int(np.argmax(p))
        if p[i] <= 0:
            break
        peaks.append(i)
        p[max(0, i - min_dist):i + min_dist] = 0
    return sorted(peaks)


def trace_lines(laser_bgr, n_lines=3, window=None, min_strength=None):
    """Return array (n_lines, W) of line y positions (NaN where not seen)."""
    red = redness(laser_bgr)
    H, W = red.shape
    window = window or max(6, H // 40)
    thr = min_strength if min_strength is not None else max(15.0, np.percentile(red, 99.5) * 0.25)
    prof = red.sum(axis=1)
    starts = _find_peaks_1d(prof, n_lines, H // 10)
    if len(starts) < n_lines:
        raise ValueError(f"found {len(starts)} laser lines, expected {n_lines}")
    # start each trace at the column where that line is strongest near its row
    lines = np.full((n_lines, W), np.nan, np.float32)
    rows = np.arange(H, dtype=np.float32)
    spacing = int(np.min(np.diff(starts))) if n_lines > 1 else H // 3
    wide = max(window, int(0.45 * spacing))  # to re-find a line after a step (gutter, box edge)
    for k, y0 in enumerate(starts):
        band = red[max(0, y0 - window):y0 + window]
        x0 = int(np.argmax(band.max(axis=0)))
        for direction in (1, -1):
            y = float(y0)
            x = x0
            misses = 0
            while 0 <= x < W:
                lo, hi = int(max(0, y - window)), int(min(H, y + window + 1))
                col = red[lo:hi, x]
                if not (col.size and col.max() >= thr):
                    lo, hi = int(max(0, y - wide)), int(min(H, y + wide + 1))
                    col = red[lo:hi, x]
                    if col.size and col.max() >= thr:   # keep only the peak, not a neighbour's tail
                        p = int(np.argmax(col))
                        lo, hi = max(lo, lo + p - window), min(hi, lo + p + window + 1)
                        col = red[lo:hi, x]
                if col.size and col.max() >= thr:
                    w = col * (col >= col.max() * 0.5)
                    yc = float((w * rows[lo:hi]).sum() / w.sum())
                    lines[k, x] = yc
                    y = yc
                    misses = 0
                else:
                    misses += 1
                    if misses > W // 8:
                        break
                x += direction
    return lines


def _fill_nan(a):
    idx = np.arange(a.size)
    ok = ~np.isnan(a)
    if ok.sum() < 2:
        return a
    return np.interp(idx, idx[ok], a[ok])


def height_map(lines, book_x0, book_x1, out_shape, scale, laser_gain, baseline=None, smooth=15):
    """Height map (page-image px) from traced lines in laser-image coordinates.

    book_x0/x1: columns (laser image) where the book starts/ends; the parts of
    each line outside them are on the flat mat and define the baseline.
    """
    n, W = lines.shape
    xs = np.arange(W, dtype=np.float32)
    heights = []
    ys = []
    for k in range(n):
        y = lines[k]
        if baseline is not None:
            base = baseline[k]
        else:
            mat = ~np.isnan(y) & ((xs < book_x0) | (xs > book_x1))
            if mat.sum() < 10:
                raise ValueError("not enough mat visible beside the book to set the laser baseline; "
                                 "use a calibration shot of the empty mat (--laser-baseline)")
            a, b = np.polyfit(xs[mat], y[mat], 1)
            base = a * xs + b
        shift = _fill_nan(y) - base
        heights.append(shift)
        ys.append(_fill_nan(y))
    heights = np.array(heights)
    # the book sits above the mat: choose the sign that makes it positive
    inside = (xs >= book_x0) & (xs <= book_x1)
    if np.median(heights[:, inside]) < 0:
        heights = -heights
    heights = heights * laser_gain
    heights[:, ~inside] = 0
    heights = np.clip(heights, 0, None)
    k = max(1, int(smooth) | 1)
    heights = np.array([cv2.GaussianBlur(h.reshape(1, -1), (k, 1), 0).ravel() for h in heights])
    ys = np.array(ys)

    # interpolate along y on a coarse grid, then scale up to the page image
    Hl = int(round(out_shape[0] / scale))
    step = 4
    gy = np.arange(0, Hl, step, dtype=np.float32)
    gx = np.arange(0, W, step)
    Z = np.zeros((gy.size, gx.size), np.float32)
    for j, x in enumerate(gx):
        order = np.argsort(ys[:, x])
        yy, zz = ys[order, x], heights[order, x]
        # linear inside, held flat beyond the outer lines
        Z[:, j] = np.interp(gy, yy, zz)
    Z = cv2.resize(Z, (out_shape[1], out_shape[0]), interpolation=cv2.INTER_LINEAR)
    return Z * scale  # heights in page-image pixels


def flatten(page_bgr, Z, camera_height, iterations=12, grid=8):
    """Undo perspective + unroll by arc length. Returns the flattened image."""
    H, W = Z.shape
    cy, cx = H / 2.0, W / 2.0
    # forward map on a coarse grid: source (x, y) -> output (u, v)
    gx = np.arange(0, W, grid, dtype=np.float32)
    gy = np.arange(0, H, grid, dtype=np.float32)
    X, Y = np.meshgrid(gx, gy)
    z = cv2.resize(Z, (gx.size, gy.size), interpolation=cv2.INTER_AREA)
    f = 1.0 - z / camera_height
    Xt = cx + (X - cx) * f          # true position on the paper, seen from above
    Yt = cy + (Y - cy) * f
    dX = np.diff(Xt, axis=1)
    dz = np.diff(z, axis=1)
    arc = np.sqrt(dX ** 2 + dz ** 2)
    U = np.concatenate([Xt[:, :1], Xt[:, :1] + np.cumsum(arc, axis=1)], axis=1)
    V = Yt
    out_w = int(np.ceil(U.max())) + 1
    out_h = H
    # invert the forward map by fixed-point iteration on the coarse grid
    ou = np.arange(0, out_w, grid, dtype=np.float32)
    ov = np.arange(0, out_h, grid, dtype=np.float32)
    TU, TV = np.meshgrid(ou, ov)
    dUdx = np.maximum(np.gradient(U, grid, axis=1), 0.2).astype(np.float32)
    dVdy = np.maximum(np.gradient(V, grid, axis=0), 0.2).astype(np.float32)
    sx, sy = TU.copy(), TV.copy()  # source guesses, in pixels
    for _ in range(iterations):  # Newton steps; the map is close to separable
        px, py = sx / grid, sy / grid
        fu = cv2.remap(U, px, py, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        fv = cv2.remap(V, px, py, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        du = cv2.remap(dUdx, px, py, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        dv = cv2.remap(dVdy, px, py, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        sx -= (fu - TU) / du
        sy -= (fv - TV) / dv
    map_x = cv2.resize(sx, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
    map_y = cv2.resize(sy, (out_w, out_h), interpolation=cv2.INTER_LINEAR)
    return cv2.remap(page_bgr, map_x, map_y, cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT)


def laser_flatten(page_bgr, laser_bgr, book_box_page, laser_gain=2.0, camera_height=None, baseline=None):
    """Full step. book_box_page = (x0, y0, x1, y1) of the book in the page image."""
    H, W = page_bgr.shape[:2]
    scale = W / laser_bgr.shape[1]
    if abs(H / laser_bgr.shape[0] - scale) > 0.02 * scale:
        raise ValueError("page and laser pictures have different aspect ratios; "
                         "the two cameras' framing needs calibrating")
    lines = trace_lines(laser_bgr)
    x0, _, x1, _ = book_box_page
    Z = height_map(lines, x0 / scale, x1 / scale, (H, W), scale, laser_gain, baseline)
    camera_height = camera_height or 2.5 * W  # rough guess until calibrated
    return flatten(page_bgr, Z, camera_height), Z
