#!/usr/bin/env python3
"""Archive references and folio labels for a scanned book.

BOOK/book.json holds the details you enter before a session:
  archive, shelfmark, title, date, creator, item_type (manuscript, book, document),
  scheme: "folio" (1r, 1v, 2r ...), "page" (1, 2, 3 ...) or "none"
  start:  first label, e.g. "1r", "12v" or "5"
  overrides: {"0007_2": "9r"}  a page whose label you corrected; counting carries on from it.
             A label that is not a number (e.g. "flyleaf", "[insert]") is used for that page
             only and does not move the count, so it suits unnumbered leaves.

  python3 refs.py init BOOK --archive "County Archives" --shelfmark "MS 12/3" --start 1r
  python3 refs.py show BOOK                    # every page with its label
  python3 refs.py set BOOK 0007_2 9r           # fix a skipped or repeated folio
  python3 refs.py apply BOOK                   # label the PDF's pages and write named copies

The PDF gets page labels (so a viewer shows and jumps to "12v"), the title
"Archive, Shelfmark", and BOOK/named/ gets copies of the pages named like
MS-12-3_f012v.jpg. Tested on generated pages only.
"""
import argparse
import json
import os
import re
import shutil
import sys

FIELDS = ("archive", "shelfmark", "title", "date", "creator", "item_type", "scheme", "start", "language", "notes")


def path(book):
    return os.path.join(book, "book.json")


def load(book):
    p = path(book)
    meta = {"scheme": "folio", "start": "1r", "item_type": "manuscript", "overrides": {}}
    if os.path.exists(p):
        with open(p) as f:
            meta.update(json.load(f))
    meta.setdefault("overrides", {})
    return meta


def save(book, meta):
    os.makedirs(book, exist_ok=True)
    with open(path(book) + ".part", "w") as f:
        json.dump(meta, f, indent=1, ensure_ascii=False)
    os.replace(path(book) + ".part", path(book))


def page_stems(book):
    d = os.path.join(book, "pages")
    if not os.path.isdir(d):
        return []
    stems = [os.path.splitext(f)[0] for f in os.listdir(d) if re.match(r"\d+_\d+\.(jpg|png)$", f)]
    return sorted(stems, key=lambda s: [int(x) for x in s.split("_")])


def parse(label, scheme):
    """(number, side) for a countable label, or None."""
    label = label.strip()
    if scheme == "folio":
        m = re.fullmatch(r"(?:f(?:ol)?\.?\s*)?(\d+)\s*([rv])", label, re.I)
        return (int(m.group(1)), m.group(2).lower()) if m else None
    m = re.fullmatch(r"(?:p\.?\s*)?(\d+)", label, re.I)
    return (int(m.group(1)), "") if m else None


def step(pos, scheme):
    n, side = pos
    if scheme == "folio":
        return (n, "v") if side == "r" else (n + 1, "r")
    return (n + 1, "")


def fmt(pos, scheme):
    return f"{pos[0]}{pos[1]}" if scheme == "folio" else str(pos[0])


def labels(book, meta=None):
    """[(stem, label)] in page order."""
    meta = meta or load(book)
    scheme = meta.get("scheme", "folio")
    stems = page_stems(book)
    if scheme == "none":
        return [(s, str(i)) for i, s in enumerate(stems, 1)]
    pos = parse(meta.get("start") or ("1r" if scheme == "folio" else "1"), scheme) \
        or ((1, "r") if scheme == "folio" else (1, ""))
    out = []
    for s in stems:
        ov = meta["overrides"].get(s)
        if ov:
            p = parse(ov, scheme)
            if p:
                pos = p
            else:
                out.append((s, ov))  # unnumbered leaf: label it, keep counting where we were
                continue
        out.append((s, fmt(pos, scheme)))
        pos = step(pos, scheme)
    return out


def safe(text):
    return re.sub(r"[^\w.-]+", "-", text).strip("-") or "scan"


def file_label(label, scheme):
    p = parse(label, scheme) if scheme != "none" else None
    if p and scheme == "folio":
        return f"f{p[0]:03d}{p[1]}"
    if p:
        return f"p{p[0]:03d}"
    return safe(label)


