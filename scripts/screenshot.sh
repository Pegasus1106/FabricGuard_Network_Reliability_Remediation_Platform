#!/usr/bin/env bash
# Capture the Grafana dashboard with headless Chrome/Chromium.
#   scripts/screenshot.sh docs/screenshots/01-baseline.png [from=now-15m]
set -euo pipefail
OUT="${1:?output png path}"
FROM="${2:-now-15m}"
URL="http://localhost:3000/d/netlab-overview/?orgId=1&from=${FROM}&to=now&kiosk&refresh="
for c in "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" google-chrome chromium chromium-browser; do
  if command -v "$c" >/dev/null 2>&1 || [[ -x "$c" ]]; then CHROME="$c"; break; fi
done
: "${CHROME:?no Chrome/Chromium found}"
"$CHROME" --headless=new --disable-gpu --hide-scrollbars --window-size=1600,2000 \
  --virtual-time-budget=15000 --screenshot="$(cd "$(dirname "$OUT")" && pwd)/$(basename "$OUT")" "$URL" 2>/dev/null
echo "wrote $OUT"
