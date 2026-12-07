###############################################################################
# SaaS tenant control for GlobalProtect users (path B, optional; off by default)
#
# What it does, for the users in var.saas_users arriving from the `vpn` zone:
#   1. SSL Forward Proxy decryption, limited to a custom URL category of SaaS
#      domains (Anthropic, Google, OpenAI). Nothing else is decrypted.
#   2. HTTP header insertion on the decrypted sessions, so the SaaS itself
#      enforces "only our tenant":
#        anthropic-allowed-org-ids     (claude.ai, claude.com, *.anthropic.com)
#        X-GoogApps-Allowed-Domains    (*.google.com; predefined type)
#        ChatGPT-Allowed-Workspace-Id  (chatgpt.com)
#      An empty value list skips that header.
#   3. QUIC blocked for the same users, otherwise Chrome/Edge reach Google over
#      UDP/443, which cannot be decrypted, and no header is ever inserted.
#   4. ALPN stripped on the decrypted sessions (var.saas_strip_alpn): header
#      insertion does not apply to HTTP/2 requests (seen live, 12.2.4), so a
#      browser left on h2 signs in to a private Google account unhindered.
#
# Prerequisites (not Terraform; see docs/DEPLOYMENT-SCM.md):
#   * scripts/scm-ssl-decrypt.sh sign-import + settings: the forward-trust CA
#     (AD CS subordinate) and forward trust/untrust marks for the folder. The
#     scm provider has no certificate resource and no forward-trust setting.
#   * the client trusts the AD CS root (and has the issuing CA) BEFORE
#     var.saas_decryption_enabled goes true, or every decrypted site errors.
#   * scripts/scm-push.sh after apply.
#
# Rule order: every rule here is created with relative_position = "top" (a new
# SCM rule is otherwise appended at the BOTTOM, behind gp-users-to-internal,
# and never matches). "top" only applies on create; QUIC is created last so it
# ends up above the SaaS allow rule.
#
# Values (org/workspace UUIDs, domains, user names) go in terraform.tfvars,
# which is not committed.
###############################################################################

variable "saas_tenant_control" {
  description = "Create the SaaS tenant-control objects (URL category, decryption profile and rule, header-insertion profile, profile group, security rules). false = none of it exists."
  type        = bool
  default     = false
}

variable "saas_decryption_enabled" {
  description = "Enable the decryption rule. Leave false until the client trusts the AD CS root CA; the rule is created disabled."
  type        = bool
  default     = false
}

variable "saas_users" {
  description = "Source users the decryption and SaaS rules apply to, as User-ID shows them (NetBIOS form, e.g. panw\\\\someuser). [\"any\"] = every GlobalProtect user."
  type        = list(string)
  default     = ["any"]
  validation {
    condition     = length(var.saas_users) > 0
    error_message = "saas_users must not be empty (use [\"any\"] for every user)."
  }
}

variable "saas_url_list" {
  description = "Hosts decrypted for the SaaS users (custom URL category, URL List). Trailing / keeps google.com from matching google.com.example.net."
  type        = list(string)
  default = [
    "claude.ai/", "*.claude.ai/", "claude.com/", "*.claude.com/", "anthropic.com/", "*.anthropic.com/",
    "chatgpt.com/", "*.chatgpt.com/", "openai.com/", "*.openai.com/",
    "google.com/", "*.google.com/",
  ]
}

variable "saas_anthropic_org_ids" {
  description = "Anthropic organization UUIDs allowed through anthropic-allowed-org-ids. Empty = header not inserted."
  type        = list(string)
  default     = []
}

variable "saas_google_allowed_domains" {
  description = "Google Workspace domains allowed through X-GoogApps-Allowed-Domains (also consumer_accounts / visitor_accounts). Empty = header not inserted."
  type        = list(string)
  default     = []
}

variable "saas_chatgpt_workspace_ids" {
  description = "ChatGPT Enterprise workspace IDs allowed through ChatGPT-Allowed-Workspace-Id. Empty = header not inserted."
  type        = list(string)
  default     = []
}

variable "saas_header_test_domains" {
  description = "DIAGNOSTIC: extra hosts (e.g. an echo service such as httpbin.org) that are decrypted and receive every tenant header, to see what actually reaches a server. Keep empty outside a test."
  type        = list(string)
  default     = []
}

variable "saas_strip_alpn" {
  description = "Strip ALPN in the decryption profile, forcing HTTP/1.1 on the decrypted SaaS sessions. Required: header insertion does not reach HTTP/2 requests (seen live on PAN-OS 12.2.4 from SCM: an echo server got the header over http/1.1 and not over h2). false only to re-test that."
  type        = bool
  default     = true
}