def display_title(meta):
    parts = [meta.get("archive"), meta.get("shelfmark")]
    t = ", ".join(x for x in parts if x)
    if meta.get("title"):
        t = f"{t}: {meta['title']}" if t else meta["title"]
    return t


def apply(book, pdf_path=None, named=True):
    """Page labels + title in the PDF (XMP kept in step, so PDF/A stays valid), named page copies."""
    meta = load(book)
    labs = labels(book, meta)
    scheme = meta.get("scheme", "folio")
    pdf_path = pdf_path or os.path.join(book, os.path.basename(os.path.abspath(book)) + ".pdf")
    notes = []
    if os.path.exists(pdf_path):
        import pikepdf
        with pikepdf.open(pdf_path, allow_overwriting_input=True) as pdf:
            if len(pdf.pages) == len(labs):
                prefix = "f. " if scheme == "folio" else ("p. " if scheme == "page" else "")
                nums = []
                for i, (_, lab) in enumerate(labs):
                    nums += [i, pikepdf.Dictionary(P=pikepdf.String((prefix + lab) if parse(lab, scheme) else lab))]
                pdf.Root.PageLabels = pdf.make_indirect(pikepdf.Dictionary(Nums=pikepdf.Array(nums)))
            else:
                notes.append(f"PDF has {len(pdf.pages)} pages but {len(labs)} page images; labels not set")
            title = display_title(meta)
            with pdf.open_metadata() as xmp:
                if title:
                    xmp["dc:title"] = title
                if meta.get("creator"):
                    xmp["dc:creator"] = [meta["creator"]]
                desc = "; ".join(x for x in (meta.get("archive"), meta.get("shelfmark"),
                                             f"{labs[0][1]}-{labs[-1][1]}" if labs else "") if x)
                if desc:
                    xmp["dc:description"] = desc
            pdf.save(pdf_path)
    if named and labs:
        nd = os.path.join(book, "named")
        shutil.rmtree(nd, ignore_errors=True)
        os.makedirs(nd)
        base = safe(meta.get("shelfmark") or os.path.basename(os.path.abspath(book)))
        pages = os.path.join(book, "pages")
        seen = {}
        for stem, lab in labs:
            src = next((os.path.join(pages, stem + e) for e in (".jpg", ".png")
                        if os.path.exists(os.path.join(pages, stem + e))), None)
            if not src:
                continue
            name = f"{base}_{file_label(lab, scheme)}"
            seen[name] = seen.get(name, 0) + 1
            if seen[name] > 1:
                name += f"_{seen[name]}"   # a repeated label stays visible instead of overwriting
                notes.append(f"label {lab} used more than once")
            dst = os.path.join(nd, name + os.path.splitext(src)[1])
            try:
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)
    return notes


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init")
    i.add_argument("book")
    for f in FIELDS:
        i.add_argument("--" + f.replace("_", "-"))
    s = sub.add_parser("show")
    s.add_argument("book")
    st = sub.add_parser("set")
    st.add_argument("book")
    st.add_argument("page", help="page file stem, e.g. 0007_2")
    st.add_argument("label", help='new label, or "-" to remove the correction')
    a = sub.add_parser("apply")
    a.add_argument("book")
    a.add_argument("--pdf")
    args = ap.parse_args()
    if args.cmd == "init":
        meta = load(args.book)
        for f in FIELDS:
            v = getattr(args, f)
            if v is not None:
                meta[f] = v
        save(args.book, meta)
        print("saved", path(args.book))
    elif args.cmd == "show":
        for stem, lab in labels(args.book):
            print(stem, lab)
    elif args.cmd == "set":
        meta = load(args.book)
        if args.label == "-":
            meta["overrides"].pop(args.page, None)
        else:
            meta["overrides"][args.page] = args.label
        save(args.book, meta)
    else:
        for n in apply(args.book, args.pdf):
            print("note:", n, file=sys.stderr)


if __name__ == "__main__":
    main()
