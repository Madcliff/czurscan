"""Decisions about doubtful words and the PDF's text layer. python3 doubt_check.py BOOK(copy; has a PDF and a reading)"""
import os, sys, json, subprocess, hashlib
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import doubt, toc, pikepdf
B = os.path.abspath(sys.argv[1]); pdf = doubt.book_pdf(B); bad = 0
def ok(n, c, x=""):
    global bad; bad += not c; print("ok  " if c else "FAIL", n, x)
def refused(n, f, w):
    try: f(); ok(n, False)
    except doubt.CannotCheck as e: ok(n, w in str(e), str(e)[:100])
def text(): return [[w[0] for w in p[2]] for p in doubt.pdf_words(pdf)]
def images():
    out = []
    with pikepdf.open(pdf) as d:
        for o in d.objects:
            if isinstance(o, pikepdf.Stream) and str(o.get("/Subtype", "")) == "/Image": out.append(hashlib.sha256(o.read_raw_bytes()).hexdigest())
    return sorted(out)
d = doubt.compare(B); t0 = text(); im = images(); start = open(pdf, "rb").read(); drawn = doubt.picture_sums(pdf, range(len(t0)), 100)
ok("comparing leaves the PDF alone", open(pdf, "rb").read() == start); ok("nothing is decided by itself", doubt.totals(d)["open"] == doubt.totals(d)["places"] > 0, str(doubt.totals(d)["places"]))
refused("no decisions: nothing written", lambda: doubt.apply(B), "no decision")
P = [(i, k, it) for i, p in enumerate(d["pages"]) for k, it in enumerate(p["items"])]
one = next(x for x in P if x[2]["kind"] == "words" and len(x[2]["a"].split()) == 1 == len(x[2]["b"].split()))
ins = next((x for x in P if x[2]["kind"] == "only in B" and x[0] == one[0]), None) or next((x for x in P if x[2]["kind"] == "only in B"), None)
dele = next((x for x in P if x[2]["kind"] == "only in A" and x not in (one, ins)), None); multi = next((x for x in P if x[2]["kind"] == "words" and x not in (one,) and len(x[2]["b"].split()) != len(x[2]["a"].split())), None)
doubt.choose(B, one[0], one[1], "b")
if ins: doubt.choose(B, ins[0], ins[1], "b")
if dele: doubt.choose(B, dele[0], dele[1], "typed", "")
if multi: doubt.choose(B, multi[0], multi[1], "typed", "Größe ſelbst “quoted” œuvre")
r = doubt.apply(B); n = doubt.pdf_words(pdf); touched = {x[0] for x in (one, ins, dele, multi) if x}
ok("only pages with corrections touched", r["pages"] == len(touched) and all(text()[i] == t0[i] for i in range(len(t0)) if i not in touched), str(r))
x = next((w for w in n[one[0]][2] if w[0] == one[2]["b"] and abs(w[1] - one[2]["rect"][0]) < 1.5 and abs(w[3] - one[2]["rect"][2]) < 1.5), None); ok("a corrected word stands where the old one stood", x is not None, f"{one[2]['a']} -> {one[2]['b']}")
ok("the old word is gone there", not any(w[0] == one[2]["a"] and abs(w[1] - one[2]["rect"][0]) < 1.5 and abs(w[2] - one[2]["rect"][1]) < 3 for w in n[one[0]][2]))
data = doubt.load(B)
for i in touched:
    A = [w for w in data["pages"][i]["a"]]; N = n[i][2]; moved = missing = 0
    for w in doubt.corrected(data["pages"][i]):
        c = [v for v in N if v[0] == w[0] and abs(v[1] - w[1]) < 1.5]; m = min((abs(v[2] - w[2]) + abs(v[4] - w[4]) for v in c), default=99); missing += m == 99; moved += 3 < m < 99
    ok(f"page {i+1}: words in place", missing <= 0.02 * len(A) and not moved, f"{missing} of {len(A)} differ in how words are cut, {moved} moved")
if multi: ok("accents, long s and quotes can be searched", any("Größe" in w[0] for w in n[multi[0]][2]) and any("œuvre" in w[0] for w in n[multi[0]][2]))
ok("pictures: same files, same look", images() == im and doubt.picture_sums(pdf, range(len(t0)), 100) == drawn)
ok("PDF as it was is kept", open(B + "/check/before-corrections.pdf", "rb").read() == start)
r2 = doubt.compare(B); ok("comparing again keeps the decisions and reading A", doubt.totals(r2)["open"] == doubt.totals(data)["open"] and json.dumps([p["a"] for p in r2["pages"]]) == json.dumps([p["a"] for p in d["pages"]]))
doubt.choose(B, one[0], one[1], "a"); doubt.apply(B); ok("a changed mind goes in too", any(w[0] == one[2]["a"] and abs(w[1] - one[2]["rect"][0]) < 1.5 for w in doubt.pdf_words(pdf)[one[0]][2]))
if os.environ.get("XDG_STATE_HOME"):       # a table of contents saved in between
    k = toc.queue(pdf, "copy"); 
    if k:
        mine = [dict(i=None, on=True, title="Mine", level=1, page=0)]
        toc.save(k["key"], mine, []); r3 = doubt.compare(B); ok("still knows reading A after a contents table was saved", json.dumps([p["a"] for p in r3["pages"]]) == json.dumps([p["a"] for p in d["pages"]]))
        doubt.choose(B, one[0], one[1], "b"); doubt.apply(B); z = pikepdf.open(pdf); ok("bookmarks survive corrections", str(z.Root.Outlines.First.Title) == "Mine"); z.close()
        toc.save(k["key"], mine, []); ok("contents can be saved again afterwards", True)
q = subprocess.run(["qpdf", "--check", pdf], capture_output=True, text=True); ok("qpdf finds no errors", q.returncode == 0, (q.stdout + q.stderr).strip().splitlines()[-1][:100])
refused("place gone", lambda: doubt.choose(B, 0, 9999, "a"), "no longer")
sub = doubt.pdf_words(pdf); d2 = pikepdf.open(B + "/check/before-corrections.pdf"); del d2.pages[-1]; d2.save(pdf + "x"); os.replace(pdf + "x", pdf); refused("page count changed", lambda: doubt.compare(B), "make the PDF again"); refused("and not written", lambda: doubt.apply(B), "compare again")
print("FAILED" if bad else "all passed", bad or "")
