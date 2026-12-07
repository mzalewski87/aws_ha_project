#!/bin/bash
# web-role (edge): nginx in front of web1-web4. TLS with the zone's Let's Encrypt wildcard
# (from Secrets Manager, refreshed daily), routing by Host, unknown hosts and bare-IP requests
# to web1 (WordPress), so scanners that only know the address still meet a real application.
# Usage: web-role install | update | tls
set -euo pipefail
. /etc/web-target/env
export DEBIAN_FRONTEND=noninteractive
say() { echo "[$(date -Is)] $*"; }

tls_refresh() {
  # Writes the certificate only when it changed; reloads nginx after a successful test.
  python3 - "$TLS_SECRET" "$REGION" <<'PY'
import json, os, subprocess, sys
import boto3
secret, region = sys.argv[1], sys.argv[2]
val = json.loads(boto3.client("secretsmanager", region_name=region).get_secret_value(SecretId=secret)["SecretString"])
cert, key = val.get("cert", ""), val.get("key", "")
if "BEGIN CERTIFICATE" not in cert or "PRIVATE KEY" not in key:
    print("secret has no certificate yet; keeping the current one")
    sys.exit(0)
d = "/etc/nginx/tls"
cur = open(f"{d}/web.crt").read() if os.path.exists(f"{d}/web.crt") else ""
if cur == cert:
    print("certificate unchanged")
    sys.exit(0)
for name, body, mode in (("web.key", key, 0o600), ("web.crt", cert, 0o644)):
    tmp = f"{d}/.{name}.new"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(body)
    os.replace(tmp, f"{d}/{name}")
subprocess.run(["nginx", "-t"], check=True)
subprocess.run(["systemctl", "reload", "nginx"], check=True)
print("certificate installed")
PY
}

install_edge() {
  exec >>/var/log/web-install.log 2>&1
  say "edge install attempt"
  apt-get update
  apt-get install -y nginx python3-boto3
  install -d -m 750 /etc/nginx/tls
  if [ ! -s /etc/nginx/tls/web.crt ]; then
    # Placeholder until the secret is readable (the first fetch needs egress through the firewall).
    openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=web-edge" \
      -keyout /etc/nginx/tls/web.key -out /etc/nginx/tls/web.crt 2>/dev/null
    chmod 600 /etc/nginx/tls/web.key
  fi

  cat > /etc/nginx/web-proxy.conf <<'NGX'
proxy_http_version 1.1;
proxy_set_header Host $host;
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_set_header X-Forwarded-Host $host;
proxy_set_header X-Forwarded-Port $server_port;
proxy_set_header Upgrade $http_upgrade;
proxy_set_header Connection $connection_upgrade;
proxy_read_timeout 120s;
proxy_buffering off;
client_max_body_size 64m;
NGX

  # $ZONE and the backend addresses are expanded now; nginx variables are escaped.
  local z="${ZONE//./\\.}"
  cat > /etc/nginx/sites-available/web-targets <<NGX
map \$http_upgrade \$connection_upgrade { default upgrade; '' close; }
log_format webt '\$remote_addr \$host [\$time_local] "\$request" \$status \$body_bytes_sent '
                '"\$http_referer" "\$http_user_agent" rt=\$request_time';
map \$host \$web_backend {
  default              http://$WEB1_IP:80;
  ~^web2\\.$z\$        http://$WEB2_IP:80;
  ~^web3\\.$z\$        http://$WEB3_IP:8080;
  ~^web4\\.$z\$        http://$WEB4_IP:3000;
}
# HTTP only redirects: a known site to itself over HTTPS, anything else (bare IP, unknown name) to
# web1. The firewall still inspects the plain request before the 301 goes back.
map \$host \$https_host {
  default              web1.$ZONE;
  ~^web[1-4]\\.$z\$    \$host;
}

server {
  listen 80 default_server;
  server_name _;
  server_tokens off;
  access_log /var/log/nginx/web-targets.log webt;
  location = /.edge-health { access_log off; return 200 "ok\\n"; }
  location / { return 301 https://\$https_host\$request_uri; }
}

server {
  listen 443 ssl default_server;
  server_name _;
  # In the server block: Ubuntu's nginx.conf already sets ssl_protocols at http level, and a
  # second one there is a "duplicate directive" error.
  ssl_certificate     /etc/nginx/tls/web.crt;
  ssl_certificate_key /etc/nginx/tls/web.key;
  ssl_protocols       TLSv1.2 TLSv1.3;
  server_tokens       off;
  add_header Strict-Transport-Security "max-age=31536000" always;
  access_log /var/log/nginx/web-targets.log webt;
  location = /.edge-health { access_log off; return 200 "ok\\n"; }
  location / {
    proxy_pass \$web_backend;
    include /etc/nginx/web-proxy.conf;
  }
}
NGX
  rm -f /etc/nginx/sites-enabled/default
  ln -sf /etc/nginx/sites-available/web-targets /etc/nginx/sites-enabled/web-targets
  nginx -t
  systemctl enable nginx
  systemctl restart nginx
  tls_refresh || say "TLS secret not readable yet; the daily timer retries"

  cat > /etc/systemd/system/web-tls-refresh.service <<'UNIT'
[Unit]
Description=Refresh the web edge TLS certificate from Secrets Manager
After=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/web-role tls
UNIT
  cat > /etc/systemd/system/web-tls-refresh.timer <<'UNIT'
[Unit]
Description=Refresh the web edge TLS certificate every 6 hours

[Timer]
OnBootSec=10min
OnUnitActiveSec=6h
Persistent=true

[Install]
WantedBy=timers.target
UNIT
  systemctl daemon-reload
  systemctl enable --now web-tls-refresh.timer
  touch /var/lib/web-target/installed
  say "edge installed"
}

case "${1:-}" in
  install) install_edge ;;
  tls) tls_refresh ;;
  update) exec >>/var/log/web-update.log 2>&1; say "edge: OS packages are updated by unattended-upgrades"; tls_refresh ;;
  *) echo "usage: web-role install|update|tls" >&2; exit 2 ;;
esac
