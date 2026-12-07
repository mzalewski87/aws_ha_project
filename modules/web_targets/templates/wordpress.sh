#!/bin/bash
# web-role (wordpress, web1): WordPress on nginx + PHP-FPM + MariaDB, with two of the most
# installed plugins (Contact Form 7, Elementor). Core, plugins and themes auto-update.
# Admin credentials are generated here: /root/web-credentials.
# Usage: web-role install | update
set -euo pipefail
. /etc/web-target/env
export DEBIAN_FRONTEND=noninteractive
say() { echo "[$(date -Is)] $*"; }
WP=/var/www/wordpress
wpcli() { sudo -u www-data -H /usr/local/bin/wp --path="$WP" "$@"; }

install_wp() {
  exec >>/var/log/web-install.log 2>&1
  say "wordpress install attempt"
  apt-get update
  apt-get install -y nginx mariadb-server php-fpm php-mysql php-curl php-gd php-intl php-mbstring \
    php-xml php-zip php-imagick unzip
  local phpv
  phpv="$(php -r 'echo PHP_MAJOR_VERSION.".".PHP_MINOR_VERSION;')"

  # WP-CLI, verified against its published SHA-512.
  if [ ! -x /usr/local/bin/wp ]; then
    local t; t="$(mktemp -d)"
    curl -fsSL --retry 3 -o "$t/wp" https://raw.githubusercontent.com/wp-cli/builds/gh-pages/phar/wp-cli.phar
    curl -fsSL --retry 3 -o "$t/wp.sha512" https://raw.githubusercontent.com/wp-cli/builds/gh-pages/phar/wp-cli.phar.sha512
    [ "$(sha512sum "$t/wp" | cut -d' ' -f1)" = "$(tr -d ' \n' < "$t/wp.sha512")" ] || { say "wp-cli hash mismatch"; exit 1; }
    install -m 755 "$t/wp" /usr/local/bin/wp
    rm -rf "$t"
  fi

  # Database with a generated password.
  [ -s /root/.web-db ] || (umask 077; openssl rand -hex 16 > /root/.web-db)
  local dbpw; dbpw="$(cat /root/.web-db)"
  mysql -e "CREATE DATABASE IF NOT EXISTS wordpress; CREATE USER IF NOT EXISTS 'wp'@'localhost' IDENTIFIED BY '$dbpw'; ALTER USER 'wp'@'localhost' IDENTIFIED BY '$dbpw'; GRANT ALL ON wordpress.* TO 'wp'@'localhost'; FLUSH PRIVILEGES;"

  install -d -o www-data -g www-data -m 755 "$WP" /var/www/.wp-cli
  if [ ! -f "$WP/wp-load.php" ]; then
    wpcli core download --locale=en_US
  fi
  if [ ! -f "$WP/wp-config.php" ]; then
    # Behind the edge the request arrives as plain HTTP; honour the edge's X-Forwarded-Proto
    # so WordPress builds https:// links and admin cookies.
    wpcli config create --dbname=wordpress --dbuser=wp --dbpass="$dbpw" --dbhost=localhost --extra-php <<'PHP'
if (isset($_SERVER['HTTP_X_FORWARDED_PROTO']) && $_SERVER['HTTP_X_FORWARDED_PROTO'] === 'https') {
  $_SERVER['HTTPS'] = 'on';
}
define('WP_AUTO_UPDATE_CORE', true);
define('DISALLOW_FILE_EDIT', true);
PHP
  fi
  if ! wpcli core is-installed; then
    local apw; apw="$(openssl rand -base64 18 | tr -d '/+=')"
    wpcli core install --url="https://web1.$ZONE" --title="web1 - WordPress" --admin_user=labadmin \
      --admin_password="$apw" --admin_email="admin@web1.$ZONE" --skip-email
    (umask 077; printf 'WordPress https://web1.%s/wp-admin/  user labadmin  password %s\n' "$ZONE" "$apw" >> /root/web-credentials)
  fi
  wpcli plugin install contact-form-7 elementor --activate
  wpcli plugin auto-updates enable --all
  wpcli theme auto-updates enable --all

  cat > /etc/nginx/sites-available/wordpress <<NGX
server {
  listen 80 default_server;
  root $WP;
  index index.php;
  # Real client address from the edge (the firewall does no source NAT).
  set_real_ip_from $EDGE_IP;
  real_ip_header X-Forwarded-For;
  client_max_body_size 64m;
  server_tokens off;
  location / { try_files \$uri \$uri/ /index.php?\$args; }
  location ~ \.php\$ {
    include snippets/fastcgi-php.conf;
    fastcgi_pass unix:/run/php/php$phpv-fpm.sock;
  }
  location ~ /\.(ht|git) { deny all; }
}
NGX
  rm -f /etc/nginx/sites-enabled/default
  ln -sf /etc/nginx/sites-available/wordpress /etc/nginx/sites-enabled/wordpress
  sed -i 's/^upload_max_filesize.*/upload_max_filesize = 64M/; s/^post_max_size.*/post_max_size = 64M/' "/etc/php/$phpv/fpm/php.ini"
  nginx -t
  systemctl enable nginx mariadb "php$phpv-fpm"
  systemctl restart "php$phpv-fpm" nginx
  touch /var/lib/web-target/installed
  say "wordpress installed"
}

update_wp() {
  exec >>/var/log/web-update.log 2>&1
  say "wordpress update"
  /usr/local/bin/wp cli update --yes --allow-root || true
  wpcli core update
  wpcli core update-db
  wpcli plugin update --all
  wpcli theme update --all
  wpcli language core update || true
}

case "${1:-}" in
  install) install_wp ;;
  update) update_wp ;;
  *) echo "usage: web-role install|update" >&2; exit 2 ;;
esac
