#!/usr/bin/env bash
set -e

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo bash $0"; exit 1; }

# 1. Missing base packages
NEED=""
for cmd_pkg in python3:python3 pip3:python3-pip Xvfb:xvfb pactl:pulseaudio-utils pulseaudio:pulseaudio jq:jq curl:curl git:git ffmpeg:ffmpeg node:nodejs npm:npm; do
  c="${cmd_pkg%%:*}"; p="${cmd_pkg##*:}"
  command -v "$c" >/dev/null 2>&1 || NEED="$NEED $p"
done
if [ -n "$NEED" ] && command -v apt-get >/dev/null 2>&1; then
  DEBIAN_FRONTEND=noninteractive apt-get update -y
  DEBIAN_FRONTEND=noninteractive apt-get install -y $NEED
fi

# 2. Memory & ZRAM base setup
[ -f "$REPO_DIR/setup_zram.sh" ] && bash "$REPO_DIR/setup_zram.sh" || echo "[WARN] setup_zram skipped"
[ -f "$REPO_DIR/setup_vps_memory.sh" ] && bash "$REPO_DIR/setup_vps_memory.sh" || echo "[WARN] setup_vps_memory skipped"

# 3. Install latest ram_guard.py (overrides older copy if setup_vps_memory installed one)
if [ -f "$REPO_DIR/ram_guard.py" ]; then
  install -m 755 "$REPO_DIR/ram_guard.py" /usr/local/bin/ram_guard.py
fi

# 4. Install Node dependencies if missing
if [ -f "$REPO_DIR/package.json" ] && [ ! -d "$REPO_DIR/node_modules" ] && command -v npm >/dev/null 2>&1; then
  (cd "$REPO_DIR" && npm install --omit=dev) || echo "[WARN] npm install failed"
fi

# 5. Install systemd units & enable timers + media service
for f in "$REPO_DIR"/deploy/systemd/*; do
  base="$(basename "$f")"
  sed "s|/root/prince7|$REPO_DIR|g" "$f" > "/etc/systemd/system/$base"
done
chmod +x "$REPO_DIR/deploy/init_media.sh"
systemctl daemon-reload
systemctl enable --now prince-media.service auto-heal.timer ram-guard.timer

echo "=== SETUP_DONE ==="
systemctl list-timers --no-pager --no-legend auto-heal.timer ram-guard.timer
echo "Next: add config.json + bot login cookies, then set groups with !ds save <tid>"
