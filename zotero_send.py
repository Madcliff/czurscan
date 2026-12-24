#!/usr/bin/env python3
"""Send a finished scan to Zotero as a new item with the PDF attached, all on this computer.

Uses the same local connector the Zotero browser extension uses
(http://127.0.0.1:23119): /connector/saveItems creates the item in the collection
currently selected in Zotero, then /connector/saveAttachment adds the PDF to it.
No API key and no internet; Zotero itself must be open. If your Zotero is too old
for saveAttachment, the item is still made and you are told to drag the PDF onto it.
With Zotero sync on, the new item then syncs like any other.

  python3 zotero_send.py BOOK

UNTESTED WITH ZOTERO: written from Zotero's own source and tests (server_connector.js),
and tested against a small imitation of that server.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import refs  # noqa: E402

ZOTERO = os.environ.get("ZOTERO_CONNECTOR", "http://127.0.0.1:23119")


def _post(path, body, headers):
    h = {"Zotero-Allowed-Request": "1", **headers}
    req = urllib.request.Request(ZOTERO + path, data=body, headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")


def running():
    try:
        with urllib.request.urlopen(ZOTERO + "/connector/ping", timeout=3) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError):
        return False


def build_item(book, meta, pdf):
    labs = refs.labels(book, meta)
    item_type = meta.get("item_type") or "manuscript"
    item = {"id": "czurscan-" + uuid.uuid4().hex[:8], "itemType": item_type,
            "title": meta.get("title") or refs.display_title(meta) or os.path.basename(os.path.abspath(book))}
    if meta.get("archive"):
        item["archive"] = meta["archive"]
    if meta.get("shelfmark"):
        item["archiveLocation"] = meta["shelfmark"]   # Zotero's "Loc. in Archive"
        item["callNumber"] = meta["shelfmark"]
    if meta.get("date"):
        item["date"] = meta["date"]
    if meta.get("language"):
        item["language"] = meta["language"]
    if meta.get("creator"):
        last, _, first = meta["creator"].partition(",")
        item["creators"] = [{"lastName": last.strip(), "firstName": first.strip(), "creatorType": "author"}
                            if first else {"name": last.strip(), "creatorType": "author"}]
    extra = []
    if labs:
        word = "Folios" if meta.get("scheme") == "folio" else "Pages"
        extra.append(f"{word} scanned: {labs[0][1]}-{labs[-1][1]} ({len(labs)} images)")
    extra.append("Scanned with czurscan on " + time.strftime("%Y-%m-%d"))
    item["extra"] = "\n".join(extra)
    if item_type == "manuscript":
        item["numPages"] = str(len(labs))
    if meta.get("notes"):
        item["notes"] = [{"note": "<p>" + meta["notes"].replace("&", "&amp;").replace("<", "&lt;") + "</p>"}]
    item["tags"] = [{"tag": "czurscan"}]
    item["attachments"] = []
    return item


def send(book):
    meta = refs.load(book)
    pdf = os.path.join(book, os.path.basename(os.path.abspath(book)) + ".pdf")
    if not os.path.exists(pdf):
        raise RuntimeError("Make the PDF first.")
    if not running():
        raise RuntimeError("Zotero is not running. Open Zotero, pick the collection to save into, and try again.")
    item = build_item(book, meta, pdf)
    session = uuid.uuid4().hex
    code, text = _post("/connector/saveItems", json.dumps({"sessionID": session, "items": [item],
                                                           "uri": "file://" + os.path.abspath(pdf)}).encode(),
                       {"Content-Type": "application/json"})
    if code != 201:
        raise RuntimeError(f"Zotero refused the new item ({code}): {text[:200]}")
    with open(pdf, "rb") as f:
        data = f.read()
    md = {"sessionID": session, "parentItemID": item["id"], "title": "PDF",
          "url": "file://" + os.path.abspath(pdf)}
    code, text = _post("/connector/saveAttachment", data,
                       {"Content-Type": "application/pdf", "X-Metadata": json.dumps(md)})
    if code == 201:
        result = f"Added \"{item['title']}\" to Zotero with the PDF attached."
    else:
        result = (f"Added \"{item['title']}\" to Zotero, but it did not take the PDF ({code}). "
                  f"Drag {pdf} onto the item in Zotero.")
    meta["zotero_sent"] = time.strftime("%Y-%m-%d %H:%M")
    refs.save(book, meta)
    return result


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    try:
        print(send(sys.argv[1]))
    except RuntimeError as e:
        sys.exit(str(e))
