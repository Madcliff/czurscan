#!/bin/sh
# Starts the czurscan web app and opens it in the browser.
# "czurscan --desktop" is what the applications menu runs: there is no terminal, so
# messages go to a log file and a failure shows a desktop notification.
if [ "$1" != "--desktop" ]; then
  exec python3 /usr/lib/czurscan/czurscan.py "$@"
fi
shift
dir="${XDG_STATE_HOME:-$HOME/.local/state}/czurscan"
log="$dir/czurscan.log"
mkdir -p "$dir"
if [ "$(stat -c %s "$log" 2>/dev/null || echo 0)" -gt 1000000 ]; then
  mv -f "$log" "$log.1"
fi
echo "--- $(date '+%Y-%m-%d %H:%M:%S') started from the menu" >> "$log"
python3 /usr/lib/czurscan/czurscan.py "$@" >> "$log" 2>&1 < /dev/null
code=$?
if [ "$code" -ne 0 ]; then
  echo "--- $(date '+%Y-%m-%d %H:%M:%S') ended with code $code" >> "$log"
  if command -v notify-send > /dev/null; then
    why=$(grep -v '^---' "$log" | tail -n 1 | cut -c1-300 | sed 's/&/\&amp;/g; s/</\&lt;/g')
    notify-send -a czurscan -u critical "czurscan stopped with an error" "$why
Log: $log"
  fi
fi
exit "$code"
