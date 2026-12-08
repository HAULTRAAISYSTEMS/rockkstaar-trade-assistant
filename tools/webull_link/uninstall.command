#!/bin/bash
# Removes Tradestaar Link from this Mac.
launchctl bootout "gui/$(id -u)/com.tradestaar.link" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/com.tradestaar.link.plist"
rm -rf "$HOME/Library/Application Support/TradestaarLink"
echo "Tradestaar Link removed. You can also remove python3 from Privacy & Security → Accessibility."
read -r -p "Press Return to close." _
