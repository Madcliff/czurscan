"""Writes the two Word files of wordout.py: the text, and the report on it. Plain XML, no other program needed."""
import collections
import html
import re
import time
import zipfile

NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
X = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
K = "application/vnd.openxmlformats-officedocument.wordprocessingml."
RT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
MANY = 600          # so many comments and no more: Word becomes slow


def esc(t):
    return html.escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", t), quote=True)


def run(t, it=False, style=None, light=None):
    if not t:
        return ""
    pr = (f'<w:rStyle w:val="{style}"/>' if style else "") + ("<w:i/>" if it else "") + (f'<w:highlight w:val="{light}"/>' if light else "")
    return f'<w:r>{"<w:rPr>" + pr + "</w:rPr>" if pr else ""}<w:t xml:space="preserve">{esc(t)}</w:t></w:r>'


def para(style, inner, extra=""):
    return f'<w:p><w:pPr><w:pStyle w:val="{style}"/>{extra}</w:pPr>{inner}</w:p>'


def size(n):
    return f'<w:sz w:val="{n}"/><w:szCs w:val="{n}"/>'


def style(sid, name, ppr="", rpr="", based="Normal", typ="paragraph", nxt=None):
    custom = "" if name in BUILTIN else ' w:customStyle="1"'
    return (f'<w:style w:type="{typ}"{custom} w:styleId="{sid}"><w:name w:val="{name}"/>' + (f'<w:basedOn w:val="{based}"/>' if based else "")
            + (f'<w:next w:val="{nxt}"/>' if nxt else "") + "<w:qFormat/>" + (f"<w:pPr>{ppr}</w:pPr>" if ppr else "") + (f"<w:rPr>{rpr}</w:rPr>" if rpr else "") + "</w:style>")


BUILTIN = {"Title", "Subtitle", "Body Text", "Block Text", "heading 1", "heading 2", "heading 3", "heading 4", "footer", "footnote text", "footnote reference",
           "annotation text", "annotation reference"}


def styles():
    font = '<w:rFonts w:ascii="Times New Roman" w:eastAsia="Times New Roman" w:hAnsi="Times New Roman" w:cs="Times New Roman"/>'
    mid, both = '<w:jc w:val="center"/>', '<w:jc w:val="both"/>'
    s = (X + f'<w:styles {NS}><w:docDefaults><w:rPrDefault><w:rPr>{font}{size(24)}</w:rPr></w:rPrDefault><w:pPrDefault/></w:docDefaults>'
         '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
         '<w:style w:type="character" w:default="1" w:styleId="DefaultParagraphFont"><w:name w:val="Default Paragraph Font"/></w:style>')
    s += style("Title", "Title", '<w:spacing w:before="0" w:after="120"/>', "<w:b/>" + size(36)) + style("Subtitle", "Subtitle", '<w:spacing w:after="320"/>', '<w:color w:val="595959"/>')
    s += style("BodyText", "Body Text", '<w:spacing w:line="300" w:lineRule="auto"/><w:ind w:firstLine="360"/>' + both)
    s += style("FirstPara", "First Paragraph", '<w:ind w:firstLine="0"/>', based="BodyText", nxt="BodyText")
    s += style("BlockText", "Block Text", '<w:spacing w:before="160" w:after="160" w:line="264" w:lineRule="auto"/><w:ind w:left="720" w:right="720"/>' + both, size(22))
    s += style("Biblio", "Bibliography Entry", '<w:spacing w:after="120"/><w:ind w:left="720" w:hanging="720"/>', size(22))
    for n, (sz, before, after, jc) in enumerate(((28, 480, 300, mid), (26, 360, 180, ""), (24, 300, 140, ""), (24, 240, 120, "")), 1):
        s += style(f"Heading{n}", f"heading {n}", f'<w:keepNext/><w:keepLines/><w:spacing w:before="{before}" w:after="{after}"/>{jc}<w:outlineLvl w:val="{n - 1}"/>',
                   ("<w:i/>" if n == 4 else "<w:b/>") + size(sz), nxt="FirstPara")
    s += style("FootnoteText", "footnote text", '<w:spacing w:after="60"/>', size(20)) + style("NoteText", "Note Text", '<w:spacing w:after="100"/>' + both, size(20))
    s += style("FootnoteReference", "footnote reference", rpr='<w:vertAlign w:val="superscript"/>', based="DefaultParagraphFont", typ="character")
    s += style("NoteRef", "Note Reference", rpr='<w:vertAlign w:val="superscript"/>', based="DefaultParagraphFont", typ="character")
    s += style("OrigPage", "Original Page", rpr='<w:color w:val="707070"/>' + size(16), based="DefaultParagraphFont", typ="character")
    s += style("CommentText", "annotation text", "", size(20)) + style("CommentReference", "annotation reference", rpr=size(16), based="DefaultParagraphFont", typ="character")
    s += style("Footer", "footer", mid, size(20))
    s += style("Plain", "Report Text", '<w:spacing w:after="140" w:line="276" w:lineRule="auto"/>', size(22)) + style("Cell", "Cell", '<w:spacing w:before="40" w:after="40"/>', size(20))
    s += style("CellHead", "Cell Head", "<w:keepNext/>", "<w:b/>", "Cell") + style("Gap", "Gap", '<w:spacing w:line="120" w:lineRule="exact"/>', size(8))
    return s + "</w:styles>"


