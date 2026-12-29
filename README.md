# czurscan

Scan books with a CZUR scanner and turn the pictures into clean, searchable PDFs and Word files.
Everything runs on your own computer: no page is ever sent to an online service.

![Scan tab](docs/scan.png)

- **Scan**: live view, capture with the pedal, the space bar or a button. Every shot is flattened, split into two
  pages, straightened and evenly lit while you turn to the next page. Or start from a PDF or a folder of photos.
- **Export**: makes the searchable PDF, and a Word file with footnotes, headings and italics.
- **Check text**: compares two readings of the text and lets you decide the doubtful words.
- **Review**: warns about missing, doubled or misplaced pages, and prepares a clickable table of contents.
- **Library clean-up**: the same for many PDFs at once, such as phone photos of book pages, or a Zotero library.
- **Models**: what is installed, and optional extras.

| Export | Check text |
|---|---|
| ![Export tab](docs/export.png) | ![Check text tab](docs/words.png) |
| **Review** | **Library clean-up** |
| ![Review tab](docs/review.png) | ![Library clean-up tab](docs/library.png) |
| **Models** | |
| ![Models tab](docs/models.png) | |

(The pictures show a made-up book with text from Elizabeth Gaskell's *Cranford*, 1853, and made-up reading mistakes.)

## Install

Download the file for your computer from [Releases](https://github.com/Madcliff/czurscan/releases). It contains
everything needed: Python, Tesseract with over 100 languages, Ghostscript, Poppler, OCRmyPDF, Ollama and both page models.
Nothing else has to be installed. It takes about 700 MB to download and 2 GB on disk.

| System | File | How |
|---|---|---|
| Windows 10/11 (Intel/AMD) | `czurscan-...-Windows-x86_64.exe` | Open it. Windows warns that the publisher is unknown: *More info*, then *Run anyway* |
| macOS (Apple silicon, M1 and later) | `czurscan-...-macOS-arm64.pkg` | Open it. macOS refuses the first time: allow it in *System Settings > Privacy & Security* |
| macOS (Intel) | `czurscan-...-macOS-x86_64.pkg` | the same |
| Linux (Intel/AMD) | `czurscan-...-Linux-x86_64.sh` | `sh czurscan-...-Linux-x86_64.sh` in a terminal |
| Linux (ARM, 64-bit) | `czurscan-...-Linux-aarch64.sh` | the same |

The warnings appear because the installers are not signed; a signature costs a yearly fee. `SHA256SUMS.txt` in the
release lets you check your download.

Then start **czurscan** from the applications menu. It opens in your browser. On Linux and macOS there is also the command
`czurscan` in the folder where it was installed (`~/czurscan/bin/czurscan` on Linux).
`czurscan --self-test` tries your installation with a made-up book.

To remove it: on Windows, in *Settings > Apps*. On Linux and macOS, delete the installation folder and the menu entry.

### Downloaded only if you want them

- **Kraken** (about 1 GB), a second OCR program for early modern print: *Models* tab, *Install Kraken*.
  Not available on Macs with an Intel processor, because PyTorch no longer supports them.
- **A vision model for the reading aid**, such as `qwen3-vl:8b` (6 GB): *Models* tab, *Download with Ollama*.

## What has been tried

| | State |
|---|---|
| Installing, cleaning, OCR, contents, Word files, replacing with a backup | tested automatically on Windows, macOS (both kinds) and Linux (both kinds) for each release, with a made-up book |
| CZUR Shine (ET13R, USB 1e4f:1301) on Linux | recognised on a real scanner |
| CZUR Shine Ultra Pro, Aura Pro on Linux | written from other projects' notes on the USB protocol, **not tried on real scanners** |
| Any CZUR scanner on Windows or macOS | **experimental**: the scanner is opened as an ordinary camera. Choose the type *Shine Ultra* and *Other*, and type the camera's number (0, 1, ...). The pedal and the Aura work on Linux only |

Reports from other scanners are welcome: on Linux, attach what `check_hardware.sh` prints.

## Run from source

```sh
git clone https://github.com/Madcliff/czurscan && cd czurscan
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt      # that file also lists the programs your system needs
python3 models.py get all            # the two page models, 55 MB
python3 czurscan.py
```

On Arch Linux, `packaging/arch/PKGBUILD` makes a package that uses the system's own programs.
`python packaging/build.py` makes the installer for the system it runs on.

## Scanning a book

```sh
./scan_book.sh shine ~/scans/book1 /dev/video2       # q to finish
./scan_book.sh aura  ~/scans/book2                   # Ctrl-C to finish
OCR=kraken DEVICE=cuda:0 ./scan_book.sh aura ~/scans/book3
```

Or with the app (pedal still works; Space or the Capture button too):

```sh
czurscan                                                   # pick book and scanner in the page
czurscan --scanner auto --book ~/scans/book2 -- --colour grey   # options after -- go to process.py
czurscan --scanner fake --device ~/scans/book1/raw --book /tmp/try   # no scanner needed
```

It opens in your browser on port 8765, or the next free port if that is taken, and prints the address
(`--port N` uses exactly that port). If czurscan is already running, `czurscan` opens that one.
The applications menu starts it without a terminal: stop it with **Quit czurscan** in the page (closing the tab
leaves it running). Its messages go to `czurscan.log` in the state folder (Linux: `~/.local/state/czurscan`, macOS: `~/Library/Application Support/czurscan/state`, Windows: `%LOCALAPPDATA%\\czurscan\\state`). "Redo shot" makes the next capture replace that shot; "Drop" moves it to
`BOOK/dropped/` (Restore brings it back); "Make PDF" (Export tab) runs `ocr.py` on the pages that are left. It listens
on this computer only; `--host 0.0.0.0` opens it to your home network, with no password.

Result: `BOOK/raw/` (untouched camera files, keep these), `BOOK/pages/` (clean pages),
`BOOK/BOOK.pdf` and `BOOK/BOOK.txt`, and `BOOK/process_log.jsonl` (one line per shot:
split point, deskew angle, flattening used, fingers removed, errors).

Re-run any step later: `python3 process.py run BOOK --force --colour grey`,
`python3 ocr.py BOOK --engine kraken`.

## Starting from a folder of photos

On the Scan tab, type a new folder for the book, open "Start from a folder of photos", give the folder with the photos and
press "Make the book". Then press Open with "No scanner"; the pages are processed as if they had been scanned.

- JPEG, PNG, HEIC (iPhone), TIFF and WebP, with any file names. A photo can show one page or two.
- The order is that of the file names, with 2 before 10, or the time the photos were taken. If the two differ, you are told.
- The photos are only read. Copies go to `BOOK/raw/`, and `BOOK/from-photos.json` lists which photo became which page.
- A photo does not say how large the page was. Give the page height in mm for true page sizes in the PDF; otherwise
  300 dots per inch are assumed, which changes only the size of the PDF's pages.
- Photos have to be upright. A dark, plain background helps to find the page.

By hand: `python3 photos.py FOLDER BOOK`, then `python3 process.py run BOOK` and `python3 ocr.py BOOK`.

## Archive references, PDF/A and Zotero

In the app, enter archive, shelfmark, title, numbering (folios or pages) and the first label
when you open a book. Each page then shows its label; "Fix label" corrects a skipped or repeated
folio and counting carries on from it (a label like "flyleaf" marks an unnumbered leaf).
Make PDF writes PDF/A-2b by default with page labels such as "f. 12v" and the title
"Archive, Shelfmark: Title", plus `BOOK/named/MS-12-3_f012v.jpg` copies. If `verapdf` is
installed (AUR or veraPDF's own installer) each PDF is also checked with it.
Send to Zotero (Zotero open) adds a manuscript item with archive, "Loc. in Archive" and call
number set to the shelfmark, the folio range in Extra, and the PDF attached.
Without the app: `python3 refs.py init BOOK --archive ... --shelfmark ... --start 1r`,
`python3 ocr.py BOOK`, `python3 zotero_send.py BOOK`.

## Cleaning up Zotero PDFs

```sh
python3 zotero_clean.py ~/Zotero/storage --dry-run                    # what would be cleaned
python3 zotero_clean.py ~/Zotero/storage --out ~/zotero-cleaned       # cleaned copies, originals untouched
python3 zotero_clean.py ~/Zotero/storage --replace --backup ~/zotero-originals   # Zotero closed first
```

Skipped: PDFs with text on most pages (`--force` redoes them), PDFs with highlights inside the
file, and PDFs you annotated in Zotero (read from a copy of `zotero.sqlite` next to `storage`),
because straightening and cropping would move the highlights. When text or annotations cannot be checked
(damaged or locked PDF, unreadable database), `--replace` skips the PDF and says why; copies are made with a warning.
Each original gets its own backup, verified by checksum before the original is touched; `backups.csv` in the backup
folder lists which backup belongs to which original. Bookmarks, web links, links inside the document, page labels, title and author are carried over; positions follow the page through cropping, splitting, straightening and flattening. Links that cannot be placed for certain, and any that start programs, run scripts or open other files, are left out and listed in `clean_left_out.csv`. After `--replace`, open Zotero and use
Settings > Search > Rebuild Index, or right-click an item > Reindex Item; the old full-text cache file
of each replaced PDF is deleted so Zotero reads the new text. With Zotero file sync on, the
replaced files upload as changed files.

## Review tab: page warnings and tables of contents

After Make PDF and after each cleaned PDF, czurscan reads the printed page numbers and looks for a table of contents.
Nothing is changed until you press Save on the Review tab. The list is kept in `~/.local/state/czurscan/toc`.

* **Page warnings**: numbers that do not join up (page missing, scanned twice, out of order), with the pages shown.
  They need printed numbers: a gap among unnumbered pages cannot be seen.
* **Contents**: entries come from the printed contents page, or from headings when there is none. Each is marked
  high, check or low; low ones are not ticked. Edit, delete or add entries, then Save to the PDF. Its lines become clickable too.
* **Web addresses and DOIs** are only offered when well formed. They are never opened.
* Saving adds bookmarks and links only; it is refused if a page's picture or text would change. A PDF that Replace put
  in place gets the same protection again: Zotero closed, no annotations, verified backup, swap in one step.

By hand: `python3 toc.py propose FILE.pdf`, `python3 pagecheck.py FILE.pdf` (both change nothing).
`zotero_clean.py --no-toc` leaves this step out.

## Reading aid (Scan tab)

Start reading lets a local vision model (Ollama) transcribe the pages. Each page is saved at once in
`BOOK/reading/<model>-<settings>/`; Stop, quitting, a crash or a power cut costs at most one page, and Start goes on
from there. Another model, model version or setting gets its own folder, so readings are never mixed. A page is read
again only if its picture changed. Blank pages are skipped. It stops by itself when less than 6 GB of memory is left.
To go on with an old book, choose "No scanner, just open the book". By hand: `python3 readaid.py BOOK`.

## Doubtful words (Check text tab)

With a PDF and a reading aid for the book that is open, Compare lines up both texts word by word and shows every
difference beside its place in the page picture. Choose the PDF's text (key 1), the reading aid (2) or type it (3);
0 undoes. Nothing is decided for you, and open places keep the PDF's text. Both readings and every decision are kept in
`BOOK/check/words.json`. "Put the corrections into the PDF" rewrites the invisible text of the pages concerned only and is
refused if a picture would change; the PDF from before stays in `BOOK/check/before-corrections.pdf`, and the text with
your corrections is also written to `BOOK/<name>.corrected.txt`. If you make the PDF again, compare again: decisions are
kept where the place is the same. Mistakes that both readings share cannot be found this way.

## Word file (Export tab)

"Make the Word file" writes `BOOK/<name>.docx` and `BOOK/<name> - report.docx`. The text is the PDF's text with your
decisions; undecided places use the reading aid's words (or the PDF's) and are yellow, with a comment that has both readings.

- Notes at the foot of a page become Word footnotes with the book's own numbers. Notes collected at the end are linked
  both ways. Numbers that do not fit are blue-green and listed; nothing is forced.
- Italics are read from the picture: leaning letters (print) or underlining (typescript), and compared with the reading aid (which rarely marks them).
  Where only one of the two sees italics, the words are marked green. Typewritten books are recognised; "Underlining" changes that.
- Headings come from the PDF's bookmarks (save the table of contents on the Review tab first), else from their look.
- Original page numbers stand in the text as [p. 12]; running heads are left out and listed in the report.
- The report lists missing pages, note numbers, undecided words, italics, headings, unpaired quotation marks, joined
  words, and words that no installed hunspell dictionary knows. It cannot tell the author's mistakes from reading mistakes.
- A Word file you have changed is never written over; the new one gets a number.

"Start from a PDF you already have" (Scan tab) makes a book folder with page pictures and a copy of the PDF; the PDF is
only read. Not handled: tables, several columns, pictures, notes with letters or stars, notes to notes.

## Aura laser calibration (once)

The laser flattening needs two numbers for your unit. Take two laser shots with
`czuraura scan`: the empty mat, then a flat box or closed book of known thickness.

```sh
python3 process.py calibrate-laser --empty-mat raw/laser_0001.jpg \
    --object-shot raw/laser_0002.jpg --object-height-mm 30 --camera-height-mm 400
```

Measure the camera's height above the mat with a ruler. Values go in `~/.config/czurscan/scanner_config.json`.

## License

czurscan is free software under the [GNU Affero General Public License, version 3](LICENSE) or later. If you share a
changed version, or let others use one over a network, you have to share its source as well.

The installers also contain other people's work under its own licenses; the full list with all license texts, and where
the source code is, is in `THIRD_PARTY_LICENSES.txt` in the installation folder and in each release. In this repository:

- `vendor/czuraura`: the Aura driver of [czur-aura-linux](https://github.com/cgillinger/czur-aura-linux), used under its MIT license
- `fonts`: [DejaVu](https://dejavu-fonts.github.io) fonts, Bitstream Vera license
- Fetched when building: the [AADD](https://huggingface.co/Chao-Yun/AADD) page flattening model (MIT) and
  [CATMuS-Print Large](https://doi.org/10.5281/zenodo.10592716) by Simon Gabay and Thibault Clérice (CC BY 4.0)

czurscan is an independent project and has no connection with CZUR.
