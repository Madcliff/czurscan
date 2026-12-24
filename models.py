"""Local models: where they live, how they are fetched once, and which GPU they can use.

Everything runs on this machine; no page ever goes to an online service.
The installers contain both models. Otherwise they are downloaded once into the user's cache folder
(Linux: ~/.cache/czurscan/models) and checked against the hash published by their authors.

  python3 models.py status
  python3 models.py get aadd          # or catmus, or all
  python3 models.py get-kraken        # Kraken itself (about 1 GB), in its own folder
"""
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import osdep  # noqa: E402  (also puts the bundled programs on PATH)

CACHE = os.path.join(osdep.CACHE, "models")

# name: file, url, hash ("sha256:<prefix>" or "md5:<full>"), size, what it does, memory
REGISTRY = {
    "aadd": {
        "file": "aadd_full.onnx",
        "url": "https://huggingface.co/Chao-Yun/AADD/resolve/main/aadd_full.onnx",
        "hash": "sha256:4147438c382a5a97199dfb54e9fa4782d903c0f3840899a06c49ae001946ec1e",
        "size": "32 MB",
        "used_for": "flattening curved pages (Shine Ultra, phone photos)",
        "memory": "under 1 GB of GPU memory, or CPU",
        "licence": "MIT",
    },
    "catmus": {
        "file": "catmus-print-fondue-large.mlmodel",
        "url": "https://zenodo.org/records/10592716/files/catmus-print-fondue-large.mlmodel?download=1",
        "hash": "md5:9ed1ed4a6c34e1f4b292b380bf9c5543",
        "size": "23 MB",
        "used_for": "OCR of early modern print with Kraken",
        "memory": "about 1-2 GB of GPU memory, or CPU (slower)",
        "licence": "CC BY 4.0",
    },
}

# Optional local vision-language model, served by Ollama (installed separately).
OLLAMA_MODEL = os.environ.get("CZURSCAN_VLM", "qwen3-vl:8b")
OLLAMA_SIZES = {"qwen3-vl:2b": "1.9 GB", "qwen3-vl:4b": "3.3 GB", "qwen3-vl:8b": "6.2 GB"}


def path(name):
    """Path of a model file: the one that came with czurscan, else the downloaded one."""
    f = REGISTRY[name]["file"]
    for d in (os.path.join(HERE, "models"), CACHE):
        p = os.path.join(d, f)
        if os.path.exists(p):
            return p
    return os.path.join(CACHE, f)


def _check(p, spec):
    algo, want = spec.split(":", 1)
    h = hashlib.new(algo)
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest().startswith(want)


