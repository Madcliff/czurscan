"""Saving a reviewed table of contents. python3 toc_save_check.py WORKDIR CLEANED.pdf (with a contents page and web links helps)"""
import os, sys, shutil, sqlite3, glob
W, SRC = os.path.abspath(sys.argv[1]), sys.argv[2]
os.environ["XDG_STATE_HOME"] = W + "/state"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import pikepdf, toc, zotero_clean as z, pdfnav
shutil.rmtree(W, ignore_errors=True); os.makedirs(W)
bad = 0
def ok(name, cond, extra=""):
    global bad; bad += not cond; print("ok  " if cond else "FAIL", name, extra)
def refused(name, f, word):
    try: f(); ok(name, False, "was not refused")
    except toc.CannotSave as e: ok(name, word in str(e), str(e)[:110])
def outline(p):
    out = []
    def walk(ns, d):
        for n in ns: out.append((d, n["title"], n["target"])); walk(n["kids"], d + 1)
    nav = pdfnav.read(p); walk(nav.outline, 1); return out, nav
a = W + "/a.pdf"; shutil.copy(SRC, a); before = open(a, "rb").read(); it = toc.queue(a, "copy"); k = it["key"]
ok("proposing leaves the PDF alone", open(a, "rb").read() == before)
ent = [dict(i=i, on=e["on"], title=e["title"], level=e["level"], page=e["page"]) for i, e in enumerate(it["entries"])]
ent[0]["title"] = "Édité (test) \\ ü"; ent[1]["page"] = 4; ent[2]["on"] = False; ent.insert(1, dict(i=None, on=True, title="Added", level=2, page=0))
prints, text = toc.page_prints(a), toc.text_print(a)
r = toc.save(k, ent, list(range(len(it["links"]))))
o, nav = outline(a); want = [e for e in ent if e["on"]]
ok("titles as edited", [x[1] for x in o] == [e["title"] for e in want]); ok("target pages as edited", [x[2][1] for x in o] == [e["page"] for e in want])
ok("pages and text unchanged", prints == toc.page_prints(a) and text == toc.text_print(a))
ntags = lambda p: sum(str(x.get("/NM", "")).startswith(toc.TAG) for q in pikepdf.open(p).pages for x in (q.obj.get("/Annots") or []))
n1 = ntags(a); ok("contents lines are links", n1 >= sum(len(e.get("lines") or []) for i, e in enumerate(it["entries"]) if i != 2), str(n1))
ok("no leftover file", glob.glob(W + "/*.tmp") == [])
t2 = toc.load(k); e2 = [dict(i=i, on=e["on"], title=e["title"], level=e["level"], page=e["page"]) for i, e in enumerate(t2["entries"])]
toc.save(k, e2, []); toc.save(k, e2, []); ok("saving again does not double links", ntags(a) <= n1); ok("same table after saving again", [x[1] for x in outline(a)[0]] == [e["title"] for e in want])
toc.save(k, [dict(e, on=False) for e in e2], []); ok("everything can be taken out again", outline(a)[0] == [] and ntags(a) == 0)
ok("look again finds the same", len(toc.again(k)["entries"]) == len(it["entries"]))
refused("page out of range", lambda: toc.save(k, [dict(i=0, on=True, title="x", level=1, page=9999)], []), "no page")
refused("empty title", lambda: toc.save(k, [dict(i=0, on=True, title=" ", level=1, page=1)], []), "no title")
open(a, "ab").write(b"\n%x"); refused("PDF changed since", lambda: toc.save(k, ent, []), "changed since")
os.remove(a); refused("PDF gone", lambda: toc.save(k, ent, []), "no longer there"); refused("bad key", lambda: toc.load("../../etc/x"), "unknown")
# a write that damages the page is caught
b = W + "/b.pdf"; shutil.copy(SRC, b); kb = toc.queue(b, "copy")["key"]; b0 = open(b, "rb").read(); w = pdfnav.add_link
def spoil(pdf, *x, **y):
    pdf.pages[1].obj["/Contents"] = pdf.make_stream(b"q Q"); return w(pdf, *x, **y)
pdfnav.add_link = spoil; full = [dict(e, i=i) for i, e in enumerate(toc.load(kb)["entries"])]
refused("a damaged page is noticed", lambda: toc.save(kb, full, []), "unchanged failed"); pdfnav.add_link = w
ok("and the PDF is as it was", open(b, "rb").read() == b0 and not os.path.exists(b + ".toc.tmp"))
# replaced originals
d = W + "/Zotero/storage/ABCD2345"; os.makedirs(d); db = W + "/Zotero/zotero.sqlite"; c = sqlite3.connect(db)
c.executescript("create table items(itemID integer,key text);create table itemAttachments(itemID integer,linkMode integer,path text);create table itemAnnotations(itemID integer,parentItemID integer);insert into items values(1,'ABCD2345');insert into itemAttachments values(1,0,'storage:b.pdf');"); c.commit()
p = d + "/b.pdf"; shutil.copy(SRC, p); k = toc.queue(p, "replace", W + "/backup", "ABCD2345/b.pdf")["key"]; p0 = open(p, "rb").read()
real = z.zotero_running; z.zotero_running = lambda: True
refused("Zotero open", lambda: toc.save(k, full, []), "Zotero is open"); z.zotero_running = lambda: False
c.execute("insert into itemAnnotations values(9,1)"); c.commit(); refused("annotated in Zotero", lambda: toc.save(k, full, []), "annotations"); c.execute("delete from itemAnnotations"); c.commit()
os.rename(db, db + "x"); refused("database missing", lambda: toc.save(k, full, []), "database"); os.rename(db + "x", db)
ok("untouched after refusals", open(p, "rb").read() == p0)
r = toc.save(k, full, []); ok("backup equals the file before", open(r["backup"], "rb").read() == p0, r["backup"].replace(W, "")); ok("table is in", len(outline(p)[0]) == r["entries"])
r2 = toc.save(k, full, []); ok("second backup is a new file", r2["backup"] != r["backup"] and open(r["backup"], "rb").read() == p0)
z.zotero_running = real
print("FAILED:" if bad else "all passed", bad or "")
