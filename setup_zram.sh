#!/usr/bin/env bash
set -euo pipefail
if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root: sudo bash setup_zram.sh"
  exit 1
fi
apt-get update
apt-get install -y zram-tools
printf "ALGO=zstd\nPERCENT=50\nPRIORITY=100\n" > /etc/default/zramswap
systemctl enable --now zramswap
systemctl restart zramswap
zramctl
swapon --show
