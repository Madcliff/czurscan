"""Starts czurscan from the installed bundle, on Linux, macOS and Windows.

"czurscan --desktop" is what the menu entry runs: there is no terminal, so messages go to a log file
and a failure shows a notification.
"""
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
# Settings of another Python on this computer must not reach the bundled one.
for _k in ("PYTHONPATH", "PYTHONHOME"):
    os.environ.pop(_k, None)
os.environ["PYTHONNOUSERSITE"] = "1"
os.environ["PYTHONUTF8"] = "1"
import osdep  # noqa: E402  (puts the bundled programs on PATH)

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PYTHON = os.path.join(sys.prefix, "python.exe") if osdep.WINDOWS else sys.executable


def tell(title, text):
    """Show a message without a terminal; if that fails, the log still has it."""
    try:
        if osdep.WINDOWS:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)
        elif osdep.MAC:
            subprocess.run(["osascript", "-e", "on run a", "-e", "display alert (item 1 of a) message (item 2 of a)", "-e", "end run", title, text])
        else:
            subprocess.run(["notify-send", "-a", "czurscan", "-u", "critical", title,
                            text.replace("&", "&amp;").replace("<", "&lt;")])
    except OSError:
        pass


def desktop(args):
    os.makedirs(osdep.STATE, exist_ok=True)
    log = os.path.join(osdep.STATE, "czurscan.log")
    if os.path.exists(log) and os.path.getsize(log) > 1000000:
        os.replace(log, log + ".1")
    with open(log, "a", encoding="utf-8") as f:
        f.write(time.strftime("--- %Y-%m-%d %H:%M:%S started from the menu\n"))
        f.flush()
        code = subprocess.run([PYTHON, os.path.join(HERE, "czurscan.py"), *args], stdin=subprocess.DEVNULL, stdout=f,
                              stderr=subprocess.STDOUT, creationflags=NO_WINDOW).returncode
        if code:
            f.write(time.strftime(f"--- %Y-%m-%d %H:%M:%S ended with code {code}\n"))
    if code:
        with open(log, encoding="utf-8", errors="replace") as f:
            said = [ln.strip() for ln in f if ln.strip() and not ln.startswith("---")]
        tell("czurscan stopped with an error", (said[-1][:300] if said else "") + "\nLog: " + log)
    return code


def main():
    args = sys.argv[1:]
    if args[:1] == ["--desktop"]:
        sys.exit(desktop(args[1:]))
    if args[:1] == ["--self-test"]:   # checks this installation with made-up pages
        cmd = [PYTHON, os.path.join(HERE, "tests", "release_check.py"), *args[1:]]
    else:
        cmd = [PYTHON, os.path.join(HERE, "czurscan.py"), *args]
    if not osdep.WINDOWS:
        os.execv(PYTHON, cmd)
    try:
        sys.exit(subprocess.run(cmd).returncode)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()