def package(path, body, title, author="", footnotes=None, comments=None):
    foot = (X + f'<w:ftr {NS}><w:p><w:pPr><w:pStyle w:val="Footer"/></w:pPr><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p></w:ftr>')
    parts = {"styles": styles(), "footer1": foot}
    kinds = {"styles": "styles", "footer1": "footer"}
    if footnotes is not None:
        parts["footnotes"], kinds["footnotes"] = (
            X + f'<w:footnotes {NS}><w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote><w:footnote w:type="continuationSeparator" w:id="0">'
            '<w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>' + "".join(footnotes) + "</w:footnotes>"), "footnotes"
        parts["settings"], kinds["settings"] = X + f'<w:settings {NS}><w:footnotePr><w:footnote w:id="-1"/><w:footnote w:id="0"/></w:footnotePr></w:settings>', "settings"
    if comments:
        parts["comments"], kinds["comments"] = X + f"<w:comments {NS}>" + "".join(comments) + "</w:comments>", "comments"
    doc = (X + f"<w:document {NS}><w:body>" + "".join(body) + '<w:sectPr><w:footerReference w:type="default" r:id="rId2"/><w:pgSz w:w="12240" w:h="15840"/>'
           '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" w:header="720" w:footer="720" w:gutter="0"/></w:sectPr></w:body></w:document>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", X + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" '
                   'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
                   f'<Override PartName="/word/document.xml" ContentType="{K}document.main+xml"/>'
                   + "".join(f'<Override PartName="/word/{n}.xml" ContentType="{K}{k}+xml"/>' for n, k in kinds.items())
                   + '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/></Types>')
        z.writestr("_rels/.rels", X + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   f'<Relationship Id="rId1" Type="{RT}officeDocument" Target="word/document.xml"/><Relationship Id="rId2" '
                   'Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>')
        z.writestr("word/_rels/document.xml.rels", X + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i}" Type="{RT}{k}" Target="{n}.xml"/>' for i, (n, k) in enumerate(kinds.items(), 1)) + "</Relationships>")
        z.writestr("word/document.xml", doc)
        for n, x in parts.items():
            z.writestr(f"word/{n}.xml", x)
        z.writestr("docProps/core.xml", X + '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                   f'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{esc(title)}</dc:title><dc:creator>{esc(author)}</dc:creator></cp:coreProperties>')


def text(paras, facts, path, meta):
    ids = iter(range(1, 10 ** 9))
    comments, feet, notes_done = [], [], {}
    linked = {id(w.mark[3]): None for p in paras for w in p.ws if w.mark and w.mark[0] == "note" and w.mark[3] is not None and w.mark[3].kind == "n"}
    when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    seen_back = set()

    def comment(inner, say, in_foot):
        if in_foot or len(comments) >= MANY:            # Word allows no comments inside footnotes
            return inner
        n = len(comments)
        comments.append(f'<w:comment w:id="{n}" w:author="czurscan" w:date="{when}" w:initials="cz"><w:p><w:pPr><w:pStyle w:val="CommentText"/></w:pPr>{run(say)}</w:p></w:comment>')
        return (f'<w:commentRangeStart w:id="{n}"/>{inner}<w:commentRangeEnd w:id="{n}"/><w:r><w:rPr><w:rStyle w:val="CommentReference"/></w:rPr>'
                f'<w:commentReference w:id="{n}"/></w:r>')

    def bookmark(name, inner):
        n = next(ids)
        return f'<w:bookmarkStart w:id="{n}" w:name="{name}"/>{inner}<w:bookmarkEnd w:id="{n}"/>'

    def reference(w, in_foot):
        _, n, after, target, sure, why = w.mark
        light = None if sure else "cyan"
        if target is None:
            out = run(str(n), style="NoteRef", light=light)
        elif target.kind == "f" and not in_foot:
            fid = notes_done.get(id(target))
            if fid is None:
                fid = notes_done[id(target)] = len(feet) + 1
                feet.append("")
                # Word shows only this text, LibreOffice also puts its own small number before it: written like this, both read well
                inner = run((f" {target.n}. " if target.n else " ")) + words(target, True)
                feet[fid - 1] = f'<w:footnote w:id="{fid}">{para("FootnoteText", inner)}</w:footnote>'
            pr = '<w:rStyle w:val="FootnoteReference"/>' + (f'<w:highlight w:val="{light}"/>' if light else "")
            out = f'<w:r><w:rPr>{pr}</w:rPr><w:footnoteReference w:customMarkFollows="1" w:id="{fid}"/><w:t>{n}</w:t></w:r>'
        elif target.kind == "n":
            out = f'<w:hyperlink w:anchor="n{target.group}_{target.n}" w:history="1">{run(str(n), style="NoteRef", light=light)}</w:hyperlink>'
            if id(target) not in seen_back:
                seen_back.add(id(target))
                out = bookmark(f"r{target.group}_{target.n}", out)
        else:
            out = run(str(n), style="NoteRef", light=light)
        if why:
            out = comment(out, f"Note {n}: {why}.", in_foot)
        return out + run(after)

    def words(p, in_foot=False):
        out, k, ws = "", 0, p.ws
        while k < len(ws):
            w = ws[k]
            if w.mark and w.mark[0] == "page":
                out += (" " if False else "") + ("" if in_foot else bookmark(f"p{w.mark[1] + 1}", run(w.t, style="OrigPage")) + run(" "))
                k += 1
                continue
            j = k + 1           # words that share everything go into one run
            same = (w.it, w.it_doubt, id(w.doubt) if w.doubt else None)
            while j < len(ws) and not w.mark and not ws[j].mark and (ws[j].it, ws[j].it_doubt, id(ws[j].doubt) if ws[j].doubt else None) == same:
                j += 1
            t = " ".join(v.t for v in ws[k:j] if v.t)
            space = j < len(ws)
            joined = space and w.mark is None and w.it and ws[j].it       # keep the space inside the italics
            say, light = None, None
            if w.doubt:
                d, light = w.doubt, "yellow"
                other = d["a"] if d["used"] == "aid" else d["b"]
                say = ("The two readings differ. PDF: " + (f"\u201c{d['a']}\u201d" if d["a"] else "nothing") + ". Reading aid: " + (f"\u201c{d['b']}\u201d" if d["b"] else "nothing") + ".")
                if not (d["b"] if d["used"] == "aid" else d["a"]):
                    say += f" \u201c{other}\u201d would stand after this word."
            elif w.it_doubt:
                light, say = "green", "Italics to check: " + w.it_doubt + "."
            elif w.mark and w.mark[0] == "ask":
                light, say = "cyan", w.mark[1][0].upper() + w.mark[1][1:] + "."
            piece = run(t + (" " if joined and not say else ""), w.it, light=light) if t else ""
            if say:
                piece = comment(piece or run("\u25cc", light=light), say, in_foot)
                if joined:
                    piece += run(" ", True)
            if w.mark and w.mark[0] == "note":
                piece += reference(w, in_foot)
            out += piece + (run(" ") if space and not joined else "")
            k = j
        return out

    body, first = [para("Title", run(facts["title"]))], True
    for p in paras:
        if p.kind == "h":
            for w in p.ws:
                w.it, w.it_doubt = False, None
            body.append(para(f"Heading{p.level or 1}", words(p)))
            first = True
            continue
        if p.kind == "n":
            inner = words(p)
            if p.n:
                ref = run(str(p.n), style="NoteRef")
                if id(p) in linked:
                    ref = f'<w:hyperlink w:anchor="r{p.group}_{p.n}" w:history="1">{ref}</w:hyperlink>'
                inner = bookmark(f"n{p.group}_{p.n}", ref) + run(" ") + inner
            body.append(para("NoteText", inner))
        else:
            body.append(para({"q": "BlockText", "b": "Biblio"}.get(p.kind, "FirstPara" if first else "BodyText"), words(p)))
        first = False
    facts["comments"] = len(comments)
    package(path, body, facts["title"], ", ".join(meta.get("authors", [])) if isinstance(meta.get("authors"), list) else str(meta.get("author") or ""), feet or None, comments)


def table(head, rows, widths):
    def row(cells, h=False):
        return ("<w:tr><w:trPr><w:cantSplit/>" + ("<w:tblHeader/>" if h else "") + "</w:trPr>" + "".join(
            f'<w:tc><w:tcPr><w:tcW w:w="{x}" w:type="dxa"/>' + ('<w:shd w:val="clear" w:color="auto" w:fill="E7E6E6"/>' if h else "") + "</w:tcPr>"
            + para("CellHead" if h else "Cell", run(str(c))) + "</w:tc>" for c, x in zip(cells, widths)) + "</w:tr>")
    edge = "".join(f'<w:{k} w:val="single" w:sz="4" w:space="0" w:color="A6A6A6"/>' for k in ("top", "left", "bottom", "right", "insideH", "insideV"))
    return (f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/><w:tblBorders>{edge}</w:tblBorders><w:tblLayout w:type="fixed"/><w:tblCellMar>'
            '<w:left w:w="100" w:type="dxa"/><w:right w:w="100" w:type="dxa"/></w:tblCellMar></w:tblPr><w:tblGrid>' + "".join(f'<w:gridCol w:w="{x}"/>' for x in widths)
            + "</w:tblGrid>" + row(head, True) + "".join(map(row, rows)) + "</w:tbl>" + para("Gap", ""))


def count(n, one, many=None):
    return f"{n} {one if n == 1 else many or one + 's'}"


def report(paras, facts, path, text_name):
    import wordout
    L = [f"p. {x}" if x else f"scan {i + 1}" for i, x in enumerate(facts["labels"])]
    body = []

    def H(t):
        body.append(para("Heading2", run(t)))

    def T(t):
        body.append(para("Plain", run(t)))
    c = facts["counts"]
    ital = wordout.italic_places(paras, facts)
    opened = [(i, a or "(nothing)", b or "(nothing)") for i, a, b in facts["open"]]
    opened.sort(key=lambda v: v[0])
    body.append(para("Title", run("Report on \u201c" + facts["title"] + "\u201d")))
    body.append(para("Subtitle", run(f"For the file {text_name}. Made by czurscan on {time.strftime('%Y-%m-%d')} from {count(facts['pages'], 'page')}.")))
    H("Summary")
    T("This list was made by a program. It shows places to look at in the scan. It cannot tell whether a mistake is the author's, the printer's or the reading program's, and nobody has checked it.")
    body.append(table(["What", "Places", "In the Word file"], [
        ["Pages that may be missing, doubled or out of order", len(facts["warnings"]), "not marked"],
        ["Note numbers", len(facts["notes"]), "blue-green"],
        ["Words where the two readings differ, not decided", len(opened), "yellow"],
        ["Italics to check", len(ital), "green"],
        ["Headings found only by their look", len(facts["heads"]), "not marked"],
        ["Quotation marks that do not pair up", len(facts["quotes"]), "not marked"],
        ["Words divided at the end of a line, joined without other evidence", len(facts["hyphens"]), "not marked"],
        ["Words that are not in the dictionaries", len(facts["spelling"]) if facts["dicts"] else "not checked", "not marked"]], [5400, 1460, 2500]))
    T("Page numbers are the printed ones. \u201cScan 12\u201d means the twelfth page of the PDF, where no printed number could be worked out.")
    H("1. Pages")
    if facts["warnings"]:
        for w in facts["warnings"]:
            T(("" if w.get("sure") == "high" else "Please check: ") + w["text"])
    else:
        T("The page numbers and the text give no sign of a missing, doubled or misplaced page.")
    H("2. Note numbers")
    if facts["notes"]:
        body.append(table(["Page", "Note", "What was found"], [[L[i], n, t] for i, n, t in facts["notes"]], [1500, 1000, 6860]))
    else:
        T(f"All {c['foot'] + c['collected']} notes are linked to a number in the text." if c["foot"] + c["collected"] else "No notes were found.")
    H("3. Words where the two readings differ")
    if not facts["reader"]:
        T("There was no second reading, so mistakes of the text recognition could not be looked for.")
    else:
        if facts["unread"]:
            T(f"{count(facts['unread'], 'page has', 'pages have')} no second reading yet.")
        if facts["troubled"]:
            T("The second reading ran on or repeated itself on " + ", ".join(L[i] for i in facts["troubled"]) + ". There the Word file keeps the PDF's words. Read these pages with care.")
        if opened:
            T(f"The Word file has the {'reading aid' if facts['use'] == 'aid' else 'PDF'}'s words here. They can be decided on the Check text tab; then make the Word file again.")
            body.append(table(["Page", "PDF", "Reading aid"], [[L[i], a, b] for i, a, b in opened], [1500, 3930, 3930]))
        else:
            T("Every difference between the two readings has been decided.")
    H("4. Italics to check")
    if facts["typed"]:
        T("The book looks typewritten, so underlining was taken as italics." if facts["auto"] else "Underlining was taken as italics, as chosen.")
    if ital:
        body.append(table(["Page", "Words", "Why"], [[L[i], t if len(t) < 160 else t[:75] + " \u2026 " + t[-75:], w[0].upper() + w[1:]] for i, t, w in ital], [1500, 4430, 3430]))
    else:
        T("None.")
    H("5. Headings found only by their look")
    if facts["heads"]:
        T("These are not in the PDF's bookmarks. They were taken as headings because they stand alone, in capitals, centred or in larger type.")
        body.append(table(["Page", "Heading"], [[L[i], t] for i, t in facts["heads"]], [1500, 7860]))
    else:
        T("None.")
    H("6. Quotation marks")
    if facts["quotes"]:
        T("In these paragraphs a double quotation mark is opened or closed but not both. A quotation that runs over several paragraphs also appears here.")
        body.append(table(["Page", "Near"], [[L[i], "\u2026 " + t + " \u2026"] for i, t in facts["quotes"]], [1500, 7860]))
    else:
        T("All double quotation marks pair up within their paragraph.")
    H("7. Words divided at the end of a line")
    if facts["hyphens"]:
        T("The hyphen was taken out. The word appears nowhere else in the book, so a hyphen that belongs to the word may have been lost.")
        body.append(table(["Page", "Divided", "In the Word file"], [[L[i], f"{a}-|{b}", w.t] for i, w, a, b in facts["hyphens"]], [1500, 3930, 3930]))
    else:
        T("None in doubt.")
    H("8. Words that are not in the dictionaries")
    if not facts["dicts"]:
        T("Not checked: no dictionary for the book's language is installed.")
    elif facts["spelling"]:
        T(f"Dictionaries: {', '.join(facts['dicts'])}. Names and foreign words are often correct. The last column has a similar word from the same book, not a correction. Words that appear more than three times are left out.")
        body.append(table(["Page", "Word", "Similar word in the book"], [[", ".join(L[i] for i in v[:4]), t, near] for _, t, v, near in facts["spelling"]], [2200, 3660, 3500]))
    else:
        T("None.")
    H("9. Lines left out")
    T("Page numbers and running heads were left out of the text. Each different line is listed once.")
    group = collections.OrderedDict()
    for i, t in facts["dropped"]:
        group.setdefault(re.sub(r"\d+", "#", t), []).append((i, t))
    if group:
        body.append(table(["First on", "Line", "Times"], [[L[v[0][0]], v[0][1], len(v)] for v in group.values()], [1500, 6460, 1400]))
    package(path, body, "Report on " + facts["title"])
