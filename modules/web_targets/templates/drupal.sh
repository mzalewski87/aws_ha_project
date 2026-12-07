#!/bin/bash
# web-role (drupal, web2): Drupal (composer recommended-project + Drush) on Apache + mod_php
# + MariaDB. Core updates weekly (composer + drush updatedb). Admin credentials are generated
# here: /root/web-credentials.
# Usage: web-role install | update
set -euo pipefail
. /etc/web-target/env
export DEBIAN_FRONTEND=noninteractive
say() { echo "[$(date -Is)] $*"; }
D=/var/www/drupal
asweb() { sudo -u www-data -H env COMPOSER_HOME=/var/www/.composer COMPOSER_NO_INTERACTION=1 "$@"; }

install_drupal() {
  exec >>/var/log/web-install.log 2>&1
  say "drupal install attempt"
  apt-get update
  apt-get install -y apache2 libapache2-mod-php mariadb-server composer unzip git php-mysql php-gd \
    php-xml php-mbstring php-curl php-zip php-intl php-apcu

  [ -s /root/.web-db ] || (umask 077; openssl rand -hex 16 > /root/.web-db)
  local dbpw; dbpw="$(cat /root/.web-db)"
  mysql -e "CREATE DATABASE IF NOT EXISTS drupal CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci; CREATE USER IF NOT EXISTS 'drupal'@'localhost' IDENTIFIED BY '$dbpw'; ALTER USER 'drupal'@'localhost' IDENTIFIED BY '$dbpw'; GRANT ALL ON drupal.* TO 'drupal'@'localhost'; FLUSH PRIVILEGES;"

  install -d -o www-data -g www-data -m 755 /var/www/.composer
  if [ ! -f "$D/composer.json" ]; then
    rm -rf "$D"
    install -d -o www-data -g www-data -m 755 "$D"
    asweb composer create-project drupal/recommended-project "$D"
  fi
  [ -x "$D/vendor/bin/drush" ] || (cd "$D" && asweb composer require drush/drush)

  if ! (cd "$D" && asweb vendor/bin/drush status --field=bootstrap 2>/dev/null | grep -q Successful); then
    local apw; apw="$(openssl rand -base64 18 | tr -d '/+=')"
    (cd "$D" && asweb vendor/bin/drush site:install standard -y \
      --db-url="mysql://drupal:$dbpw@localhost/drupal" --site-name="web2 - Drupal" \
      --account-name=labadmin --account-pass="$apw" --account-mail="admin@web2.$ZONE" \
      --site-mail="admin@web2.$ZONE")
    (umask 077; printf 'Drupal https://web2.%s/user/login  user labadmin  password %s\n' "$ZONE" "$apw" >> /root/web-credentials)
  fi
  if ! grep -q 'web_targets: behind the nginx edge' "$D/web/sites/default/settings.php"; then
    # Behind the edge: trust its X-Forwarded-* headers, and answer only for our own host name.
    local s="$D/web/sites/default/settings.php" z ip
    z="$(printf '%s' "$ZONE" | sed 's/\./\\./g')"; ip="$(printf '%s' "$WEB2_IP" | sed 's/\./\\./g')"
    chmod u+w "$s" "$D/web/sites/default"
    cat >> "$s" <<PHP

// web_targets: behind the nginx edge
\$settings['reverse_proxy'] = TRUE;
\$settings['reverse_proxy_addresses'] = ['$EDGE_IP'];
\$settings['trusted_host_patterns'] = ['^web2\\.$z\$', '^$ip\$'];
PHP
    chmod 444 "$s"; chmod 555 "$D/web/sites/default"
  fi

  cat > /etc/apache2/sites-available/drupal.conf <<APACHE
<VirtualHost *:80>
  DocumentRoot $D/web
  ServerSignature Off
  RemoteIPHeader X-Forwarded-For
  RemoteIPInternalProxy $EDGE_IP
  <Directory $D/web>
    AllowOverride All
    Require all granted
  </Directory>
  ErrorLog \${APACHE_LOG_DIR}/drupal-error.log
  CustomLog \${APACHE_LOG_DIR}/drupal-access.log combined
</VirtualHost>
APACHE
  a2enmod -q rewrite remoteip
  a2dissite -q 000-default
  a2ensite -q drupal
  echo "ServerTokens Prod" > /etc/apache2/conf-available/web-target.conf
  a2enconf -q web-target
  apache2ctl configtest
  systemctl enable apache2 mariadb
  systemctl restart apache2
  touch /var/lib/web-target/installed
  say "drupal installed"
}

update_drupal() {
  exec >>/var/log/web-update.log 2>&1
  say "drupal update"
  cd "$D"
  asweb composer update "drupal/core-*" drush/drush --with-all-dependencies
  asweb vendor/bin/drush updatedb -y
  asweb vendor/bin/drush cache:rebuild
}

case "${1:-}" in
  install) install_drupal ;;
  update) update_drupal ;;
  *) echo "usage: web-role install|update" >&2; exit 2 ;;
esac
