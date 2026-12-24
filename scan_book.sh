#!/usr/bin/env bash
# One command per book: capture with the pedal, pages are cleaned while you scan,
# and the searchable PDF is made when you press q.
#
#   ./scan_book.sh shine ~/scans/quarter-sessions-1650 /dev/video2
#   ./scan_book.sh aura  ~/scans/tracts-1642
#   OCR=kraken DEVICE=cuda:0 ./scan_book.sh aura ~/scans/tracts-1642
#
# Env: OCR=tesseract|kraken  LANGS=eng  DEVICE=cpu|cuda:0  PROCESS_ARGS="--colour grey"
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
scanner="${1:?usage: scan_book.sh shine|aura BOOKDIR [/dev/videoN]}"
book="${2:?usage: scan_book.sh shine|aura BOOKDIR [/dev/videoN]}"
device="${3:-}"
mkdir -p "$book/raw"
py="${PYTHON:-python3}"

"$py" "$here/process.py" watch "$book" ${PROCESS_ARGS:-} > "$book/process.out" 2>&1 &
watcher=$!
trap 'kill $watcher 2>/dev/null || true' EXIT

trap ":" INT   # Ctrl-C stops the capture, not this script
case "$scanner" in
  shine) "$py" "$here/capture_shine.py" --out "$book/raw" --pedal ${device:+--device "$device"} ;;
  aura)  "$here/capture_aura.sh" "$book/raw" || true ;;   # Ctrl-C ends the czuraura pedal loop
  *) echo "scanner must be shine or aura"; exit 1 ;;
esac

echo "Finishing page processing..."
sleep 2; kill $watcher 2>/dev/null || true; wait $watcher 2>/dev/null || true
"$py" "$here/process.py" run "$book" ${PROCESS_ARGS:-}       # anything the watcher had not reached
if [[ "${OCR:-tesseract}" == kraken ]]; then
  "$py" "$here/ocr.py" "$book" --engine kraken --device "${DEVICE:-cpu}"
else
  "$py" "$here/ocr.py" "$book" --lang "${LANGS:-eng}"
fi
