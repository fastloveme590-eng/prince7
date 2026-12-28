#!/usr/bin/env bash
set -euo pipefail
ID="${1:-}"
case "$ID" in
  1) F="/root/prince7/messenger_call_audio.py" ;;
  2) F="/root/prince7/messenger_call_audio2.py" ;;
  3) F="/root/prince7/messenger_call_audio3.py" ;;
  4) F="/root/prince7/messenger_call_audio4.py" ;;
  5) F="/root/prince7/messenger_call_audio5.py" ;;
  *) echo "Usage: bash /usr/local/bin/prince_roll.sh <1|2|3|4|5>"; exit 1 ;;
esac
LPID=$(pgrep -f "python3.*${F} login" | head -n 1 || true)
DPID=$(pgrep -f "python3.*${F} daemon" | head -n 1 || true)
[ -n "$LPID" ] || { echo "[ERR] Running login process not found for $F"; exit 1; }
CWD=$(readlink -f "/proc/$LPID/cwd" || echo "/root/prince7")
DISP=$(tr '\0' '\n' < "/proc/$LPID/environ" 2>/dev/null | awk -F= '$1=="DISPLAY"{print $2; exit}' || true)
echo "[INFO] Rolling ID $ID | login=$LPID daemon=${DPID:-none} cwd=$CWD DISPLAY=${DISP:-auto}"
mapfile -d '' CMD < "/proc/$LPID/cmdline"
kill -TERM "$LPID" 2>/dev/null || true
[ -n "$DPID" ] && kill -TERM "$DPID" 2>/dev/null || true
for _ in $(seq 1 12); do
  kill -0 "$LPID" 2>/dev/null || break
  sleep 0.5
done
kill -KILL "$LPID" 2>/dev/null || true
[ -n "$DPID" ] && kill -KILL "$DPID" 2>/dev/null || true
sleep 1
cd "$CWD"
if [ -n "$DISP" ]; then
  DISPLAY="$DISP" MALLOC_ARENA_MAX=2 setsid nohup "${CMD[@]}" > "/tmp/prince_roll_${ID}.log" 2>&1 < /dev/null &
else
  MALLOC_ARENA_MAX=2 setsid nohup "${CMD[@]}" > "/tmp/prince_roll_${ID}.log" 2>&1 < /dev/null &
fi
NEWPID=$!
sleep 3
echo "[OK] ID $ID restarted! new PID=$NEWPID | log=/tmp/prince_roll_${ID}.log"
ps -eo pid,pcpu,rss,cmd | grep -F "$F" | grep -v grep || true
