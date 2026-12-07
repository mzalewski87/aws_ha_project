#!/usr/bin/env bash
###############################################################################
# panel-threatvault-key.sh — put the organisation's Threat Vault API key into the admin panel's
# secret (path B, optional FVP demo: root panel_fvp_demo = true).
#
# A firewall only logs the Cloud Report ID of an Advanced Threat Prevention / FVP detection; the
# report itself is only available from the Threat Vault API (PANW "View Advanced Threat
# Prevention Report"). The panel fetches it with this key. Terraform creates the secret EMPTY,
# so the key never reaches Terraform state, tfvars or the repo.
#
# The key: Customer Support Portal > Assets > API Key Management > Threat Vault API (Super User
# account; needs an active (Advanced) Threat Prevention subscription; one key per organisation,
# rate-limited per key — pan.dev/cdss/docs/authentication).
#
# Required env (values never committed; e.g. from ~/.config/aws_ha_scm/secrets.env):
#   AWS_REGION              region of the panel (Region A)
#   THREAT_VAULT_API_KEY    the key
#   PANEL_TV_SECRET         root output panel_threatvault_secret
#
# Usage: panel-threatvault-key.sh [set|status]     (default: set)
#   set     store the key (a new secret version); the panel picks it up within 5 minutes
#   status  say whether the secret has a value (never prints it)
###############################################################################
set -euo pipefail
MODE="${1:-set}"
REGION="${AWS_REGION:?AWS_REGION required}"
SECRET="${PANEL_TV_SECRET:?PANEL_TV_SECRET required (terraform output -raw panel_threatvault_secret)}"
say() { echo "[threatvault] $*"; }

case "$MODE" in
  status)
    if aws secretsmanager describe-secret --region "$REGION" --secret-id "$SECRET" \
         --query 'VersionIdsToStages' --output json | grep -q AWSCURRENT; then
      say "$SECRET has a value"
    else
      say "$SECRET exists but has no value yet"
    fi ;;
  set)
    KEY="${THREAT_VAULT_API_KEY:?THREAT_VAULT_API_KEY required}"
    [ "${#KEY}" -ge 20 ] || { say "THREAT_VAULT_API_KEY looks too short" >&2; exit 1; }
    # Through a private temp file, not argv: a command-line argument is visible in `ps`.
    TMP="$(mktemp)"; trap 'rm -f "$TMP"' EXIT; chmod 600 "$TMP"
    printf '%s' "$KEY" > "$TMP"
    aws secretsmanager put-secret-value --region "$REGION" --secret-id "$SECRET" \
      --secret-string "file://$TMP" --query 'VersionId' --output text >/dev/null
    say "key stored in $SECRET (the panel re-reads it within 5 minutes)" ;;
  *) echo "usage: $0 [set|status]" >&2; exit 2 ;;
esac
