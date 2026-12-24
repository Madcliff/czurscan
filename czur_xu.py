#!/usr/bin/env python3
"""Small helper for the CZUR vendor "extension unit" (XU) on a UVC camera.

UNTESTED ON HARDWARE. Written from two community protocol write-ups:
  - folio (Shine Ultra Pro, USB 1e4f:1309): pedal = selector 0x11, autofocus = 0x12
  - czur-aura-linux (Aura Pro, USB 04fc:1101): capture/ack/exposure on its own selectors
Both use the same XU GUID {63610682-5070-49ab-b8cc-b3855e8d221d}, but at a
different unit id per model, so this script looks the unit up by GUID.

Read-only by default. Only `pedal` and `focus` send anything, and only the
two commands documented for the Shine Ultra Pro.

Usage:
  python3 czur_xu.py list                      # CZUR-looking video nodes, USB ids, XU units
  python3 czur_xu.py info /dev/videoN          # every XU selector: length + current value
  python3 czur_xu.py pedal /dev/videoN         # print a line on each pedal press (Shine Ultra Pro)
  python3 czur_xu.py focus /dev/videoN         # start autofocus once (Shine Ultra Pro)
"""
import glob
import os
import re
import struct
import sys
import time
import uuid
import ctypes

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import osdep  # noqa: E402

CZUR_XU_GUID = "63610682-5070-49ab-b8cc-b3855e8d221d"
SYSFS = "/sys/class/video4linux"

UVC_SET_CUR = 0x01
UVC_GET_CUR = 0x81
UVC_GET_LEN = 0x85
UVC_GET_INFO = 0x86

# _IOWR('u', 0x21, struct uvc_xu_control_query), struct is 16 bytes on 64-bit Linux
_STRUCT = "<BBBxH2xQ"
UVCIOC_CTRL_QUERY = (3 << 30) | (struct.calcsize(_STRUCT) << 16) | (ord("u") << 8) | 0x21


def xu_query(fd, unit, selector, query, size, payload=None):
    import fcntl
    buf = ctypes.create_string_buffer(size)
    if payload is not None:
        ctypes.memmove(buf, bytes(payload), min(size, len(payload)))
    req = bytearray(struct.pack(_STRUCT, unit, selector, query, size, ctypes.addressof(buf)))
    fcntl.ioctl(fd, UVCIOC_CTRL_QUERY, req, True)
    return buf.raw


def xu_len(fd, unit, selector):
    return struct.unpack("<H", xu_query(fd, unit, selector, UVC_GET_LEN, 2))[0]


def parse_extension_units(desc: bytes):
    """Return [(unit_id, guid_str, num_controls)] from raw USB descriptors."""
    units = []
    i = 0
    while i + 2 <= len(desc):
        blen = desc[i]
        if blen == 0:
            break
        btype = desc[i + 1]
        # CS_INTERFACE (0x24), VC_EXTENSION_UNIT (0x06)
        if btype == 0x24 and blen >= 21 and desc[i + 2] == 0x06:
            unit_id = desc[i + 3]
            guid = str(uuid.UUID(bytes_le=bytes(desc[i + 4:i + 20])))
            ncontrols = desc[i + 20]
            units.append((unit_id, guid, ncontrols))
        i += blen
    return units


def usb_dir_for_node(node):
    name = os.path.basename(node)
    intf = os.path.realpath(os.path.join(SYSFS, name, "device"))
    return os.path.dirname(intf)


def node_info(node):
    d = usb_dir_for_node(node)

    def rd(f):
        try:
            with open(os.path.join(d, f), "rb") as fh:
                return fh.read()
        except OSError:
            return b""
    vid = rd("idVendor").decode().strip()
    pid = rd("idProduct").decode().strip()
    prod = rd("product").decode(errors="replace").strip()
    units = parse_extension_units(rd("descriptors"))
    return vid, pid, prod, units


def find_czur_unit(node):
    for unit_id, guid, _ in node_info(node)[3]:
        if guid == CZUR_XU_GUID:
            return unit_id
    return None


