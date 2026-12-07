#!/bin/bash
# web_targets bootstrap (${role}). Installs the role script and runs it from a systemd unit
# that retries every 60 s until it succeeds: egress goes through the firewalls, whose policy
# may not be there yet. Progress: /var/log/web-install.log, `systemctl status web-install`.
set -u
hostnamectl set-hostname "${hostname}" || true

install -d -m 755 /etc/web-target /var/lib/web-target
cat > /etc/web-target/env <<'WEBENV'
ROLE=${role}
${env}
WEBENV
chmod 644 /etc/web-target/env

cat > /usr/local/sbin/web-role <<'WEBROLE'
${script}
WEBROLE
chmod 755 /usr/local/sbin/web-role

# Amazon Time Sync (link-local, never leaves the VPC): the firewalls only let this spoke
# out on 80/443, so the default Ubuntu NTP pool would be refused.
if [ -d /etc/chrony/sources.d ]; then
  echo "server 169.254.169.123 prefer iburst minpoll 4 maxpoll 4" > /etc/chrony/sources.d/aws.sources
  chronyc reload sources >/dev/null 2>&1 || true
fi

# Swap: npm/composer builds and Jenkins peak above the RAM of a small instance.
if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile \
    && echo "/swapfile none swap sw 0 0" >> /etc/fstab
fi

# OS security updates daily (Ubuntu's unattended-upgrades), reboot at night when a kernel needs it.
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'APT'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT
cat > /etc/apt/apt.conf.d/52web-target-reboot <<'APT'
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:30";
APT

cat > /etc/systemd/system/web-install.service <<'UNIT'
[Unit]
Description=Install the web target role (retries until it succeeds)
After=network-online.target
Wants=network-online.target
ConditionPathExists=!/var/lib/web-target/installed
# Without this, quick failures trip systemd's start-rate limit and the unit is abandoned.
StartLimitIntervalSec=0

[Service]
# Not oneshot: systemd refuses Restart= on a oneshot unit (see modules/spoke1_app).
Type=simple
ExecStart=/usr/local/sbin/web-role install
Restart=on-failure
RestartSec=60s

[Install]
WantedBy=multi-user.target
UNIT

# Weekly application updates (WordPress plugins, Drupal core, Jenkins WAR, Next.js), on top
# of the daily OS updates: the sites stay current, so what the firewall catches is new.
cat > /etc/systemd/system/web-update.service <<'UNIT'
[Unit]
Description=Update the web target application
ConditionPathExists=/var/lib/web-target/installed

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/web-role update
UNIT
cat > /etc/systemd/system/web-update.timer <<'UNIT'
[Unit]
Description=Weekly web target application update

[Timer]
OnCalendar=Sun 03:00
RandomizedDelaySec=1h
Persistent=true

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable web-install.service web-update.timer
systemctl start --no-block web-install.service
systemctl start web-update.timer
