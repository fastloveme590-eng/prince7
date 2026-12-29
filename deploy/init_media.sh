#!/usr/bin/env bash
set -u

if command -v pulseaudio >/dev/null 2>&1; then
  pulseaudio --check >/dev/null 2>&1 || pulseaudio --start --exit-idle-time=-1 >/dev/null 2>&1 || true
  sleep 1
fi

if command -v pactl >/dev/null 2>&1; then
  EXISTING="$(pactl list short sinks 2>/dev/null | awk '{print $2}')"
  for SINK in PrinceSink1 PrinceSink2 PrinceSink3 PrinceSink4 PrinceSink5 PrinceBrowserOut3 PrinceBrowserOut4 PrinceBrowserOut5; do
    if ! printf '%s\n' "$EXISTING" | grep -Fxq "$SINK"; then
      pactl load-module module-null-sink "sink_name=$SINK" "sink_properties=device.description=$SINK" >/dev/null 2>&1 || true
    fi
  done
fi

if command -v Xvfb >/dev/null 2>&1; then
  for D in 101 102 103 104 105; do
    if ! pgrep -f "Xvfb :${D}( |$)" >/dev/null 2>&1; then
      nohup Xvfb ":${D}" -screen 0 1280x720x24 -ac >/tmp/xvfb_${D}.log 2>&1 &
    fi
  done
fi