def get(name, progress=None):
    m = REGISTRY[name]
    if os.path.exists(path(name)):
        return path(name)
    os.makedirs(CACHE, exist_ok=True)
    dst = os.path.join(CACHE, m["file"])
    if os.path.exists(dst):
        return dst
    tmp = dst + ".part"
    req = urllib.request.Request(m["url"], headers={"User-Agent": "czurscan"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    if not _check(tmp, m["hash"]):
        os.remove(tmp)
        raise RuntimeError(f"{name}: downloaded file does not match its published hash")
    os.replace(tmp, dst)
    return dst


def nvidia_card():
    """Name and memory of a working NVIDIA card, or None (nvidia-smi prints its errors to stdout too)."""
    if not shutil.which("nvidia-smi"):
        return None
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (r.stdout.strip() or None) if r.returncode == 0 else None


KRAKEN_VERSION = "7.3"
KRAKEN_ENV = os.path.join(osdep.DATA, "kraken")


def kraken_exe():
    """Kraken's program: the one czurscan installed, else one on PATH (e.g. from pipx), else None."""
    own = os.path.join(KRAKEN_ENV, "Scripts" if osdep.WINDOWS else "bin", "kraken" + (".exe" if osdep.WINDOWS else ""))
    return own if os.path.exists(own) else shutil.which("kraken")


# PyTorch, which Kraken needs, is no longer made for Macs with an Intel processor.
KRAKEN_POSSIBLE = not (osdep.MAC and platform.machine() == "x86_64")


def get_kraken():
    """Install Kraken in a folder of its own, so that its many packages cannot disturb czurscan."""
    if not KRAKEN_POSSIBLE:
        sys.exit("Kraken cannot be installed on Macs with an Intel processor: PyTorch, which it needs, no longer supports them")
    if os.path.isdir(KRAKEN_ENV):
        shutil.rmtree(KRAKEN_ENV)   # an earlier try that did not finish, or an older version
    os.makedirs(os.path.dirname(KRAKEN_ENV), exist_ok=True)
    print("Kraken: making its folder", KRAKEN_ENV, flush=True)
    subprocess.run([sys.executable, "-m", "venv", KRAKEN_ENV], check=True)
    py = os.path.join(KRAKEN_ENV, "Scripts" if osdep.WINDOWS else "bin", "python" + (".exe" if osdep.WINDOWS else ""))
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    pip = [py, "-m", "pip", "install", "--progress-bar", "off", "--disable-pip-version-check"]
    if nvidia_card() is None and not osdep.MAC:   # without an NVIDIA card the much smaller PyTorch will do
        subprocess.run(pip + ["torch>=2.9,<=2.14", "torchvision", "--index-url", "https://download.pytorch.org/whl/cpu"], check=True, env=env)
    subprocess.run(pip + ["kraken==" + KRAKEN_VERSION], check=True, env=env)
    subprocess.run([py, "-c", "import kraken"], check=True, env=env)
    print("Kraken is installed", flush=True)


def kraken_has_cuda():
    """True if the PyTorch in Kraken's own environment can use the NVIDIA card."""
    exe = kraken_exe()
    try:
        if exe and exe.startswith(KRAKEN_ENV):
            python = os.path.join(os.path.dirname(exe), "python" + (".exe" if osdep.WINDOWS else ""))
            r = subprocess.run([python, "-c", "import torch; print(torch.cuda.is_available())"], capture_output=True, text=True, timeout=120)
            return r.returncode == 0 and r.stdout.strip().endswith("True")
        with open(exe, "rb") as f:   # a pip/pipx script: its first line names the Python it runs with
            first = f.readline().decode(errors="replace").strip()
        if not first.startswith("#!"):
            return False
        r = subprocess.run([first[2:].split()[0], "-c", "import torch; print(torch.cuda.is_available())"],
                           capture_output=True, text=True, timeout=120)
        return r.returncode == 0 and r.stdout.strip().endswith("True")
    except (OSError, TypeError, IndexError, subprocess.TimeoutExpired):
        return False


def gpu_info():
    """What hardware each kind of model can use right now."""
    info = {"nvidia": nvidia_card(), "onnx_providers": [], "ollama": None, "kraken": bool(kraken_exe()), "kraken_possible": KRAKEN_POSSIBLE}
    try:
        import onnxruntime as ort
        info["onnx_providers"] = ort.get_available_providers()
    except ImportError:
        pass
    import readaid
    if shutil.which("ollama") or readaid.answers():
        try:
            if readaid.has_models():
                readaid.ensure_server()
            info["ollama"] = sorted(readaid.installed())
        except readaid.Stop:
            info["ollama"] = []
    return info


def best_torch_device():
    """cuda:0 when an NVIDIA card works and Kraken can use it, else cpu."""
    return "cuda:0" if nvidia_card() and kraken_has_cuda() else "cpu"


def status():
    rows = []
    for name, m in REGISTRY.items():
        p = path(name)
        rows.append({"name": name, "present": os.path.exists(p), "path": p, **{k: m[k] for k in
                     ("size", "used_for", "memory", "licence")}})
    return rows


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "status":
        for r in status():
            print(f"{r['name']:8s} {'ok' if r['present'] else 'missing':8s} {r['size']:7s} {r['used_for']}")
        print("hardware:", gpu_info())
    elif cmd == "get-kraken":
        get_kraken()
    elif cmd == "get":
        names = list(REGISTRY) if sys.argv[2] == "all" else sys.argv[2:]
        for n in names:
            print(n, "->", get(n, lambda d, t: print(f"\r{d >> 20} / {t >> 20} MB", end="", flush=True)))
    else:
        print(__doc__)
