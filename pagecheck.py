#!/usr/bin/env python3
"""Warn about pages that may be missing, repeated or out of order. It only warns; it changes nothing.

  python3 pagecheck.py FILE.pdf                 # a PDF that has text

It reads the page or folio numbers printed on the pages (pagenum.py). A number counts only when its
neighbours agree with it, so one misread number does not raise an alarm. Pages without a number are
counted along. Each warning says how sure it is and which pages to look at:
  high   numbers on both sides are read clearly and do not join up, or two pages have the same text
  check  it fits, but part of it is only one number or was hard to read
  low    probably only a misread number, or a plate without a number
"""
import argparse
import re

import pagenum


def names(d, kind, first, count):
    """What the missing numbers are called: "12", "12 to 15", "f. 3v"."""
    a, b = d["name"](kind, first, None), d["name"](kind, first + count - 1, None)
    a, b = a.label if a else "?", b.label if b else "?"
    return a if a == b else f"{a} to {b}"


def shingles(page):
    w = [pagenum.plain(x[4]) for ln in page.lines for x in ln.words]
    w = [x for x in w if len(x) > 1]
    return {tuple(w[i:i + 3]) for i in range(len(w) - 2)}


def same_text(pages):
    """[(i, j, share)] of pages near each other whose words are nearly the same."""
    sh = [shingles(p) for p in pages]
    out = []
    for i in range(len(pages)):
        for j in range(i + 1, min(len(pages), i + 5)):
            small = min(len(sh[i]), len(sh[j]))
            if small >= 25 and max(len(sh[i]), len(sh[j])) < 1.6 * small:
                share = len(sh[i] & sh[j]) / small
                if share >= 0.45:
                    out.append((i, j, share))
    return out


