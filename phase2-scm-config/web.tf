###############################################################################
# Web targets (path B, optional; off by default) — pairs with root enable_web_targets
#
# web1-web4.<zone> (WordPress, Drupal, Tomcat + Jenkins, Next.js behind an nginx edge in the
# web spoke) are published on a SECOND floating IP of the untrust subnet (.101, its own EIP),
# so the GlobalProtect / app address .100 is untouched. What this file adds:
#   * loopback.2 holding $web_floating, in the untrust zone and the logical router, like the
#     .100 on loopback.1;
#   * NAT inbound-web-dnat: destination .101 -> the edge, NO source NAT, so the edge and the
#     applications log the real client address, and replies return through the firewalls
#     because the web spoke's only route is the TGW;
#   * rule inbound-web: internet -> the edge, ports 80/443 only, any App-ID (scanners rarely
#     look like clean web-browsing), lab-threat-prevention attached;
#   * rule web-egress: the web spoke may reach the internet on 80/443 only (packages, plugin
#     updates, SSM, Secrets Manager), inspected; spokes-outbound stops matching that spoke
#     (negate_source), so nothing else leaves it and nothing in it reaches the other spokes;
#   * SSL Inbound Inspection of the HTTPS sessions with the zone's Let's Encrypt wildcard,
#     the same certificate the edge serves (PAN-OS 10.1+ proxies inbound inspection, so TLS 1.3
#     and PFS ciphers decrypt too). The certificate is imported into the folder by
#     scripts/scm-web-cert.sh; the rule exists only with web_decryption_enabled = true, so it is
#     never created against a certificate that is not there yet.
# Security and decryption policy match the PRE-NAT destination (.101) and the POST-NAT zone
# (trust). The decryption rule matches any destination from untrust to trust on 443: the only
# other untrust -> trust flow is the CloudFront app on port 80.
###############################################################################

variable "web_targets_enabled" {
  description = "Web targets: loopback.2 with the second floating IP, NAT inbound-web-dnat, rules inbound-web and web-egress (pair with root enable_web_targets)."
  type        = bool
  default     = false
}

variable "web_floating_cidr" {
  description = "Second floating untrust address as a /32 (root output web_targets.floating_ip); its EIP is the sites' public address."
  type        = string
  default     = "10.10.10.101/32"
}

variable "web_edge_ip" {
  description = "Private address of the nginx edge (root output web_targets.edge_ip)."
  type        = string
  default     = "10.15.0.10"
}

variable "web_spoke_cidr" {
  description = "Web spoke VPC CIDR (root web_targets_vpc_cidr)."
  type        = string
  default     = "10.15.0.0/16"
}

variable "web_decryption_enabled" {
  description = "Create the SSL Inbound Inspection rule. Only after scripts/scm-web-cert.sh has imported the certificate into the folder."
  type        = bool
  default     = false
}

variable "web_cert_name" {
  description = "Name of the imported certificate in the folder (scripts/scm-web-cert.sh WEB_CERT_NAME). A renewed certificate is imported under a new name and set here."
  type        = string
  default     = "web-le"
}

locals {
  web_on      = var.web_targets_enabled
  web_dst     = trimsuffix(var.web_floating_cidr, "/32")
  web_ifaces  = local.web_on ? [scm_loopback_interface.web[0].name] : []
  spokes_srcs = local.web_on ? [var.web_spoke_cidr] : ["any"]
}

resource "scm_variable" "web_floating" {
  count  = local.web_on ? 1 : 0
  name   = "$web_floating"
  type   = "ip-netmask"
  value  = var.web_floating_cidr
  folder = local.folder
}

resource "scm_loopback_interface" "web" {
  count         = local.web_on ? 1 : 0
  name          = "$web_loopback"
  default_value = "loopback.2"
  folder        = local.folder
  comment       = "Web targets floating IP (DNAT to the web edge)"
  ip            = [{ name = scm_variable.web_floating[0].name }]
}

