#!/usr/bin/env python3
"""Make a fake curved book spread (and Aura-style laser picture) to test the pipeline.

  python3 tests/make_synthetic.py OUTBOOKDIR [--gain 1.5] [--finger] [--tilt 1.2]

Writes OUTBOOKDIR/raw/page_0001.jpg (4320x3240), laser_0001.jpg (1536x1152)
and OUTBOOKDIR/truth_left.png / truth_right.png (the flat pages).
The geometry is a simple model (camera straight above, laser shift = height / gain),
so a pass here only shows the code is self-consistent, not that it fits the real Aura.
"""
import argparse
import os
import textwrap

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.interpolate import griddata

TEXT = ("It is a truth very generally acknowledged that the records of the county were kept "
        "with more care than the parish books, and that the clerk of the peace wrote a fair hand. "
        "The justices met at the sessions in the spring and again after harvest, and the business "
        "before them was the repair of bridges, the relief of maimed soldiers, and the licensing "
        "of alehouses. ")


def flat_page(w, h, seed):
    rng = np.random.default_rng(seed)
    img = Image.new("RGB", (w, h), (236, 228, 208))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSerif.ttf", 44)
    except OSError:
        font = ImageFont.load_default(size=44)
    words = (TEXT * 8).split()
    rng.shuffle(words)
    lines = textwrap.wrap(" ".join(words), 58)
    y = 180
    for ln in lines:
        if y > h - 200:
            break
        d.text((150, y), ln, fill=(40, 32, 28), font=font)
        y += 64
    return np.array(img)[:, :, ::-1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--gain", type=float, default=1.5)
    ap.add_argument("--camera-px", type=float, default=4114.0)  # 400 mm at ~10.3 px/mm
    ap.add_argument("--finger", action="store_true")
    ap.add_argument("--tilt", type=float, default=0.0, help="rotate the book this many degrees")
    a = ap.parse_args()
    os.makedirs(os.path.join(a.out, "raw"), exist_ok=True)

    PW, PH = 1900, 2700                      # flat page size (texture px)
    left, right = flat_page(PW, PH, 1), flat_page(PW, PH, 2)
    cv2.imwrite(os.path.join(a.out, "truth_left.png"), left)
    cv2.imwrite(os.path.join(a.out, "truth_right.png"), right)
    tex = np.concatenate([left, right], axis=1)
    TW = tex.shape[1]

    W, H = 4320, 3240
    cx, cy = W / 2, H / 2
    D = a.camera_px

    # true surface: X across, height z(X). Page block rises towards the gutter.
    def z_of_t(t):  # t: 0 at outer edge .. 1 at gutter
        rise = 40 + 200 * np.sin(np.pi / 2 * np.clip(t / 0.9, 0, 1)) ** 2
        drop = np.where(t > 0.9, (t - 0.9) / 0.1, 0)
        return rise * (1 - 0.7 * drop)

    # build the surface by arc length so the texture is not stretched
    s = np.arange(0, TW, 2.0)                # arc length samples
    t = np.where(s < PW, s / PW, (TW - s) / PW)
    z = z_of_t(t)
    X = np.zeros_like(s)
    for i in range(1, s.size):               # dX = sqrt(ds^2 - dz^2)
        ds, dz = s[i] - s[i - 1], z[i] - z[i - 1]
        X[i] = X[i - 1] + np.sqrt(max(ds * ds - dz * dz, 0.05 * ds * ds))
    X += cx - X[-1] / 2
    Ys = np.arange(0, PH, 8.0)
    Y0 = cy - PH / 2

    # forward: texture (s, v) -> apparent image (x, y), then invert by scattered interpolation
    S, V = np.meshgrid(s[::4], Ys)
    Xg = np.interp(S, s, X)
    Zg = np.interp(S, s, z)
    Yg = Y0 + V
    f = D / (D - Zg)
    xa = cx + (Xg - cx) * f
    ya = cy + (Yg - cy) * f
    step = 8
    gx, gy = np.meshgrid(np.arange(0, W, step), np.arange(0, H, step))
    pts = np.stack([xa.ravel(), ya.ravel()], 1)
    ms = griddata(pts, S.ravel(), (gx, gy), method="linear")
    mv = griddata(pts, V.ravel(), (gx, gy), method="linear")
    inside = ~np.isnan(ms)
    ms = np.nan_to_num(ms, nan=-10).astype(np.float32)
    mv = np.nan_to_num(mv, nan=-10).astype(np.float32)
    map_s = cv2.resize(ms, (W, H), interpolation=cv2.INTER_LINEAR)
    map_v = cv2.resize(mv, (W, H), interpolation=cv2.INTER_LINEAR)
    mask = cv2.resize(inside.astype(np.uint8), (W, H), interpolation=cv2.INTER_NEAREST)
    page = cv2.remap(tex, map_s, map_v, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
    mat = np.full_like(page, 22)
    page = np.where(mask[..., None] > 0, page, mat)
    # gutter shading
    xs = np.arange(W)
    gx_ = np.interp(TW / 2, s, X)
    shade = 1 - 0.45 * np.exp(-((xs - gx_) / 40.0) ** 2)
    page = (page * shade[None, :, None]).astype(np.uint8)

    if a.finger:
        lx = int(np.interp(0, s, X))
        cv2.ellipse(page, (lx + 20, int(cy + 500)), (150, 60), 0, 0, 360, (140, 172, 224), -1)
        cv2.ellipse(page, (lx + 20, int(cy + 640)), (140, 55), 0, 0, 360, (135, 168, 220), -1)

    # laser picture: dim page + three red lines shifted by height / gain
    L = 1536
    sc = W / L
    las = (cv2.resize(page, (L, int(H / sc))) * 0.25).astype(np.uint8)
    zx = np.interp(xs, X, z, left=0, right=0)  # height under each image column (approx.)
    for yl in (0.3 * H, 0.5 * H, 0.7 * H):
        yy = yl - zx / a.gain                   # raised surface pulls the line up
        pts_ = np.stack([xs / sc, yy / sc], 1).astype(np.int32)
        cv2.polylines(las, [pts_], False, (30, 30, 255), 2, cv2.LINE_AA)

    if a.tilt:
        M = cv2.getRotationMatrix2D((cx, cy), a.tilt, 1)
        page = cv2.warpAffine(page, M, (W, H), borderValue=(22, 22, 22))
    cv2.imwrite(os.path.join(a.out, "raw", "page_0001.jpg"), page, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not a.tilt:
        cv2.imwrite(os.path.join(a.out, "raw", "laser_0001.jpg"), las, [cv2.IMWRITE_JPEG_QUALITY, 92])
    print("wrote", a.out)


if __name__ == "__main__":
    main()
