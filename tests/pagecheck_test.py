"""Take pages out of, double, swap and move pages in cleaned books. python3 pagecheck_test.py CLEANED.pdf... [-v]"""
import os, sys, random
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import pagenum, pagecheck
V = "-v" in sys.argv; tot = {}
def run(name, f, pages, want, spot=None):
    got, note = pagecheck.check(pages); hard = [w for w in got if w["sure"] != "low"]
    hit = [w for w in hard if w["what"] in want and (spot is None or any(abs(i - spot) <= 2 for i in w["show"]))]
    other = [w for w in hard if w not in hit]
    t = tot.setdefault(name, [0, 0, 0, 0]); t[0] += 1; t[1] += bool(hit) if want else not hard; t[2] += len(other); t[3] += len(got) - len(hard)
    if V and ((want and not hit) or other): print(f"  {name} {os.path.basename(f)} at {spot is not None and spot + 1}: {note}; " + " | ".join(w["sure"] + " " + w["text"] for w in got))
for f in [a for a in sys.argv[1:] if a != "-v"]:
    P = pagenum.read_pages(f); pagenum.read_spots(f, P); n = len(P); r = random.Random(f); run("nothing wrong", f, P, ())
    body = next((i for i, x in enumerate(pagenum.printed(P)[0]) if x and x.kind == "a"), 2)
    if body + 3 >= n - 4: continue      # nothing numbered to take out
    for _ in range(6):
        k = r.randrange(body + 3, n - 4); run("one page out", f, P[:k] + P[k + 1:], ("gap",), k - 1); run("three pages out", f, P[:k] + P[k + 3:], ("gap",), k - 1)
        run("page scanned twice", f, P[:k + 1] + P[k:], ("repeat",), k); run("two pages swapped", f, P[:k] + [P[k + 1], P[k]] + P[k + 2:], ("order",), k)
        m = r.randrange(body + 3, n - 4)
        if abs(m - k) > 3: q = P[:k] + P[k + 1:]; q.insert(m, P[k]); run("one page moved", f, q, ("order",))
    k = r.randrange(body + 2, max(body + 3, n - 9)); 
    if k + 8 <= n: run("four pages bound late", f, P[:k] + P[k + 4:k + 8] + P[k:k + 4] + P[k + 8:], ("order", "repeat"))
print(f"{'':24s}  cases  right  other warnings  hints (low)")
for k, t in tot.items(): print(f"{k:24s} {t[0]:6d} {t[1]:6d} {t[2]:8d} {t[3]:14d}")
