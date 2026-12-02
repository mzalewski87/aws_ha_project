# Architecture Decision Record — AWS VM-Series HA + Multi-Region GlobalProtect

Status: **Accepted**. Companion: `globalprotect-design.md`, `ROADMAP.md`.

## Context

The primary goal is **resilient delivery of a GlobalProtect Portal + VPN Gateway
that survives a whole-AWS-region outage**. Around that core, the project also
provides centralized transit inspection, spoke VPCs (an Apache app and a Windows
domain controller), optional EDL and EKS, and a CDN — but GP resilience is the
north star.

## Decisions

### D1 — HA model: Active/Passive HA pair per region (NOT GWLB)

- Each region runs **two VM-Series in a PAN-OS Active/Passive HA pair** (HA1
  control + HA2 state sync), with EIP / secondary-IP or route-table failover via
  the **PAN-OS AWS HA plugin** (IAM instance profile required).
- **Why:** a GlobalProtect Portal/Gateway terminates **client-dialed VPN on a
  public IP**. GWLB is a transparent GENEVE bump-in-the-wire with no
  client-addressable per-FW public IP — the wrong tool for VPN termination.
  Active/Passive keeps a single stable public entry per region, with failover
  invisible to clients.
- GWLB is **not** used for the GP path. It may be revisited only for east-west /
  transit inspection scaling in a later iteration; not in scope for v1.
- Native HA configuration (Setup/Election/Control-Link/Data-Link) has no `panos`
  provider resource and is device-local (different peer-ip/priority per
  firewall), so it is pushed via `scripts/configure-ha.sh` (direct SSH, per
  firewall). Note: `ethernet1/1` must be the HA2 link — an AWS platform
  requirement — so the HA2 ENI is attached at `device_index=1`.

### D2 — Regional resilience: multi-region, delivered in phases

- **Region A first**, fully working end-to-end (Portal + Gateway + Panorama +
  automation). **Region B** (second full stack) + global front-end is a later
  phase. The foundation is **multi-region-ready from day one**: region is a
  variable, the provider is aliased per region, there are no hardcoded
  AZ/region/CIDR assumptions, and all naming is region-scoped.
- **Why phased:** avoids a big-bang 2-region + cross-region + GA + cert/DNS
  bring-up that is hard to debug. Delivers a working, HA GP early, then layers
  regional resilience without rework.

### D3 — Portal global entry: AWS Global Accelerator

- The GP **Portal** FQDN resolves to **Global Accelerator** (2 static anycast
  IPs), which health-checks the per-region portal endpoints and fails over
  cross-region in under a minute. Supports TCP 443 (SSL) and UDP 4501 (IPSec).
- **Why over Route 53 failover:** anycast + sub-minute failover independent of
  DNS TTL/cache; a single stable IP set the client keeps forever. Route 53
  latency/failover is recorded as the alternative, not chosen.

### D4 — GP Gateways rely on GlobalProtect-native selection

- Each region exposes a **gateway**; the Portal's **external gateway list**
  carries all regions with priorities; the agent selects **best available** (SSL
  response time) and fails over natively when a region is unreachable. **No load
  balancer for gateway failover** — this is a built-in GP capability.

### D5 — Centralized inspection: Transit Gateway (appliance mode)

- Spoke VPCs + the security VPC attach to a **Transit Gateway**; TGW route
  tables force spoke↔spoke and spoke↔internet through the security-VPC FWs.
  **`appliance_mode_support = enable`** on the security-VPC attachment (required
  for flow symmetry across AZs).
- **Why over VPC peering:** a scalable centralized hub matching PANW's AWS
  reference architectures; peering is non-transitive and doesn't scale to the
  spoke count.

### D6 — Central management: single Panorama (EC2 BYOL)

- One Panorama manages **all** firewalls in **all** regions. HA-Panorama is a
  possible later enhancement, not v1. Log-collector setup (disk-pair, DLF,
  collector group, ES-reinit restart) is PAN-OS-side and cloud-agnostic.

### D7 — Bootstrap: user-data inline init-cfg (S3 optional)

- Prefer **EC2 user-data** carrying `init-cfg.txt` (base64, read via IMDSv2).
  Introduce an **S3 bootstrap bucket** (with S3 gateway VPC endpoint + IAM
  `s3:GetObject`) only if `bootstrap.xml` / a large content bundle is required.
- **Why:** keeps the bootstrap path off any PUT-based, SSL-inspected upload flow.

### D8 — Management-plane access: SSM Session Manager (not Bastion)

- The `panos` provider + XML-API automation reach Panorama/FWs via **SSM
  Session Manager port-forwarding** through an SSM jump host (PAN-OS has no SSM
  agent). Requires SSM agent + instance-profile SSM permissions (+ SSM VPC
  endpoints if there is no NAT egress).

### D9 — Keep the project's own modules (don't wholesale-adopt swfw-modules)

- Author project-owned modules; **read** `terraform-aws-swfw-modules` as the
  authoritative reference for resource shapes, HA-plugin IAM, ENI ordering, and
  TGW/GWLB wiring. Revisit partial adoption in a v2 ROADMAP.

### D10 — Service choices

- Front Door → **CloudFront** (+ optional WAF); container platform → **EKS**;
  management access → **SSM**; workload identity → **IAM instance profile**;
  object storage → **S3**; block storage → **EBS**. IMDSv2 is required on all
  instances.

