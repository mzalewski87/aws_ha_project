#!/usr/bin/env bash
###############################################################################
# web-floating-ip.sh — put the web targets' floating IP (.101 of the untrust subnet) on the
# ACTIVE firewall and bind the web EIP to it (path B, root enable_web_targets = true).
#
# Why a script: the active unit is decided at run time (the PAN-OS AWS HA plugin moves the
# secondary IPs and their EIPs on failover), and modules/firewall ignores changes to the ENI
# address lists on purpose, so Terraform cannot place an extra secondary IP on an existing
# pair. The active unit is the one whose untrust ENI holds the GlobalProtect floating IP
# (.100) — the same address the HA plugin keeps on the active unit.
#
# After a failover the plugin moves EVERY secondary IP of the untrust ENI, .101 included, with
# its EIP. That is the documented secondary-IP behaviour, but it was live-tested with .100
# only; `status` after a failover test shows whether .101 followed. If not, run `apply` again.
#
# Env: AWS_REGION (Region A); AWS credentials (e.g. AWS_PROFILE).
# Inputs come from the root output `web_targets` (run from anywhere; the root is found
# relative to this script).
#
# Usage: web-floating-ip.sh [apply|status]   (default: apply)
###############################################################################
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
MODE="${1:-apply}"
say() { echo "[web-ip] $*"; }
die() { echo "[web-ip] ERROR: $*" >&2; exit 1; }
command -v jq >/dev/null || die "jq is required"

OUT="$(terraform -chdir="$HERE/.." output -json web_targets 2>/dev/null || true)"
[ -n "$OUT" ] && [ "$OUT" != "null" ] || die "root output web_targets is empty (enable_web_targets = true, then apply)"
REGION="${AWS_REGION:-$(jq -r '.region' <<<"$OUT")}"
WEB_IP="$(jq -r '.floating_ip' <<<"$OUT")"
ANCHOR_IP="$(jq -r '.anchor_floating_ip' <<<"$OUT")"
ALLOC="$(jq -r '.eip_allocation_id' <<<"$OUT")"
PUBLIC="$(jq -r '.public_ip' <<<"$OUT")"
ENIS=()   # "<fw> <eni>" (no mapfile: macOS ships bash 3.2)
while IFS= read -r line; do ENIS+=("$line"); done < <(jq -r '.fw_untrust_eni_ids | to_entries[] | "\(.key) \(.value)"' <<<"$OUT")
[ "${#ENIS[@]}" -eq 2 ] || die "expected two firewall untrust ENIs, got ${#ENIS[@]}"

holder() {  # $1 = private IP -> "<fw> <eni>" of the untrust ENI that holds it, or empty
  local fw eni
  for line in "${ENIS[@]}"; do
    read -r fw eni <<<"$line"
    if aws ec2 describe-network-interfaces --region "$REGION" --network-interface-ids "$eni" \
         --query 'NetworkInterfaces[0].PrivateIpAddresses[].PrivateIpAddress' --output text | tr '\t' '\n' | grep -qx "$1"; then
      echo "$fw $eni"; return 0
    fi
  done
}

status() {
  local a w e
  a="$(holder "$ANCHOR_IP")"; w="$(holder "$WEB_IP")"
  e="$(aws ec2 describe-addresses --region "$REGION" --allocation-ids "$ALLOC" \
        --query 'Addresses[0].[NetworkInterfaceId,PrivateIpAddress]' --output text)"
  say "active unit (holds $ANCHOR_IP): ${a:-none}"
  say "$WEB_IP is on: ${w:-not assigned}"
  say "EIP $PUBLIC is bound to: $e"
  [ -n "$a" ] && [ "${a#* }" = "${w#* }" ] && [ "$e" = "${a#* }"$'\t'"$WEB_IP" ]
}

case "$MODE" in
  status)
    if status; then say "OK: $PUBLIC -> $WEB_IP on the active unit"; else say "NOT aligned (run: $0 apply)"; exit 1; fi ;;
  apply)
    read -r FW ENI <<<"$(holder "$ANCHOR_IP")"
    [ -n "${ENI:-}" ] || die "no untrust ENI holds $ANCHOR_IP — is the pair up?"
    say "active unit: $FW ($ENI)"
    if ! holder "$WEB_IP" | grep -q " $ENI\$"; then
      aws ec2 assign-private-ip-addresses --region "$REGION" --network-interface-id "$ENI" \
        --private-ip-addresses "$WEB_IP" --allow-reassignment >/dev/null
      say "assigned $WEB_IP to $ENI"
    fi
    aws ec2 associate-address --region "$REGION" --allocation-id "$ALLOC" --network-interface-id "$ENI" \
      --private-ip-address "$WEB_IP" --allow-reassociation >/dev/null
    say "EIP $PUBLIC -> $WEB_IP ($ENI)"
    status >/dev/null || die "verification failed; run: $0 status"
    say "done" ;;
  *) die "usage: $0 [apply|status]" ;;
esac
