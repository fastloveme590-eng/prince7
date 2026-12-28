#!/usr/bin/env bash
set -u

if [ "$(id -u)" -ne 0 ]; then
  echo "[STOP] Run as root: sudo bash setup_vps_memory.sh"
  exit 1
fi

DIR="$(cd "$(dirname "$0")" && pwd)"
echo "=== VPS MEMORY SETUP FROM: $DIR ==="

# 1. Install ck monitor command
if [ -f "$DIR/ck" ]; then
  cp "$DIR/ck" /usr/local/bin/ck
  chmod 755 /usr/local/bin/ck
  echo "[OK] ck installed -> /usr/local/bin/ck"
fi

# 2. Apply zram-friendly sysctl tuning
if [ -d /etc/sysctl.d ]; then
  cat <<'SYSCTL' > /etc/sysctl.d/99-vm-zram-parameters.conf
vm.swappiness = 180
vm.watermark_boost_factor = 0
vm.watermark_scale_factor = 125
vm.page-cluster = 0
SYSCTL
  sysctl -p /etc/sysctl.d/99-vm-zram-parameters.conf >/dev/null 2>&1 \
    && echo "[OK] sysctl zram tuning applied" \
    || echo "[SKIP] sysctl blocked on this VPS"
fi

# 3. Enable zstd zram (200% virtual, 0 RAM until used)
ZS="$(cat /sys/module/zswap/parameters/enabled 2>/dev/null || echo N)"
if [ "$ZS" = "Y" ]; then
  echo "[SKIP] zswap is active (Y); skipping zram"
elif ! command -v apt-get >/dev/null 2>&1; then
  echo "[SKIP] apt-get not found (non-Debian/Ubuntu)"
elif ! (modprobe zram 2>/dev/null || [ -e /sys/class/zram-control ] || [ -e /dev/zram0 ]); then
  echo "[SKIP] zram not supported by host kernel"
else
  ZUSED="$(awk '$1=="/dev/zram0"{print $4}' /proc/swaps 2>/dev/null || echo 0)"
  if [ "${ZUSED:-0}" -ge 262144 ]; then
    echo "[SKIP] zram0 already active (>256 MiB used)"
  else
    DEBIAN_FRONTEND=noninteractive apt-get update -qq && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq zram-tools || \
    echo "[WARN] zram-tools install failed"
    if [ -d /etc/default ] && { [ -x /usr/sbin/zramswap ] || command -v zramswap >/dev/null 2>&1; }; then
      printf "ALGO=zstd\nPERCENT=200\nPRIORITY=100\n" > /etc/default/zramswap
      systemctl enable zramswap >/dev/null 2>&1 || true
      systemctl restart zramswap >/dev/null 2>&1 \
        && echo "[OK] zstd zram (200%, prio=100) enabled" \
        || echo "[WARN] zramswap restart failed"
    fi
  fi
fi

# 4. Safe 8G backup swapfile (only if non-zram swap < 4G & free disk >= 35G)
NON_ZRAM_KB="$(awk 'NR>1 && $1 !~ /zram/ {s+=$3} END{print s+0}' /proc/swaps 2>/dev/null || echo 0)"
AVAIL_G="$(df -BG --output=avail / 2>/dev/null | tail -n1 | tr -dc '0-9')"
if [ ! -f /swapfile_guard ] && [ "${NON_ZRAM_KB:-0}" -lt 4194304 ] && [ "${AVAIL_G:-0}" -ge 35 ]; then
  echo "[INFO] Creating 8G backup /swapfile_guard..."
  { ionice -c3 nice -n 19 dd if=/dev/zero of=/swapfile_guard bs=1M count=8192 status=none && \
    chmod 600 /swapfile_guard && \
    mkswap /swapfile_guard >/dev/null && \
    swapon /swapfile_guard && \
    (grep -q '^/swapfile_guard ' /etc/fstab || echo '/swapfile_guard none swap sw,nofail 0 0' >> /etc/fstab) && \
    echo "[OK] /swapfile_guard (8G, nofail) enabled"; } || \
  { rm -f /swapfile_guard; echo "[SKIP] swapfile not allowed on this VPS"; }
else
  echo "[SKIP] extra swapfile not needed (non-zram=${NON_ZRAM_KB} KiB, free=${AVAIL_G:-0}G)"
fi

# 5. Install ram_guard.py + 20-min systemd timer
ARCH="$(uname -m)"
if [ "$ARCH" != "x86_64" ]; then
  echo "[SKIP] ram_guard supports x86_64 only (found $ARCH)"
elif [ -f "$DIR/ram_guard.py" ] && python3 -m py_compile "$DIR/ram_guard.py"; then
  cp "$DIR/ram_guard.py" /usr/local/bin/ram_guard.py
  chmod 755 /usr/local/bin/ram_guard.py
  if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    PYBIN="$(command -v python3 || echo /usr/bin/python3)"
    cat <<SVC > /etc/systemd/system/ram-guard.service
[Unit]
Description=Zero-Drop Chrome Cold RAM Guard (zram)

[Service]
Type=oneshot
Nice=19
IOSchedulingClass=idle
ExecStart=$PYBIN /usr/local/bin/ram_guard.py --auto
SVC
    cat <<'TMR' > /etc/systemd/system/ram-guard.timer
[Unit]
Description=Run Zero-Drop RAM Guard every 20 minutes

[Timer]
OnBootSec=10min
OnActiveSec=20min
OnUnitActiveSec=20min
AccuracySec=30s

[Install]
WantedBy=timers.target
TMR
    systemctl daemon-reload
    systemctl enable --now ram-guard.timer >/dev/null 2>&1 \
      && echo "[OK] ram-guard.timer enabled (every 20 min)" \
      || echo "[WARN] ram-guard.timer enable failed"
  else
    echo "[SKIP] systemd inactive; manual run: python3 /usr/local/bin/ram_guard.py --auto"
  fi
fi

# 6. OOM killer protection for audio & bot scripts (works for any fork)
for p in $(pgrep -x pulseaudio 2>/dev/null || true); do
  [ -w "/proc/$p/oom_score_adj" ] && echo -500 > "/proc/$p/oom_score_adj" 2>/dev/null || true
done
for p in $(pgrep -x Xvfb 2>/dev/null || true); do
  [ -w "/proc/$p/oom_score_adj" ] && echo -500 > "/proc/$p/oom_score_adj" 2>/dev/null || true
done
for p in $(pgrep -f "[m]essenger_call_audio" 2>/dev/null || true); do
  [ -w "/proc/$p/oom_score_adj" ] && echo -300 > "/proc/$p/oom_score_adj" 2>/dev/null || true
done
echo "[OK] OOM protection applied"

echo "=== DONE! CURRENT STATUS ==="
free -h
zramctl 2>/dev/null || true
swapon --show 2>/dev/null || true
df -h /dev/shm 2>/dev/null || true
