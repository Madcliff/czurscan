"""Word files: nothing is overwritten or changed, open places are marked, decisions go in. word_check.py BOOK(copy; has a PDF and a reading) WORKDIR"""
import os, sys, zipfile, re, shutil, hashlib, xml.dom.minidom as X
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import wordout, doubt, readaid, pikepdf
B, D = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2]); os.makedirs(D); bad = 0
def ok(n, c, x=""):
    global bad; bad += not c; print("ok  " if c else "FAIL", n, x)
def refused(n, f, w):
    try: f(); ok(n, False)
    except wordout.CannotExport as e: ok(n, w in str(e), str(e)[:90])
sha = doubt.file_sha
def tree(d): return {os.path.relpath(os.path.join(a, f), d): sha(os.path.join(a, f)) for a, _, fs in os.walk(d) for f in fs}
def parts(p):
    with zipfile.ZipFile(p) as z: return {n: z.read(n).decode() for n in z.namelist()}
def plain(x): return re.sub(r"<[^>]+>", "", re.sub(r"</w:p>", "\n", x))
pdf = doubt.book_pdf(B); before = tree(B); r = wordout.export(B); T, R = os.path.join(B, r["text"]), os.path.join(B, r["report"]); after = tree(B)
ok("the PDF, pictures and readings are unchanged", all(after.get(k) == v for k, v in before.items() if not k.startswith("check")) , pdf[-20:])
p = parts(T); [X.parseString(v) for q in (p, parts(R)) for v in q.values()]; ok("all parts are proper XML", True, str(len(p)))
doc = p["word/document.xml"]; t = doubt.totals(doubt.load(B)); items = [i for q in doubt.load(B)["pages"] for i in q["items"] if i["kind"] != "marks"]
ok("every open place is marked and listed", r["open"] == t["open_words"] and doc.count('w:val="yellow"') >= 0.9 * r["open"], f"{r['open']} of {t['open_words']}")
ok("comments are tied to their places", doc.count("<w:commentReference") == doc.count("<w:commentRangeStart") == p.get("word/comments.xml", "").count("<w:comment "), str(doc.count("<w:commentReference")))
names = re.findall(r'w:name="([^"]+)"/>', doc); ok("links lead somewhere", set(re.findall(r'w:anchor="([^"]+)"', doc)) <= set(names) and len(names) == len(set(names)))
ids = set(re.findall(r'<w:footnoteReference [^>]*w:id="(\d+)"', doc)); ok("notes have a body", ids <= set(re.findall(r'<w:footnote w:id="(\d+)"', p.get("word/footnotes.xml", ""))))
one = next((i, k, it) for i, q in enumerate(doubt.load(B)["pages"]) for k, it in enumerate(q["items"]) if it["kind"] == "words" and "PAGE" not in it["b"])
doubt.choose(B, one[0], one[1], "typed", "Zwölfkampf"); r2 = wordout.export(B); d2 = parts(os.path.join(B, r2["text"]))["word/document.xml"]
ok("a decision goes in and is no longer marked", "Zwölfkampf" in plain(d2) and r2["open"] == r["open"] - 1 and r2["text"] == r["text"])
with open(T, "ab") as f: f.write(b"edited")
mine = sha(T); r3 = wordout.export(B); ok("a file changed by the user is not written over", sha(T) == mine and r3["text"] != r["text"], r3["text"])
r4 = wordout.export(B); ok("and the new one is renewed in place", r4["text"] == r3["text"] and sha(T) == mine)
r5 = wordout.export(B, use="pdf"); a = plain(parts(os.path.join(B, r5["text"]))["word/document.xml"]); ok("the PDF's words can be used for open places", r5["open"] == r4["open"])
src = os.path.join(D, "a b.pdf"); shutil.copy(pdf, src); s0 = sha(src); g = wordout.from_pdf(src, os.path.join(D, "new")); ok("a book from a PDF; the PDF is only read", sha(src) == s0 and sha(os.path.join(D, "new", "new.pdf")) == s0 and g["text"])
r6 = wordout.export(os.path.join(D, "new")); ok("works without a second reading", r6["open"] == 0 and r6["words"] > 50, str(r6["words"]))
refused("a folder with files is refused", lambda: wordout.from_pdf(src, os.path.join(D, "new")), "not empty"); refused("no such PDF", lambda: wordout.from_pdf(D + "/x.pdf", D + "/n2"), "no such")
open(D + "/bad.pdf", "w").write("no pdf"); refused("not a PDF", lambda: wordout.from_pdf(D + "/bad.pdf", D + "/n3"), "could not be read"); ok("nothing left behind", not os.path.exists(D + "/n3"))
z = pikepdf.new(); z.add_blank_page(); z.add_blank_page(); z.save(D + "/blank.pdf"); g = wordout.from_pdf(D + "/blank.pdf", D + "/blank"); ok("a PDF without text says so", not g["text"])
refused("no text yet", lambda: wordout.export(D + "/blank"), "make the PDF first")
z = pikepdf.open(src); z.add_blank_page(); z.pages.insert(0, z.pages[-1]); z.save(D + "/gaps.pdf"); wordout.from_pdf(D + "/gaps.pdf", D + "/gaps"); ok("blank pages do no harm", wordout.export(D + "/gaps")["words"] == r6["words"], str(r6["words"]))
print("FAILED" if bad else "all passed", bad or "")
