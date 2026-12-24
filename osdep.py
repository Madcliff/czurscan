"""What differs between Linux, macOS and Windows: folders, stopping background work, locks, free memory.

Importing this also puts the programs that come with the installer (Tesseract, Poppler, Ghostscript...)
on PATH, so nothing has to be installed or activated separately.
"""
import os
import shutil
import signal
import subprocess
import sys
import threading

WINDOWS = os.name == "nt"
MAC = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")
HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")

# The installer puts a marker beside the app; its Python environment then holds every program as well.
BUNDLED = os.path.exists(os.path.join(HERE, "BUNDLED"))


def _dir(xdg, linux, mac, windows):
    if WINDOWS:
        base = os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local")
        return os.path.join(base, "czurscan", *windows)
    if MAC and not os.environ.get(xdg):
        return os.path.join(HOME, "Library", *mac)
    return os.path.join(os.environ.get(xdg) or os.path.join(HOME, *linux), "czurscan")


CACHE = _dir("XDG_CACHE_HOME", (".cache",), ("Caches", "czurscan"), ("cache",))
CONFIG = _dir("XDG_CONFIG_HOME", (".config",), ("Application Support", "czurscan"), ("config",))
STATE = _dir("XDG_STATE_HOME", (".local", "state"), ("Application Support", "czurscan", "state"), ("state",))
DATA = _dir("XDG_DATA_HOME", (".local", "share"), ("Application Support", "czurscan", "data"), ("data",))


def _paths():
    here = []
    if BUNDLED:
        p = sys.prefix
        here = ([p, os.path.join(p, "Library", "mingw-w64", "bin"), os.path.join(p, "Library", "usr", "bin"),
                 os.path.join(p, "Library", "bin"), os.path.join(p, "Scripts")] if WINDOWS else [os.path.join(p, "bin")])
        for t in (os.path.join(p, "share", "tessdata"), os.path.join(p, "Library", "share", "tessdata"),
                  os.path.join(p, "Library", "bin", "tessdata")):
            if os.path.exists(os.path.join(t, "eng.traineddata")):
                os.environ["TESSDATA_PREFIX"] = t
                break
    old = [d for d in os.environ.get("PATH", os.defpath).split(os.pathsep) if d]
    # pipx puts programs in ~/.local/bin, which programs started from the desktop menu do not search.
    tail = [] if WINDOWS else [os.path.join(HOME, ".local", "bin")]
    if MAC:
        tail += ["/opt/homebrew/bin", "/usr/local/bin"]
    os.environ["PATH"] = os.pathsep.join(here + [d for d in old if d not in here] + [d for d in tail if d not in old + here])


_paths()
if os.path.isdir(os.path.join(HERE, "vendor")):
    sys.path.append(os.path.join(HERE, "vendor"))   # the Aura driver
if MAC and (os.environ.get("TMPDIR") or "/tmp").startswith(("/tmp", "/private/tmp")):
    # Tesseract looks for files under /tmp in the user's own temporary folder there, so use that one from the start.
    _t = subprocess.run(["getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True).stdout.strip()
    if os.path.isdir(_t):
        os.environ["TMPDIR"] = _t
os.environ.setdefault("PYTHONUTF8", "1")   # for the scripts czurscan starts: UTF-8 files on every system


# ---------- background commands ------------------------------------------------

def popen(cmd, stoppable=False, **kw):
    """Start a command apart from this one, so that stop() reaches it and everything it started.

    stoppable: a czurscan script that calls watch_stop(), for an orderly stop on Windows, which has no SIGTERM.
    """
    if not WINDOWS:
        return subprocess.Popen(cmd, start_new_session=True, **kw)
    if stoppable:
        kw["stdin"] = subprocess.PIPE
        kw["env"] = {**(kw.get("env") or os.environ), "CZURSCAN_STOP_ON_STDIN": "1"}
    return subprocess.Popen(cmd, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW, **kw)


def ask_stop(proc):
    """Ask a command to stop in an orderly way; returns at once."""
    if proc is None or proc.poll() is not None:
        return
    if not WINDOWS:
        proc.terminate()
    elif proc.stdin is not None:
        try:
            proc.stdin.write("stop\n" if isinstance(proc.stdin, __import__("io").TextIOBase) else b"stop\n")
            proc.stdin.close()
        except (OSError, ValueError):
            pass
    else:
        _kill_tree(proc)


def _kill_tree(proc):
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)


def end_group(proc, wait=5):
    """Stop a background command and everything it started."""
    if proc is None or proc.poll() is not None:
        return
    if WINDOWS:
        ask_stop(proc)
        try:
            proc.wait(wait)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                proc.wait(wait)
            except subprocess.TimeoutExpired:
                pass
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
            proc.wait(wait)
            return
        except ProcessLookupError:
            return
        except subprocess.TimeoutExpired:
            pass


def watch_stop():
    """In a script started with popen(stoppable=True): turn the Windows stop request into SIGTERM's handler."""
    if os.environ.pop("CZURSCAN_STOP_ON_STDIN", None) is None or not WINDOWS:
        return

    # Keep the pipe for ourselves: a program started from here that inherits it would hang until we stop reading.
    pipe, nul = os.dup(0), os.open(os.devnull, os.O_RDONLY)
    os.dup2(nul, 0)
    os.close(nul)

    def wait():
        if os.read(pipe, 16).strip() == b"stop":
            signal.raise_signal(signal.SIGTERM)
    threading.Thread(target=wait, daemon=True).start()


# ---------- files ----------------------------------------------------------------

def lock(f):
    """Lock an open file, or raise OSError when another process holds it. Closing the file frees it."""
    if WINDOWS:
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)


def sync(path):
    """Make sure a file, or the entries of a folder, are on the disk."""
    if WINDOWS:
        if os.path.isdir(path):
            return   # Windows cannot do this for folders
        fd = os.open(path, os.O_RDWR | os.O_BINARY)
    else:
        fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# ---------- the computer -----------------------------------------------------------

def free_memory():
    """GB of memory that programs can still use, or None when that cannot be found out."""
    try:
        with open("/proc/meminfo") as f:
            for ln in f:
                if ln.startswith("MemAvailable"):
                    return int(ln.split()[1]) / 1048576
    except OSError:
        pass
    try:
        import psutil
        return psutil.virtual_memory().available / 2 ** 30
    except ImportError:
        return None


def running(*names):
    """Whether a program with one of these names runs. Raises OSError when that cannot be found out."""
    try:
        import psutil
    except ImportError:
        if WINDOWS or not shutil.which("pgrep"):
            raise OSError("the list of running programs could not be read") from None
        return subprocess.run(["pgrep", "-x", "|".join(names)], capture_output=True).returncode == 0
    want = {n.lower() for n in names} | {n.lower() + ".exe" for n in names}
    return any((p.info["name"] or "").lower() in want for p in psutil.process_iter(["name"]))
