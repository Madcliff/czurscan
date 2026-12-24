#!/usr/bin/env python3
"""Capture pages from a CZUR Shine Ultra (or any UVC document camera) on Linux.

UNTESTED ON HARDWARE. The Shine Ultra Pro streams MJPEG up to 4608x3456 at about
7 fps (per the folio project's measurements), so a capture just keeps the next
whole frame of the live stream. Your Shine Ultra (non-Pro) may differ: run
check_hardware.sh first and set --size to the largest MJPEG size it lists.

Triggers (any of them):
  - Space or Enter in this terminal (a USB foot pedal that types a key works too)
  - the CZUR pedal, polled through the vendor extension unit (--pedal; Pro protocol)
  - --auto: fires when the picture has changed and then held still (page turned)

Each shot is saved untouched as RAWDIR/page_0001.jpg, page_0002.jpg, ...
Press q to stop.

Example:
  python3 capture_shine.py --device /dev/video2 --out ~/scans/book1/raw --pedal
"""
import argparse
import os
import re
import sys
import threading
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import czur_xu  # noqa: E402
import osdep  # noqa: E402


class Stream:
    def __init__(self, device, size):
        if osdep.LINUX:
            self.cap = cv2.VideoCapture(device, cv2.CAP_V4L2)
        else:   # cameras are counted from 0 there
            self.cap = cv2.VideoCapture(int(device), cv2.CAP_DSHOW if osdep.WINDOWS else cv2.CAP_AVFOUNDATION)
        if not self.cap.isOpened():
            raise RuntimeError(f"Cannot open {device}. Is it plugged in, and not in use by another program?")
        self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        w, h = size
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        # Ask for the undecoded JPEG so the camera's own file is kept as-is.
        self.raw = self.cap.set(cv2.CAP_PROP_CONVERT_RGB, 0)
        self.lock = threading.Lock()
        self.frame = None
        self.seq = 0
        self.last_time = time.time()
        self.small = None
        self.running = True
        self.t = threading.Thread(target=self._loop, daemon=True)
        self.t.start()

    def _loop(self):
        while self.running:
            ok, f = self.cap.read()
            if not ok or f is None:
                time.sleep(0.05)
                continue
            with self.lock:
                self.frame = f
                self.seq += 1
                self.last_time = time.time()

    def next_frame(self, timeout=5.0):
        """Return the first frame that starts after this call (never a stale one)."""
        with self.lock:
            start = self.seq
        t0 = time.time()
        while time.time() - t0 < timeout:
            with self.lock:
                if self.seq > start + 1 or (self.seq > start and self.raw):
                    return self.frame.copy()
            time.sleep(0.01)
        return None

    def latest(self):
        with self.lock:
            return None if self.frame is None else self.frame.copy()

    def close(self):
        self.running = False
        self.t.join(timeout=2)
        self.cap.release()


def to_jpeg_bytes(frame):
    """Raw MJPEG buffer if we got one, else re-encode the decoded frame."""
    flat = frame.reshape(-1)
    if frame.dtype == np.uint8 and flat.size > 4 and flat[0] == 0xFF and flat[1] == 0xD8:
        end = flat.size
        # trim padding after the JPEG end marker if any
        tail = flat[-65536:].tobytes()
        k = tail.rfind(b"\xff\xd9")
        if k >= 0:
            end = flat.size - len(tail) + k + 2
        return flat[:end].tobytes(), True
    if frame.ndim == 3:
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 97])
        return buf.tobytes(), False
    return None, False


def decode_small(frame, width=320):
    if frame.ndim == 3:
        img = frame
    else:
        img = cv2.imdecode(frame.reshape(-1), cv2.IMREAD_REDUCED_GRAYSCALE_8)
        if img is None:
            return None
    if img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    h, w = img.shape
    return cv2.resize(img, (width, int(h * width / w)), interpolation=cv2.INTER_AREA)


def next_index(out):
    nums = [int(m.group(1)) for f in os.listdir(out) if (m := re.match(r"page_(\d+)\.jpg$", f))]
    return max(nums, default=0) + 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--device", help="video node (default: find the Shine by its CZUR control unit)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--size", default="4608x3456", help="MJPEG size, e.g. 4608x3456")
    ap.add_argument("--pedal", action="store_true", help="poll the CZUR pedal (Shine Ultra Pro protocol)")
    ap.add_argument("--autofocus", action="store_true", help="run CZUR autofocus once at start")
    ap.add_argument("--auto", action="store_true", help="capture automatically after each page turn")
    ap.add_argument("--still-seconds", type=float, default=0.8)
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    w, h = map(int, args.size.lower().split("x"))
    try:
        _, args.device = czur_xu.resolve("shine", args.device)
        stream = Stream(args.device, (w, h))
    except RuntimeError as e:
        sys.exit(str(e))
    triggers = []
    tlock = threading.Lock()

    def fire(src):
        with tlock:
            triggers.append(src)

    if args.autofocus:
        try:
            print("autofocus lens position:", czur_xu.start_autofocus(args.device))
        except Exception as e:  # noqa
            print("autofocus not available:", e)

    if args.pedal:
        def pedal_loop():
            try:
                for _ in czur_xu.pedal_events(args.device):
                    fire("pedal")
            except Exception as e:  # noqa
                print(f"\r\npedal polling stopped: {e}\r")
        threading.Thread(target=pedal_loop, daemon=True).start()

    if args.auto:
        def auto_loop():
            prev = None
            changed = False
            still_since = None
            while True:
                f = stream.latest()
                small = decode_small(f) if f is not None else None
                if small is None:
                    time.sleep(0.2)
                    continue
                if prev is not None:
                    diff = float(np.mean(cv2.absdiff(small, prev)))
                    if diff > 6.0:
                        changed, still_since = True, None
                    elif changed:
                        still_since = still_since or time.time()
                        if time.time() - still_since >= args.still_seconds:
                            fire("auto")
                            changed, still_since = False, None
                prev = small
                time.sleep(0.15)
        threading.Thread(target=auto_loop, daemon=True).start()

    idx = next_index(args.out)
    print(f"Saving to {args.out} from page_{idx:04d}.jpg. Space/Enter = capture, q = quit.")
    import select
    import termios
    import tty
    old = termios.tcgetattr(sys.stdin)
    tty.setcbreak(sys.stdin.fileno())
    try:
        while True:
            r, _, _ = select.select([sys.stdin], [], [], 0.05)
            if r:
                ch = sys.stdin.read(1)
                if ch in ("q", "Q"):
                    break
                fire("key")
            with tlock:
                pending, triggers[:] = list(triggers), []
            for src in pending:
                frame = stream.next_frame()
                if frame is None:
                    print("\r\nno frame from camera\r")
                    continue
                data, untouched = to_jpeg_bytes(frame)
                path = os.path.join(args.out, f"page_{idx:04d}.jpg")
                with open(path + ".part", "wb") as fh:
                    fh.write(data)
                os.replace(path + ".part", path)  # watcher never sees half a file
                print(f"\r{src:5s} -> {os.path.basename(path)}{'' if untouched else ' (re-encoded)'}\r")
                idx += 1
    finally:
        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old)
        stream.close()


if __name__ == "__main__":
    main()
