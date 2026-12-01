#!/usr/bin/env bash
###############################################################################
# scm-ssl-decrypt.sh — SSL Forward Proxy certificates for path B (Strata Cloud
# Manager). Path A's setup-ssl-decrypt.sh talks to Panorama; this is its SCM
# counterpart. It does NOT create a decryption rule (phase2-scm-config/saas.tf
# does), so running it decrypts nothing on its own.
#
# The scm Terraform provider (1.0.x) has no certificate resource and no
# "forward trust" setting. The SCM config API has both:
#   POST /config/identity/v1/certificates:import    (PEM cert + encrypted key)
#   GET/POST/PUT /config/security/v1/ssl-decryption-settings
#                (forward_trust_certificate.rsa / forward_untrust_certificate.rsa)
# Out of the box the tenant pushes its predefined Forward-Trust-CA /
# Forward-UnTrust-CA to the firewalls but marks NEITHER as forward trust/untrust
# (seen live), so decryption has nothing to sign with until `settings` runs.
#
# forward-TRUST  = a subordinate CA signed by the AD CS issuing CA (template
#                  SubCA), so every client that trusts the lab root trusts the
#                  certificates the firewall mints. Unlike path A, the key is
#                  generated HERE and uploaded: the public SCM API has no CSR
#                  flow (POST /certificates must be signed by a CA already in
#                  SCM). The key is encrypted with a one-time passphrase for
#                  the upload and the local copy is deleted afterwards. SCM then
#                  pushes the same CA to both HA peers.
# forward-UNTRUST= the tenant's predefined Forward-UnTrust-CA, which nobody
#                  trusts: a server with a bad certificate still gives the user
#                  a warning instead of being laundered into a trusted one.
#
# The SubCA template does not allow the CA host's computer account (SYSTEM) to
# enroll ("Access is denied" in certutil -CATemplates), so the request is
# submitted as the domain admin through a one-shot scheduled task, as in
# setup-pki.sh. That password travels in the RunCommand text and stays in the
# SSM command history for its retention period (lab-only account).
#
# Modes:
#   export-ca DIR  write the PUBLIC root and issuing CA certificates (DER .cer)
#                  for clients: Root -> Cert:\LocalMachine\Root,
#                  Issuing -> Cert:\LocalMachine\CA
#   sign-import    key + CSR locally, AD CS signs it as SubCA, import into SCM
#   settings       mark forward trust / untrust for the folder
#   status         show the certificate and the folder's decryption settings
#   remove         clear the folder's forward trust/untrust and delete the cert
# A config push (scripts/scm-push.sh) is needed for the firewalls to see any of it.
#
# Env (values never committed; source ~/.config/aws_ha_scm/secrets.env first):
#   SCM_TSG_ID SCM_CLIENT_ID SCM_CLIENT_SECRET   (scm-lib.sh)
#   AWS_REGION
#   SUB_CA_ID        issuing CA instance (export-ca, sign-import)
#   DOMAIN_ADMIN DOMAIN_PASSWORD                 (sign-import; DEPLOYMENT-SCM.md B6)
# Optional: SCM_FOLDER (AWS-HA-Transit) FORWARD_TRUST_NAME (lab-fwd-trust-ca)
#   FORWARD_TRUST_CN FORWARD_UNTRUST_NAME (Forward-UnTrust-CA) DOMAIN (panw.labs)
#   CA_ROOT_CN (PANW Lab Root CA) SUB_CA_CN (PANW Lab Issuing CA)
###############################################################################
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=scm-lib.sh
. "$HERE/scm-lib.sh"

MODE="${1:-status}"
FOLDER="${SCM_FOLDER:-AWS-HA-Transit}"
FT_NAME="${FORWARD_TRUST_NAME:-lab-fwd-trust-ca}"
FT_CN="${FORWARD_TRUST_CN:-PANW Lab NGFW Forward Trust CA}"
FU_NAME="${FORWARD_UNTRUST_NAME:-Forward-UnTrust-CA}"
DOMAIN="${DOMAIN:-panw.labs}"
ROOT_CN="${CA_ROOT_CN:-PANW Lab Root CA}"
SUB_CN="${SUB_CA_CN:-PANW Lab Issuing CA}"
REGION="${AWS_REGION:-eu-central-1}"
POLL_MAX="${POLL_MAX:-900}"
for v in "$FT_NAME" "$FT_CN" "$FU_NAME" "$ROOT_CN" "$SUB_CN"; do
  [[ "$v" =~ ^[A-Za-z0-9._\ -]{1,63}$ ]] || scm_die "invalid name: $v"
done
FOLDER_Q="$(scm_urlenc "$FOLDER")"

