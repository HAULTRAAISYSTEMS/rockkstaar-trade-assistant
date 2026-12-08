#!/bin/bash
# Tradestaar Link installer: copies the helper into your Library and starts it
# at login. Double-click this file in Finder (first time: right-click → Open).
set -euo pipefail
cd "$(dirname "$0")"
HOME_DIR="$HOME/Library/Application Support/TradestaarLink"
AGENT="$HOME/Library/LaunchAgents/com.tradestaar.link.plist"
PY="$(command -v python3 || true)"
if [ -z "$PY" ] || ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null; then
  echo "python3 isn't ready on this Mac. Run: xcode-select --install   then double-click this file again."
  read -r -p "Press Return to close." _; exit 1
fi
PY_REAL="$("$PY" -c 'import os, sys; print(os.path.realpath(sys.executable))')"
mkdir -p "$HOME_DIR" "$HOME/Library/LaunchAgents"
cp tradestaar_link.py "$HOME_DIR/"
# Keep the search-box spot from an earlier setup; take the allowed sites from this download.
"$PY" - "$HOME_DIR/config.json" config.json <<'PYEOF'
import json, sys
old = {}
try:
    old = json.load(open(sys.argv[1]))
except Exception:
    pass
new = json.load(open(sys.argv[2]))
if old.get("offset"):
    new["offset"] = old["offset"]
json.dump(new, open(sys.argv[1], "w"), indent=2)
PYEOF
cat > "$AGENT" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.tradestaar.link</string>
  <key>ProgramArguments</key><array><string>$PY_REAL</string><string>$HOME_DIR/tradestaar_link.py</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>$HOME_DIR/link.log</string>
</dict></plist>
PLIST
launchctl bootout "gui/$(id -u)/com.tradestaar.link" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$AGENT"
echo
echo "Tradestaar Link is running and will start when you log in."
echo
echo "One more step: allow it to click and type in Webull."
echo "  System Settings → Privacy & Security → Accessibility → +"
echo "  Press Cmd+Shift+G, paste this path, and add it:"
echo "    $PY_REAL"
echo
open "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility" || true
SETUP="$("$PY" -c 'import json; print(json.load(open("config.json")).get("setup_url", ""))')"
[ -n "$SETUP" ] && open "$SETUP"
read -r -p "Press Return to close." _
