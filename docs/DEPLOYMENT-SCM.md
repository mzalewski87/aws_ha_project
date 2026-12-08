# Deployment Guide — Path B: Strata Cloud Manager

> **STATUS (2026-10-21): LIVE-VERIFIED on a fresh AWS account in TWO regions (eu-central-1 +
> eu-west-1) behind Global Accelerator, including (for Region A) a full teardown and a second
> deployment from the repository code alone, and (for Region B) a rebuild of both firewalls.
> All four units run PAN-OS 12.2.4.**
>
> Verified live:
> - VM-Series (Marketplace image 12.2.3, upgraded in place to 12.2.4) with the Advanced Routing
>   Engine onboard to SCM. The folder
>   configuration (logical router, interfaces, zones, NAT, policy) applies in one pass and is
>   pushed to and committed on both firewalls.
> - Active/Passive HA is configured from SCM, and the pair was upgraded in place to 12.2.4
>   through SCM.
> - A forced failover moves the public EIP and the floating IPs. It also moves the TGW
>   inspection routes (`ReplaceRoute`), seen in CloudTrail, once the trust ENI carries a
>   floating IP; see [HA failover](#ha-failover-what-moves-and-why).
> - GlobalProtect, built locally on both units: a client connected and reached the DC. The
>   certificate is Let's Encrypt.
> - Guacamole: TOTP is enforced and there is no default account from the first boot.
> - The two-tier AD CS PKI.
> - Advanced IP Defense in list mode (`alert` and `block`).
> - The admin/test panel: AD login, policy simulation, failover tests with timings, both regions.
> - AWS WAF on the panel and the HTTPS test website (`website.<zone>`, CloudFront): geo allow-list,
>   rate limit, managed rules (a SQLi probe gets 403); the NLB is reachable only from CloudFront.
> - Region B: second pair onboarded into the SAME SCM folder with per-device region overrides,
>   HA from SCM, GP gateway `gw-b`, portal listing both gateways on all four units, a replica DC
>   (AD replication 0 failures both ways), Global Accelerator health-checking both regions'
>   portals, and the panel showing and testing both regions.
>
> **Not covered:**
> - A region-outage run with the current Global Accelerator health-check threshold of 1. The one
>   live run (threshold 3) measured a 73 s portal outage; re-run the panel's *Region outage* test
>   to measure the improvement.
> - GP session behaviour *during* a failover (only the state after it was checked).
> - SSL decryption beyond the optional SaaS tenant-control scope ([run D](#optional-run-d--saas-tenant-control-ssl-forward-proxy--header-insertion)).
> - The root CA's CRL in AD (see [PKI](#pki-notes)).
> - Frontier Virtual Patching end to end: the optional module, the panel's demo trigger, the ATP
>   Plus licence and Advanced Forwarding are in place on all four units (2026-12-02); the FVP
>   checkbox in the Vulnerability Protection profile is still missing; see
>   [Frontier Virtual Patching](#frontier-virtual-patching).
>
> Path A (Panorama, [DEPLOYMENT.md](DEPLOYMENT.md)) is unchanged.

Path B is the same AWS deployment as path A: VPCs, TGW, a VM-Series Active/Passive HA pair,
GlobalProtect, DC + PKI, and Guacamole. The difference is that **Strata Cloud Manager**
replaces Panorama as the management plane. Select it with `management_mode = "scm"`.

## What changes vs path A

| Concern | Path A (Panorama) | Path B (SCM) |
|---|---|---|
| Management plane | Panorama EC2 + EBS log disk | SCM tenant (no EC2) |
| Bootstrap init-cfg | `panorama-server=<ip>`, `vm-auth-key`, `tplname`, `dgname` | `panorama-server=cloud` + registration PIN |
| Activation | manual serial + licence + device cert (OTP) on Panorama | none — the device-certificate PIN is in the firewall's init-cfg |
| Config container | template stack + device group | one SCM **folder** |
| Per-device values | template variables + raw-XML override script | `scm_variable` with `device =` (native) |
| Config workspace | `phase2-panorama-config/` (`panos` provider) | `phase2-scm-config/` (`scm` provider) |
| Registration | `register-fw-panorama.sh` | `scm-onboard-fw.sh` |
| Commit / push | `configure-panorama.sh commit` | `scm-push.sh` (waits for every firewall's local commit) |
| HA | `configure-ha.sh` (SSH per firewall) | `scm-ha.sh` (SCM `/ha-configurations`) |
| Version rule | Panorama >= firewall PAN-OS | none; path B runs the newest PAN-OS SCM supports |
| Routing engine | legacy virtual router | **ARE** — `scm_logical_router`; init-cfg `plugin-op-commands=advance-routing:enable` |
| Logging | Panorama log collector | Strata Logging Service (tenant side) |
| Jump host | inside `modules/panorama` | `modules/ssm_jumphost` |
| GP portal/gateway | `panos` resources + one raw-XML node | device-local XML on **each** unit (`scm-gp-local.sh`) |

---

## Deployment procedure (fresh AWS account)

Commands run from the repository root unless noted. Values in `<...>` are yours. Secrets
(auth code, PIN, SCM client secret, passwords) belong in an **untracked** env file that you
`source`; never in a tracked file or a commit.

### B0 — Prerequisites (once per account / tenant)

1. **AWS**
   - Credentials for the target account (SSO: `aws sso login`, refresh before long runs; an
     expired token makes a long apply fail late).
   - Subscribe to the **VM-Series BYOL** Marketplace product (`scripts/accept-marketplace-terms.sh`
     prints the link; the Panorama product is not needed).
   - An EC2 key pair, or set `ssh_public_key` and let Terraform create one.
2. **Licensing**
   - A Software NGFW **deployment profile** with enough credits: 2 firewalls per region, and
     every redeploy consumes activations again.
   - **Activate the profile against the SCM tenant (TSG) the firewalls will join, before they
     boot.** Without this, the firewalls license and fetch a device certificate but never get an
     SCM endpoint (see [Troubleshooting](#troubleshooting)).
3. **SCM**
   - The tenant's **TSG ID**.
   - A **service account** (client ID + secret) that can edit configuration and push.
   - Export the following variables in your untracked env file:
     ```bash
     export SCM_TSG_ID=<tsg id> SCM_CLIENT_ID=<sa>@<tsg>.iam.panserviceaccount.com
     export SCM_CLIENT_SECRET=<secret> TF_VAR_scm_client_secret="$SCM_CLIENT_SECRET"
     ```
4. **Registration PIN**: generate a device-certificate registration PIN (ID + value) in the
   Customer Support Portal. It expires, so generate it shortly before step B1.
5. **Domain** (needed for Let's Encrypt, Guacamole and the panel): a domain you control where you
   can delegate a subdomain (NS records) to Route53.

### B1 — Root variables

Copy `terraform.tfvars.example` to `terraform.tfvars` and set at least:

```hcl
management_mode   = "scm"
vmseries_version  = "12.2.3"   # newest Marketplace image SCM lists (11.1.x fails SCM's bootstrap push);
                               # upgraded to the mandatory 12.2.4 in B4b
key_name          = "<key pair name>"
ssh_public_key    = "ssh-ed25519 AAAA..."   # with key_name: Terraform imports the key in EVERY region
                                            # (key pairs are per region; Region B needs it too)

fw_auth_code              = "<BYOL auth code>"   # secrets: prefer TF_VAR_* from your env file
fw_registration_pin_id    = "<PIN id>"
fw_registration_pin_value = "<PIN value>"

dc_promote_to_dc         = true
dc_ad_test_user_name     = "admin"
dc_ad_test_user_password = "<strong password>"   # becomes a Domain Admin; used by the PKI scripts
dc_safe_mode_password    = "<strong password>"

enable_custom_domain              = true
custom_domain_subdomain_zone      = "<lab.example.com>"
custom_domain_cert_mode           = "letsencrypt"
custom_domain_letsencrypt_email   = "<you@example.com>"
custom_domain_letsencrypt_staging = true          # flip to false once everything works (5 certs/week limit)

enable_guacamole      = true     # https://rdp.<zone>/guacamole/
guac_ldap_enabled     = true     # AD accounts in group guacusers sign in to Guacamole (B8)
enable_panel          = true     # https://panel.<zone>/   (path B only)
panel_enable_failover = true     # panel operators may stop/start the firewalls (failover tests)
web_app_hostname      = "website"   # https://website.<zone>: test site via CloudFront + ACM + WAF
waf_allowed_countries = ["PL"]   # WAF geo allow-list for panel + website — must include YOUR country
# panel_alb_ingress_cidrs = ["<your public IP>/32"]
```

A plan refuses to run when `management_mode = "scm"` is set without the registration PIN.

### B2 — Networking, jump host, firewalls

```bash
terraform init
M=module.region_a.module
terraform apply -target=$M.vpc_security -target=$M.vpc_mgmt -target=$M.vpc_spoke1 \
                -target=$M.vpc_spoke2 -target=$M.transit_gateway -target=$M.bootstrap \
                -target=$M.ssm_jumphost
terraform apply -target=$M.firewall -target=$M.loadbalancer -target=$M.routing -target=$M.spoke1_app
```

The firewalls boot, license, fetch their device certificate with the PIN and appear in the
tenant as *Available Devices*, usually 10–35 minutes after launch.

If a firewall never appears, check its system log for `NOV-021 Insufficient credits`. The BYOL
credit pool is empty, and every deploy or rebuild consumes activations. Deactivate old serials in
the Customer Support Portal, then recreate the instances.

### B3 — DNS delegation and certificate

```bash
terraform apply -target='module.custom_domain[0].aws_route53_zone.sub[0]'
terraform output custom_domain_name_servers     # create these NS records at the parent zone
dig +norecurse @<parent zone NS> NS <lab.example.com>   # check the delegation at the parent
terraform apply -target=module.custom_domain    # Let's Encrypt wildcard via DNS-01
```

### B4 — SCM folder, onboarding, HA, push

Keep `ip_defense_mode = "off"` in `phase2-scm-config/terraform.tfvars` for now (see B9).

```bash
source <your env file>                    # SCM_TSG_ID, SCM_CLIENT_ID, SCM_CLIENT_SECRET, TF_VAR_scm_client_secret
terraform -chdir=phase2-scm-config init
cp phase2-scm-config/terraform.tfvars.example phase2-scm-config/terraform.tfvars   # tsg id, client id
terraform -chdir=phase2-scm-config apply -parallelism=4     # 1) folder, defaults, interfaces, router, zones, NAT, policy

# 2) wait for both firewalls, move them into the folder, write fw_devices.auto.tfvars.json.
#    Keys: the management IPs (root output fw_mgmt_private_ips) or the serials.
WAIT_MINUTES=45 bash scripts/scm-onboard-fw.sh AWS-HA-Transit \
  10.10.0.11=10.10.20.11/24,10.10.10.11/24 \
  10.10.0.12=10.10.20.12/24,10.10.10.12/24

terraform -chdir=phase2-scm-config apply -parallelism=4     # 3) per-device overrides

# 4) HA configs (stored in SCM), then ONE push carries everything, then check
J=phase2-scm-config/fw_devices.auto.tfvars.json
PRIMARY_SERIAL=$(jq -r '.fw_devices|to_entries[]|select(.value.trust_ip=="10.10.20.11/24")|.key' $J) \
SECONDARY_SERIAL=$(jq -r '.fw_devices|to_entries[]|select(.value.trust_ip=="10.10.20.12/24")|.key' $J) \
PRIMARY_MGMT_IP=10.10.0.11 SECONDARY_MGMT_IP=10.10.0.12 \
PRIMARY_HA2_IP=10.10.30.11 SECONDARY_HA2_IP=10.10.30.12 \
  bash scripts/scm-ha.sh
bash scripts/scm-push.sh AWS-HA-Transit
bash scripts/scm-verify.sh AWS-HA-Transit     # expect one active + one passive, our rules before deny-all
```

The addresses above are the defaults (`security_vpc_cidr = 10.10.0.0/16`). For other CIDRs, read
them from `terraform output fw_mgmt_private_ips` and `fw_ha2_private_ips`.

### B4b — Upgrade to PAN-OS 12.2.4 (mandatory)

The deployment requires **PAN-OS 12.2.4 or later**. Frontier Virtual Patching needs it, and every
pair must run the same release. The newest VM-Series BYOL Marketplace image is 12.2.3, so the
firewalls are upgraded in place right after B4:

```bash
bash scripts/scm-upgrade.sh AWS-HA-Transit 12.2.4
```

- The script upgrades only the units of the folder that are not on 12.2.4 yet. The others are
  excluded in the upgrade rule (`exclude_devices`), and the script refuses to schedule if SCM did
  not store the exclusion.
- It refuses to start while any device of the folder is disconnected.
- Both units of a pair reboot within seconds of each other. Expect a few minutes of outage for
  that region.
- Check with `scm-verify.sh` (or the panel's Status page): 12.2.4 on every unit.

### B5 — Everything else (DC, PKI hosts, Guacamole, panel)

**Only after B4.** The spokes reach the internet through the firewalls, and until those carry NAT
and policy the DC's SSM agent cannot come online.

```bash
terraform apply        # DC (promoted to panw.labs), CA hosts, Guacamole, panel, website, WAF, ACM
```

### B6 — PKI chain

```bash
export AWS_REGION=<region> DOMAIN=panw.labs DOMAIN_ADMIN=admin DOMAIN_PASSWORD=<dc_ad_test_user_password>
export ROOT_CA_ID=$(terraform output -raw pki_root_ca_instance_id)
export SUB_CA_ID=$(terraform output -raw pki_sub_ca_instance_id)
aws ec2 start-instances --instance-ids "$ROOT_CA_ID"     # needed on a re-run: the script stops the root at the end
bash scripts/setup-pki.sh
DC_INSTANCE_ID=$(terraform output -raw dc_instance_id) bash scripts/setup-machine-autoenroll.sh
```

### B7 — GlobalProtect (on EACH unit)

GP sign-in uses **AD accounts in the group `vpnusers`** (`GP_AUTH=ldap`). First the AD side, on
the DC (group, bind account `svc-gp-ldap`, test user `gpuser` in the group; `GP_USERS` adds more
members):

```bash
source <your env file>   # GP_LDAP_BIND_PASSWORD GP_USER_PASSWORD (letters + digits, AD complexity)
AWS_REGION=<region> DC_INSTANCE_ID=$(terraform output -raw dc_instance_id) GP_USERS="admin" \
  bash scripts/gp-ldap-setup.sh
```

Environment, for every `scm-gp-local.sh` mode (all modes need `GW_FQDN` and `CERT_CN`):

```bash
source <your env file>   # SCM_TSG_ID SCM_CLIENT_ID SCM_CLIENT_SECRET
                         # GPAPI_PASSWORD (temporary admin) GP_LDAP_BIND_PASSWORD
export KEY_FILE=<SSH private key of the firewalls>
export JUMP_INSTANCE_ID=$(terraform output -raw ssm_jumphost_instance_id)
export GW_FQDN=gw-a.<zone> CERT_CN=gp.<zone> GP_AUTH=ldap
for ip in 10.10.0.11 10.10.0.12; do
  for mode in admin build letsencrypt; do FW_IP=$ip bash scripts/scm-gp-local.sh $mode; done
done
```

`GP_AUTH=local` (the default) uses a local account on each unit instead (`gpuser`, password
`GP_USER_PASSWORD`).

What each mode does:
- `admin` creates a temporary superuser (`gpapi`) over SSH.
- `build` writes the certificate placeholder, TLS profile, sign-in (`GP_AUTH=ldap`: LDAP server
  profile with both DCs, group mapping `vpnusers`, authentication profile `gp-ldap`), tunnel
  node, gateway and portal.
- `letsencrypt` installs the real certificate. Run it right after `build`: until then the unit
  serves the placeholder certificate.
- `forwarding` turns Advanced Forwarding on (needed for FVP and inline cloud analysis; the units
  ship with a local override that disables it, PANW known issue PAN-331498). Per unit, `FW_IP`
  required; see [Frontier Virtual Patching](#frontier-virtual-patching).
- `cleanup` deletes `gpapi`. Run it **after B8 and B9** (and `forwarding`), which still need
  `gpapi`.

On an active unit, every Frontier Virtual Patching content download (every few minutes) triggers
an HA-Sync of about 2 minutes. Config writes during it fail with "A commit is pending".
`build` waits it out.

A message such as "commit job N … was still running when the session ended" (after `admin` or
`cleanup`) means the commit outlived the SSH session. Check it with `show jobs id N`; it usually
ends OK.

### B8 — AD access: Guacamole (if `guac_ldap_enabled`) and panel (if `enable_panel`)

```bash
# Guacamole: rule guacamole-ldap-to-dc is created by B4 (default guac_ldap_source_cidrs).
# Group guacusers + bind account svc-guacamole (password from the Guacamole secret).
AWS_REGION=<region> DC_INSTANCE_ID=$(terraform output -raw dc_instance_id) \
  GUAC_SECRET_ARN=$(terraform output -raw guacamole_admin_secret_arn) \
  GUAC_USERS="admin" bash scripts/guacamole-ldap-setup.sh
```

Panel:

```bash
# Rule panel-ldap-to-dc is created by B4 with the default panel_source_cidrs.
# AD groups: panel-admins (viewer) / panel-operators (operator: failover tests; signs in alone). AD accounts only.
AWS_REGION=<region> DC_INSTANCE_ID=$(terraform output -raw dc_instance_id) \
  PANEL_USERS="admin" PANEL_OPERATORS="admin" bash scripts/panel-setup.sh ad

# Firewall account panelro (role panel-ro) on every unit, created through gpapi (still there from B7).
AWS_REGION=<region> JUMP_INSTANCE_ID=$(terraform output -raw ssm_jumphost_instance_id) \
  PANEL_SECRET_ARN=$(terraform output -raw panel_secret_arn) FW_IPS="10.10.0.11 10.10.0.12" \
  FW_ADMIN_USER=gpapi FW_ADMIN_PASSWORD="$GPAPI_PASSWORD" bash scripts/panel-setup.sh fw
```

### B9 — Optional: Advanced IP Defense

The rules use PANW's predefined IP lists (`panw-aipd-*`), which ship with the **threat content
package**. A freshly booted firewall has none (`No valid threat content package exists`), and a
push that contains the rules is rejected by every such unit (`Unknown address
'panw-aipd-scanning-ip-list'`, seen live on a rebuilt Region B pair).

1. Install content on **each** unit first (same environment as B7; `gpapi` must exist):
   ```bash
   for ip in 10.10.0.11 10.10.0.12; do FW_IP=$ip bash scripts/scm-gp-local.sh content; done
   ```
   It downloads and installs the latest Apps+Threats and Antivirus and polls every job.
2. Set `ip_defense_mode = "alert"` (or `"block"`) in `phase2-scm-config/terraform.tfvars`, then
   apply and push:
   ```bash
   terraform -chdir=phase2-scm-config apply -parallelism=4
   bash scripts/scm-push.sh AWS-HA-Transit
   ```
3. Remove the temporary admin from every unit:
   ```bash
   for ip in 10.10.0.11 10.10.0.12; do FW_IP=$ip bash scripts/scm-gp-local.sh cleanup; done
   ```

The rule mechanics are explained [below](#advanced-ip-defense--list-based-variant-ip_defense_mode--off--alert--block).

### B10 — Optional: Region B + Global Accelerator (multi-region)

The second region uses the same `region_stack` (`eu-west-1`, CIDRs `10.2x.0.0/16`). Its
firewalls join the **same SCM folder**; only the region-specific values (floating IP and
gateways) are overridden per device. Steps, in order:

1. **Region B infrastructure.** Set `enable_region_b = true` and `region_b = "eu-west-1"` in the
   root `terraform.tfvars`, then apply Region B alone first. The cross-region resources iterate
   over Region B route tables, which do not exist yet. `IncorrectState` or
   `InvalidTransitGatewayID.NotFound` on the first pass is AWS eventual consistency; re-run.
   ```bash
   terraform apply -target=module.region_b
   ```
2. **Peering and Global Accelerator.** Set `enable_global_accelerator = true` and apply
   everything: TGW peering, cross-region routes, GA, `gw-b` and the panel's Region B pair.
   ```bash
   terraform apply
   ```
   Re-run once if the peering was not `available` yet (`IncorrectState`).
3. **Onboard the Region B pair.** Add `"10.20.10.100"` to `gp_local_ips` in
   `phase2-scm-config/terraform.tfvars`. Region B's first boot took about 35 minutes.
   ```bash
   WAIT_MINUTES=60 bash scripts/scm-onboard-fw.sh AWS-HA-Transit \
     10.20.0.11=10.20.20.11/24,10.20.10.11/24,10.20.10.100/32,10.20.20.1,10.20.10.1 \
     10.20.0.12=10.20.20.12/24,10.20.10.12/24,10.20.10.100/32,10.20.20.1,10.20.10.1
   terraform -chdir=phase2-scm-config apply -parallelism=4
   ```
   The three extra fields are the floating IP and the two gateways. The onboarding keeps the
   Region A entries in `fw_devices.auto.tfvars.json`.
4. **Content, if IP Defense is on (B9).** Fresh units have no threat content, so run `admin` and
   `content` on `10.20.0.11` and `10.20.0.12` before the push.
5. **HA and push** to all four units:
   ```bash
   J=phase2-scm-config/fw_devices.auto.tfvars.json
   PRIMARY_SERIAL=$(jq -r '.fw_devices|to_entries[]|select(.value.trust_ip=="10.20.20.11/24")|.key' $J) \
   SECONDARY_SERIAL=$(jq -r '.fw_devices|to_entries[]|select(.value.trust_ip=="10.20.20.12/24")|.key' $J) \
   PRIMARY_MGMT_IP=10.20.0.11 SECONDARY_MGMT_IP=10.20.0.12 \
   PRIMARY_HA2_IP=10.20.30.11 SECONDARY_HA2_IP=10.20.30.12 bash scripts/scm-ha.sh
   bash scripts/scm-push.sh AWS-HA-Transit      # waits for every connected unit
   ```
6. **Upgrade the Region B pair** to 12.2.4. The Region A pair is excluded automatically.
   ```bash
   bash scripts/scm-upgrade.sh AWS-HA-Transit 12.2.4
   ```
7. **Region B DC.** Set `region_b_create_dc = true` and run `terraform apply`. It needs the
   Region B firewalls for egress. It joins `panw.labs` as an additional DC; promotion takes
   25–40 min. Check on either DC: `repadmin /replsummary` shows 0 fails. DC↔DC traffic uses TGW
   peering directly, not the firewalls.
8. **GlobalProtect.** Every portal lists both gateways, `GATEWAYS="gw-a.<zone>:1 gw-b.<zone>:1"`.
   Equal priority lets each client pick the best-responding gateway; use `:1` / `:2` to prefer
   one.
   - Region B units (`admin` if not done yet, then `build` and `letsencrypt`):
     ```bash
     GW_FQDN=gw-b.<zone> GW_NAME=gp-gateway-eu-west FLOATING=10.20.10.100/32 \
     IP_POOL=10.20.200.0/24 DNS_SERVER_PRIMARY=10.23.0.10 DNS_SERVER_SECONDARY=10.13.0.10
     ```
     With `GP_AUTH=ldap` the LDAP servers follow the DNS servers, so Region B units ask their
     own DC first and Region A units theirs.
     Global Accelerator starts sending Region B traffic as soon as port 443 answers, so run
     `build` and `letsencrypt` back to back.
   - Region A units: run `admin` and `build` again with `GATEWAYS` and
     `DNS_SERVER_SECONDARY=10.23.0.10`. The Let's Encrypt certificate is kept.
9. **Panel account on Region B:**
   `FW_IPS="10.20.0.11 10.20.0.12" ... panel-setup.sh fw`. Then run `cleanup` on all four units.
10. **Verify:**
    - `aws globalaccelerator list-endpoint-groups --region us-west-2 --listener-arn …` shows
      both regions `HEALTHY`;
    - `https://gw-b.<zone>/global-protect/prelogin.esp` answers with a trusted certificate;
    - the panel topology shows both pairs;
    - a panel *HA failover* on Region B moves EIP and routes both ways.

### Verification checklist

| Check | How | Expected |
|---|---|---|
| SCM sees the pair(s) | `bash scripts/scm-verify.sh AWS-HA-Transit` | all units connected on 12.2.4, one `active` + one `passive` per pair, our rules above `deny-all` |
| Portal | `curl -s https://gp.<zone>/global-protect/prelogin.esp` | `<status>Success</status>`, trusted certificate |
| GP client | connect a GlobalProtect client to `gp.<zone>` with an AD account in `vpnusers` (e.g. `gpuser`) | tunnel up, DC reachable, DNS suffix set; an account outside `vpnusers` is refused |
| Guacamole | `https://rdp.<zone>/guacamole/` | login + TOTP enrolment, RDP to the DC |
| Panel | `https://panel.<zone>/` | AD login; Status shows every unit; Policy simulation answers |
| HA moves everything | panel → Failover tests → *HA failover* (each region) | EIP **and** routes follow the active unit, both ways; portal outage a few seconds |
| Website + WAF | `curl -s -o /dev/null -w '%{http_code}' https://website.<zone>/` and a probe like `?id=1' OR '1'='1` | `200`; the probe `403` |
| No path around CloudFront | `curl -m 8 http://<app NLB DNS name>/` | times out |
| Global Accelerator | `aws globalaccelerator list-endpoint-groups --region us-west-2 --listener-arn <443 listener>` | every region `HEALTHY` |
| Firewall ENIs | primary of each `fw1-untrust` / `fw1-trust` ENI (see [HA failover](#ha-failover-what-moves-and-why)) | the unit's own `.11`, never the floating `.100` (a plan postcondition also checks it) |

---

## HA failover: what moves, and why

The PAN-OS AWS HA plugin (secondary-IP mode, live on PAN-OS 12.2.4, plugin 6.2.1) runs on the
unit that becomes active. On takeover it moves the **secondary IPs** of the failed unit's
dataplane ENIs to its own ENIs; the EIP follows the untrust floating IP. It also rewrites
**the route-table entries that point at those ENIs** (`ReplaceRoute`).

An ENI **without** a secondary IP is left alone. With the floating IP on the untrust ENI only,
the EIP followed every failover, but the TGW inspection routes (`0.0.0.0/0` → trust ENI)
stayed on the now-passive unit. The portal was up, but every east-west and spoke flow was
black-holed: the panel's LDAP login, RDP via Guacamole, GP users to the DC, and spoke egress.
The panel's live topology made it visible (EIP on fw2, routes on fw1).

**Fix:** fw1's trust ENI carries a floating secondary IP as well (`<trust subnet>.100`). PANW's
guide asks for this too: "add a secondary IP address to your dataplane interfaces on the first
(to be active) HA peer". The `aws_route` to the trust ENI ignores `network_interface_id`, because
the plugin owns it at runtime and Terraform used to point it back at fw1. The route is replaced
only when fw1's trust ENI itself is recreated.

**Verified in CloudTrail:**
- With the trust IP in place, a soft failover made the new active unit call
  `AssignPrivateIpAddresses` (both floating IPs) and `ReplaceRoute` (both TGW-attachment route
  tables), about 6 s after the suspend. The failback moved them back.
- Before the fix, a failback moved only the untrust IP and made no `ReplaceRoute` call.

**Existing deployments** created before this change need the secondary IP added once to the
trust ENI the routes point at, because `private_ips` is in `ignore_changes`:

```bash
aws ec2 assign-private-ip-addresses --network-interface-id <route-target trust ENI> \
  --private-ip-addresses <trust subnet>.100 --allow-reassignment
```

**The floating IP must be a SECONDARY address (found live, Region B).** The plugin maps the
failed unit's primary address to the peer's primary, and moves secondaries. The module used to
pass the ENI addresses as an unordered set, so AWS sometimes made the **floating .100 the
primary** of fw1's ENI ("10.20.10.100" sorts before "10.20.10.11"). The next failover then
moved fw1's own `.11` and put the EIP on fw2's own `.12`: portal and gateway dead, and GA marked
the region unhealthy.

The module now passes an **ordered** list (`private_ip_list`, first = primary) for fresh
deployments. Check an existing deployment; on fw1's untrust and trust ENIs the floating `.100`
must NOT be the primary:

```bash
aws ec2 describe-network-interfaces --filters "Name=tag:Name,Values=<prefix>-fw1-untrust,<prefix>-fw1-trust" \
  --query 'NetworkInterfaces[].[TagSet[?Key==`Name`]|[0].Value, PrivateIpAddresses[?Primary].PrivateIpAddress|[0]]' --output text
```

A primary cannot be changed in place. Recreate the affected pair's firewalls, which costs new
serials and BYOL activations, then onboard, set up HA, upgrade and build GP again (B10 steps 3–9).
For Region B:

```bash
F='module.region_b[0].module.firewall'
R=""; for n in fw1-mgmt fw1-ha2 fw1-trust fw1-untrust fw2-mgmt fw2-ha2 fw2-trust fw2-untrust; do
  R="$R -replace=$F.aws_network_interface.fw[\"$n\"]"; done
terraform apply $R -replace="$F.aws_instance.fw[\"fw1\"]" -replace="$F.aws_instance.fw[\"fw2\"]" \
  -target=$F -target='module.region_b[0].module.routing'
terraform apply        # afterwards: panel, cross-region routes
bash scripts/scm-folder-release.sh AWS-HA-Transit ngfw-shared <old serial 1> <old serial 2>
```

Done live for Region B. Two lessons from it:
- Replace **all eight ENIs and both instances**, and limit `-target` to
  `module.region_b[0].module.firewall` and `module.region_b[0].module.routing`. The panel hosts
  are `create_before_destroy` and depend on these ENIs. With the panel in the same run, Terraform
  forces the ENIs into create-before-destroy too and fails with `InvalidIPAddress.InUse`, after it
  has already removed the TGW route. Apply the panel afterwards.
- Drop the old serials from `phase2-scm-config/fw_devices.auto.tfvars.json` before onboarding the
  new ones. Move the old (disconnected) devices out of the folder and deactivate them in the
  Customer Support Portal.

Other HA facts:
- HA1 needs TCP 28769/28260 **and** ICMP between the mgmt IPs.
- Preemption is off (PANW guidance for AWS), so after a failover the roles stay swapped until a
  failback (the panel's *Align the pair*).
- `running-sync` can read `not synchronized` for a while after an SCM push and then recover by
  itself. The panel waits 90 s before it forces `sync-to-remote`. On SCM-managed units that was
  checked live not to overwrite the peer's own interface addresses, which come from SCM
  per-device variables.

## Routing: ARE (logical routers), not the legacy virtual router

SCM-managed firewalls report `advanced_routing: true`. SCM's own **bootstrap push**
(`NGFW-Bootstrap-Push`) is also rejected when interfaces are not in a logical router
(`Interface ethernet1/2 has no logical-router configured`), which is what a legacy virtual router
created over REST produced on the first attempt. The router is `scm_logical_router`: one
`default` VRF with the four interfaces and two static routes whose next hops are folder
variables. init-cfg turns ARE on from the first boot.

## Firmware and in-place upgrades

The firewalls launch on the newest PAN-OS that is both in the Marketplace for VM-Series BYOL and
listed by SCM (`GET /config/device/v1/software-versions`). That was 12.2.3 at the time of
writing.

**The minimum supported release of this deployment is 12.2.4** (Frontier Virtual Patching, and
one release on every unit). Until the Marketplace offers a 12.2.4 image, every fresh or rebuilt
pair is upgraded in place right after onboarding (B4b, B10 step 6).

An older release (11.1.15) failed SCM's bootstrap push: a tenant DLP data profile references an
application (`general-browsing`) that release does not know. Changing `vmseries_version`
recreates the firewalls, which means:
- BYOL activations are consumed again;
- the firewalls get new serials;
- `scm-onboard-fw.sh`, the overrides apply and `scm-ha.sh` must be re-run;
- the old devices must be deactivated in the Customer Support Portal.

`scripts/scm-upgrade.sh <folder> <version>` upgrades in place through an SCM upgrade rule and
schedule. It was run live from 12.2.3 to 12.2.4, and the GP portal kept its Let's Encrypt
certificate. The live API differs from the OpenAPI document in ways that each cost a failed run:
- Dates are `YYYY/MM/DD`. Dashes are rejected as `invalid date` for every value.
- `job_type` must be `download-install-reboot`. If it is omitted the schedule is accepted, but
  nothing happens at the start time.
- Start times are read as **UTC**.
- `GET /software-upgrade-status` stays empty during a real upgrade. Completion is judged by the
  devices: target version, connected, and every pair active/passive.
- Both units rebooted within a few seconds of each other despite `ha_orchestration`. Plan it as
  a short outage.
- The script refuses to start unless every firewall of the folder is connected, and it always
  removes its schedule.

## What the `scm` provider cannot do (and what covers it)

| Needed | Why not Terraform | Covered by |
|---|---|---|
| HA (incl. HA2 on `ethernet1/1`) | no HA resource; `ethernet_interface` has no `ha` mode | `scripts/scm-ha.sh` (REST) |
| GP portal + gateway (+ tunnel node, pool, DNS) | **SCM exposes no NGFW portal/gateway object** | device-local XML API — `scripts/scm-gp-local.sh` |
| Moving devices out of a folder | not in the provider | `scripts/scm-folder-release.sh` (teardown) |

Prisma Access Agent was evaluated and rejected: its API (`MobileAgent`) belongs to Prisma Access
(cloud), so it cannot replace GlobalProtect on our own VM-Series.

## GlobalProtect notes

**Run every mode on EACH unit.** Local configuration (the GP objects *and* the temporary `gpapi`
admin) is **not replicated** between SCM-managed peers. The local commit warns "...not currently
synchronized to the HA peer, therefore this commit will only be applied to the local device".
When GP was built only on the active unit, a forced failover left the portal dead (`HTTP 000`).

Local config **survives SCM pushes**.

**Certificate.** A self-signed certificate whose subject equals its issuer must be a CA, and a CA
certificate carries only `keyUsage = Certificate Sign`. Browsers then refuse it
(`ERR_SSL_KEY_USAGE_INCOMPATIBLE`). So `build` creates a placeholder, and `letsencrypt` installs
the wildcard from `module.custom_domain`. One wildcard covers the portal and every gateway.
`build` keeps `gp-le` if it is already present: an earlier version re-pointed the TLS profile at
the placeholder and silently broke a trusted portal.

**Let's Encrypt staging → production** needs a new ACME account, and the staging objects cannot
be refreshed against production ("No account exists with the provided key"). The steps are:
1. `terraform state rm` the `acme_registration` and `acme_certificate`.
2. Set `custom_domain_letsencrypt_staging = false`.
3. Apply `module.custom_domain`.
4. Run `letsencrypt` on each unit.

**Multi-gateway portal.** `GATEWAYS="gw-a.<zone>:1 gw-b.<zone>:1"` lists several external
gateways (FQDN and priority) on the portal. With equal priorities the client uses the
best-responding gateway (*best available*); give one gateway a lower number to prefer it. An IP
would go in `<ip>`, not `<fqdn>`.

**AD sign-in (`GP_AUTH=ldap`).** The same model as path A (`modules/panorama_config/gp.tf`),
written as local XML:
- LDAP server profile `gp-ad-ldap` (shared) with one entry per DC, this region's first, and
  `bind-timelimit` 3 s: during a region outage the firewall gives up on the dead DC before the
  GP sign-in times out. AD replication keeps the accounts on both DCs.
- Group mapping `gp-group-map` includes only `cn=vpnusers,cn=users,<base DN>` (lowercase, as
  group mapping normalises DNs).
- Authentication profile `gp-ldap`: login attribute `sAMAccountName`, allow-list = the group,
  `user-domain` = the NetBIOS name. Group mapping stores members as `DOMAIN\user`, so without
  `user-domain` a member typing a bare name is refused.
- The firewalls reach the DCs from their **management interface**: the security VPC's
  management subnets route the Region A and Region B DC CIDRs to the TGW. No service route is
  needed.
- Bind account `svc-gp-ldap` (plain domain user) from `scripts/gp-ldap-setup.sh`; re-run it to
  reset the password, then `build` with the same `GP_LDAP_BIND_PASSWORD`.
- Group mapping runs on the **active** unit only: on the passive one User-ID is down ("Reason:
  HA state") and takes over on failover. Right after a `build` it needs up to a minute; sign-ins
  before that fail with "User is not in allowlist" in the system log. That is not a config error.
- Do **not** add a `username-modifier` (`%USERDOMAIN%\%USERINPUT%`) to `gp-ldap`: the LDAP
  search then looks for `sAMAccountName=DOMAIN\user` and every sign-in fails "Invalid
  username/password" (seen live).
- Verified live (2026-11-20, both regions): `gpuser` (in `vpnusers`) signs in to the portal and
  both gateways; a valid AD account outside the group is refused ("User is not in allowlist");
  a wrong password is refused. Check with the system log (`subtype eq auth`).

**DNS for clients.** The gateway pushes `DNS_SERVER_PRIMARY` (default the DC, `10.13.0.10`), an
optional `DNS_SERVER_SECONDARY` and `DNS_SUFFIX` (default `panw.labs`). The VPC resolver cannot
see the AD zone. Verified: the client shows the suffix and the DC as its DNS server, and
`nslookup panw.labs` returns the DC. An actual domain join over the VPN was not tested.

**Commit gotchas (each failed a real commit):**
- The portal requires `custom-login-page`, `custom-home-page` and `custom-help-page`
  (`factory-default`).
- The TLS `max-version` must be `tls1-2` (`max` is rejected).
- "A commit is pending" means retry after the running commit.
- The job result is the first non-empty `<result>`.
- `dns-server` takes `<member>` children.
- The client IP pool must be in exactly one place (`remote-user-tunnel-configs`).

## PKI notes

Terraform creates the two CA hosts. `scripts/setup-pki.sh` builds the chain and
`scripts/setup-machine-autoenroll.sh` sets the autoenrollment policy; both use only SSM
RunCommand and both ran live on path B. Fixed along the way:

- **The issuing CA can end up outside the domain.** Its user-data retries the join for about
  20 minutes and gives up. `setup-pki.sh` now checks membership and joins the host itself. The
  symptom was a misleading "user name or password is incorrect" from
  `Install-AdcsCertificationAuthority`.
- **Publishing the root into AD silently did nothing** when it ran as SYSTEM. It now runs as a
  domain admin and the script verifies the AD container.

Known gap: `certutil -dspublish` of the **root CRL** fails with `ERROR_DS_REFERRAL`, because the
root is a standalone, non-domain CA. The chain and the issuing CA work, but revocation checking
of the root by clients is not covered.

RunCommand keeps the command text, including the domain-admin password, in SSM history for its
retention period. Use a lab-only account and rotate it afterwards.

## WAF, the test website and what stays outside WAF

`enable_waf` (default on) puts **AWS WAF** in front of the two public **web** endpoints
(`waf.tf`, `modules/waf`):

| Endpoint | WAF scope | Attached to |
|---|---|---|
| `https://panel.<zone>/` | REGIONAL (Region A) | the panel ALB |
| `https://website.<zone>/` (`web_app_hostname`) | CLOUDFRONT (us-east-1) | the CloudFront distribution |

Rules, in order:
1. `geo-allow-only` blocks every source country not in `waf_allowed_countries` (lab: `["PL"]`;
   default empty = no geo rule). **Include your own country**, or you lock yourself out of the
   panel.
2. A per-IP rate limit per 5 minutes: `waf_panel_rate_limit` 1000 (the panel's failover page
   polls, about 150 requests per 5 min per open tab) and `waf_website_rate_limit` 2000.
3. AWS managed groups: IP reputation, anonymous IPs (VPN/Tor), known bad inputs (Log4j and
   friends), the core rule set, and SQLi. The anonymous-IP group's `HostingProviderIPList` rule is
   set to **count**: it would block every visitor coming from a cloud provider, including your own
   tests from EC2.

Blocks show up in CloudWatch metrics and as WAF sampled requests per rule.

**Website.** CloudFront (ACM certificate in us-east-1, auto-renewing) → app NLB → firewall DNAT →
Apache in spoke 1, so the firewalls still inspect it. The NLB has a security group that admits
only **CloudFront's origin-facing prefix list** (`app_nlb_cloudfront_only`, default on), so the
site cannot be reached around CloudFront and its WAF. Turning this on for an existing deployment
replaces the NLB; CloudFront follows the new name in the same apply.

**Outside WAF, by design:**
- GlobalProtect (`gp.<zone>` via Global Accelerator, `gw-a`/`gw-b` on the firewall EIPs). WAF
  only fronts HTTP(S) on ALB, CloudFront and API Gateway, and GP clients must reach the firewalls
  directly.
- Port 80 on the firewall EIP (directly, or `http://gp.<zone>` through GA) no longer reaches the
  test page: `inbound-app-dnat` / `inbound-app` accept only the app NLB's nodes
  (`app_source_cidrs`, the Region A untrust subnets; the NLB does not preserve the client
  address), so the page is reachable only through CloudFront and WAF. Port 80 on the EIP now
  lands on the firewall itself, which answers `301 -> https://<same host>/` (seen live
  2026-12-07). Use `https://website.<zone>`; for a redirect on `http://gp.<zone>` see
  `enable_http_redirect`.
- Guacamole's ALB can take the same module (`modules/waf`, scope REGIONAL) if wanted.

## Global Accelerator: how traffic really flows

Both endpoint groups have a 100 % traffic dial. That is **not** a 50/50 split and there is no
"primary" region. GA sends each client to the **nearest healthy** region, measured from the
client's GA edge location. Clients in Poland land in eu-central-1 (Region A). Clients nearer to
Ireland land in eu-west-1. If a region's endpoint fails its health check, all of its clients move
to the other region.

The panel shows exactly this: the region serving clients near the panel is *serving (nearest)*,
the other healthy region *standby*, and an unhealthy one *not serving*. It reads endpoint health
from the GA API, cached 15 s.

An active/standby design would set Region B's traffic dial to 0 % and raise it on failure, which
needs automation (GA does not move traffic to a 0 % group by itself). The proximity behaviour
fits GlobalProtect better: users near each region use it, and each region backs up the other.

**Failover time.** GA health checks run every 10 s, the shortest interval GA allows. With the
default threshold of 3, a region outage left the portal unreachable for **73 s** in the panel's
region test. The threshold is now **1** (`health_check_threshold` in `modules/global_accelerator`).
Detection takes about 10 s, and the rest is GA propagation plus the firewalls going down. The
price is that a single lost health check also moves traffic.

## Guacamole (both paths)

- An internet-facing ALB (ACM certificate) leads to the Guacamole host in the mgmt VPC, which
  opens RDP to the DC **through the firewalls** over the TGW. No RDP port is exposed.
- The admin password is generated into Secrets Manager (`terraform output
  guacamole_admin_secret_arn`). The default `guacadmin` account is removed before the container
  is reachable, and **TOTP is mandatory**.
- If TOTP is not enforced or `guacadmin` still exists, the bootstrap stops the container (fails
  closed).
- The ALB is open to the internet by default (`alb_ingress_cidrs`); narrowing it is the cheapest
  hardening.
- The host's PostgreSQL lives on the instance. The AMI is pinned at first creation
  (`ignore_changes = [ami]`), so a new AL2023 release does not replace it.
- On the firewalls, rule `guacamole-rdp-to-dc` (`trust→trust`, `ms-rdp`) is placed ahead of
  `deny-all`.

### Optional: sign-in with AD accounts (`guac_ldap_enabled`)

Members of one AD group (default `guacusers`) can sign in with their domain account. TOTP stays
mandatory: on first sign-in each user enrols a code. Nobody is added in Guacamole by hand. The
bootstrap creates a Guacamole user group with the same name as the AD group and gives it the DC
connection. Guacamole matches AD groups to its own groups by name, so adding someone to the AD
group is all it takes.

1. Root `terraform.tfvars`: `guac_ldap_enabled = true` (optionally `guac_ldap_group`). This
   **replaces the Guacamole host** when toggled on an existing deployment. The new host starts
   with a new database, so the admin and everyone else enrol TOTP again (the admin password stays
   the same).
2. Firewall rule `guacamole-ldap-to-dc` (`trust→trust`, `ldap`, Guacamole subnet → DC). Path B
   creates it by default (`guac_ldap_source_cidrs` in `phase2-scm-config`). Path A needs
   `guac_ldap_source_cidrs = ["10.11.20.0/23"]` in `phase2-panorama-config`, then apply and
   commit-all.
3. Group and bind account on the DC (re-run after every host replacement, because the bind password
   is regenerated with the host's secret):

   ```bash
   AWS_REGION=<region> DC_INSTANCE_ID=$(terraform output -raw dc_instance_id) \
     GUAC_SECRET_ARN=$(terraform output -raw guacamole_admin_secret_arn) \
     GUAC_USERS="admin" bash scripts/guacamole-ldap-setup.sh
   ```

   The bind account (`svc-guacamole`) is a plain domain user, used only to look accounts up.
   Its password is the `ldap_bind_password` that Terraform generated into the Guacamole secret.

Notes:
- **Who can sign in** is decided by the LDAP search filter (direct or nested membership of
  `CN=<group>,CN=Users,<base>`). An AD account outside the group gets "invalid credentials".
  **What a user sees** comes from the Guacamole group of the same name.
- It uses plain LDAP on 389, like the panel login: the DC has no LDAPS certificate yet. The bind
  crosses only the TGW and the firewalls.
- Group membership is read at every sign-in, so removing someone from the AD group takes effect
  on their next sign-in. Their Guacamole account (only the TOTP key) stays until an admin
  deletes it.
- The settings were live-verified on 2026-10-21 on Guacamole 1.6.0: extensions ldap, postgresql
  and totp loaded, AD user signed in with TOTP and opened RDP to the DC. That test reconfigured the
  running container by hand. The bootstrap block in `user-data.sh.tpl` applies the same
  settings, but it first runs on the next host replacement.

## Optional run C — Advanced IP Defense, Frontier Virtual Patching, admin panel

### Advanced IP Defense — list-based variant (`ip_defense_mode = off | alert | block`)

PANW publishes the IP-reputation categories as **predefined external dynamic lists**
(`panw-aipd-*`, `panw-torexit-ip-list`, `panw-bulletproof-ip-list`, `panw-highrisk-ip-list`).
Every SCM folder inherits them, so nothing is created in the tenant.

`phase2-scm-config` puts the rules at the top of the pre-rulebase:
- `alert`: outbound `allow` + log. It opens nothing and blocks nothing; a hit is visible by rule
  name in the traffic log.
- `block`: outbound `deny`, plus an inbound `deny` for the listed sources.

Verified live:
- A firewall expands a list into addresses (`panw-aipd-c2-infra-ip-list`: 5500 entries, type
  `predefined-ip`).
- `test security-policy-match` shows a listed address hitting `ipdef-outbound-alert` /
  `ipdef-outbound-block`, while an ordinary address hits `spokes-outbound`. No traffic is sent.

The profile-based delivery (attached to a zone, cloud lookup, 12.2.3+) has no object in the SCM
API or provider.

Gotcha: **a new SCM rule is appended at the BOTTOM** of the rulebase. `relative_position = "top"`
only works when the rule is created, so an existing rule has to be recreated.

### Frontier Virtual Patching

Sources: PANW *Frontier Virtual Patching*, *Configure Frontier Virtual Patching*, *Frontier
Virtual Patching Signature Lifecycle*, *Configure Advanced Forwarding Settings*, *Advanced Threat
Prevention License Options* (all 2026) and the solution guide *Protecting Vulnerable Systems by
Using Frontier Virtual Patching*, checked against the live lab.

**How it works.** FVP signatures cover vulnerabilities that are not public yet; they stay in the
PANW cloud (vaulted). With FVP on, the firewall downloads a pre-filter; sessions that match it go
to the FVP cloud over **Advanced Forwarding** (PAE) and the cloud answers malicious or benign. A
block action (`reset-*`, `default`) holds the session until the verdict, `alert` mirrors it.
Malicious verdicts are logged as *Pre-Disclosure Vulnerability Exploit* with a unique Threat ID
and a Cloud Report ID. After the vendor discloses the flaw the signature moves into a normal
content release with the same Threat ID; the cloud keeps it up to 7 days longer. The viewer
animates this (flows 10–12, scenario 7).

**FVP is a checkbox in a Vulnerability Protection profile**: tab *Frontier Virtual Patching* →
*Enable Pre-emptive Protections with Frontier Virtual Patching*, plus an action per severity
(Critical/High/Medium; default `alert`, `reset-both` recommended). `alert` mirrors the session:
the detection is logged and the traffic passes. PANW documents FVP as off in the *Default* and
*Default Strict* profiles and does not say anything about `best-practice`; in this lab SCM pushes
the predefined `best-practice` with FVP on and every severity at `alert` (seen on the units
2026-12-05). It is read-only, so `lab-threat-prevention` with `best-practice` only **detects**;
blocking needs a UI clone with `reset-both`. Firewalls without ATP Plus do not see the tab at all.

#### Prerequisites and their state in the lab (read on all four units 2026-12-02)

| Prerequisite | Lab state | How to check (CLI) |
|---|---|---|
| PAN-OS 12.2.4+ | OK | `show system info` |
| Content 9157-10279 or later | OK (9174-10361) | `show system info` (app-version) |
| **ATP Plus licence** (VM-Series: **VM Flex / Software NGFW credits only**; fixed VM licences cannot carry it) | OK on all 4 after the Flex deployment profile got ATP Plus and `request license fetch` (issued 2026-12-02; the old *Adv Threat Prevention* entry is still listed) | `request license info` must list *Advanced Threat Prevention Plus* (description *ATPPlus*) |
| Device certificate | OK (valid) | `show device-certificate status` |
| FVP tab in SCM's Vulnerability Protection profile | visible, FVP ticked in `best-practice-1` (2026-12-05) | the tab appears in a Vulnerability Protection profile |
| **Advanced Forwarding** | OK on all 4 since 2026-12-02, after clearing a local override (see below): discovery *Completed* (HTTP 200), WifUpload disabled; active units 4 *ACTIVE* connections, passive units 0 (they follow the active role across a failover) | `debug dataplane pae show connections list active` (VM-Series: 4–8 *ACTIVE*), `show paed discovery-status` (*Completed*, HTTP 200), `show paed fqdns`, `show ctd-agent status security-client` (WifUpload *Disabled due to Advanced Forwarding Mode*) |
| Rule for Advanced Forwarding over the management interface | in code (`fvp_enabled`): `pae-advanced-forwarding` | `show running security-policy` |
| Outbound 443 to `cds.fvp.tpcloud.paloaltonetworks.com`, `storage.googleapis.com` | management egress is open | after enabling, check the threat log and `show paed fqdns` |
| VP profile with FVP ticked, in the group on the rules | `best-practice-1` in `lab-threat-prevention`, FVP on, all severities `reset-both` (pushed 2026-12-05) | `show config pushed-shared-policy`: `cloud-inline-avp yes` and `mica-engine-avp-enabled` entries |
| Logs to Strata Logging Service | OK | Log Viewer shows the threat entries (the cloud report itself: Threat Vault API) |

The admin panel's FVP page reads every row above from each unit and shows how it is deployed.

**ATP Plus.** In the Customer Support Portal edit the VM-Series Flex deployment profile and add
*Advanced Threat Prevention Plus*, then `request license fetch` on every unit. The profile must be
the one whose auth code is in the bootstrap (`secrets.env`): until it carried ATP Plus, every fetch
returned only *Adv Threat Prevention Sub* with the old issue date (seen 2026-12-01 and 2026-12-02).

**Advanced Forwarding.** PANW: enabled by default on new platforms with 12.2.2+, disabled on units
upgraded from older releases, and "explicitly set it in your management configuration". In SCM
it sits in *Configuration → NGFW and Prisma Access → Network & Device → Device Setup → Content-ID
→ Content Cloud Settings → Enable Advanced Forwarding*, set in the folder (the lab's
`AWS-HA-Transit` card is *Customized*, so a change in *All Firewalls* would not reach the units).
The lab tenant's dialog shows only the service URL, the service account gets HTTP 403 on that part
of the API, and the `scm` provider (1.0.13, 1.0.14 beta) has no field for it.

That alone would not have been enough: all four units carried a **local**
`deviceconfig setting conn-pool-settings conn-pool pae enable no`, and
`debug dataplane pae show connections list active` answered *Advanced Forwarding is not enabled*.
This is PANW known issue **PAN-331498** (PAN-OS 12.2.2 release notes): the firewall writes that
override itself at initialisation, and local configuration beats anything pushed. It is not listed
as fixed in the 12.2.3 or 12.2.4 notes, and it was there on 12.2.4. PANW's workaround, on each unit:
`scripts/scm-gp-local.sh forwarding` with `FW_IP=<unit>` (after `admin`), or in the CLI
`set deviceconfig setting conn-pool-settings conn-pool pae enable yes` + `commit` (the release
note's text drops `conn-pool-settings`; the path above is the one on the units). The local commit
warns that the peer is not synchronised; answer `y` and do **not** run `sync-to-remote`, which
would overwrite the peer's local GP configuration. PANW warns of a short break in the cloud
connection when switching. Afterwards: discovery *Completed* (HTTP 200), `show paed fqdns` lists
the regional `pae` and `chs` FQDNs, WifUpload is *Disabled due to Advanced Forwarding Mode*, and
the active units show 4 *ACTIVE* connections. The local value survives SCM pushes (checked after a
push, 2026-12-03). The passive units show 0, and the connections follow the active role: in a
forced failover in Region B (2026-12-05, `request high-availability state suspend` on the active
unit) the newly active unit had 4 *ACTIVE* connections within 39 s and the suspended one dropped to
0; the same after failing back. By default the PAE connections leave through the **management
interface** from the reserved range `127.140.0.0/16`, which the rulebase evaluates, hence rule
`pae-advanced-forwarding` (apps `paloalto-pae-discovery-service`, `paloalto-pae-service`,
`paloalto-chs-service`, present in content 9174). A data-plane service route would be faster but
would need a source address with a public path (untrust primaries have no EIP).

#### Enabling it (module, off by default)

0. Advanced Forwarding on **each** unit (local override, see above). Same environment as B7;
   `gpapi` must exist on the unit (`admin`), remove it afterwards (`cleanup`):
   ```bash
   for ip in 10.10.0.11 10.10.0.12; do FW_IP=$ip bash scripts/scm-gp-local.sh forwarding; done
   ```
   It reads the local value first and commits only when it is not `yes` already. All four units
   deployed so far carried the override, so run it on every rebuilt or new unit too.
1. SCM UI: clone `best-practice` in *Security Services → Vulnerability Protection* (the lab
   uses a folder clone, `best-practice-1`). The clone cannot be made through the API:
   best-practice's informational/low rules use the default action, which the API reads back as
   `"action": {}` and refuses on write, even as the documented `{"default": {}}` (seen live
   2026-12-01). `bash scripts/scm-fvp-profile.sh <clone>` checks that its rules equal
   best-practice and shows any FVP field once the API exposes one.
2. `phase2-scm-config/terraform.tfvars`: `threat_vulnerability_profile = "<the clone>"` and
   `fvp_enabled = true`; apply; `scm-push.sh`. `fvp_enabled` refuses the predefined
   `best-practice` and adds rules `pae-advanced-forwarding` (above) and `panel-fvp-demo` (see
   the demo below). Until FVP is ticked
   the clone behaves exactly like best-practice, so this can be done ahead of the SCM release.
3. Once the SCM release shows the FVP section: open the clone, tick FVP, set the three actions
   to `reset-both`, Save, push. (Saving FVP on a **folder** clone failed once with
   `cloud-inline-avp unexpected node here`, 2026-11-21, before the release; if it fails again,
   clone in the Global scope and point the variable there.)
4. Detections appear in *Incidents & Alerts → Log Viewer → Network/Threat*, threat name
   *Pre-Disclosure Vulnerability Exploit*, and on the panel's FVP page. The cloud analysis report
   behind the Cloud Report ID comes from the Threat Vault API (panel: see below).

#### Demo trigger from the admin panel (`panel_fvp_demo`)

PANW demonstrates FVP by replaying a synthetic demo capture with `tcpreplay` through a virtual
wire. This lab's firewalls are layer 3 behind the TGW, so the panel does the equivalent with a
real session: it extracts the client's bytes from the capture and sends them over a fresh TCP
connection to the Spoke 1 Apache server, through the firewalls, then reads the active unit's
threat log for that destination.

- Root `panel_fvp_demo = true`: route panel subnets → Spoke 1 via the TGW (inspected) and the
  *FVP demo* page. The switch travels in the panel's SSM topology parameter, so toggling it does
  not replace the panel hosts (new panel code does, once).
- `phase2-scm-config` `fvp_enabled = true`: rule `panel-fvp-demo` (panel subnets → Spoke 1,
  `web-browsing`, `lab-threat-prevention`). Without it the session hits `deny-all`.
- `scripts/panel-setup.sh fw`: the `panel-ro` role now also reads logs (re-run it once). It
  needs a superuser on every unit; the temporary `gpapi` from B7 is gone after
  `scm-gp-local.sh cleanup`, so recreate it per unit first (`FW_IP=<unit> bash
  scripts/scm-gp-local.sh admin`) and remove it again with `cleanup` afterwards.
- Page: a requirements table with, per unit, what the firewall reports right now (PAN-OS,
  content, licence, device certificate, Advanced Forwarding and its active connections, PAE
  discovery, the legacy WifUpload client, the pushed `pae-advanced-forwarding` and
  `panel-fvp-demo` rules, the profile group, its Vulnerability Protection profile and whether that
  profile carries FVP: SCM pushes it as `cloud-inline-avp yes` plus `mica-engine-avp-enabled`
  with one action per severity, "Critical/High-Severity/Medium-Severity Zero-Day Exploits") and
  how each requirement is deployed; "unknown" when the read-only role may not run a check. Upload
  of the demo capture (.pcap/.pcapng) with an optional expected threat id, *Send the demo session*
  (operators), and the runs with the matching threat-log entries: the newest run (and a running
  one) is unfolded, older runs fold into one line each (time, result, threat, action) and open on
  click. Clicking an entry opens the
  event view: an animated attack chain (source, firewall rule, FVP cloud over Advanced
  Forwarding, verdict, action), every log field, the cloud report id with a copy button, and two
  downloads: the event as JSON and an A4 **PDF report** (`/fvp/report/<run>/<entry>.pdf`, built on
  the panel host with reportlab; verdict card, key tiles, the attack chain as a numbered vector
  drawing, all fields, the cloud analysis report (below) and the run's steps). Runs share the
  failover lease, so a demo never runs during a failover test.
- **Cloud analysis report (Threat Vault).** The firewall logs only the *Cloud Report ID*; the
  report itself (firewall and session info, payload SHA256, detection service results with
  MITRE ATT&CK techniques, CVE mapping) is only available from the **Threat Vault API**: PANW,
  *View Advanced Threat Prevention Report*: "NGFWs do not have direct access to reports through
  PAN-OS"; the download link next to the report ID in the SCM Log Viewer is documented for
  Prisma Access. The panel fetches it (`POST /service/v1/atp/reports`, pan.dev/threat-vault) and
  shows it in the event view: detection services, malware families with confidence bars, MITRE
  techniques (linked to attack.mitre.org), CVE table, plus downloads of the raw JSON and, for
  operators, the sample PCAP (`GET .../atp/reports/pcaps`). The event PDF gets the same section,
  and the cloud report has an A4 PDF of its own (`/fvp/atp/<run>/<entry>.pdf`, once fetched:
  verdict card, key tiles, a timeline session → cloud detection → report fetched, firewall and
  session, detection results, MITRE/CVE, the full report id). A
  report is stored in the runs table after the first successful fetch (the key has a daily
  quota); *Ask Threat Vault again* (operators) refreshes it. A fresh detection's report appears
  in Threat Vault 1-2 minutes later, and until then the API answers **HTTP 500** `{"success":
  false, "message": "Failed to query Threat Vault API"}` (the same as for any unknown id; seen
  2026-12-07), not 404. The panel treats exactly that answer as "still generating": the event
  view shows a progress bar and checks again by itself every 3 s for 2 minutes, then every 10 s,
  and stops after 10 minutes or when the view is closed; pending answers are reused for 2 s so
  several open tabs do not multiply the calls. Any other 5xx is shown as an error. The live answer for an FVP
  detection (2026-12-07) matches neither the published schema nor the example: the report sits in
  `data.reports.reports[]`, and `detection_results` lists the *Frontier Virtual Patching Service*
  with its verdict, detection time and signature results (threat name, signature id, severity,
  category, verdict, default action, description, release/update dates); the parser accepts all
  three shapes. The PDF names the payload fields but leaves the bytes to the JSON download.
  - The key: Customer Support Portal → *Assets → API Key Management → Threat Vault API* (Super
    User account; needs an active (Advanced) Threat Prevention subscription; one key per
    organisation). Terraform creates the secret `<prefix>-panel-threatvault` **empty** (only with
    `panel_fvp_demo`); put the key in with
    `AWS_REGION=<region> PANEL_TV_SECRET=$(terraform output -raw panel_threatvault_secret)
    THREAT_VAULT_API_KEY=... bash scripts/panel-threatvault-key.sh` (from `secrets.env`), so it
    never reaches Terraform state. The panel re-reads it within 5 minutes; the FVP page says
    whether it is set. The panel hosts reach the API through their normal outbound path.
- **Web shell (optional, `panel_web_shell = true`).** A *Shell* tab with an interactive terminal
  (xterm.js over a WebSocket) on the hosts tagged `PanelShell=<prefix>`: both panel hosts and,
  with `enable_web_targets`, web1-web4. Behind it is an AWS Session Manager session (`aws ssm
  start-session` in a pseudo-terminal on the panel host), so nothing listens on SSH and either
  panel host can open a shell on any tagged host. The session runs as `ssm-user` in a `bash`
  login shell (the module's own Session Manager document `PanelShell-<prefix>`, shell profile
  `exec bash -l`), which may use `sudo`. The page draws the tagged hosts on a diagram (firewall
  pair, Transit Gateway, management VPC, web spoke): a click opens the terminal. The terminal can
  be maximized, opened in its own browser tab (`/shell/t/<instance-id>`), reconnected after it
  ends, and themed (colours, font size; kept in the browser's local storage). The tab is shown to every signed-in user; the page says when the sign-in lacks the
  permission (membership is read at sign-in: sign out and in after being added). Who: members of the AD group `panel-shell` (`PANEL_SHELL_USERS=... bash
  scripts/panel-setup.sh ad`; the group alone does not grant sign-in), with a sign-in in the last
  30 minutes; at most 2 shells per user and 4 per panel host; a session ends after 15 minutes
  without input or after 2 hours. The audit log gets `shell_start`, every typed line
  (`shell_input`; a line edited with arrow keys or Tab is marked `edited`, since its final text
  cannot be reconstructed) and `shell_end`. IAM: `ssm:StartSession` only on instances with that
  tag and that document. xterm.js (MIT) and the Session Manager plugin are fetched at
  boot, pinned by hash; the ALB idle timeout is 3600 s for the WebSocket. Anyone in the group is
  root on those hosts, so keep the group small and narrow `panel_alb_ingress_cidrs`.
- **Panel hosts are disposable.** Both panel hosts are rebuilt (new instances, new addresses) on
  every change to the panel code or its user_data: anything installed on them is gone after the
  next apply. Tools belong on the tools host below.
- **Tools host (optional, `enable_tools_host = true`).** A persistent Kali Linux host in the
  Region A mgmt VPC (private subnet `.50.0/24`, NAT egress, no inbound rule), from the official
  Marketplace listing "Kali Linux by Kali" (free; subscribe once per account,
  `scripts/accept-marketplace-terms.sh` checks it). First boot installs the SSM agent, then nmap,
  masscan, netcat, tcpdump, dig, whois, wpscan, nikto, whatweb, droopescan, testssl.sh, sqlmap,
  ffuf, gobuster, nuclei, SecLists and Metasploit (log `/var/log/tools-install.log`, done when
  `/var/lib/tools-host/installed` exists, ~15-25 minutes; packages that failed are listed there).
  Terraform never replaces it: AMI and user_data changes are ignored, and EC2 termination
  protection is on (`tools_host_termination_protection`; set it to `false` and apply before a
  teardown). One disk, no snapshots. The full-upgrade pulls in `systemd-resolved`, which gets no DNS from
  this image's DHCP client; the install pins it to the Amazon DNS (`169.254.169.253`), otherwise
  after the reboot nothing resolves and the SSM agent hibernates (`TargetNotConnected`). Shell: the panel's Shell tab (with `panel_web_shell`) or
  `aws ssm start-session --target <root output tools_host.instance_id>`. Scans leave through the
  NAT gateway, so against `https://web1-4.<zone>` they arrive at the firewalls like any internet
  client: **in the firewall logs the source is the mgmt NAT gateway's public address**, not the
  host's private one. Private targets go over the TGW through the firewalls: routes to Spoke 1,
  Spoke 2 and the web spoke, and phase2 `tools_enabled = true` adds rule `tools-to-lab-targets`
  (host subnet -> Spoke 1 + web spoke, any port, threat profile group, logged; `tools_targets`);
  anything else, e.g. the DC, is dropped and logged by deny-all. Scan only the lab's own targets.
- **Logs that outlive the hosts.** Every audit record also goes to CloudWatch Logs
  `/panel/<prefix>/audit` (the app ships it from a background thread; one stream per host and
  start), and with the shell every session's full transcript streams to
  `/panel/<prefix>/shell-sessions` (the shell document's `cloudWatchLogGroupName`, written by the
  SSM agent on the target: panel hosts, web targets, tools host). Retention 365 days
  (`log_retention_days` in modules/panel). Root output `panel_log_groups`; e.g.
  `aws logs tail /panel/<prefix>/shell-sessions --since 1d`. Before this, the audit trail lived
  only in journald on the host and vanished with every rebuild.
- **Nothing before the sign-in names the panel.** The sign-in page has the title "Sign in", no
  product name, vendor, footer or description, and a neutral inline style; static files (scripts,
  styles) are served only to a signed-in session; error pages are bare status lines; the session
  cookie is `sid` and the `Server` header says `web`; `robots.txt` and `X-Robots-Tag` ask not to
  index. The host name (`panel.<zone>`) is unchanged.
- **Logo (optional, kept out of the repo).** The panel header (after sign-in) and both PDFs show
  the official Palo Alto Networks logo when `panel_logo_file` points at it; otherwise the text
  "Palo Alto Networks". The sign-in page carries no vendor branding, and the logo is served only
  to a signed-in session. Download the logo yourself from the Brand Center
  (paloaltonetworks.com/company/brand → *Palo Alto Networks Logos* → .svg), take
  `RGB/SVG/panw_RGB_Logo_Positive.svg` (the variant for light backgrounds) and keep it outside
  the repository, e.g. `~/.config/aws_ha_scm/`; then `panel_logo_file =
  "~/.config/aws_ha_scm/panw_RGB_Logo_Positive.svg"` in `terraform.tfvars`. It travels with the
  static files as `brand/logo.svg`; the panel (`brand.py`) reads only its plain shapes (paths,
  polygons, rectangles, fills) and serves a freshly written SVG from them, with the dark lettering
  turned white for the dark header, and draws the same shapes as vectors in the PDFs (no image
  library on the hosts). An SVG with anything else (text, gradients, arcs, scripts) is refused
  and the text shows instead. Changing the file replaces the panel hosts, like any code change.
- The panel's code travels in three Secrets Manager secrets, `<prefix>-panel-app` (Python core),
  `<prefix>-panel-fvp` (`fvp_*.py`, `threatvault.py` and the self-contained helpers `shell_core.py`,
  `auditlog.py`, `swr.py`) and `<prefix>-panel-static` (JS/CSS and the optional logo): a
  secret holds at most 64 KB, and a precondition stops the apply if a bundle outgrows it.
- MTU: EC2 hosts use jumbo frames (MSS ~8960) and the firewall interfaces have MTU 1500 without
  MSS clamping, so a server's large answer through the firewalls was dropped (seen live: HTTP to
  the Spoke 1 server from a panel host timed out with the default MSS and answered 200 with MSS
  1360). The demo session therefore sets MSS 1360. Any other jumbo-frame host talking to a
  server THROUGH the firewalls can hit the same; small exchanges (LDAP binds) are unaffected.
- The demo capture and its threat id come from your Palo Alto Networks contact and are uploaded at
  run time; nothing of them is in this repository. Whether a replayed session triggers the demo
  signature exactly like `tcpreplay` does is to be confirmed once the prerequisites are met.

`lab-threat-prevention` itself (`threat_prevention = true`, default) attaches Vulnerability
Protection, Anti-Spyware and Antivirus/WildFire to every allow rule. URL Filtering and File
Blocking are left out on purpose (their best-practice profiles break DC updates and GP client
downloads). Without the group, rules match App-ID only (seen live 2026-11-19: every rule had an
empty `profile_setting`).

Content (Apps+Threats) must stay current: SCM's update schedule needs a role with device-settings
rights (the lab's service account got HTTP 403), so update content with `scm-gp-local.sh content`
or set the schedule in the SCM UI.

### Admin panel (`modules/panel`, path B only)

A web console on its own ALB (`https://panel.<zone>/`), with two hosts in two AZs of the mgmt VPC.
It sits outside the firewall path it reports on, so it stays up through firewall and AZ failures.

**Login.** NTLM bind to the DC plus membership of `panel-admins` (viewer) or
`panel-operators` (operator; this group alone is enough, no need to be in `panel-admins`
too). Groups are matched by DN (`CN=...,CN=Users,<base>`).
- Sessions use secure, HttpOnly, SameSite=Strict cookies, with an absolute 8 h lifetime.
- Forms carry CSRF tokens.
- Login is rate-limited per client IP and per user.
- Every action is a JSON line in `journalctl -u panel`.

**Status.** HA state, version and sync of every unit, refreshed every 15 s while the page is open.

**No page waits for a firewall.** Pages render at once and the firewall data arrives as JSON
(`/status.json`, `/fvp/readiness`) behind a loading bar like the Threat Vault wait. The same
loading bar and button spinners show on every tab.
- The panel keeps the last answer (`swr.py`, stale-while-revalidate) and serves it at once. An
  answer older than its limit (status 15 s, FVP requirements 60 s, the simulation's active unit
  30 s, Shell hosts 30 s, topology parameter 60 s) is rebuilt in the background.
- Only the very first read waits. Concurrent readers share that one build.
- All units are asked at once with an 8 s answer timeout, so a slow or stopped unit costs its own
  timeout, not the sum of all.
- A successful sign-in starts the reads in the background before the redirect, so the Status
  page usually has its data by the time it opens.
- The sign-in page cannot load the gated static files, so a small neutral script (`/s.js`) shows
  "Signing in…".

**Policy simulation.** It asks the **active** unit which rule a session would hit
(`test security-policy-match`), so no traffic is sent.
- The result is animated: the rulebase (`show running security-policy`) is walked top to bottom,
  showing why each earlier rule was skipped and which rule matched.
- The packet is shown delivered or dropped, with a "why" list.
- It can load a sample address from a predefined IP list, as a destination (outbound) or as a
  source (inbound).

**Failover tests.** Operators only, and only with `panel_enable_failover = true`. The page shows
a live topology: HA roles, EC2 state, sync, priority, which unit holds the EIP and which the
routes point at, and whether the portal answers.

| Test | What it does | Typical |
|---|---|---|
| Check and repair sync | waits for `running-sync`, forces `sync-to-remote` only as a last resort | seconds |
| HA failover | suspend the active unit, wait for the takeover, restore it, fail back | ~1 min (measured 47 s) |
| Hard failover | stop the active unit's EC2 instance, takeover, start it, wait until it is passive and synchronized, fail back | ~9 min (measured ~7.5 min; PAN-OS boot) |
| Region outage | stop BOTH units of a region (portal moves to the other region via GA), observe 30 s, start them, wait for a clean pair, fail back | ~10 min (measured 8.5 min with a 60 s observation) |

The "typical" durations the panel shows are the measured times plus 30 %, rounded down to whole
minutes. A region test starts only when the other region's pair is clean and Global Accelerator
reports it healthy, so clients always have somewhere to go.
| Align the pair | make the preferred primary (lowest HA priority) active again | ~1 min |
| Recover | start stopped units, clear `suspended`, wait for a clean pair | varies |

- Measured live: takeover 0.7–7.7 s, and the portal was unreachable for about 5 s per
  switchover (the AWS IP move).
- Every run is stored in DynamoDB (`<prefix>-panel-runs`), with its phases, timeline, portal
  outages (probed every second until the portal is back) and history.

**Topology.** The panel learns which pairs exist (instance ids, regions, management IPs) and
the Global Accelerator ARN from the SSM parameter `/panel/<prefix>/topology`, which Terraform
writes. The hosts re-read it every 60 s, so adding Region B or rebuilding firewalls never
replaces the panel hosts (they used to be recreated whenever an instance id changed, which forced
create-before-destroy on the firewall ENIs). SSM refuses parameter names that start with `aws` or
`ssm`, hence the `/panel/` prefix.

Guard rails:
- a typed confirmation;
- a sign-in within the last hour for operators;
- **one test at a time across both hosts** (a conditional DynamoDB lease, renewed by a
  heartbeat);
- refusal to start unless the pair is a clean active/passive pair;
- a timeout on every wait;
- **a disruptive step is undone if its wait fails** (suspend → functional, stop → start);
- the IAM role can stop/start the two firewall instances and nothing else in EC2.

The firewall account (`panelro`, role `panel-ro`) can run XML-API **operational** commands only.
That includes HA suspend and also restart, so treat panel operator access like firewall admin
access. A plain `superreader` cannot run `test`/`request`/`show` through the XML API ("User not
authorized to perform this operation").

Known limits:
- The AD bind is NTLM over plain LDAP (the DC has no LDAPS certificate yet).
- A host replaced *during* a test interrupts it. The run shows as "interrupted"; use *Recover*.
- The region test needs Region B and Global Accelerator.

---

## Optional run D — SaaS tenant control (SSL Forward Proxy + header insertion)

Optional, off by default (`saas_tenant_control = false`). For the users in `saas_users` arriving
from the `vpn` zone (GlobalProtect), the firewalls decrypt only a custom URL category of SaaS hosts
(Anthropic, Google, OpenAI) and insert the tenant-restriction headers the SaaS itself enforces:

| Header | Inserted for | Variable |
|---|---|---|
| `X-GoogApps-Allowed-Domains` (type *Google Apps Access Control*) | `*.google.com` | `saas_google_allowed_domains` |
| `anthropic-allowed-org-ids` (Custom) | claude.ai, claude.com, anthropic.com | `saas_anthropic_org_ids` |
| `ChatGPT-Allowed-Workspace-Id` (Custom) | chatgpt.com | `saas_chatgpt_workspace_ids` |

An empty list skips that header. Values go in `phase2-scm-config/terraform.tfvars` (never
committed). Verified live 2026-11-28 for Google: a private Gmail account is refused, an account of
the listed Workspace domain signs in. Anthropic and ChatGPT were not tested (both need paid
Enterprise/Console tenants).

What `phase2-scm-config/saas.tf` creates: URL category `lab-saas-tenant-control`, decryption
profile `lab-saas-forward-proxy`, decryption rule `decrypt-saas-tenant-control` (created
**disabled** until `saas_decryption_enabled = true`), header profile `lab-saas-tenant-headers`,
profile group `lab-saas-tenant-control` (threat engines + the header profile), and two rules at the
top: `gp-saas-block-quic` (deny QUIC) above `gp-saas-tenant-control` (allow the category with the
group).

### Steps

```bash
# 1) Forward-trust CA: a subordinate CA signed by the AD CS issuing CA (template SubCA), imported
#    into the folder; then mark forward trust / untrust. Not in the scm provider -> SCM API.
export AWS_REGION=eu-central-1 SUB_CA_ID=<pki-sub-ca instance> DOMAIN_ADMIN=admin \
       DOMAIN_PASSWORD=<dc_ad_test_user_password>
bash scripts/scm-ssl-decrypt.sh sign-import
bash scripts/scm-ssl-decrypt.sh settings
bash scripts/scm-ssl-decrypt.sh status

# 2) Client trust: export the PUBLIC root + issuing CA and import them on the client
bash scripts/scm-ssl-decrypt.sh export-ca ./client-ca
#    Windows (admin PowerShell): lab-root-ca.cer -> Cert:\LocalMachine\Root,
#                                lab-issuing-ca.cer -> Cert:\LocalMachine\CA

# 3) phase2-scm-config/terraform.tfvars
#    saas_tenant_control = true, saas_users = ["panw\\<user>"], saas_google_allowed_domains = [...]
#    saas_decryption_enabled = false  -> apply + scm-push.sh
#    saas_decryption_enabled = true   -> only once the client trusts the root; apply + scm-push.sh
```

### Verification (on the active unit)

```
show running decryption-policy              # decrypt-saas-tenant-control present
show log decryption src in <GP client IP>   # Proxy = Forward, SNI accounts.google.com, claude.ai ...
show counter global                         # ctd_header_insert > 0 = headers inserted
```

The local URL log stays empty (the generated URL profile only allows); look in SCM Log Viewer.

### Lessons (all seen live)

- **No header insertion over HTTP/2.** With the browser on `h2` the sessions were decrypted but
  no header reached the server (echo test against httpbin.org: absent over `h2`, present over
  `http/1.1`). `saas_strip_alpn = true` (default) strips ALPN so decrypted sessions run HTTP/1.1.
  Symptom of getting it wrong: decryption works and a private Google account still signs in.
- QUIC must be blocked for the same users, or Chrome/Edge reach Google over UDP/443, which cannot
  be decrypted.
- A **disabled** decryption rule is not pushed to the firewalls at all.
- The tenant pushes its predefined `Forward-Trust-CA` / `Forward-UnTrust-CA` but marks neither;
  `scm-ssl-decrypt.sh settings` sets the folder's marks (`forward_untrust` = the predefined
  `Forward-UnTrust-CA`, which no client trusts).
- SCM import: the key passphrase may be **at most 31 characters**; a rejected import (HTTP 400)
  still leaves the certificate behind **without its key** (the script deletes that leftover).
- AD CS: the CA host's computer account cannot enroll for `SubCA` ("Access is denied"), so the
  request is submitted as the domain admin through a one-shot scheduled task (as in
  `setup-pki.sh`); `certreq` writes PEM, not DER. The path A script `setup-ssl-decrypt.sh` still
  assumes DER.
- The SCM header profile is rendered on the firewall as a URL Filtering profile
  `<name>-url` with an `http-header-insertion` block, referenced by the profile group.
- Enabling SaaS Security (Data Security / SaaS Inline) in the SCM UI adds a `SaaS Security`
  data-filtering profile to `lab-saas-tenant-control`; `saas.tf` ignores that field so an apply
  keeps it.
- Custom-header insertion needs no licence beyond decryption; the client must trust the AD CS
  root (import it before turning `saas_decryption_enabled` on).
- Debugging aid: `saas_header_test_domains = ["httpbin.org"]` adds an echo service to the category
  and to every header; `https://httpbin.org/headers` then shows what really reaches a server.
  Keep it empty outside a test.

## Optional run E — Web targets web1-web4 (internet-facing, inspected)

Optional, off by default (root `enable_web_targets`, phase2 `web_targets_enabled`). Four popular
stacks published to the internet through the firewall pair, so threat prevention, and Frontier
Virtual Patching where it is on, meet real scanning and exploit traffic:

| Site | Stack | Host |
|---|---|---|
| `web1.<zone>` (and any other name or the bare IP) | WordPress, nginx + PHP-FPM + MariaDB, Contact Form 7 + Elementor | `10.15.0.11` |
| `web2.<zone>` | Drupal (composer + Drush), Apache + mod_php + MariaDB | `10.15.0.12` |
| `web3.<zone>` | Tomcat 10.1 (docs/examples/manager webapps), Jenkins LTS at `/jenkins` (ready, no wizard) | `10.15.0.13` |
| `web4.<zone>` | Next.js (App Router, server action, route handler), Node.js LTS | `10.15.0.14` |
| (edge) | nginx: TLS with the zone wildcard, routing by `Host` | `10.15.0.10` |

Live-verified 2026-12-07 (Region A): all four sites answer 200 over HTTPS with the Let's Encrypt
chain (checked from a cloud host; a corporate decrypting proxy on the client shows its own
issuer instead), the edge logs public client addresses, and the first unknown scanners arrived
minutes after publication (the names appear in Certificate Transparency logs). Not yet checked:
the decryption flag in the firewall logs, and an HA failover with .101.

Nothing is deliberately vulnerable. OS updates come from unattended-upgrades every day (reboot at
04:30 when a kernel needs it); `web-update.timer` updates the applications every Sunday (WordPress
core, plugins and themes, Drupal core, the Jenkins WAR, next/react). What the firewall catches is
therefore attack traffic against current software. Expect mostly ordinary Threat Prevention
signatures (scanners, known CVEs); an FVP detection needs an exploit attempt for a
vulnerability that has no signature yet, which is rare.

Traffic path: client -> web EIP -> untrust **.101** (second floating IP, on loopback.2) -> NAT
`inbound-web-dnat` to the edge, **no source NAT** -> edge -> backend. The web spoke has its own
VPC (`web_targets_vpc_cidr`, 10.15.0.0/16) and its only route is the TGW, so replies and egress
pass the firewalls too. Rule `inbound-web` admits 80/443 with any App-ID and
`lab-threat-prevention`. Rule `web-egress` lets the spoke out on 80/443 only (packages, plugin
updates, SSM, Secrets Manager); `spokes-outbound` excludes the spoke (`negate_source`), and no rule
lets it reach the other spokes. HTTPS is decrypted with SSL Inbound Inspection (rule
`decrypt-web-inbound`, profile `lab-web-inbound`: TLS 1.2 minimum, max = `max` for TLS 1.3),
using the same Let's Encrypt wildcard the edge serves. The firewall, the edge
(`/var/log/nginx/web-targets.log`) and the applications all log the real client address.

### Steps

```bash
# 0) Prerequisites: enable_custom_domain + custom_domain_cert_mode = "letsencrypt", path B.
#    One more VPC and one more EIP in Region A. The default quota of 5 VPCs per region is
#    already full with the lab's 4 VPCs + the default VPC (hit live: VpcLimitExceeded); request
#    10 first (Service Quotas: vpc L-F678F1CE; EIPs ec2 L-0263D0A3). Both were approved
#    automatically in about 13 minutes.
# 1) Root terraform.tfvars: enable_web_targets = true (with panel_web_shell = true the five hosts
#    also show up in the panel's Shell tab). Then apply.
terraform apply
# 2) Second floating IP on the ACTIVE unit + the web EIP on it (Terraform cannot know which unit
#    is active; the ENI address lists are ignore_changes on purpose).
AWS_REGION=<region A> bash scripts/web-floating-ip.sh apply      # status: check only
# 3) phase2-scm-config/terraform.tfvars: web_targets_enabled = true (defaults match the root
#    defaults; root output web_targets has the values). Apply, push.
terraform -chdir=phase2-scm-config apply -parallelism=4 && bash scripts/scm-push.sh AWS-HA-Transit
# 4) HTTPS inspection: import the wildcard into the folder, then enable the rule. Apply, push.
bash scripts/scm-web-cert.sh import
#    web_decryption_enabled = true
terraform -chdir=phase2-scm-config apply -parallelism=4 && bash scripts/scm-push.sh AWS-HA-Transit
```

The hosts install themselves from a unit that retries every 60 s until egress works (step 3);
WordPress and Next.js need about 5 minutes after that, Drupal (composer) about 10. Progress: Shell
tab or Session Manager, `sudo tail -f /var/log/web-install.log`. Generated credentials:
`sudo cat /root/web-credentials` on the host (WordPress, Drupal, Jenkins: user `labadmin` each;
Jenkins starts without its setup wizard). The panel's Shell page lists the sites, where to sign
in, and opens a terminal on each host.

### Verification

- `bash scripts/web-floating-ip.sh status` -> OK; `dig +short web1.<zone>` = root output
  `web_targets.public_ip`.
- `curl -sI http://web1.<zone>/` -> 301 to `https://web1.<zone>/` (the edge answers plain HTTP
  only with a redirect, plus HSTS on HTTPS; a request for an unknown host name is sent to web1).
- `curl -sI https://web2.<zone>/` -> 200 with the Let's Encrypt chain; the traffic log shows rule
  `inbound-web` with the client's public address, NAT `inbound-web-dnat`, and with step 4 the
  session flagged as decrypted (decryption log: `decrypt-web-inbound`, success). The decryption
  rules carry the log forwarding profile `Cortex Data Lake` explicitly: SCM adds it to security
  rules by default but not to decryption rules, and without it decryption logs stay on the
  firewall (`show logging-status` on a unit: the `decryption` line shows "Not Available").
- On the edge: `sudo tail /var/log/nginx/web-targets.log` shows public client addresses.
- `curl -s https://web3.<zone>/examples/` from outside and a known exploit pattern (e.g. a
  path-traversal string) in a query: a threat log entry appears.

### Caveats

- **Failover with two floating IPs is not live-tested.** The HA plugin moves every secondary IP
  of the untrust ENI with its EIP; after a failover test run `web-floating-ip.sh status`, and
  `apply` if .101 stayed behind. The panel's failover tests know only the main EIP.
- The Region B units get loopback.2 too (one folder for both pairs); the address is never routed
  there.
- **Certificate renewal:** the root renews the wildcard on apply; the edge picks it up within six
  hours (`web-tls-refresh.timer`). The firewall copy is a separate object: import the new one
  under a new name (`WEB_CERT_NAME=web-le-2 bash scripts/scm-web-cert.sh import`), set
  `web_cert_name`, apply, push, then `scm-web-cert.sh remove` the old one.
- Turning it off: phase2 `web_targets_enabled = false` (apply, push), `scm-web-cert.sh remove`,
  root `enable_web_targets = false` (apply). The secondary IP .101 stays on the untrust ENI
  (ignore_changes): `aws ec2 unassign-private-ip-addresses --network-interface-id <eni>
  --private-ip-addresses <.101>`.
- These hosts are on the internet on purpose. The panel Shell tab gives sudo on them; treat a
  host that misbehaves as compromised and replace it (`terraform apply -replace=...`); the
  installers rebuild it.

## Teardown

Reverse order, one workspace at a time:

1. **SCM:**
   ```bash
   bash scripts/scm-folder-release.sh AWS-HA-Transit
   terraform -chdir=phase2-scm-config destroy -parallelism=4
   ```
   SCM refuses to delete a folder with devices in it, and its API cannot delete devices. Zones are
   deleted only after the rules that name them (`depends_on`); otherwise SCM answers 409.
2. **AWS:** refresh the SSO session, then run `terraform destroy` in the root.
3. **Licences:** deactivate the firewalls' serials in the Customer Support Portal. This removes
   them from SCM and frees the credits.

What a teardown leaves or changes:
- **Route53 zone.** It is destroyed, so a redeploy gets **new name servers**. Update the parent
  delegation and verify it against the parent's authoritative server
  (`dig +norecurse @<parent ns> NS <zone>`), not a caching resolver; resolvers cache the old NS
  for about a day.
- **Let's Encrypt production** allows 5 identical certificates a week. Use staging while
  iterating.
- **EBS volumes.** The firewall module sets `delete_on_termination = true` (the Marketplace
  default keeps the root volume). After a destroy, list unattached EBS volumes anyway.

## Troubleshooting

**Firewalls never appear in SCM (`GET /config/setup/v1/devices` returns `[]`).** On the firewall
CLI (SSH via the SSM jump host), run `show cloud-management-status`:

| Output | Meaning |
|---|---|
| `Endpoint:` **empty**, `Connected: no` | The serial is not associated with a tenant: the deployment profile was not activated for this TSG (B0). Licence and device certificate can look perfectly healthy — that is the trap. |
| Endpoint set, DNS/TCP/SSL failing | Network: outbound HTTPS/DNS from the mgmt subnet (NAT, route, SG egress). |

Once the profile is activated, the devices appear within minutes without a reboot.

**Endpoint still empty although the profile lists the new serials.** First confirm egress works:
`show log system direction equal backward | match cloud` shows a `gRPC connection ... established`
line. After reusing licence slots, SCM took tens of minutes to list the new serials. Deactivating
a device in the Customer Support Portal removes it from SCM.

**`scm-onboard-fw.sh` waits forever.** A management-IP key matches only a **connected** device.
Stale entries of replaced firewalls (same IP, disconnected) are ignored on purpose. After a
rebuild, if SCM is slow to list the new units, pass their serials as keys instead.

**Push rejected with `Unknown address 'panw-aipd-…'`.** The unit has no threat content yet (fresh
boot or rebuild) and IP Defense is on. Run `admin` + `content` on it (B9), then push again.

**`A commit is pending` from `scm-gp-local.sh`.** The active unit is HA-syncing after a content
download (about 2 minutes, every few minutes with Frontier Virtual Patching). The script retries;
if it gives up, run the mode again.

**Firewall never appears and the system log shows `NOV-021 Insufficient credits`.** The BYOL
credit pool is empty; deactivate old serials in the Customer Support Portal, then recreate the
instances (`-replace` on `aws_instance.fw`).

**Hostname is `ip-10-10-0-11`, not `fw1`.** DHCP overrides the init-cfg hostname. Identify devices
by serial or management IP. In SCM the device `name` is the serial.

**DC never shows up in SSM / `create-ad-test-user` times out.** B5 ran before B4: the spokes have
no egress until the firewalls carry NAT and policy.

**East-west traffic dead after a failover, portal fine.** The routes did not follow. Check the
panel topology or `describe-route-tables`, and see [HA failover](#ha-failover-what-moves-and-why).

**Other live findings:**
- SCM rejects `All` as a parent folder; use `ngfw-shared`.
- SCM rejects raw port names at folder level; use `$variable` names + `default_value`.
- A push's parent job finishes immediately. The firewalls commit in **child** jobs, and
  `scm-push.sh` waits for every connected unit.
