#!/bin/bash
# Schedules Scout every weekday at 07:30 with launchd (macOS).
# If the Mac is asleep at 07:30, launchd runs the job when it wakes.
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/com.scout.daily.plist"
mkdir -p "$HOME/Library/LaunchAgents" "$DIR/logs"
DAYS=""
for d in 1 2 3 4 5; do
  DAYS="$DAYS<dict><key>Weekday</key><integer>$d</integer><key>Hour</key><integer>7</integer><key>Minute</key><integer>30</integer></dict>"
done
cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.scout.daily</string>
  <key>ProgramArguments</key><array><string>/usr/bin/python3</string><string>$DIR/scout.py</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>StartCalendarInterval</key><array>$DAYS</array>
  <key>StandardOutPath</key><string>$DIR/logs/scout.log</string>
  <key>StandardErrorPath</key><string>$DIR/logs/scout.log</string>
</dict></plist>
PLISTEOF
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
echo "Scout scheduled: weekdays 07:30. Logs: $DIR/logs/scout.log"
