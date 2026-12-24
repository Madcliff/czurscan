#!/usr/bin/env python3
"""Make one searchable PDF (plus plain text) from BOOKDIR/pages.

Two engines:
  tesseract  OCRmyPDF + Tesseract. Fast, CPU only, fine for 19th-20th c. print.
             Output is PDF/A. Tested here on synthetic pages.
  kraken     Kraken with the CATMuS-Print model (16th c. prints onwards,
             several West European languages, CC BY 4.0). Better on early modern
             type, long s and ligatures; runs on an NVIDIA GPU with --device cuda:0.
             The text layer is drawn by this script from Kraken's ALTO output.

  python3 ocr.py BOOKDIR                         # tesseract, English
  python3 ocr.py BOOKDIR --lang eng+lat
  python3 ocr.py BOOKDIR --engine kraken            # model fetched once; GPU used if attached
  python3 ocr.py BOOKDIR --vlm                      # plus a reading-aid transcription (Ollama)

Writes BOOKDIR/BOOKNAME.pdf and BOOKDIR/BOOKNAME.txt (Kraken also keeps ALTO XML in BOOKDIR/alto).
"""
import argparse
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import models  # noqa: E402

KRAKEN_CMD = ["{kraken}", "-i", "{img}", "{out}", "-a", "-d", "{device}",
              "segment", "-bl", "ocr", "-m", "{model}"]


def page_files(book):
    files = sorted(glob.glob(os.path.join(book, "pages", "*_*.*")),
                   key=lambda p: [int(x) for x in re.findall(r"\d+", os.path.basename(p))])
    return [f for f in files if f.lower().endswith((".jpg", ".jpeg", ".png", ".tif", ".tiff"))]


def run_tesseract(book, pages, out_pdf, out_txt, lang, jobs, pdfa=True):
    import img2pdf
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "in.pdf")
        with open(src, "wb") as f:
            f.write(img2pdf.convert(pages))
        cmd = ["ocrmypdf", "-l", lang, "--output-type", "pdfa" if pdfa else "pdf", "--optimize", "1",
               "--jobs", str(jobs), "--sidecar", out_txt, src, out_pdf]
        print(" ".join(cmd))
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        if r.returncode:   # its own last words say more than a traceback
            said = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
            print(r.stdout, flush=True)
            sys.exit(f"OCRmyPDF stopped with code {r.returncode}: " + " | ".join(said[-6:]))


def find_font():
    for p in [os.path.join(models.HERE, "fonts", "DejaVuSans.ttf"),
              "/usr/share/fonts/TTF/DejaVuSans.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans.ttf"]:
        if os.path.exists(p):
            return p
    try:
        p = subprocess.run(["fc-match", "-f", "%{file}", "DejaVu Sans"], capture_output=True, text=True).stdout
        return p if p.endswith(".ttf") and os.path.exists(p) else None
    except OSError:
        return None


def alto_words(path):
    """[(x, y, w, h, text)] in pixels, grouped per line: [[words...], ...]."""
    root = ET.parse(path).getroot()
    lines = []
    for el in root.iter():
        if el.tag.endswith("TextLine"):
            words = []
            for s in el:
                if s.tag.endswith("String") and s.get("CONTENT"):
                    words.append(tuple(float(s.get(k, 0)) for k in ("HPOS", "VPOS", "WIDTH", "HEIGHT"))
                                 + (s.get("CONTENT"),))
            if not words and el.get("CONTENT"):
                words.append(tuple(float(el.get(k, 0)) for k in ("HPOS", "VPOS", "WIDTH", "HEIGHT"))
                             + (el.get("CONTENT"),))
            if words:
                lines.append(words)
    return lines


def draw_pdf(pages, altos, out_pdf, normalise_long_s=True):
    from reportlab.pdfgen import canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    font = "Helvetica"
    fp = find_font()
    if fp:
        pdfmetrics.registerFont(TTFont("OCRFont", fp))
        font = "OCRFont"
    c = canvas.Canvas(out_pdf)
    for img_path, alto in zip(pages, altos):
        im = Image.open(img_path)
        dpi = im.info.get("dpi", (300, 300))[0] or 300
        k = 72.0 / float(dpi)
        W, H = im.size[0] * k, im.size[1] * k
        c.setPageSize((W, H))
        c.drawImage(img_path, 0, 0, W, H)
        for line in alto_words(alto) if alto else []:
            for x, y, w, h, text in line:
                if normalise_long_s:
                    text = text.replace("ſ", "s")
                if font == "Helvetica":
                    text = text.encode("latin-1", "replace").decode("latin-1")
                size = max(1.0, h * k * 0.85)
                tw = pdfmetrics.stringWidth(text, font, size) or 1.0
                t = c.beginText()
                t.setTextRenderMode(3)  # invisible, searchable
                t.setFont(font, size)
                t.setHorizScale(100.0 * (w * k) / tw)
                t.setTextOrigin(x * k, H - (y + h) * k + 0.2 * h * k)
                t.textOut(text)
                c.drawText(t)
        c.showPage()
    c.save()


