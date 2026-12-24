"""Flatten one page with a learned model (UVDoc or AADD) through ONNX Runtime.

The input and output handling follows UVDoc's published demo code (input 488x712 RGB in [0,1]; output a 2 x gh x gw grid of sampling
positions in [-1, 1], channel 0 = x).

The installers contain the model (32 MB). From source, get it once with:
  python3 models.py get aadd
AADD (AAAI 2026, MIT licence) is a UVDoc network trained with an extra
"keep text lines axis-aligned" loss. UVDoc (MIT) works the same way.

It runs on the CPU. With a CUDA build of ONNX Runtime an NVIDIA card is used
instead (under 1 GB of its memory).
"""
import numpy as np
import cv2

IMG_SIZE = (488, 712)  # (width, height), from UVDoc's utils.py
_session = None


def _get_session(model_path):
    global _session
    if _session is None:
        import onnxruntime as ort
        prov = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider")
                if p in ort.get_available_providers()]
        _session = ort.InferenceSession(model_path, providers=prov)
    return _session


def _upsample_align_corners(grid, H, W):
    """Bilinear upsample (gh, gw) -> (H, W) like torch align_corners=True."""
    gh, gw = grid.shape
    xs = np.linspace(0, gw - 1, W, dtype=np.float32)
    ys = np.linspace(0, gh - 1, H, dtype=np.float32)
    mx, my = np.meshgrid(xs, ys)
    return cv2.remap(grid.astype(np.float32), mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def predict_grid(page_bgr, model_path):
    sess = _get_session(model_path)
    rgb = cv2.cvtColor(page_bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    inp = cv2.resize(rgb, IMG_SIZE, interpolation=cv2.INTER_AREA).transpose(2, 0, 1)[None]
    name = sess.get_inputs()[0].name
    outs = sess.run(None, {name: inp.astype(np.float32)})
    for o in outs:  # the 2D grid is the output whose channel axis is 2
        if o.ndim == 4 and o.shape[1] == 2:
            return o[0]
    raise RuntimeError("model gave no 2-channel grid output: " + str([o.shape for o in outs]))


def dewarp(page_bgr, model_path, want_grid=False):
    """The flattened page; with want_grid also the grid, to take link positions through the same step."""
    H, W = page_bgr.shape[:2]
    g = predict_grid(page_bgr, model_path)
    gx = _upsample_align_corners(g[0], H, W)
    gy = _upsample_align_corners(g[1], H, W)
    map_x = (gx + 1) * 0.5 * (W - 1)
    map_y = (gy + 1) * 0.5 * (H - 1)
    out = cv2.remap(page_bgr, map_x, map_y, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return (out, g) if want_grid else out
