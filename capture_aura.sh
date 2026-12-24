#!/usr/bin/env bash
# Capture page + laser pairs from a CZUR Aura on Linux, using the community
# driver czur-aura-linux (https://github.com/cgillinger/czur-aura-linux,
# GPL-2.0-or-later OR MIT). That driver is verified on the Aura Pro (USB 04fc:1101).
# UNTESTED with your Aura: run `czuraura probe` first (see check_hardware.sh).
#
# Put the scanner in scanner mode: long-press the knob (>1 s), then short-press once.
# Each pedal press saves RAW/page_0001.jpg (4320x3240) and RAW/laser_0001.jpg (1536x1152).
#
# Usage: ./capture_aura.sh ~/scans/book1/raw [exposure 0..4000, higher = darker]
set -euo pipefail
out="${1:?usage: capture_aura.sh RAWDIR [EXPOSURE]}"
exposure="${2:-}"
mkdir -p "$out"

if ! command -v czuraura >/dev/null 2>&1; then
  echo "czuraura is not installed. Install it once with:"
  echo "  pipx install git+https://github.com/cgillinger/czur-aura-linux"
  exit 1
fi

czuraura status
if [[ -n "$exposure" ]]; then
  exec czuraura pedal --out "$out" --exposure "$exposure"
else
  exec czuraura pedal --out "$out"
fi