resource "scm_nat_rule" "inbound_web_dnat" {
  count = local.web_on ? 1 : 0

  name        = "inbound-web-dnat"
  description = "Web targets: second floating IP -> nginx edge, no source NAT (real client address)"
  folder      = local.folder
  position    = "pre"
  from        = ["untrust"]
  to          = ["untrust"]
  source      = ["any"]
  destination = [var.web_floating_cidr]
  # The security rule inbound-web limits this to 80/443.
  service  = "any"
  nat_type = "ipv4"
  destination_translation = {
    translated_address = var.web_edge_ip
  }
  depends_on = [scm_nat_rule.inbound_app_dnat, scm_zone.untrust]
}

resource "scm_security_rule" "inbound_web" {
  count = local.web_on ? 1 : 0

  name            = "inbound-web"
  description     = "Web targets: internet -> nginx edge (DNAT), inspected"
  folder          = local.folder
  position        = "pre"
  from            = ["untrust"]
  to              = ["trust"]
  source          = ["any"]
  destination     = ["${local.web_dst}/32"]
  application     = ["any"]
  service         = ["service-http", "service-https"]
  action          = "allow"
  log_end         = true
  profile_setting = local.threat_profile
  depends_on      = [scm_security_rule.gp_portal_gateway_inbound]
}

resource "scm_security_rule" "web_egress" {
  count = local.web_on ? 1 : 0

  name            = "web-egress"
  description     = "Web spoke -> internet on 80/443 only (packages, updates, SSM), inspected"
  folder          = local.folder
  position        = "pre"
  from            = ["trust"]
  to              = ["untrust"]
  source          = [var.web_spoke_cidr]
  destination     = ["any"]
  application     = ["any"]
  service         = ["service-http", "service-https"]
  action          = "allow"
  log_end         = true
  profile_setting = local.threat_profile
  depends_on      = [scm_security_rule.inbound_web]
}

resource "scm_decryption_profile" "web" {
  count  = local.web_on ? 1 : 0
  name   = "lab-web-inbound"
  folder = local.folder

  ssl_inbound_proxy = {
    block_unsupported_cipher  = true
    block_unsupported_version = true
    block_if_no_resource      = false
    block_if_hsm_unavailable  = false
  }
  # Every algorithm is set explicitly (nothing left to an API default). TLS 1.3 needs max
  # = "max"; the edge serves TLS 1.2 and 1.3 only.
  ssl_protocol_settings = {
    min_version                = "tls1-2"
    max_version                = "max"
    keyxchg_algo_rsa           = true
    keyxchg_algo_dhe           = true
    keyxchg_algo_ecdhe         = true
    enc_algo_3des              = false
    enc_algo_rc4               = false
    enc_algo_aes_128_cbc       = true
    enc_algo_aes_256_cbc       = true
    enc_algo_aes_128_gcm       = true
    enc_algo_aes_256_gcm       = true
    enc_algo_chacha20_poly1305 = true
    auth_algo_md5              = false
    auth_algo_sha1             = true
    auth_algo_sha256           = true
    auth_algo_sha384           = true
  }
}

resource "scm_decryption_rule" "web" {
  count      = local.web_on && var.web_decryption_enabled ? 1 : 0
  depends_on = [scm_zone.untrust, scm_zone.trust]

  name        = "decrypt-web-inbound"
  description = "SSL Inbound Inspection of the web targets (zone wildcard, same certificate as the edge)"
  folder      = local.folder
  position    = "pre"
  from        = ["untrust"]
  to          = ["trust"]
  source      = ["any"]
  source_user = ["any"]
  destination = ["any"]
  service     = ["service-https"]
  category    = ["any"]
  action      = "decrypt"
  type        = { ssl_inbound_inspection = { certificates = [var.web_cert_name] } }
  profile     = scm_decryption_profile.web[0].name
  log_success = true
  log_fail    = true
  log_setting = local.log_forwarding_profile
}