# run_ps INSTANCE POWERSHELL LABEL -> stdout of the script; fails loudly.
run_ps() {
  local inst="$1" ps="$2" label="$3" pfile cid status out
  pfile="$(umask 077; mktemp "${TMPDIR:-/tmp}/ssl-params.XXXXXX")"
  printf '%s' "$ps" | jq -R -s '{commands: (rtrimstr("\n") | split("\n"))}' > "$pfile"
  cid="$(aws ssm send-command --region "$REGION" --instance-ids "$inst" \
        --document-name AWS-RunPowerShellScript --parameters "file://${pfile}" \
        --timeout-seconds 600 --query 'Command.CommandId' --output text)" \
    || { rm -f "$pfile"; scm_die "send-command failed ($label)"; }
  rm -f "$pfile"
  local deadline=$(( $(date +%s) + POLL_MAX ))
  while :; do
    status="$(aws ssm get-command-invocation --region "$REGION" --command-id "$cid" \
              --instance-id "$inst" --query Status --output text 2>/dev/null || echo Pending)"
    case "$status" in Success|Failed|TimedOut|Cancelled) break ;; esac
    [ "$(date +%s)" -lt "$deadline" ] || scm_die "$label still running after ${POLL_MAX}s (command $cid)"
    sleep 5
  done
  out="$(aws ssm get-command-invocation --region "$REGION" --command-id "$cid" --instance-id "$inst" \
        --query StandardOutputContent --output text 2>/dev/null || true)"
  if [ "$status" != "Success" ]; then
    printf '%s\n' "$out" >&2
    aws ssm get-command-invocation --region "$REGION" --command-id "$cid" --instance-id "$inst" \
      --query StandardErrorContent --output text >&2 2>/dev/null || true
    scm_die "$label: $status"
  fi
  printf '%s' "$out"
}

# run_ps_admin POWERSHELL LABEL -> runs POWERSHELL on the issuing CA as the domain admin
# (scheduled task) and prints what it wrote to $LOG.
run_ps_admin() {
  local body_b64 da dp
  : "${DOMAIN_ADMIN:?DOMAIN_ADMIN required}" "${DOMAIN_PASSWORD:?DOMAIN_PASSWORD required}"
  da="${DOMAIN_ADMIN//\'/\'\'}"; dp="${DOMAIN_PASSWORD//\'/\'\'}"
  body_b64="$(printf '%s' "$1" | base64 | tr -d '\n')"
  run_ps "$SUB_CA_ID" "\$ErrorActionPreference='Stop'
\$log = 'C:\\Windows\\Temp\\scm-ssl-step.log'
\$ps1 = 'C:\\Windows\\Temp\\scm-ssl-step.ps1'
Remove-Item \$log -ErrorAction SilentlyContinue
Set-Content -Path \$ps1 -Encoding UTF8 -Value ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('${body_b64}')))
\$a = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument ('-NoProfile -ExecutionPolicy Bypass -File ' + \$ps1)
Register-ScheduledTask -TaskName 'scm-ssl-step' -Action \$a -User '${da}@${DOMAIN}' -Password '${dp}' -RunLevel Highest -Force | Out-Null
Start-ScheduledTask -TaskName 'scm-ssl-step'
\$deadline = (Get-Date).AddMinutes(10)
Start-Sleep -Seconds 5
do { Start-Sleep -Seconds 3; \$t = Get-ScheduledTask -TaskName 'scm-ssl-step' } while (\$t.State -eq 'Running' -and (Get-Date) -lt \$deadline)
Unregister-ScheduledTask -TaskName 'scm-ssl-step' -Confirm:\$false
Remove-Item \$ps1 -ErrorAction SilentlyContinue
if (Test-Path \$log) { Get-Content \$log -Raw; Remove-Item \$log } else { 'ERR=the task wrote no log' }" "$2"
}

cert_id() {  # name -> uuid of the certificate defined IN the folder (not inherited)
  scm_api GET "/config/identity/v1/certificates?folder=${FOLDER_Q}&name=$(scm_urlenc "$1")" \
    | jq -r --arg f "$FOLDER" --arg n "$1" '[.data[]? | select(.name==$n and .folder==$f)][0].id // empty'
}

settings_get() {  # the folder's own ssl-decryption-settings object (or empty)
  scm_api GET "/config/security/v1/ssl-decryption-settings?folder=${FOLDER_Q}" \
    | jq -c --arg f "$FOLDER" '[.data[]? | select(.folder==$f)][0] // empty'
}

case "$MODE" in
export-ca)
  : "${SUB_CA_ID:?SUB_CA_ID required}"
  DIR="${2:?usage: export-ca DIR}"
  mkdir -p "$DIR"
  out="$(run_ps "$SUB_CA_ID" "\$ErrorActionPreference='Stop'
