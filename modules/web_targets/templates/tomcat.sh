#!/bin/bash
# web-role (tomcat, web3): Apache Tomcat 10.1 (Ubuntu package, with the docs/examples/manager
# webapps people usually leave on) and Jenkins LTS deployed in it as /jenkins. The Jenkins WAR
# is the current LTS, verified against its published SHA-256, and refreshed weekly.
# Jenkins is ready to use: no setup wizard, an admin `labadmin` with a generated password
# (/root/web-credentials), created on the first start by an init.groovy.d script. Plugins are
# installed from the Jenkins UI (Manage Jenkins > Plugins) as needed.
# Usage: web-role install | update
set -euo pipefail
. /etc/web-target/env
export DEBIAN_FRONTEND=noninteractive
say() { echo "[$(date -Is)] $*"; }
WEBAPPS=/var/lib/tomcat10/webapps

# Download the current Jenkins LTS WAR to $1 if it differs from the deployed one. The version
# comes from the update centre; mirrors behind get.jenkins.io sometimes answer with an HTML
# page, so the checksum file is checked for shape before it is trusted.
fetch_jenkins() {
  local out="$1" v sum t
  v="$(curl -fsSL --retry 3 https://updates.jenkins.io/stable/latestCore.txt | tr -d ' \r\n')"
  [[ "$v" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]] || { say "unexpected Jenkins version: $v"; return 1; }
  sum="$(curl -fsSL --retry 3 "https://get.jenkins.io/war-stable/$v/jenkins.war.sha256" | awk '{print $1}')"
  [[ "$sum" =~ ^[0-9a-f]{64}$ ]] || { say "no usable checksum for Jenkins $v"; return 1; }
  if [ -f "$WEBAPPS/jenkins.war" ] && [ "$(sha256sum "$WEBAPPS/jenkins.war" | cut -d' ' -f1)" = "$sum" ]; then
    say "Jenkins $v already deployed"; return 0
  fi
  t="$(mktemp -d)"
  curl -fsSL --retry 3 -o "$t/jenkins.war" "https://get.jenkins.io/war-stable/$v/jenkins.war"
  [ "$(sha256sum "$t/jenkins.war" | cut -d' ' -f1)" = "$sum" ] || { rm -rf "$t"; say "Jenkins WAR hash mismatch"; return 1; }
  install -o tomcat -g tomcat -m 644 "$t/jenkins.war" "$out"
  rm -rf "$t"
  say "Jenkins $v staged"
}

install_tomcat() {
  exec >>/var/log/web-install.log 2>&1
  say "tomcat install attempt"
  apt-get update
  apt-get install -y tomcat10 tomcat10-admin tomcat10-docs tomcat10-examples openjdk-21-jre-headless fontconfig

  install -d -o tomcat -g tomcat -m 750 /var/lib/jenkins
  # The packaged unit sandboxes Tomcat (ProtectSystem=strict); Jenkins needs its home writable.
  install -d -m 755 /etc/systemd/system/tomcat10.service.d
  cat > /etc/systemd/system/tomcat10.service.d/jenkins.conf <<'UNIT'
[Service]
ReadWritePaths=/var/lib/jenkins
Environment=JENKINS_HOME=/var/lib/jenkins
UNIT
  # JAVA_OPTS lives in /etc/default/tomcat10 (an EnvironmentFile wins over Environment=).
  sed -i '/^JAVA_OPTS=/d' /etc/default/tomcat10
  echo 'JAVA_OPTS="-Djava.awt.headless=true -Xmx1536m -Djenkins.install.runSetupWizard=false"' >> /etc/default/tomcat10

  # First-start admin: the groovy script reads the password and URL from .lab-admin, then deletes
  # the file, so the password exists only in Jenkins' own (hashed) user store and in
  # /root/web-credentials.
  install -d -o tomcat -g tomcat -m 750 /var/lib/jenkins/init.groovy.d
  cat > /var/lib/jenkins/init.groovy.d/10-lab-admin.groovy <<'GROOVY'
import jenkins.model.Jenkins
import jenkins.model.JenkinsLocationConfiguration
import hudson.security.HudsonPrivateSecurityRealm
import hudson.security.FullControlOnceLoggedInAuthorizationStrategy

def f = new File(Jenkins.get().getRootDir(), '.lab-admin')
if (f.exists()) {
  def lines = f.readLines()
  def j = Jenkins.get()
  def realm = new HudsonPrivateSecurityRealm(false)
  realm.createAccount('labadmin', lines[0].trim())
  j.setSecurityRealm(realm)
  def auth = new FullControlOnceLoggedInAuthorizationStrategy()
  auth.setAllowAnonymousRead(false)
  j.setAuthorizationStrategy(auth)
  j.save()
  if (lines.size() > 1) {
    def loc = JenkinsLocationConfiguration.get()
    loc.setUrl(lines[1].trim())
    loc.save()
  }
  f.delete()
}
GROOVY
  chown tomcat:tomcat /var/lib/jenkins/init.groovy.d/10-lab-admin.groovy
  if [ ! -f /var/lib/jenkins/config.xml ] && ! grep -q '^Jenkins ' /root/web-credentials 2>/dev/null; then
    local apw; apw="$(openssl rand -base64 18 | tr -d '/+=')"
    (umask 077; printf '%s\nhttps://web3.%s/jenkins/\n' "$apw" "$ZONE" > /var/lib/jenkins/.lab-admin)
    chown tomcat:tomcat /var/lib/jenkins/.lab-admin
    (umask 077; printf 'Jenkins https://web3.%s/jenkins/  user labadmin  password %s\n' "$ZONE" "$apw" >> /root/web-credentials)
  fi

  # Behind the edge: take the client address and scheme from X-Forwarded-* (only from the edge).
  python3 - "$EDGE_IP" <<'PY'
import re, sys
p = "/etc/tomcat10/server.xml"
s = open(p).read()
if "RemoteIpValve" not in s:
    proxy = re.escape(sys.argv[1])  # internalProxies is a Java regex
    valve = ('<Valve className="org.apache.catalina.valves.RemoteIpValve" internalProxies="%s" '
             'remoteIpHeader="x-forwarded-for" protocolHeader="x-forwarded-proto" '
             'portHeader="x-forwarded-port" />\n      </Host>' % proxy)
    s = s.replace("</Host>", valve, 1)
    open(p, "w").write(s)
PY
  # Server header without the version.
  grep -q 'server="Apache"' /etc/tomcat10/server.xml || \
    sed -i 's#<Connector port="8080" protocol="HTTP/1.1"#<Connector port="8080" protocol="HTTP/1.1" server="Apache"#' /etc/tomcat10/server.xml

  fetch_jenkins "$WEBAPPS/jenkins.war"
  systemctl daemon-reload
  systemctl enable tomcat10
  systemctl restart tomcat10
  touch /var/lib/web-target/installed
  say "tomcat + jenkins installed (Jenkins: labadmin, password in /root/web-credentials)"
}

update_tomcat() {
  exec >>/var/log/web-update.log 2>&1
  say "tomcat/jenkins update"
  local before after
  before="$(sha256sum "$WEBAPPS/jenkins.war" 2>/dev/null | cut -d' ' -f1 || true)"
  fetch_jenkins "$WEBAPPS/jenkins.war"
  after="$(sha256sum "$WEBAPPS/jenkins.war" | cut -d' ' -f1)"
  [ "$before" = "$after" ] || systemctl restart tomcat10
}

case "${1:-}" in
  install) install_tomcat ;;
  update) update_tomcat ;;
  *) echo "usage: web-role install|update" >&2; exit 2 ;;
esac
