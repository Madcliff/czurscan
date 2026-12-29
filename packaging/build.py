#!/usr/bin/env python3
"""Build the installer for the system this runs on. Needs conda with conda-forge, rattler-build and constructor.

  python packaging/build.py          # writes dist/installers/

1. fetch the two models (checked against their hashes) and make the czurscan conda package,
2. make a folder with everything czurscan needs, from conda-forge,
3. collect the license of every package in it, and where its source is,
4. turn that folder into an installer (.sh; also .pkg on macOS; .exe on Windows).
"""
import glob
import json
import os
import platform
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")
APP = os.path.join(DIST, "app")
WIN, MAC = os.name == "nt", sys.platform == "darwin"
VERSION = open(os.path.join(ROOT, "VERSION")).read().strip()
CONDA = os.environ.get("CONDA_EXE", "conda")

SPECS = ["python=3.13", "numpy", "py-opencv=*=headless*", "ffmpeg=*=lgpl*", "pillow", "pillow-heif", "reportlab", "pikepdf", "img2pdf",
         "ocrmypdf", "fpdf2", "uharfbuzz", "pypdfium2", "pydantic",   # some builds of ocrmypdf do not ask for these
         "tesseract", "poppler", "ghostscript", "onnxruntime", "psutil", "ollama", "pip"]
# Windows: OpenBLAS instead of Intel's MKL, which is not free software and much larger.
SPECS += ["libblas=*=*openblas"] if WIN else ["hunspell", "hunspell-en"]
COPYLEFT = ("GPL", "MPL", "EPL", "CDDL")


def run(*cmd, **kw):
    print("+", *cmd, flush=True)
    subprocess.run(cmd, check=True, **kw)


def stage():
    """The app's own files, as they go into the package."""
    shutil.rmtree(DIST, ignore_errors=True)
    os.makedirs(APP)
    sys.path.insert(0, ROOT)
    import models
    os.makedirs(os.path.join(ROOT, "models"), exist_ok=True)
    for n, m in models.REGISTRY.items():
        if not os.path.exists(os.path.join(ROOT, "models", m["file"])):
            shutil.copy(models.get(n), os.path.join(ROOT, "models", m["file"]))
        if not models._check(os.path.join(ROOT, "models", m["file"]), m["hash"]):
            sys.exit(n + ": the model file does not match its hash")
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
    files = [f for f in files if not f.startswith((".github/", "packaging/", "docs/"))]
    files += ["models/" + m["file"] for m in models.REGISTRY.values()]
    for f in files:
        dst = os.path.join(APP, "app", f)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy(os.path.join(ROOT, f), dst)
    open(os.path.join(APP, "app", "BUNDLED"), "w").close()
    here = os.path.join(ROOT, "packaging", "conda")
    for f in ("menu.json", "czurscan.png", "czurscan.ico", "czurscan.icns", "install.py", "czurscan_launch.py"):
        shutil.copy(os.path.join(here, f), APP)
    shutil.copy(os.path.join(ROOT, "LICENSE"), APP)


def licenses(prefix, out):
    """One text with the license files of all packages, and for copyleft ones where their source is."""
    info = json.loads(subprocess.run([CONDA, "info", "--json"], capture_output=True, text=True, check=True).stdout)
    import yaml   # comes with conda
    rows, texts, missing = [], [], []
    for meta in sorted(glob.glob(os.path.join(prefix, "conda-meta", "*.json"))):
        with open(meta, encoding="utf-8") as f:
            m = json.load(f)
        name, lic = m["name"], m.get("license") or "not stated"
        folder = m.get("extracted_package_dir") or ""
        if not os.path.isdir(folder):
            folder = next((os.path.join(d, m["fn"].rsplit(".conda", 1)[0].rsplit(".tar.bz2", 1)[0]) for d in info["pkgs_dirs"]
                           if os.path.isdir(os.path.join(d, m["fn"].rsplit(".conda", 1)[0].rsplit(".tar.bz2", 1)[0]))), "")
        src = []
        for r in ("rendered_recipe.yaml", "meta.yaml"):
            p = os.path.join(folder, "info", "recipe", r)
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    try:
                        d = yaml.safe_load(f)
                    except yaml.YAMLError:
                        continue
                d = d.get("recipe", d)
                s = d.get("source") or []
                for x in s if isinstance(s, list) else [s]:
                    u = x.get("url") or x.get("git") or x.get("git_url")
                    src += u if isinstance(u, list) else [u] if u else []
                if src:
                    break
        if not src:   # recipes with several outputs keep it elsewhere
            for p in glob.glob(os.path.join(folder, "info", "recipe", "**", "rendered_recipe.yaml"), recursive=True) + \
                    glob.glob(os.path.join(folder, "info", "recipe", "**", "meta.yaml"), recursive=True):
                with open(p, encoding="utf-8", errors="replace") as f:
                    src += [u for u in re.findall(r"^[\s-]*(?:git_)?(?:url|git):\s*[\"']?((?:https?|git)://[^\s\"']+)", f.read(), re.M) if u not in src]
        files = [p for p in glob.glob(os.path.join(folder, "info", "licenses", "**", "*"), recursive=True) if os.path.isfile(p)]
        if not files:
            missing.append(name)
        rows.append((name, m["version"], lic, src))
        for p in files:
            with open(p, encoding="utf-8", errors="replace") as f:
                texts.append(f"\n{'=' * 78}\n{name} {m['version']} ({lic}): {os.path.basename(p)}\n{'=' * 78}\n{f.read()}")
    with open(out, "w", encoding="utf-8") as f:
        f.write(f"czurscan {VERSION} is free software under the GNU Affero General Public License, version 3 or later (see LICENSE).\n"
                "Its installer also contains the programs, libraries and models below, each under its own license.\n"
                "Their authors do not endorse czurscan.\n\n"
                "Models and fonts\n"
                "  AADD page flattening (aadd_full.onnx), MIT, Chaoyun Wang and others, https://huggingface.co/Chao-Yun/AADD\n"
                "  CATMuS-Print Large, CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/), Simon Gabay and Thibault Clérice,\n"
                "    https://doi.org/10.5281/zenodo.10592716, unchanged\n"
                "  czuraura (Aura scanner driver), used under its MIT license, https://github.com/cgillinger/czur-aura-linux\n"
                "  DejaVu fonts 2.37, Bitstream Vera license (see fonts/LICENSE), https://dejavu-fonts.github.io\n\n"
                "Packages, built by conda-forge (build recipes: https://github.com/conda-forge/<name>-feedstock).\n"
                "For those whose license asks for it, the address of the exact source code follows.\n\n")
        for name, v, lic, src in rows:
            f.write(f"  {name} {v}: {lic}\n")
            if any(c in lic.upper() for c in COPYLEFT):
                f.write("".join(f"      source: {u}\n" for u in src) or "      source: see the build recipe\n")
        f.write("\n" + "".join(texts))
    print("licenses:", len(rows), "packages; no license file in:", ", ".join(missing) or "none")
    bad = [r[:3] for r in rows if any(w in r[2].lower() for w in ("proprietary", "intel simplified", "issl", "nvidia", "not stated"))]
    if bad:
        sys.exit(f"not free software, or unclear: {bad}")