foreach (\$p in @(@('root','Cert:\\LocalMachine\\Root','${ROOT_CN}'), @('issuing','Cert:\\LocalMachine\\My','${SUB_CN}'))) {
  \$c = Get-ChildItem \$p[1] | Where-Object { \$_.GetNameInfo('SimpleName', \$false) -eq \$p[2] } | Sort-Object NotAfter -Descending | Select-Object -First 1
  if (-not \$c) { Write-Error ('not found: ' + \$p[2]); exit 1 }
  'CERT|' + \$p[0] + '|' + [Convert]::ToBase64String(\$c.RawData)
}" "export CA certificates")"
  while IFS='|' read -r tag kind b64; do
    [ "$tag" = "CERT" ] || continue
    printf '%s' "$b64" | tr -d '\r' | base64 -d > "$DIR/lab-$kind-ca.cer"
    scm_log "$DIR/lab-$kind-ca.cer: $(openssl x509 -inform DER -in "$DIR/lab-$kind-ca.cer" -noout -subject -enddate | tr '\n' ' ')"
  done <<<"$out"
  [ -s "$DIR/lab-root-ca.cer" ] && [ -s "$DIR/lab-issuing-ca.cer" ] || scm_die "export incomplete"
  ;;

sign-import)
  : "${SUB_CA_ID:?SUB_CA_ID required}"
  [ -z "$(cert_id "$FT_NAME")" ] || scm_die "$FT_NAME already exists in folder $FOLDER (run remove first)"
  W="$(umask 077; mktemp -d "${TMPDIR:-/tmp}/ssl-fwd.XXXXXX")"
  trap 'rm -rf "$W"' EXIT
  openssl req -new -newkey rsa:2048 -nodes -keyout "$W/key.pem" -out "$W/req.csr" -subj "/CN=${FT_CN}" \
    -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign,digitalSignature" 2>/dev/null
  scm_log "CSR generated locally (key never leaves $W except encrypted for the SCM upload)"
  csr_b64="$(base64 < "$W/req.csr" | tr -d '\n')"
  # Runs as the domain admin on the issuing CA. Writes CERT=<b64 DER> or ERR=<text> to the log.
  res="$(run_ps_admin "\$log = 'C:\\Windows\\Temp\\scm-ssl-step.log'
try {
  \$req = 'C:\\Windows\\Temp\\scm-fwd.req'; \$cer = 'C:\\Windows\\Temp\\scm-fwd.cer'
  Remove-Item \$cer, (\$cer -replace '\\.cer\$','.rsp') -ErrorAction SilentlyContinue
  [IO.File]::WriteAllBytes(\$req, [Convert]::FromBase64String('${csr_b64}'))
  \$ca = (Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Services\\CertSvc\\Configuration').Active
  \$out = certreq -q -config (\$env:COMPUTERNAME + '\\' + \$ca) -submit -attrib 'CertificateTemplate:SubCA' \$req \$cer 2>&1 | Out-String
  if (Test-Path \$cer) { 'CERT=' + [Convert]::ToBase64String([IO.File]::ReadAllBytes(\$cer)) | Out-File \$log -Encoding ascii }
  else { 'ERR=' + (whoami) + ': ' + \$out | Out-File \$log -Encoding ascii }
  Remove-Item \$req, \$cer -ErrorAction SilentlyContinue
} catch { 'ERR=' + \$_ | Out-File \$log -Encoding ascii }" "sign the forward-trust CSR (SubCA)")"
  res="$(printf '%s' "$res" | tr -d '\r\n ')"
  case "$res" in CERT=*) ;; *) scm_die "AD CS did not issue the certificate: $res" ;; esac
  # certreq writes the certificate as Base64 PEM (with BEGIN/END lines), not DER.
  printf '%s' "${res#CERT=}" | base64 -d > "$W/cert.raw"
  if grep -q 'BEGIN CERTIFICATE' "$W/cert.raw"; then
    openssl x509 -in "$W/cert.raw" -out "$W/cert.pem"
  else
    openssl x509 -inform DER -in "$W/cert.raw" -out "$W/cert.pem"
  fi
  scm_log "issued: $(openssl x509 -in "$W/cert.pem" -noout -subject -issuer -enddate | tr '\n' ' ')"
  openssl x509 -in "$W/cert.pem" -noout -ext basicConstraints | grep -q 'CA:TRUE' \
    || scm_die "issued certificate is not a CA (basicConstraints) — PAN-OS cannot re-sign with it"
  [ "$(openssl x509 -in "$W/cert.pem" -noout -pubkey | openssl sha256)" = "$(openssl pkey -in "$W/key.pem" -pubout | openssl sha256)" ] \
    || scm_die "issued certificate does not match the local key"
  pp="$(openssl rand -hex 15)"   # SCM: passphrase at most 31 characters
  openssl rsa -in "$W/key.pem" -aes256 -traditional -passout "pass:$pp" -out "$W/key.enc.pem" 2>/dev/null
  rm -f "$W/key.pem"
  body="$(jq -n --arg n "$FT_NAME" --arg f "$FOLDER" --arg c "$(base64 < "$W/cert.pem" | tr -d '\n')" \
                --arg k "$(base64 < "$W/key.enc.pem" | tr -d '\n')" --arg p "$pp" \
          '{name:$n, folder:$f, format:"pem", certificate_file:$c, key_file:$k, passphrase:$p}')"
  # A rejected import can still leave the certificate behind WITHOUT its key (seen live: HTTP 400
  # on the passphrase, object created anyway). Remove that half-object so a re-run starts clean.
  if ! scm_api POST "/config/identity/v1/certificates:import" "$body" >/dev/null; then
    unset body pp
    id="$(cert_id "$FT_NAME")"
    [ -z "$id" ] || { scm_api DELETE "/config/identity/v1/certificates/$id" >/dev/null; scm_log "removed the key-less leftover $FT_NAME"; }
    scm_die "certificate import failed"
  fi
  unset body pp
  id="$(cert_id "$FT_NAME")"; [ -n "$id" ] || scm_die "import reported success but $FT_NAME is not in folder $FOLDER"
  scm_log "imported $FT_NAME into folder $FOLDER (id $id); local key material deleted"
  ;;

