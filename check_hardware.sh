#!/usr/bin/env bash
# Run on your own Linux machine with each scanner plugged in (one at a time),
# switched on and in scanner mode. Read-only: nothing here changes the scanner.
# Paste the output back to Claude.
#   Arch:   sudo pacman -S --needed usbutils v4l-utils python
#   Debian: sudo apt install usbutils v4l-utils python3
here="$(cd "$(dirname "$0")" && pwd)"
echo "== USB devices (CZUR is usually 1e4f:xxxx for Shine, 04fc:xxxx for Aura)"
lsusb | grep -iE "1e4f|04fc|czur|sonix|icatch" || lsusb
echo
echo "== Video nodes"
v4l2-ctl --list-devices
for d in /dev/video*; do
  if v4l2-ctl -d "$d" --list-formats-ext 2>/dev/null | grep -q MJPG; then
    echo; echo "== $d formats"; v4l2-ctl -d "$d" --list-formats-ext | grep -E "MJPG|YUYV|Size" | head -40
    echo "== $d controls"; v4l2-ctl -d "$d" -L 2>/dev/null | head -40
  fi
done
echo
echo "== Vendor extension units (CZUR XU marked)"
python3 "$here/czur_xu.py" list
echo
echo "== Is there a UVC camera-button input device (pedal as a key)?"
grep -A4 -i "camera\|czur" /proc/bus/input/devices | grep -E "Name|Handlers" || echo "none"
echo
echo "Next, for the node marked CZUR XU:  python3 $here/czur_xu.py info /dev/videoN"
echo "Shine Ultra pedal test:              python3 $here/czur_xu.py pedal /dev/videoN"
echo "Aura (after pipx install, see README): czuraura probe"