def main():
    stage()
    env = {**os.environ, "CZURSCAN_VERSION": VERSION}
    chan = os.path.join(DIST, "channel")
    run("rattler-build", "build", "--recipe", os.path.join(ROOT, "packaging", "conda", "recipe.yaml"), "--output-dir", chan,
        "-c", "conda-forge", env=env)
    url = "file:///" + os.path.abspath(chan).replace("\\", "/").lstrip("/")
    prefix = os.path.join(DIST, "env")
    env = {**os.environ, "CONDA_OVERRIDE_GLIBC": "2.28"} if not (WIN or MAC) else dict(os.environ)
    run(CONDA, "create", "-y", "-q", "--no-shortcuts", "-p", prefix, "--override-channels", "-c", url, "-c", "conda-forge", "czurscan=" + VERSION, *SPECS, env=env)
    third = os.path.join(DIST, "THIRD_PARTY_LICENSES.txt")
    licenses(prefix, third)
    arch = {"amd64": "x86_64", "arm64": "arm64" if MAC else "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    system = "Windows" if WIN else "macOS" if MAC else "Linux"
    name = f"czurscan-{VERSION}-{system}-{arch}"
    here = os.path.join(DIST, "construct")
    os.makedirs(here)
    shutil.copy(os.path.join(ROOT, "LICENSE"), here)
    shutil.copy(third, here)
    out = os.path.join(DIST, "installers")
    os.makedirs(out)
    for kind in ["exe"] if WIN else ["sh", "pkg"] if MAC else ["sh"]:
        cfg = {"name": "czurscan", "version": VERSION, "company": "czurscan", "reverse_domain_identifier": "io.github.madcliff",
               "installer_type": kind, "installer_filename": f"{name}.{kind}", "environment": prefix,
               "channels": [url, "conda-forge"], "license_file": "LICENSE",
               "extra_files": [{"THIRD_PARTY_LICENSES.txt": "THIRD_PARTY_LICENSES.txt"}],
               "menu_packages": ["czurscan"], "initialize_conda": False, "register_python": False, "register_envs": False,
               "write_condarc": False, "keep_pkgs": False}
        if WIN:
            cfg.update(default_prefix="%LOCALAPPDATA%\\Programs\\czurscan", check_path_length=False,
                       icon_image=os.path.join(ROOT, "packaging", "conda", "czurscan.png"))
        else:
            cfg.update(default_prefix="$HOME/czurscan")
        if not (WIN or MAC):   # menuinst leaves the icon line of the menu entry unfinished
            with open(os.path.join(here, "post_install.sh"), "w") as f:
                f.write('for d in "${XDG_DATA_HOME:-$HOME/.local/share}" /usr/share /usr/local/share; do\n'
                        '  for f in "$d"/applications/czurscan*.desktop; do\n'
                        '    [ -w "$f" ] && sed -i "s|^Icon=.*|Icon=$PREFIX/Menu/czurscan.png|" "$f"\n  done\ndone\nexit 0\n')
            cfg["post_install"] = "post_install.sh"
        if kind == "pkg":
            cfg.update(pkg_name="czurscan", default_location_pkg="Applications")
        with open(os.path.join(here, "construct.yaml"), "w") as f:
            json.dump(cfg, f, indent=1)   # JSON is YAML
        run("constructor", here, "--output-dir", out)
    for f in os.listdir(out):
        print(f, os.path.getsize(os.path.join(out, f)) >> 20, "MB")


if __name__ == "__main__":
    main()