settings)
  [ -n "$(cert_id "$FT_NAME")" ] || scm_die "$FT_NAME is not in folder $FOLDER (run sign-import first)"
  cur="$(settings_get)"
  base="$cur"; [ -n "$base" ] || base='{}'
  sd="$(jq -c --arg t "$FT_NAME" --arg u "$FU_NAME" \
        '(.ssl_decrypt // {}) + {forward_trust_certificate:{rsa:$t}, forward_untrust_certificate:{rsa:$u}}' <<<"$base")"
  if [ -n "$cur" ]; then
    scm_api PUT "/config/security/v1/ssl-decryption-settings" \
      "$(jq -nc --arg f "$FOLDER" --argjson s "$sd" '{folder:$f, ssl_decrypt:$s}')" >/dev/null
  else
    scm_api POST "/config/security/v1/ssl-decryption-settings" \
      "$(jq -nc --arg f "$FOLDER" --argjson s "$sd" '$s + {folder:$f}')" >/dev/null
  fi
  now="$(settings_get)"
  [ "$(jq -r '.ssl_decrypt.forward_trust_certificate.rsa // empty' <<<"$now")" = "$FT_NAME" ] \
    && [ "$(jq -r '.ssl_decrypt.forward_untrust_certificate.rsa // empty' <<<"$now")" = "$FU_NAME" ] \
    || scm_die "settings not stored as expected: $now"
  scm_log "folder $FOLDER: forward trust = $FT_NAME, forward untrust = $FU_NAME (push to apply)"
  ;;

status)
  id="$(cert_id "$FT_NAME")"
  if [ -n "$id" ]; then
    scm_api GET "/config/identity/v1/certificates/$id" \
      | jq -r '"certificate: \(.name)  cn=\(.common_name // "-")  issuer=\(.issuer // "-")  expires=\(.not_valid_after // .expiry_epoch // "-")"'
  else
    echo "certificate: $FT_NAME not in folder $FOLDER"
  fi
  echo "ssl-decryption-settings (folder $FOLDER and inherited):"
  scm_api GET "/config/security/v1/ssl-decryption-settings?folder=${FOLDER_Q}" \
    | jq -c '.data[]? | {folder, forward_trust: .ssl_decrypt.forward_trust_certificate, forward_untrust: .ssl_decrypt.forward_untrust_certificate}'
  ;;

remove)
  cur="$(settings_get)"
  if [ -n "$cur" ]; then
    sd="$(jq -c '(.ssl_decrypt // {}) | del(.forward_trust_certificate, .forward_untrust_certificate)' <<<"$cur")"
    scm_api PUT "/config/security/v1/ssl-decryption-settings" \
      "$(jq -nc --arg f "$FOLDER" --argjson s "$sd" '{folder:$f, ssl_decrypt:$s}')" >/dev/null
    scm_log "folder $FOLDER: forward trust/untrust cleared"
  fi
  id="$(cert_id "$FT_NAME")"
  [ -z "$id" ] || { scm_api DELETE "/config/identity/v1/certificates/$id" >/dev/null; scm_log "deleted $FT_NAME"; }
  ;;

*) scm_die "unknown mode: $MODE (export-ca DIR | sign-import | settings | status | remove)" ;;
esac
