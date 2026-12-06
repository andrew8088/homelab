#!/usr/bin/env bash
# Run locally: ./scripts/setup-host-health.sh [ssh-host]
set -euo pipefail
host=${1:-pm}
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
ssh "$host" 'install -d -m 0755 /usr/local/lib/homelab-health'
scp "$script_dir/host-health.py" "$host:/usr/local/lib/homelab-health/host-health.py"
ssh "$host" bash -s <<'REMOTE'
set -euo pipefail
command -v python3
command -v smartctl
command -v logrotate
install -d -m 0700 /var/log/homelab-health
install -d -m 0755 /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/60-homelab-health.conf <<'EOF'
[Journal]
Storage=persistent
SyncIntervalSec=15s
EOF
cat > /etc/logrotate.d/homelab-health <<'EOF'
/var/log/homelab-health/health.jsonl {
    daily
    maxsize 20M
    rotate 30
    compress
    delaycompress
    missingok
    notifempty
    create 0600 root root
}
EOF
cat > /etc/systemd/system/homelab-health.service <<'EOF'
[Unit]
Description=Record host temperatures, pressure and hardware counters
After=local-fs.target
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/lib/homelab-health/host-health.py sample
UMask=0077
Nice=10
TimeoutStartSec=20
EOF
cat > /etc/systemd/system/homelab-health.timer <<'EOF'
[Unit]
Description=Sample host health every 30 seconds
[Timer]
OnBootSec=30s
OnUnitActiveSec=30s
AccuracySec=1s
[Install]
WantedBy=timers.target
EOF
cat > /etc/systemd/system/homelab-smart.service <<'EOF'
[Unit]
Description=Record disk health and sudden power loss counters
After=local-fs.target
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /usr/local/lib/homelab-health/host-health.py smart
UMask=0077
Nice=10
TimeoutStartSec=45
EOF
cat > /etc/systemd/system/homelab-smart.timer <<'EOF'
[Unit]
Description=Sample disk counters every 30 minutes
[Timer]
OnBootSec=45s
OnUnitActiveSec=30min
AccuracySec=5s
[Install]
WantedBy=timers.target
EOF
cat > /etc/systemd/system/homelab-boot-evidence.service <<'EOF'
[Unit]
Description=Preserve previous boot evidence and record orderly stops
After=local-fs.target systemd-journald.service
Before=homelab-health.service homelab-smart.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/python3 /usr/local/lib/homelab-health/host-health.py boot
ExecStop=/usr/bin/python3 /usr/local/lib/homelab-health/host-health.py shutdown
UMask=0077
TimeoutStartSec=45
TimeoutStopSec=10
[Install]
WantedBy=multi-user.target
EOF
systemd-analyze verify /etc/systemd/system/homelab-health.service /etc/systemd/system/homelab-health.timer /etc/systemd/system/homelab-smart.service /etc/systemd/system/homelab-smart.timer /etc/systemd/system/homelab-boot-evidence.service
logrotate --debug /etc/logrotate.d/homelab-health
systemctl daemon-reload
systemctl restart systemd-journald
journalctl --flush
systemctl enable --now homelab-boot-evidence.service homelab-health.timer homelab-smart.timer
systemctl start homelab-health.service homelab-smart.service
systemctl list-timers 'homelab-*' --no-pager
REMOTE