### D11 — Two management paths from one codebase (Panorama = A, SCM = B)
`management_mode = "panorama" | "scm"` selects the management plane; everything
that is not management (VPCs, TGW, HA pair, DC/PKI, GP, Guacamole) is shared.
- **A (default)** keeps the self-hosted Panorama and is the live-verified path.
- **B** uses Strata Cloud Manager: no Panorama EC2, firewalls bootstrap with
  `panorama-server=cloud` + registration PIN, config lives in one SCM folder
  (`phase2-scm-config/`, `scm` provider), per-device values via `scm_variable`
  `device =` overrides.
- **Routing: ARE.** Path B uses the Advanced Routing Engine (`scm_logical_router`,
  init-cfg `advance-routing:enable`), not path A's legacy virtual router. SCM's own
  bootstrap push rejects interfaces that are not in a logical router. HA failover with
  ARE is verified live (EIP, floating IPs and TGW routes move) — **provided every
  dataplane ENI whose routes must follow carries a floating secondary IP**: the AWS HA
  plugin (secondary-IP mode) rewrites only routes that point at ENIs it moves IPs from,
  so fw1's trust ENI has one too (see DEPLOYMENT-SCM.md, "HA failover").
- **Scope honesty:** the `scm` provider has no HA resource and no HA2 interface
  mode, and SCM's public API has no NGFW GlobalProtect portal/gateway object.
  Those are covered by REST scripts (`scripts/scm-*.sh`, from the pan.dev OpenAPI)
  and, for GP, by device-local XML API as in path A.
- **Firmware:** launch on the newest PAN-OS present in both the Marketplace and SCM's list
  (12.2.3), then upgrade in place through SCM to the **minimum supported 12.2.4**
  (`scripts/scm-upgrade.sh`), required by Frontier Virtual Patching. Every unit runs the same
  release.
- Prisma Access Agent was rejected: its API is Prisma Access (cloud) only and
  cannot replace GP on our own VM-Series.
- Path B is **live-verified in two regions** behind Global Accelerator; see `docs/DEPLOYMENT-SCM.md`.

### D12 — Browser RDP access to the DC via Apache Guacamole (both paths)
A Docker-based Guacamole host in the mgmt VPC behind an internet-facing ALB (ACM
cert via the Route53 custom-domain zone). RDP to the DC crosses the TGW and the
firewalls, so it is inspected and logged; it needs an explicit `trust→trust`
`ms-rdp` allow because `deny-all` also matches intrazone traffic. Because the ALB
is public by design, the controls are mandatory TOTP, a generated admin password
in Secrets Manager (default `guacadmin` deleted), no secrets in user-data, IMDSv2,
encrypted EBS and SSM-only host access.

### D13 — Optional SaaS tenant control for GlobalProtect users (path B)
`saas_tenant_control` (default off) adds SSL Forward Proxy limited to a URL category of SaaS
hosts and to chosen users from the `vpn` zone, plus HTTP header insertion of the vendors' own
tenant restrictions (Google `X-GoogApps-Allowed-Domains`, Anthropic `anthropic-allowed-org-ids`,
ChatGPT `ChatGPT-Allowed-Workspace-Id`). The SaaS enforces "only our tenant"; the firewall only
decrypts and injects. Rationale: the narrowest decryption scope that still demonstrates tenant
control, without decrypting anything else.
- Forward-trust CA = a subordinate of the AD CS issuing CA, so clients trusting the lab root
  trust it. The `scm` provider has no certificate/forward-trust object; `scripts/scm-ssl-decrypt.sh`
  uses the SCM API. Unlike path A the key is generated off-box and uploaded (no CSR flow in the
  public API).
- ALPN is stripped on the decrypted sessions: header insertion did not reach HTTP/2 requests
  (live, PAN-OS 12.2.4). QUIC is blocked for the same users.

### D14 — Frontier Virtual Patching as an optional module with an in-panel demo (path B)
FVP is enabled by a Vulnerability Protection profile made in the SCM UI (the checkbox is not in
the API or the `scm` provider) and carried by `lab-threat-prevention`; `fvp_enabled` guards
against the predefined profile and adds the rule for the demo session plus
`pae-advanced-forwarding` (Advanced Forwarding over the management interface comes from
127.140.0.0/16 and is evaluated by the rulebase, so `deny-all` would drop it). Licence (ATP Plus;
on VM-Series only with VM Flex credits), Advanced Forwarding and the FVP checkbox are
prerequisites outside Terraform. Advanced Forwarding needs a per-unit local fix
(`scm-gp-local.sh forwarding`): the units write a local `pae enable no` override that beats any
pushed setting (PANW known issue PAN-331498); the panel's FVP page reads every requirement live from each unit
and says how it is deployed, instead of the docs asserting a state.
- **Trigger: a real session, not tcpreplay.** PANW's demo replays a capture through a virtual
  wire; this design is layer 3 behind a TGW. The panel extracts the client bytes from an
  operator-uploaded capture and sends them over a fresh TCP connection to the Spoke 1 server
  through the firewalls, then reads the threat log back (`panel_fvp_demo`). No new hosts or
  interfaces; fidelity versus tcpreplay is to be confirmed live.
- The demo capture and threat id are supplied at run time and never committed.

## Consequences / risks

- Active/Passive cross-AZ failover for a public EIP is the trickiest AWS-specific
  mechanic. Multi-region + GP-native gateway failover mitigates whole-AZ loss
  regardless of the intra-region choice.
- Global Accelerator adds cost; documented Route 53 fallback (D3).
- Larger scope than a pure GP project because it also includes
  transit/EDL/EKS/DC — sequenced in the ROADMAP so GP lands first.