def check(pages, labels=None):
    """[{"what", "sure", "text", "show": [page indexes], "boxes": {index: rect}}], and a line about what was read."""
    n = len(pages)
    d = {}
    numbers, step, stray = pagenum.printed(pages, d)
    if not d or n == 0:
        return [], "no pages"
    pos, read, name = d["pos"], d["read"], d["name"]
    known = sorted(pos)
    out = []
    pdf = lambda i: f"PDF page {i + 1}"  # noqa: E731

    def warn(what, sure, text, *show):
        out.append({"what": what, "sure": sure, "text": text, "show": list(dict.fromkeys(i for i in show if 0 <= i < n)),
                    "boxes": {str(i): read[i].rect for i in show if 0 <= i < n and read[i] and read[i].rect}})
    twins = same_text(pages)
    for i, j, share in twins:
        warn("repeat", "high" if share >= 0.7 else "check", f"{pdf(i)} and {pdf(j)} have nearly the same text: scanned twice?", i, j)
    twin_pages = {j for _, j, _ in twins}
    clear = lambda i: read[i].source == "read" and read[i].support >= 3  # noqa: E731
    if len(known) < 2:
        return out, "too few page numbers could be read to check their order"

    # single pages whose clearly read number belongs somewhere else
    loose = {}
    for i, tok, rect in stray:
        for kind, value, side, fixed in pagenum.readings(tok):
            if not fixed and i not in pos and i not in loose:
                loose[i] = (kind, d["place"](kind, value, side, step), tok, rect)
    # Two or more pages in a row that are off by the same amount are a real shift: a page is missing before them.
    group = []
    for i in sorted(loose) + [n + 99]:
        if group and i <= n and i - group[-1] <= 3 and loose[i][0] == loose[group[-1]][0] and loose[i][1] - i == loose[group[-1]][1] - group[-1] \
                and not any(group[-1] < k < i for k in known):
            group.append(i)
            continue
        if len(group) >= 2:
            for k in group:
                kind, p, tok, rect = loose.pop(k)
                value, side = next((v, sd) for kd, v, sd, fixed in pagenum.readings(tok) if kd == kind and not fixed)
                pos[k], read[k] = p, pagenum.Number(kind, value, side, "read", tok, rect, len(group) + 1)
        group = [i]
    known = sorted(pos)
    where = {}
    for i in known:
        where.setdefault((read[i].kind, pos[i]), []).append(i)
    used = set()

    def expected(i):
        """Place on the number scale that page i should have, from the nearest page that was read."""
        k = min(known, key=lambda a: (abs(a - i), a))
        return read[k].kind, pos[k] + i - k
    for i in list(loose):       # two pages that changed places
        for j in loose:
            if i < j <= i + 40 and loose[i][0] == loose[j][0] and i not in used and j not in used:
                if expected(i) == loose[j][:2] and expected(j) == loose[i][:2]:
                    used |= {i, j}
                    warn("order", "high", f"{pdf(i)} is numbered {loose[i][2]} and {pdf(j)} is numbered {loose[j][2]}: they seem to be swapped", i, j)
    displaced = set()
    jumps = []
    for a, b in zip(known, known[1:]):
        if read[a].kind != read[b].kind:
            if read[b].kind == "a" and read[a].kind == "r":      # preface in roman numerals, then page 1
                lack = pos[b] - (b - a) - (1 if d["folio"] else 0)
                if lack >= 1 and lack == int(lack):
                    warn("gap", "check", f"after the roman numerals the numbering goes on with {read[b].label} on {pdf(b)}, "
                         f"but only {b - a - 1} pages lie between: {int(lack)} may be missing", a, b)
            continue
        jump = pos[b] - pos[a] - (b - a)
        if abs(jump) > 1e-6:
            jumps.append((a, b, jump))
    gaps = {}
    for a, b, jump in jumps:
        if jump > 0:
            gaps[(a, b)] = [pos[a] + 1 + k for k in range(int(pos[b] - pos[a]) - 1)]
    for a, b, jump in jumps:
        kind = read[a].kind
        sure = "high" if clear(a) and clear(b) else "check"
        between = f"between {pdf(a)} ({read[a].label}) and {pdf(b)} ({read[b].label})"
        if jump > 0:
            lost, room = gaps[(a, b)], b - a - 1
            found = [i for v in lost for i in where.get((kind, v), [])] + \
                    [i for i in loose if loose[i][0] == kind and loose[i][1] in lost and not a < i < b and i not in used]
            count = int(jump) if jump == int(jump) else jump
            if found and len(found) >= 0.5 * count:
                displaced |= set(found)
                used |= {i for i in found if i in loose}
                spot = pdf(min(found)) if len(found) == 1 else f"PDF pages {min(found) + 1} to {max(found) + 1}"
                warn("order", sure, f"{names(d, kind, lost[0], len(lost))} should come {between}, but stands at {spot}", a, b, min(found), max(found))
            elif jump > 60 and pos[b] > 2 * pos[a]:
                warn("number", "low", f"the numbering jumps from {read[a].label} on {pdf(a)} to {read[b].label} on {pdf(b)}: "
                     "another part, or many pages missing", a, b)
            elif room == 0:
                warn("gap", sure, f"{names(d, kind, lost[0], len(lost))} missing {between}", a, b)
            else:
                text = f"{count} page{'s' if count != 1 else ''} missing {between}; the {room} between " \
                       f"{'have' if room > 1 else 'has'} no readable number"
                warn("gap", "check" if sure == "high" else sure, text, a, *range(a + 1, min(b, a + 4)), b)
        else:
            extra = int(-jump) if jump == int(jump) else -jump
            doubled = [i for i in range(a, b + 1) if i in twin_pages]
            back = [i for i in known if b <= i and pos[i] <= pos[a] and read[i].kind == kind]
            if set(range(a, b + 1)) & (displaced | used):
                continue
            if pos[b] <= pos[a] and pos[b] - (b - a) < (2 if d["folio"] else 1):
                continue                               # it starts again at 1: another part or volume
            if doubled:
                continue                               # already said above
            if pos[b] <= pos[a]:
                twice = [i for i in back if (kind, pos[i]) in where and len(where[(kind, pos[i])]) > 1]
                other = [i for i in where.get((kind, pos[b]), []) if i != b]
                warn("repeat" if twice else "order", sure, f"the numbers go back from {read[a].label} on {pdf(a)} to {read[b].label} on {pdf(b)}"
                     + (f"; {read[b].label} is also on {pdf(other[0])}" if other else ""), a, b, *other[:1])
            else:
                warn("extra", "low", f"{extra} more page{'s' if extra != 1 else ''} than numbers {between}: a plate or blank page "
                     "without a number, or a page scanned twice", a, *range(a + 1, min(b, a + 4)), b)
    for i, (kind, p, tok, rect) in loose.items():
        if i in used or not known[0] < i < known[-1] + 1:
            continue
        k, e = expected(i)
        want = name(k, e, None)
        if want is None or (k == kind and abs(p - e) < 1e-6) or tok.strip(pagenum.EDGE) == want.label:
            continue
        near = k == kind and abs(p - e) <= 12
        beside = k == kind and not d["folio"] and abs(p - e) * d["step"] == 1 and tok.isdigit()
        if beside:
            warn("order", "check", f"{pdf(i)} is clearly numbered {tok}, but {want.label} was expected: it may have changed places with the page beside it",
                 i - 1, i, i + 1)
            continue
        warn("number", "low",
             f"{pdf(i)} is numbered {tok}, but {want.label} was expected: " + ("a page from elsewhere, or a misread number" if near else "probably misread"), i)
        out[-1]["boxes"][str(i)] = rect
    last = known[-1]
    tail = [i for i in loose if i > last and i not in used]
    for i in tail[:1]:
        kind, p, tok, rect = loose[i]
        if kind == read[last].kind and p > pos[last] + i - last:
            warn("gap", "check", f"{pdf(i)}, near the end, is numbered {tok}, but {pdf(last)} is {read[last].label}: pages may be missing between them", last, i)
    a = known[0]
    lead = pos[a] - a - (2 if d["folio"] else 1)
    if read[a].kind == "a" and 0 < lead <= 30:
        warn("start", "check" if clear(a) else "low", f"the first number is {read[a].label}, on {pdf(a)}: {int(lead)} page{'s' if lead != 1 else ''} before it may be missing", a)
    if labels:
        wrong = []
        for i in known:
            got = pagenum.readings((labels[i] or "").split()[-1]) if i < len(labels) and (labels[i] or "").split() else []
            if got and read[i].source == "read" and not any(
                    k == read[i].kind and v == read[i].value and (not s or not read[i].side or s == read[i].side) for k, v, s, _ in got):
                wrong.append(i)
        runs = []
        for i in wrong:
            if runs and i - runs[-1][-1] <= 3:
                runs[-1].append(i)
            else:
                runs.append([i])
        for run in runs:
            i = run[0]
            warn("label", "high" if len(run) > 2 else "check", f"{pdf(i)} has the label {labels[i]}, but {read[i].label} is printed on it"
                 + (f" (and so on to {pdf(run[-1])})" if len(run) > 1 else ""), i)
    order = {"high": 0, "check": 1, "low": 2}
    out.sort(key=lambda w: (order[w["sure"]], w["show"][0] if w["show"] else 0))
    clean = sum(read[i].source == "read" for i in known)
    first, end = read[known[0]], read[known[-1]]
    return out, f"numbers read on {clean} of {n} pages, from {first.label} to {end.label}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdf")
    args = ap.parse_args()
    pages = pagenum.read_pages(args.pdf)
    pagenum.read_spots(args.pdf, pages)
    got, note = check(pages)
    print(note)
    for w in got:
        print(f"{w['sure']:6s} {w['text']}")
    if not got:
        print("no warnings" if re.match("numbers read", note) else "")


if __name__ == "__main__":
    main()
