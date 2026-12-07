#!/bin/bash
# Kali tools host, first boot only (cloud-init runs user_data once per instance).
# 1) SSM agent first, so the host is reachable even while the toolset installs.
# 2) The toolset, one package at a time (a package missing from the repo does not stop the rest).
# Progress: /var/log/tools-install.log; done when /var/lib/tools-host/installed exists.
exec > >(tee -a /var/log/tools-install.log) 2>&1
set -u
export DEBIAN_FRONTEND=noninteractive
APT_OPTS=(-y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)
echo "== $(date -u +%FT%TZ) start"

hostnamectl set-hostname "${hostname}" || true

# DNS that survives the full-upgrade: it pulls in systemd-resolved, which takes over
# /etc/resolv.conf (stub 127.0.0.53) but gets no DNS server from this image's DHCP client.
# After the reboot nothing resolved and the SSM agent went into hibernation (seen live).
# Pin resolved to the Amazon DNS (link-local, every VPC); harmless while resolved is absent.
mkdir -p /etc/systemd/resolved.conf.d
printf '[Resolve]\nDNS=169.254.169.253\n' > /etc/systemd/resolved.conf.d/90-aws-dns.conf

retry() { local n=0; until "$@"; do n=$((n + 1)); [ "$n" -ge 10 ] && return 1; sleep 30; done; }

# --- SSM agent (AWS docs: "Manually installing SSM Agent on Debian Server instances") ----------
if ! systemctl is-active --quiet amazon-ssm-agent; then
  retry curl -fsSL -o /tmp/amazon-ssm-agent.deb \
    "https://s3.${region}.amazonaws.com/amazon-ssm-${region}/latest/debian_amd64/amazon-ssm-agent.deb"
  dpkg -i /tmp/amazon-ssm-agent.deb && rm -f /tmp/amazon-ssm-agent.deb
  systemctl enable --now amazon-ssm-agent
fi

# --- Toolset ---------------------------------------------------------------------------------
retry apt-get update
retry apt-get "$${APT_OPTS[@]}" full-upgrade
BASE="bash-completion curl wget git jq unzip python3-pip pipx tmux vim"
NET="nmap masscan netcat-traditional tcpdump dnsutils whois"
WEB="wpscan nikto whatweb testssl.sh"
FUZZ="sqlmap ffuf gobuster nuclei seclists"
MSF="metasploit-framework"
FAILED=""
for p in $BASE $NET $WEB $FUZZ $MSF; do
  retry apt-get "$${APT_OPTS[@]}" install "$p" || FAILED="$FAILED $p"
done
# droopescan (Drupal scanner) is not packaged everywhere: pipx into /opt/pipx, linked to /usr/local/bin.
PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx install droopescan || FAILED="$FAILED droopescan"
systemctl enable --now postgresql 2>/dev/null || true   # Metasploit database (msfdb init per user)

cat > /etc/motd <<'MOTD'

  Kali tools host (persistent: Terraform never replaces it).
  nmap masscan nc tcpdump dig whois | wpscan nikto whatweb droopescan testssl.sh
  sqlmap ffuf gobuster nuclei (nuclei -update-templates) | SecLists: /usr/share/seclists
  Metasploit: msfdb init && msfconsole
  Scan only the lab's own targets.

MOTD
mkdir -p /var/lib/tools-host
echo "${hostname} $(date -u +%FT%TZ) failed:$${FAILED:- none}" > /var/lib/tools-host/installed
echo "== $(date -u +%FT%TZ) done, failed:$${FAILED:- none}"
[ -f /var/run/reboot-required ] && { echo "== reboot (kernel update)"; systemctl reboot; }
exit 0