locals {
  saas_on = var.saas_tenant_control

  saas_header_rules = concat(
    length(var.saas_anthropic_org_ids) == 0 ? [] : [{
      name = "anthropic-tenant"
      type = [{
        name    = "Custom"
        domains = concat(["claude.ai", "*.claude.ai", "claude.com", "*.claude.com", "anthropic.com", "*.anthropic.com"], var.saas_header_test_domains)
        headers = [{
          name   = "anthropic-allowed-org-ids"
          header = "anthropic-allowed-org-ids"
          value  = join(",", var.saas_anthropic_org_ids)
          log    = true
        }]
      }]
    }],
    length(var.saas_google_allowed_domains) == 0 ? [] : [{
      name = "google-tenant"
      type = [{
        name    = "Google Apps Access Control"
        domains = concat(["*.google.com", "google.com"], var.saas_header_test_domains)
        headers = [{
          name   = "X-GoogApps-Allowed-Domains"
          header = "X-GoogApps-Allowed-Domains"
          value  = join(", ", var.saas_google_allowed_domains)
          log    = true
        }]
      }]
    }],
    length(var.saas_chatgpt_workspace_ids) == 0 ? [] : [{
      name = "chatgpt-tenant"
      type = [{
        name    = "Custom"
        domains = concat(["chatgpt.com", "*.chatgpt.com"], var.saas_header_test_domains)
        headers = [{
          name   = "ChatGPT-Allowed-Workspace-Id"
          header = "ChatGPT-Allowed-Workspace-Id"
          value  = join(",", var.saas_chatgpt_workspace_ids)
          log    = true
        }]
      }]
    }],
  )
  saas_headers_on = local.saas_on && length(local.saas_header_rules) > 0
}

resource "scm_url_category" "saas" {
  count       = local.saas_on ? 1 : 0
  name        = "lab-saas-tenant-control"
  folder      = local.folder
  type        = "URL List"
  description = "SaaS hosts decrypted for tenant control (header insertion)"
  list        = concat(var.saas_url_list, [for d in var.saas_header_test_domains : "${d}/"])
}

resource "scm_decryption_profile" "saas" {
  count  = local.saas_on ? 1 : 0
  name   = "lab-saas-forward-proxy"
  folder = local.folder

  ssl_forward_proxy = {
    block_expired_certificate = true
    block_untrusted_issuer    = true
    # OCSP/CRL "unknown" and timeouts are common for SaaS CDNs; blocking them breaks sessions
    # for reasons unrelated to tenant control.
    block_unknown_cert        = false
    block_timeout_cert        = false
    block_unsupported_version = true
    block_unsupported_cipher  = true
    strip_alpn                = var.saas_strip_alpn
  }
}

resource "scm_decryption_rule" "saas" {
  count      = local.saas_on ? 1 : 0
  depends_on = [scm_zone.vpn, scm_zone.untrust]

  name              = "decrypt-saas-tenant-control"
  description       = "SSL Forward Proxy for SaaS tenant control (GlobalProtect users only)"
  folder            = local.folder
  position          = "pre"
  relative_position = "top"
  disabled          = !var.saas_decryption_enabled
  from              = ["vpn"]
  to                = ["untrust"]
  source            = ["any"]
  source_user       = var.saas_users
  destination       = ["any"]
  service           = ["service-https"]
  category          = [scm_url_category.saas[0].name]
  action            = "decrypt"
  type              = { ssl_forward_proxy = {} }
  profile           = scm_decryption_profile.saas[0].name
  log_success       = true
  log_fail          = true
  log_setting       = local.log_forwarding_profile
}

resource "scm_http_header_profile" "saas" {
  count                 = local.saas_headers_on ? 1 : 0
  name                  = "lab-saas-tenant-headers"
  folder                = local.folder
  description           = "Tenant restriction headers (Anthropic, Google Workspace, ChatGPT)"
  http_header_insertion = local.saas_header_rules
}

# Threat engines as on every other allow rule (lab-threat-prevention), plus the header profile.
resource "scm_profile_group" "saas" {
  count  = local.saas_headers_on ? 1 : 0
  name   = "lab-saas-tenant-control"
  folder = local.folder

  vulnerability               = var.threat_prevention ? scm_profile_group.threat[0].vulnerability : null
  spyware                     = var.threat_prevention ? ["best-practice"] : null
  virus_and_wildfire_analysis = var.threat_prevention ? ["best-practice"] : null
  saas_security               = [scm_http_header_profile.saas[0].name]

  # SaaS Security (Data Security / SaaS Inline in the SCM UI) attaches its own data-filtering
  # profile to the group; keep it instead of removing it on every apply.
  lifecycle {
    ignore_changes = [data_filtering]
  }
}

resource "scm_security_rule" "saas_allow" {
  count      = local.saas_on ? 1 : 0
  depends_on = [scm_security_rule.gp_users_to_internal]

  name              = "gp-saas-tenant-control"
  description       = "GlobalProtect users to the SaaS category: header insertion via the profile group"
  folder            = local.folder
  position          = "pre"
  relative_position = "top"
  from              = ["vpn"]
  to                = ["untrust"]
  source            = ["any"]
  source_user       = var.saas_users
  destination       = ["any"]
  category          = [scm_url_category.saas[0].name]
  application       = ["any"]
  service           = ["application-default"]
  action            = "allow"
  log_end           = true
  profile_setting   = local.saas_headers_on ? { group = [scm_profile_group.saas[0].name] } : local.threat_profile
}

resource "scm_security_rule" "saas_block_quic" {
  count      = local.saas_on ? 1 : 0
  depends_on = [scm_security_rule.saas_allow]

  name              = "gp-saas-block-quic"
  description       = "QUIC cannot be decrypted: force browsers back to TLS so headers get inserted"
  folder            = local.folder
  position          = "pre"
  relative_position = "top"
  from              = ["vpn"]
  to                = ["untrust"]
  source            = ["any"]
  source_user       = var.saas_users
  destination       = ["any"]
  application       = ["quic"]
  service           = ["any"]
  action            = "deny"
  log_end           = true
}
