#!/bin/bash
mkdir -p /root/war_room
cp "$(dirname "$0")/server.js" "$(dirname "$0")/index.html" /root/war_room/
[ -f /root/war_room/pin.txt ] || printf %s "duble?12vai" >/root/war_room/pin.txt
cat >/etc/systemd/system/warroom.service <<'UEOF'
[Unit]
Description=War Room Dashboard
After=network.target
[Service]
Type=simple
WorkingDirectory=/root/war_room
ExecStart=/usr/bin/node /root/war_room/server.js
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
UEOF
ufw allow 8787/tcp >/dev/null 2>&1 || true
systemctl daemon-reload && systemctl enable --now warroom
echo "URL: http://$(curl -s ifconfig.me):8787 | PIN: $(cat /root/war_room/pin.txt)"
