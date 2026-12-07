#!/bin/bash
# Admin panel first-boot provisioning (rendered by Terraform; shell vars use $VAR only,
# never braces, so templatefile leaves them alone).
set -euo pipefail
exec > >(tee /var/log/panel-bootstrap.log) 2>&1

dnf install -y python3-pip jq
mkdir -p /opt/panel
# app code revision: ${app_sha}
# The code travels in three secrets (Python core, FVP modules, static files): one secret holds at most 64 KB.
for SID in ${app_secret_ids}; do
  APP=$(aws secretsmanager get-secret-value --region "${region}" --secret-id "$SID" --query SecretString --output text)
  echo "$APP" | base64 -d | gunzip > /opt/panel/bundle.json
  for f in $(jq -r 'keys[]' /opt/panel/bundle.json); do
    mkdir -p "/opt/panel/$(dirname "$f")"
    jq -r --arg f "$f" '.[$f]' /opt/panel/bundle.json > "/opt/panel/$f"
  done
done
chmod -R a+rX /opt/panel
python3 -m venv /opt/panel/venv
/opt/panel/venv/bin/pip install --quiet "flask>=3.1,<3.2" "gunicorn>=23,<24" "requests>=2.32,<3" "ldap3>=2.9,<2.10" "pycryptodome>=3.20,<4" "boto3>=1.34,<2" "reportlab>=4.2,<4.6" "flask-sock>=0.7,<0.8"  # pycryptodome: MD4 for NTLM (OpenSSL 3 dropped it); reportlab: FVP PDF report; flask-sock: web shell WebSocket

# Web shell components (installed always, small; the tab only appears with web_shell): the Session
# Manager plugin behind `aws ssm start-session`, and xterm.js, which is too big for the 64 KB code
# secrets, from the npm registry. Both pinned by hash; a failed download leaves the shell tab
# without a terminal ("components are not installed"), never the panel without a boot.
fetch() { # url sha256|sha512-b64 output
  curl -fsSL --retry 3 -o "$3" "$1" || return 1
  case "$2" in
    sha512-*) [ "sha512-$(openssl dgst -sha512 -binary "$3" | base64 -w0)" = "$2" ] ;;
    *) echo "$2  $3" | sha256sum -c --quiet - ;;
  esac
}
T=$(mktemp -d)
if fetch https://s3.amazonaws.com/session-manager-downloads/plugin/1.2.896.0/linux_64bit/session-manager-plugin.rpm \
    89a4a07fcb92169bdd2f07c2531acd11b84857338172e7638964aaa08fd5f0e3 "$T/smp.rpm"; then
  dnf install -y "$T/smp.rpm" || echo "session-manager-plugin install failed"
else
  echo "session-manager-plugin download failed or hash mismatch"
fi
mkdir -p /opt/panel/static/vendor
if fetch https://registry.npmjs.org/@xterm/xterm/-/xterm-6.0.0.tgz \
    sha512-TQwDdQGtwwDt+2cgKDLn0IRaSxYu1tSUjgKarSDkUM0ZNiSRXFpjxEsvc/Zgc5kq5omJ+V0a8/kIM2WD3sMOYg== "$T/xterm.tgz" &&
   fetch https://registry.npmjs.org/@xterm/addon-fit/-/addon-fit-0.11.0.tgz \
    sha512-jYcgT6xtVYhnhgxh3QgYDnnNMYTcf8ElbxxFzX0IZo+vabQqSPAjC3c1wJrKB5E19VwQei89QCiZZP86DCPF7g== "$T/fit.tgz"; then
  tar xzf "$T/xterm.tgz" -C "$T" package/lib/xterm.js package/css/xterm.css
  cp "$T/package/lib/xterm.js" "$T/package/css/xterm.css" /opt/panel/static/vendor/
  tar xzf "$T/fit.tgz" -C "$T" package/lib/addon-fit.js
  cp "$T/package/lib/addon-fit.js" /opt/panel/static/vendor/
else
  echo "xterm.js download failed or hash mismatch"
fi
rm -rf "$T"
chmod -R a+rX /opt/panel/static

SECRET=$(aws secretsmanager get-secret-value --region "${region}" --secret-id "${secret_id}" --query SecretString --output text)
umask 077
cat > /etc/panel.env <<ENV
PANEL_LDAP_HOST=${ldap_host}
PANEL_DOMAIN=${domain}
PANEL_NETBIOS=${netbios}
PANEL_BASE_DN=${base_dn}
PANEL_ADMIN_GROUP=${admin_group}
PANEL_SPOKE_HOST=${spoke_host}
PANEL_TOPO_PARAM=${topo_param}
PANEL_FAILOVER_ENABLED=${failover_enabled}
PANEL_RUNS_TABLE=${runs_table}
PANEL_OPERATOR_GROUP=${operator_group}
PANEL_SHELL_GROUP=${shell_group}
PANEL_HOME=/var/lib/panel
PANEL_GP_FQDN=${gp_fqdn}
AWS_DEFAULT_REGION=${region}
PANEL_FW_USER=$(echo "$SECRET" | jq -r .fw_user)
PANEL_FW_PASSWORD=$(echo "$SECRET" | jq -r .fw_password)
PANEL_SESSION_SECRET=$(echo "$SECRET" | jq -r .session_secret)
ENV
useradd --system --no-create-home --shell /sbin/nologin panel || true
install -d -o panel -g panel -m 700 /var/lib/panel  # HOME of the aws CLI / Session Manager plugin (web shell)
chown root:panel /etc/panel.env && chmod 640 /etc/panel.env

# One worker: login rate-limit state is in memory, so several workers would multiply the limit.
# 16 threads: an open web shell holds one for its whole session (at most 4 per host).
cat > /etc/systemd/system/panel.service <<UNIT
[Unit]
Description=Lab admin panel
After=network-online.target
[Service]
User=panel
EnvironmentFile=/etc/panel.env
WorkingDirectory=/opt/panel
ExecStart=/opt/panel/venv/bin/gunicorn --workers 1 --threads 16 --bind 0.0.0.0:8080 --access-logfile - app:app
Restart=always
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now panel
