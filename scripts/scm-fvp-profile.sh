#!/usr/bin/env bash
###############################################################################
# scm-fvp-profile.sh — check the Vulnerability Protection profile that carries (or will carry)
# Frontier Virtual Patching (path B, optional FVP module). Read-only.
#
# FVP is a checkbox in a Vulnerability Protection profile that neither the SCM API nor the scm
# provider exposes, and the predefined best-practice profile is read-only (SCM pushes it with FVP
# at alert for every severity: logged, never blocked). So the
# profile is a CLONE OF best-practice MADE IN THE SCM UI (Security Services -> Vulnerability
# Protection -> best-practice -> Clone), referenced by phase2-scm-config's
# threat_vulnerability_profile (with fvp_enabled = true). Once the tenant's SCM release shows
# the FVP section, open the clone, tick "Enable Pre-emptive Protections with Frontier Virtual
# Patching", set the zero-day actions to reset-both, Save, push. Until then it behaves exactly
# like best-practice.
#
# Why not create the clone here: best-practice's informational/low rules use the DEFAULT action,
# which the API returns as "action": {} and refuses on write, even as the documented
# {"default": {}} ("missing 'action'", seen live 2026-12-01). Writing "alert" instead would
# change behaviour. Why not Terraform: the provider does not know the FVP field, so an update
# from Terraform could drop the checkbox set in the UI.
#
# Usage: scm-fvp-profile.sh <profile name>
# Env: SCM_TSG_ID SCM_CLIENT_ID SCM_CLIENT_SECRET (scm-lib.sh); optional SCM_FOLDER (AWS-HA-Transit)
###############################################################################
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=scm-lib.sh
. "$HERE/scm-lib.sh"

NAME="${1:?usage: scm-fvp-profile.sh <profile name>}"
FOLDER="${SCM_FOLDER:-AWS-HA-Transit}"
[[ "$NAME" =~ ^[A-Za-z0-9._-]{1,63}$ ]] || scm_die "invalid profile name: $NAME"
URI="/config/security/v1/vulnerability-protection-profiles"

all="$(for f in "$FOLDER" All; do scm_api GET "${URI}?folder=$(scm_urlenc "$f")&limit=500"; done | jq -s -c '[.[].data[]?]')"
got="$(jq -c --arg n "$NAME" '[.[] | select(.name==$n)][0] // empty' <<<"$all")"
[ -n "$got" ] || scm_die "$NAME not found in folder $FOLDER or Global"
src="$(jq -c '[.[] | select(.name=="best-practice" and .folder=="All")][0] // empty' <<<"$all")"
jq -r '"\(.name) (folder \(.folder)): \(.rules|length) rules, cloud_inline_analysis=\(.cloud_inline_analysis // "-")"' <<<"$got"
if [ -n "$src" ]; then
  if [ "$(jq -c '.rules' <<<"$got")" = "$(jq -c '.rules' <<<"$src")" ]; then
    echo "rules: identical to best-practice"
  else
    echo "rules: DIFFER from best-practice"
  fi
fi
# An FVP block, once the API exposes it, shows up here as an extra field.
jq -r '"other fields: \((keys - ["id","name","folder","description","rules","threat_exception","cloud_inline_analysis","snippet"]) | join(", ") | if .=="" then "none (the FVP checkbox is not visible through the API)" else . end)"' <<<"$got"