def to_pdfa(pdf):
    """Turn a PDF with its own text layer into PDF/A-2b in place (OCRmyPDF keeps the text)."""
    tmp = pdf + ".pdfa.pdf"
    subprocess.run(["ocrmypdf", "-q", "--skip-text", "--output-type", "pdfa-2", pdf, tmp], check=True)
    os.replace(tmp, pdf)


def verapdf_check(pdf):
    """'passed', 'failed: ...' or None when veraPDF is not installed (it is optional)."""
    if not shutil.which("verapdf"):
        return None
    r = subprocess.run(["verapdf", "--format", "text", pdf], capture_output=True, text=True)
    out = r.stdout.strip()
    return "passed" if out.startswith("PASS") else "failed: " + out[:200]


def run_kraken(book, pages, out_pdf, out_txt, model, device, pdfa=True):
    alto_dir = os.path.join(book, "alto")
    os.makedirs(alto_dir, exist_ok=True)
    altos = []
    for p in pages:
        out = os.path.join(alto_dir, os.path.splitext(os.path.basename(p))[0] + ".xml")
        if not os.path.exists(out):
            cmd = [a.format(kraken=models.kraken_exe(), img=p, out=out, model=model, device=device) for a in KRAKEN_CMD]
            print(" ".join(cmd))
            subprocess.run(cmd, check=True)
        altos.append(out)
    draw_pdf(pages, altos, out_pdf)
    if pdfa:
        to_pdfa(out_pdf)
    with open(out_txt, "w") as f:
        for a in altos:
            for line in alto_words(a):
                f.write(" ".join(w[4] for w in line) + "\n")
            f.write("\f")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("book")
    ap.add_argument("--engine", choices=["tesseract", "kraken"], default="tesseract")
    ap.add_argument("--lang", default="eng", help="Tesseract languages, e.g. eng+lat+fra")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    ap.add_argument("--kraken-model", default=models.path("catmus"))
    ap.add_argument("--device", default="auto", help="kraken: auto (GPU if an NVIDIA card is attached), cpu or cuda:0")
    ap.add_argument("--no-pdfa", dest="pdfa", action="store_false", help="plain PDF instead of PDF/A-2b")
    ap.add_argument("--vlm", action="store_true", help="also write a reading-aid transcription with a local Ollama vision model")
    ap.add_argument("--vlm-model", default=models.OLLAMA_MODEL)
    args = ap.parse_args()

    pages = page_files(args.book)
    if not pages:
        sys.exit("no pages in " + os.path.join(args.book, "pages"))
    name = os.path.basename(os.path.abspath(args.book))
    out_pdf = os.path.join(args.book, name + ".pdf")
    out_txt = os.path.join(args.book, name + ".txt")
    if args.engine == "tesseract":
        if not shutil.which("ocrmypdf"):
            sys.exit("ocrmypdf not found; install OCRmyPDF and Tesseract, or use the czurscan installer")
        run_tesseract(args.book, pages, out_pdf, out_txt, args.lang, args.jobs, args.pdfa)
    else:
        if not models.kraken_exe():
            sys.exit("Kraken is not installed; get it on the Models tab")
        if not os.path.exists(args.kraken_model):
            print("fetching the CATMuS-Print model once...")
            args.kraken_model = models.get("catmus")
        device = models.best_torch_device() if args.device == "auto" else args.device
        run_kraken(args.book, pages, out_pdf, out_txt, args.kraken_model, device, args.pdfa)
    import refs
    for note in refs.apply(args.book, out_pdf):   # folio labels and title, if book.json has them
        print("note:", note)
    if args.pdfa:
        v = verapdf_check(out_pdf)
        print("PDF/A-2b written;", ("veraPDF check " + v) if v else "veraPDF not installed, so not checked independently")
    if args.vlm:
        import readaid      # saves every page at once and goes on where it stopped
        try:
            _, st = readaid.read(args.book, args.vlm_model, say=lambda t: print(t, flush=True))
            print("reading aid:", readaid.line(st))
        except readaid.Stop as e:
            print("reading aid not finished:", e)
    print("wrote", out_pdf, "and", out_txt)


if __name__ == "__main__":
    main()