# USB ids -> (kind, name). The kind is the driver czurscan uses: "shine" (plain camera) or "aura".
KNOWN = {
    "1e4f:1301": ("shine", "CZUR Shine (ET13R)"),       # confirmed on a real scanner
    "1e4f:1309": ("shine", "CZUR Shine Ultra Pro"),     # from the folio project's notes, not tried here
}
KIND_NAMES = {"shine": "Shine", "aura": "Aura"}


def cameras():
    """Every camera's capture node (not its metadata node), from sysfs; opens nothing."""
    out = []
    try:
        names = [n for n in os.listdir(SYSFS) if re.fullmatch(r"video\d+", n)]
    except OSError:
        return out
    for n in sorted(names, key=lambda x: int(x[5:])):
        try:
            with open(os.path.join(SYSFS, n, "index")) as f:
                if f.read().strip() != "0":
                    continue
            vid, pid, prod, units = node_info(n)
            d = usb_dir_for_node(n)
            try:
                with open(os.path.join(d, "serial")) as f:
                    serial = f.read().strip()
            except OSError:
                serial = ""
        except (OSError, ValueError):
            continue
        out.append({"node": "/dev/" + n, "usb": f"{vid}:{pid}", "name": prod or "unnamed camera",
                    "id": f"usb:{vid}:{pid}:{serial}@{os.path.basename(d)}",
                    "czur": any(g == CZUR_XU_GUID for _, g, _ in units)})
    return out


def scanners():
    """Connected CZUR scanners: [{node, usb, name, id, kind}]; kind is None for an unknown model.

    A camera counts if its USB id is known or it has CZUR's control unit. The vendor id alone is
    not used: 04fc belongs to a chip maker (Sunplus), and the owner of 1e4f is not in the public list.
    """
    aura = {}
    try:   # the Aura driver has its own detection
        from czuraura.device import list_devices
        from czuraura.models import MODELS
        for d in list_devices(sysfs=SYSFS):
            m = MODELS[d.product_id]
            aura[d.path] = ("aura", m.name) if m.family == "xu" else (None, m.name + ", not supported yet")
    except ImportError:
        pass
    out = []
    for c in cameras():
        known = aura.get(c["node"]) or KNOWN.get(c["usb"])
        if known:
            out.append({**c, "kind": known[0], "name": known[1]})
        elif c["czur"]:
            out.append({**c, "kind": None, "name": f"CZUR scanner, unknown model ({c['name']})"})
    return out


def _listing(items):
    return ", ".join(f"{c['name']} at {c['node']}" for c in items) or "none"


def resolve(kind, device=None):
    """(kind, video node) to open. kind: "shine", "aura" or "auto".

    device: nothing (find the scanner), an id from scanners(), or a path, which is used as given.
    Looks again every time, because /dev/video numbers change when a scanner is plugged in again.
    """
    if not osdep.LINUX and not (device or "").isdigit():
        raise RuntimeError("On Windows and macOS czurscan cannot find the scanner by itself yet: choose the type Shine Ultra and "
                           "'Other', and give the camera's number (0 for the first camera, 1 for the second)")
    if not osdep.LINUX and kind != "shine":
        raise RuntimeError("The Aura works on Linux only for now")
    if device and not device.startswith("usb:"):
        if kind == "auto":
            raise RuntimeError("Choose the scanner type (shine or aura) for " + device)
        return kind, device
    found = scanners()
    if device:
        match = [c for c in found if c["id"] == device]
        if not match:   # the same scanner in another USB socket
            base = device.rpartition("@")[0]
            match = [c for c in found if c["id"].rpartition("@")[0] == base]
        if not match:
            raise RuntimeError("That scanner is no longer connected. Check its cable and power, then press Refresh.")
    else:
        match = [c for c in found if c["kind"] and kind in ("auto", c["kind"])]
        if not match:
            what = "CZUR scanner" if kind == "auto" else "CZUR " + KIND_NAMES.get(kind, kind)
            raise RuntimeError(f"No {what} found. Check its cable and power, and that it is switched on. "
                               f"Other cameras: {_listing(found or cameras())}")
    if len(match) > 1:
        raise RuntimeError(f"More than one scanner fits; choose one: {_listing(match)}")
    c = match[0]
    if kind == "auto":
        if not c["kind"]:
            raise RuntimeError(f"{c['name']} at {c['node']}: choose the scanner type yourself.")
        kind = c["kind"]
    elif c["kind"] and c["kind"] != kind:
        raise RuntimeError(f"{c['name']} is not of the type {KIND_NAMES.get(kind, kind)}; change the scanner type.")
    return kind, c["node"]


