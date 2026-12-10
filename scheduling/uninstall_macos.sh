#!/bin/bash
PLIST="$HOME/Library/LaunchAgents/com.scout.daily.plist"
launchctl unload "$PLIST" 2>/dev/null; rm -f "$PLIST"
echo "Daily Scout removed."
