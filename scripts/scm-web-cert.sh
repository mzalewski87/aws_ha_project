#!/usr/bin/env bash
###############################################################################
# scm-web-cert.sh — import the zone's Let's Encrypt wildcard into the SCM folder for SSL Inbound
# Inspection of the web targets (path B, phase2-scm-config web.tf, web_decryption_enabled).
#
# Inbound inspection decrypts with the SERVER's own certificate and key, so the firewalls need
# the same wildcard the web edge serves. The scm provider has no certificate resource; the SCM
# config API imports one (POST /config/identity/v1/certificates:import, the call
# scm-ssl-decrypt.sh uses). The key is encrypted with a one-time passphrase for the upload
# (SCM accepts at most 31 characters) and the local copies are deleted afterwards.
# The full chain (leaf + Let's Encrypt intermediate) is imported, as PANW asks for TLS 1.2
# inbound inspection; if SCM refuses a multi-certificate file, the leaf alone is imported.
#
# Renewal: the root re-issues the certificate when it nears expiry (terraform apply). Import
# the new one under a NEW name (WEB_CERT_NAME=web-le-2 ... import), set web_cert_name in
# phase2-scm-config, apply, push, then `remove` the old name. A certificate referenced by a
# decryption rule cannot be deleted.
#
# Env (values never committed; source ~/.config/aws_ha_scm/secrets.env first):
#   SCM_TSG_ID SCM_CLIENT_ID SCM_CLIENT_SECRET   (scm-lib.sh)
# Optional: SCM_FOLDER (AWS-HA-Transit), WEB_CERT_NAME (web-le)
#
# Usage: scm-web-cert.sh [import|status|remove]   (default: status)
# A config push (scripts/scm-push.sh) is needed for the firewalls to receive it.
###############################################################################
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=scm-lib.sh
. "$HERE/scm-lib.sh"

MODE="${1:-status}"
FOLDER="${SCM_FOLDER:-AWS-HA-Transit}"
FOLDER_Q="$(scm_urlenc "$FOLDER")"
NAME="${WEB_CERT_NAME:-web-le}"
[[ "$NAME" =~ ^[A-Za-z0-9._-]{1,31}$ ]] || scm_die "invalid WEB_CERT_NAME: $NAME"

cert_id() {  # name -> uuid of the certificate defined IN the folder (not inherited)
  scm_api GET "/config/identity/v1/certificates?folder=${FOLDER_Q}&name=$(scm_urlenc "$1")" \
    | jq -r --arg f "$FOLDER" --arg n "$1" '[.data[]? | select(.name==$n and .folder==$f)][0].id // empty'
}

case "$MODE" in
import)
  [ -z "$(cert_id "$NAME")" ] || scm_die "$NAME already exists in folder $FOLDER (renewal: import under a new WEB_CERT_NAME)"
  W="$(umask 077; mktemp -d "${TMPDIR:-/tmp}/web-cert.XXXXXX")"
  trap 'rm -rf "$W"' EXIT
  ( umask 077
    terraform -chdir="$HERE/.." output -raw custom_domain_cert_pem > "$W/chain.pem" 2>/dev/null || true
    terraform -chdir="$HERE/.." output -raw custom_domain_cert_key_pem > "$W/key.pem" 2>/dev/null || true )
  grep -q 'BEGIN CERTIFICATE' "$W/chain.pem" && grep -q 'PRIVATE KEY' "$W/key.pem" \
    || scm_die "no Let's Encrypt certificate in the root outputs (enable_custom_domain + custom_domain_cert_mode = letsencrypt, then apply)"
  openssl x509 -in "$W/chain.pem" -out "$W/leaf.pem"
  [ "$(openssl x509 -in "$W/leaf.pem" -noout -pubkey | openssl sha256)" = "$(openssl pkey -in "$W/key.pem" -pubout | openssl sha256)" ] \
    || scm_die "certificate and key in the root outputs do not match"
  scm_log "certificate: $(openssl x509 -in "$W/leaf.pem" -noout -subject -enddate | tr '\n' ' ')"
  pp="$(openssl rand -hex 15)"   # 30 characters; SCM refuses more than 31
  # Traditional encrypted PEM for RSA (the format scm-ssl-decrypt.sh imports successfully; the
  # acme provider issues RSA 2048 by default); PKCS#8 for anything else.
  openssl rsa -in "$W/key.pem" -aes256 -traditional -passout "pass:$pp" -out "$W/key.enc.pem" 2>/dev/null \
    || openssl pkey -in "$W/key.pem" -aes256 -passout "pass:$pp" -out "$W/key.enc.pem" 2>/dev/null
  rm -f "$W/key.pem"
  try_import() {  # $1 = certificate file
    local body
    body="$(jq -n --arg n "$NAME" --arg f "$FOLDER" --arg c "$(base64 < "$1" | tr -d '\n')" \
                  --arg k "$(base64 < "$W/key.enc.pem" | tr -d '\n')" --arg p "$pp" \
            '{name:$n, folder:$f, format:"pem", certificate_file:$c, key_file:$k, passphrase:$p}')"
    if scm_api POST "/config/identity/v1/certificates:import" "$body" >/dev/null; then return 0; fi
    # A rejected import can leave the certificate behind WITHOUT its key (seen live with
    # scm-ssl-decrypt.sh); remove the half-object so the next attempt starts clean.
    local id; id="$(cert_id "$NAME")"
    [ -z "$id" ] || { scm_api DELETE "/config/identity/v1/certificates/$id" >/dev/null; scm_log "removed a key-less leftover of $NAME"; }
    return 1
  }
  if try_import "$W/chain.pem"; then
    scm_log "imported $NAME (leaf + chain) into folder $FOLDER"
  elif try_import "$W/leaf.pem"; then
    scm_log "imported $NAME (leaf only: SCM refused the chain file) into folder $FOLDER"
  else
    unset pp; scm_die "certificate import failed"
  fi
  unset pp
  [ -n "$(cert_id "$NAME")" ] || scm_die "import reported success but $NAME is not in folder $FOLDER"
  scm_log "next: phase2-scm-config web_decryption_enabled = true (web_cert_name = \"$NAME\"), apply, scripts/scm-push.sh"
  ;;

status)
  id="$(cert_id "$NAME")"
  if [ -n "$id" ]; then
    scm_api GET "/config/identity/v1/certificates/$id" \
      | jq -r '"certificate: \(.name)  cn=\(.common_name // "-")  issuer=\(.issuer // "-")  expires=\(.not_valid_after // .expiry_epoch // "-")"'
  else
    echo "certificate: $NAME not in folder $FOLDER"
  fi
  ;;

remove)
  id="$(cert_id "$NAME")"
  [ -n "$id" ] || { scm_log "$NAME is not in folder $FOLDER"; exit 0; }
  scm_api DELETE "/config/identity/v1/certificates/$id" >/dev/null \
    || scm_die "delete refused (still referenced by decrypt-web-inbound? point web_cert_name elsewhere or disable it first)"
  scm_log "deleted $NAME"
  ;;

*) scm_die "unknown mode: $MODE (import | status | remove)" ;;
esac