def cmd_list():
    nodes = sorted(glob.glob("/dev/video*"), key=lambda p: int(p.replace("/dev/video", "") or 0))
    if not nodes:
        print("No /dev/video* nodes. Is the scanner plugged in and in scanner mode?")
    for n in nodes:
        try:
            vid, pid, prod, units = node_info(n)
        except Exception as e:  # noqa
            print(n, "?", e)
            continue
        mark = " <-- CZUR XU" if any(g == CZUR_XU_GUID for _, g, _ in units) else ""
        print(f"{n}  {vid}:{pid}  {prod}{mark}")
        for u, g, c in units:
            print(f"     XU unit {u}  {{{g}}}  controls={c}")


def cmd_info(node):
    unit = find_czur_unit(node)
    if unit is None:
        sys.exit(f"{node}: no CZUR extension unit found")
    print(f"{node}: CZUR XU is unit {unit}")
    fd = os.open(node, os.O_RDWR)
    try:
        for sel in range(1, 0x21):
            try:
                n = xu_len(fd, unit, sel)
                info = xu_query(fd, unit, sel, UVC_GET_INFO, 1)[0]
            except OSError:
                continue
            line = f"  sel 0x{sel:02x} len {n:3d} info 0x{info:02x}"
            if info & 0x01 and n <= 64:  # GET supported
                try:
                    line += "  cur " + xu_query(fd, unit, sel, UVC_GET_CUR, n).hex(" ")
                except OSError as e:
                    line += f"  cur <{e.strerror}>"
            print(line)
    finally:
        os.close(fd)


PEDAL_SEL = 0x11
PEDAL_CLEAR = bytes([0x7A, 0x20, 0x00, 0xA7])


def pedal_events(node, interval=0.1):
    """Yield once per pedal press (Shine Ultra Pro latch on selector 0x11)."""
    if not osdep.LINUX:
        raise RuntimeError("the scanner's own pedal works on Linux only for now; use Space or the Capture button")
    unit = find_czur_unit(node)
    if unit is None:
        raise RuntimeError("no CZUR extension unit on " + node)
    fd = os.open(node, os.O_RDWR)
    try:
        xu_query(fd, unit, PEDAL_SEL, UVC_SET_CUR, 4, PEDAL_CLEAR)
        while True:
            cur = xu_query(fd, unit, PEDAL_SEL, UVC_GET_CUR, 4)
            if len(cur) >= 3 and cur[0] == 0x7A and cur[2] == 0x01:
                xu_query(fd, unit, PEDAL_SEL, UVC_SET_CUR, 4, PEDAL_CLEAR)
                yield time.time()
            time.sleep(interval)
    finally:
        os.close(fd)


def start_autofocus(node):
    unit = find_czur_unit(node)
    fd = os.open(node, os.O_RDWR)
    try:
        xu_query(fd, unit, 0x12, UVC_SET_CUR, 6, bytes([0x7A, 0x21, 0x02, 0x00, 0x00, 0xA7]))
        for _ in range(10):
            time.sleep(0.5)
            st = xu_query(fd, unit, 0x12, UVC_GET_CUR, 6)
            if st[4] == 1:
                return st[3]
    finally:
        os.close(fd)
    return None


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
    elif sys.argv[1] == "list":
        cmd_list()
    elif sys.argv[1] == "info":
        cmd_info(sys.argv[2])
    elif sys.argv[1] == "pedal":
        print("Press the pedal (Ctrl-C to stop)")
        for t in pedal_events(sys.argv[2]):
            print("pedal", time.strftime("%H:%M:%S"))
    elif sys.argv[1] == "focus":
        print("lens position:", start_autofocus(sys.argv[2]))
    else:
        print(__doc__)
