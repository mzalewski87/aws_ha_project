#!/bin/bash
# web-role (nextjs, web4): a small Next.js app (App Router: server components, a server
# action, a route handler) on the current Node.js LTS from nodejs.org (checksum-verified),
# run by systemd as an unprivileged user. next/react are updated and rebuilt weekly.
# Usage: web-role install | update
set -euo pipefail
. /etc/web-target/env
export DEBIAN_FRONTEND=noninteractive
say() { echo "[$(date -Is)] $*"; }
NODE_MAJOR=24
APP=/opt/webapp
asapp() { sudo -u nextjs -H env PATH="/opt/node/bin:/usr/bin:/bin" NEXT_TELEMETRY_DISABLED=1 "$@"; }

install_node() {
  local t base file sum
  base="https://nodejs.org/dist/latest-v$NODE_MAJOR.x"
  t="$(mktemp -d)"
  curl -fsSL --retry 3 -o "$t/SHASUMS256.txt" "$base/SHASUMS256.txt"
  file="$(awk '$2 ~ /^node-v[0-9.]+-linux-x64\.tar\.xz$/ {print $2}' "$t/SHASUMS256.txt" | head -1)"
  [ -n "$file" ] || { rm -rf "$t"; say "no linux-x64 build in SHASUMS256.txt"; return 1; }
  if [ -x /opt/node/bin/node ] && [ "$(/opt/node/bin/node --version)" = "$(echo "$file" | sed -E 's/^node-(v[0-9.]+)-.*/\1/')" ]; then
    rm -rf "$t"; return 0
  fi
  curl -fsSL --retry 3 -o "$t/$file" "$base/$file"
  sum="$(awk -v f="$file" '$2 == f {print $1}' "$t/SHASUMS256.txt")"
  [ "$(sha256sum "$t/$file" | cut -d' ' -f1)" = "$sum" ] || { rm -rf "$t"; say "Node.js hash mismatch"; return 1; }
  rm -rf /opt/node.new && mkdir -p /opt/node.new
  tar -xJf "$t/$file" -C /opt/node.new --strip-components=1
  rm -rf /opt/node && mv /opt/node.new /opt/node
  rm -rf "$t"
  say "Node.js $(/opt/node/bin/node --version) installed"
}

write_app() {
  install -d -o nextjs -g nextjs -m 755 "$APP" "$APP/app" "$APP/app/api" "$APP/app/api/health"
  cat > "$APP/package.json" <<'JSON'
{
  "name": "web4",
  "private": true,
  "scripts": {
    "build": "next build",
    "start": "next start -H 0.0.0.0 -p 3000"
  }
}
JSON
  cat > "$APP/app/layout.js" <<'JS'
export const metadata = { title: "web4 - Next.js" };
export default function RootLayout({ children }) {
  return (
    <html lang="en">
      <body style={{ fontFamily: "system-ui, sans-serif", margin: "3rem auto", maxWidth: 720, color: "#141414" }}>
        {children}
      </body>
    </html>
  );
}
JS
  cat > "$APP/app/page.js" <<'JS'
import { cookies, headers } from "next/headers";

export const dynamic = "force-dynamic";

// A server action: the form posts to the server through React Server Components.
async function remember(formData) {
  "use server";
  const name = String(formData.get("name") || "").slice(0, 40);
  (await cookies()).set("name", name, { httpOnly: true, sameSite: "lax" });
}

export default async function Page() {
  const name = (await cookies()).get("name")?.value || "guest";
  const ua = (await headers()).get("user-agent") || "";
  return (
    <main>
      <h1>web4 - Next.js</h1>
      <p>Hello, {name}. Rendered on the server at {new Date().toISOString()}.</p>
      <form action={remember}>
        <input name="name" placeholder="your name" maxLength={40} />
        <button type="submit">Remember me</button>
      </form>
      <p style={{ color: "#666", fontSize: 13 }}>{ua.slice(0, 120)}</p>
    </main>
  );
}
JS
  cat > "$APP/app/api/health/route.js" <<'JS'
export const dynamic = "force-dynamic";
export async function GET() {
  return Response.json({ ok: true, time: new Date().toISOString() });
}
JS
  chown -R nextjs:nextjs "$APP"
}

build_app() {
  (cd "$APP" && asapp npm install --no-audit --no-fund next@latest react@latest react-dom@latest)
  (cd "$APP" && asapp npm run build)
}

install_nextjs() {
  exec >>/var/log/web-install.log 2>&1
  say "nextjs install attempt"
  apt-get update
  apt-get install -y xz-utils
  id nextjs >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/nextjs --shell /usr/sbin/nologin nextjs
  install_node
  write_app
  build_app
  cat > /etc/systemd/system/web4.service <<'UNIT'
[Unit]
Description=web4 Next.js app
After=network-online.target

[Service]
User=nextjs
WorkingDirectory=/opt/webapp
Environment=NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PATH=/opt/node/bin:/usr/bin:/bin
ExecStart=/opt/node/bin/npm run start
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectSystem=full
ProtectHome=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable web4
  systemctl restart web4
  touch /var/lib/web-target/installed
  say "nextjs installed"
}

update_nextjs() {
  exec >>/var/log/web-update.log 2>&1
  say "nextjs update"
  install_node
  build_app
  systemctl restart web4
}

case "${1:-}" in
  install) install_nextjs ;;
  update) update_nextjs ;;
  *) echo "usage: web-role install|update" >&2; exit 2 ;;
esac
