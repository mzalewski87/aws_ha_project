# AWS VM-Series HA — Multi-Region GlobalProtect (Transit VPC)

Terraform IaC that deploys Palo Alto Networks VM-Series firewalls in an
**Active/Passive HA pair per AWS region**, centrally managed by a self-hosted
**Panorama**, to deliver a **resilient, multi-region GlobalProtect Portal + VPN
Gateway**. A **Transit Gateway** in appliance mode provides centralized
east-west and north-south inspection; spoke VPCs host an Apache app and a
Windows Active Directory domain controller (with a replica DC in Region B); and
**AWS Global Accelerator** anycast fronts the portal so clients survive a whole
region outage.

## Choose a management path

One codebase, two management planes, selected with `management_mode`:

| | Path A — Panorama (default) | Path B — Strata Cloud Manager |
|---|---|---|
| Manager | self-hosted Panorama EC2 | SCM tenant (no EC2) |
| Status | live-verified, **multi-region** (Region B + Global Accelerator) | live-verified, **multi-region** (Region B in the same SCM folder + Global Accelerator) |
| Firewall PAN-OS | pinned, <= Panorama | **12.2.4 minimum** (Marketplace 12.2.3 image upgraded in place through SCM), Advanced Routing Engine |
| Extra prerequisites | Panorama serial, licence, OTP | SCM tenant, service account, deployment profile **activated for the tenant**, registration PIN |
| Runbook | [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | [docs/DEPLOYMENT-SCM.md](docs/DEPLOYMENT-SCM.md) (fresh account → working, step by step) |

Both paths can add an **Apache Guacamole** browser-RDP gateway to the domain controller
(TOTP, firewall-inspected, no RDP exposed). Path B adds:
- an **admin/test panel**: AD login, live HA topology, an animated `test security-policy-match`
  simulation, failover tests with measured takeover / portal-outage times;
- **Advanced IP Defense** (PANW predefined IP lists, `alert` / `block`);
- in-place PAN-OS upgrades through SCM;
- **AWS WAF** (geo allow-list, rate limit, managed rules) on the panel and on an HTTPS test
  website served by CloudFront; the app NLB accepts only CloudFront.

Public endpoints of a path-B deployment (`<zone>` = your delegated subdomain):

| Endpoint | Front door | Protection |
|---|---|---|
| `gp.<zone>` (GP portal) | Global Accelerator, nearest healthy region | firewall policy (GP must reach the firewalls directly; no WAF) |
| `gw-a.<zone>`, `gw-b.<zone>` (GP gateways) | firewall EIP per region | firewall policy |
| `https://website.<zone>/` | CloudFront → NLB → firewall → Apache | WAF (CLOUDFRONT scope) + firewall |
| `https://panel.<zone>/` | ALB in the mgmt VPC | WAF (REGIONAL) + AD login |
| `https://rdp.<zone>/guacamole/` | ALB in the mgmt VPC | TOTP; RDP inspected by the firewalls |

Path B quick start (details and exact commands in [docs/DEPLOYMENT-SCM.md](docs/DEPLOYMENT-SCM.md)):
1. B0 SCM tenant, service account, deployment profile, PIN; Marketplace subscription.
2. B1–B3 `terraform.tfvars` with `management_mode = "scm"`, networking + firewalls, DNS delegation.
3. B4 `phase2-scm-config` apply → `scm-onboard-fw.sh` → apply → `scm-ha.sh` → `scm-push.sh`.
4. B4b `scm-upgrade.sh AWS-HA-Transit 12.2.4`.
5. B5–B8 full `terraform apply`, PKI, GlobalProtect on each unit (plus `scm-gp-local.sh forwarding`
   for Advanced Forwarding), panel accounts.
6. B9–B10 optional IP Defense; Region B + Global Accelerator.

Design decisions D11/D12 are in [docs/ARCHITECTURE-DECISION.md](docs/ARCHITECTURE-DECISION.md).

## What it deploys

- **Active/Passive VM-Series HA pair per region** (HA1 control + HA2 state sync)
  with EIP + route-table failover driven by the PAN-OS AWS HA plugin (IAM
  instance profile).
- **Multi-region resilience** via AWS Global Accelerator anycast in front of the
  portal, cross-region Transit Gateway peering, GlobalProtect-native gateway
  failover, and an AD replica DC in Region B for region-outage LDAP/AD
  authentication failover.
- **Centralized inspection with Transit Gateway (appliance mode)** — spoke and
  security VPCs attach to the TGW; route tables force spoke↔spoke and
  spoke↔internet traffic through the firewalls.
- **GlobalProtect Portal + tunnel-mode Gateway** with local or AD/LDAP
  authentication.
- **Windows AD domain controller** in a spoke, with a **replica DC in Region B**.
- **CloudFront** in front of the Apache app.
- **Single Panorama** (path A) managing all firewalls in all regions over cross-region
  TGW peering — or **Strata Cloud Manager** (path B), one folder for both regions' pairs.
- **SSM Session Manager** (via a jump host) for the `panos` provider and XML-API
  automation — no bastion.
- **Optional add-ons:** HTTP→HTTPS redirect ALB, custom domain (Route53
  delegated subdomain + Let's Encrypt wildcard), and an EKS + WordPress + custom
  EDL egress-control stack.

## Failover behavior

- **In-region firewall failover:** on failure of the active unit, the PAN-OS AWS
  HA plugin moves the public EIP and the TGW route to the passive peer
  automatically (EC2 API via the IAM instance profile) — no manual AWS calls,
  transparent to clients.
- **Whole-region failover:** Global Accelerator health-checks the per-region
  portal endpoints and shifts anycast traffic to the surviving region;
  GlobalProtect agents select the best-available gateway natively across regions;
  and the Region B replica DC keeps AD/LDAP authentication available.

## Architecture

```mermaid
flowchart TB
    clients["GlobalProtect clients / App users"]
    ga["AWS Global Accelerator<br/>(anycast) — GP Portal"]
    cf["CloudFront — App"]
    clients --> ga
    clients --> cf

    subgraph RA["Region A (primary — hosts Panorama)"]
      direction TB
      subgraph RAsec["Security VPC"]
        fw1a["VM-Series FW1 (active)"] <-->|"HA1 + HA2"| fw2a["VM-Series FW2 (passive)"]
      end
      pano["Mgmt VPC: Panorama + SSM jump host"]
      appa["Spoke1: App (Apache)"]
      dca["Spoke2: AD Domain Controller"]
      tgwa["Transit Gateway (appliance mode)"]
      RAsec <--> tgwa
      pano <--> tgwa
      tgwa <--> appa
      tgwa <--> dca
    end

    subgraph RB["Region B (secondary)"]
      direction TB
      subgraph RBsec["Security VPC"]
        fw1b["VM-Series FW1 (active)"] <-->|"HA1 + HA2"| fw2b["VM-Series FW2 (passive)"]
      end
      dcb["Spoke2: replica AD DC"]
      tgwb["Transit Gateway"]
      RBsec <--> tgwb
      tgwb <--> dcb
    end

    ga --> RAsec
    ga -. "region failover" .-> RBsec
    cf --> appa
    tgwa <-. "cross-region peering" .-> tgwb
    dca <-. "AD replication" .-> dcb
    pano -. "manages both regions" .-> RBsec
```

## Repo layout

```
main.tf / cross_region.tf   root: 2x module.region_stack (A default, B via aws.region_b) + GA
modules/region_stack/       composes one region from the building-block modules below
modules/{vpc,transit_gateway,bootstrap,panorama,firewall,routing,
         loadbalancer,cloudfront,spoke1_app,spoke2_dc,global_accelerator}
modules/panorama_config/    panos v2 resources (network + policy + GP + EDL)  ── used by ↓
phase2-panorama-config/     separate panos workspace (SSM tunnel; vm-auth-key handoff; commit)
optional/eks-deploy/        EKS + WordPress + custom EDL egress control (aws+helm+kubernetes)
scripts/                    configure/register/marketplace/vm-auth-key/log-collector helpers
docs/                       PREREQUISITES, CONFIGURATION, DEPLOYMENT, ACCESS, ADR, ROADMAP, GP design
```

## Phases (see [docs/ROADMAP.md](docs/ROADMAP.md) for detail)

1a base networking + Panorama · 2a Panorama config (panos workspace, SSM tunnel)
· 1b firewalls + app LB + routing + CloudFront · 2b register FWs · 3 DC ·
GP portal/gateway · R2 Region B + Global Accelerator · optional EKS/WordPress/EDL.

## Deploy (quickstart)

Full runbook with verification, tests, and troubleshooting:
**[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)**.

```bash
cp terraform.tfvars.example terraform.tfvars   # fill REPLACE_ME
bash scripts/accept-marketplace-terms.sh       # 0. subscribe BYOL AMIs (console)
terraform init

# 1a. base networking + Panorama (region A is module.region_a)
terraform apply \
  -target=module.region_a.module.vpc_security -target=module.region_a.module.vpc_mgmt \
  -target=module.region_a.module.vpc_spoke1   -target=module.region_a.module.vpc_spoke2 \
  -target=module.region_a.module.transit_gateway \
  -target=module.region_a.module.bootstrap -target=module.region_a.module.panorama

# 2a. Panorama config (panos workspace via the SSM tunnel)
bash scripts/configure-panorama.sh tunnel      # keep open in another shell
( cd phase2-panorama-config && terraform init && terraform apply )   # writes vm-auth-key

# 1b. firewalls + app NLB + routing + CloudFront + spoke1 app
terraform apply \
  -target=module.region_a.module.firewall  -target=module.region_a.module.loadbalancer \
  -target=module.region_a.module.routing   -target=module.region_a.module.cloudfront \
  -target=module.region_a.module.spoke1_app

bash scripts/register-fw-panorama.sh           # 2b. register FW serials + commit-all
terraform apply                                # 3/GP/R2: converge (DC, then flags below)
#   GP: enable_globalprotect=true (+ cert) in phase2 and re-apply
#   R2: enable_region_b=true + enable_global_accelerator=true, then apply
```

## Interactive architecture viewer

A zero-dependency browser app — interactive walkthrough, animated traffic
flows, and a failure simulator for this architecture. Published from
[`viewer/`](viewer/) to GitHub Pages on every push to `main`:

**https://mzalewski87.github.io/aws_ha_project/**

Open it in a full tab; it is a canvas app and uses the width. Runs locally too
(`open viewer/index.html`, no server needed). See [viewer/README.md](viewer/README.md).

## Documentation

- **[docs/PREREQUISITES.md](docs/PREREQUISITES.md)** — install tools + log in to AWS from the CLI (do this first).
- **[docs/CONFIGURATION.md](docs/CONFIGURATION.md)** — every parameter: which file, required?, where to source it.
- **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)** — the full deploy runbook (phases, verification, tests, teardown, troubleshooting).
- **[docs/DEPLOYMENT-SCM.md](docs/DEPLOYMENT-SCM.md)** — path B runbook (Strata Cloud Manager instead of Panorama): step-by-step procedure, verification, HA notes, Guacamole, Advanced IP Defense, the admin/test panel, teardown, troubleshooting.
- **[docs/ACCESS.md](docs/ACCESS.md)** — 🔌 how to connect: RDP to the Windows DC, the Panorama GUI/API, and firewall CLI (all via SSM, no bastion).
- **[docs/ARCHITECTURE-DECISION.md](docs/ARCHITECTURE-DECISION.md)** — the load-bearing design decisions.
- **[docs/ROADMAP.md](docs/ROADMAP.md)** — phased build order.
- **[docs/globalprotect-design.md](docs/globalprotect-design.md)** — GlobalProtect multi-region design.

## Secrets

No secrets are committed. Copy each `*.tfvars.example` to `*.tfvars`
(git-ignored) and fill in your own values; `*.pem` keys are git-ignored too.
