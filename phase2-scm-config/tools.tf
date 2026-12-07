###############################################################################
# Kali tools host (root enable_tools_host) -> lab targets, inspected and logged
#
# The host sits in the mgmt VPC (10.11.50.0/23). Its routes to Spoke 1, Spoke 2 and the web spoke
# go over the TGW and hairpin through the firewalls (trust -> trust). This rule lets its scans and
# attack simulations reach Spoke 1 and the web targets on any port, with the threat profile group,
# so they show up in the traffic and threat logs with the host's private address as source.
# Everything else from it (e.g. the DC in Spoke 2) is dropped and logged by deny-all.
# Traffic it sends to the PUBLIC names (web1-4.<zone>) leaves through the mgmt NAT gateway and
# arrives on the web EIP like any internet client: in the logs the source is the NAT address.
###############################################################################

variable "tools_enabled" {
  description = "Rule tools-to-lab-targets for the Kali tools host (pair with root enable_tools_host)."
  type        = bool
  default     = false
}

variable "tools_source_cidrs" {
  description = "Tools host subnets in the mgmt VPC."
  type        = list(string)
  default     = ["10.11.50.0/23"]
}

variable "tools_targets" {
  description = "What the tools host may reach through the firewalls (Spoke 1 and the web spoke by default)."
  type        = list(string)
  default     = ["10.12.0.0/16", "10.15.0.0/16"]
}

resource "scm_security_rule" "tools_to_lab" {
  count      = var.tools_enabled ? 1 : 0
  depends_on = [scm_security_rule.gp_users_to_internal]

  name            = "tools-to-lab-targets"
  description     = "Kali tools host scans and attack simulations against the lab targets, inspected and logged"
  folder          = local.folder
  position        = "pre"
  from            = ["trust"]
  to              = ["trust"]
  source          = var.tools_source_cidrs
  destination     = var.tools_targets
  application     = ["any"]
  service         = ["any"]
  action          = "allow"
  log_end         = true
  profile_setting = local.threat_profile
}
