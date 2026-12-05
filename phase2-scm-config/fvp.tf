###############################################################################
# Frontier Virtual Patching (path B, optional; off by default)
#
# FVP itself is a checkbox in a Vulnerability Protection profile ("Enable Pre-emptive
# Protections with Frontier Virtual Patching") that is neither in the public SCM API nor in the
# scm provider, so the profile is made in the SCM UI (a clone of best-practice with FVP ticked
# and the zero-day actions set) and referenced by name through var.threat_vulnerability_profile;
# lab-threat-prevention, on every allow rule, then carries it. See docs/DEPLOYMENT-SCM.md
# ("Frontier Virtual Patching") for the licence, Advanced Forwarding and version prerequisites.
#
# What this file adds when fvp_enabled = true:
#   * a guard: not with the predefined best-practice profile (read-only; in this lab SCM pushes
#     it with FVP at alert for every severity = mirror mode, logged but never blocked, while the
#     demo expects a block) and not without the threat profile group at all;
#   * rule panel-fvp-demo: the admin panel's FVP demo session (root panel_fvp_demo) from the
#     panel subnets to the Spoke 1 server, inspected with lab-threat-prevention. Without it the
#     session would hit deny-all (trust -> trust is not allowed by default).
#   * rule pae-advanced-forwarding: FVP sends sessions to the cloud over Advanced Forwarding
#     (PAE). Over the management interface (the default, no service route) those connections
#     come from the reserved range 127.140.0.0/16, belong to no zone and ARE evaluated by the
#     rulebase (PANW "Configure Advanced Forwarding Settings"), so deny-all would drop them.
#     The three App-IDs are in content 9174 (checked on a unit 2026-12-02).
###############################################################################

variable "fvp_enabled" {
  description = "Frontier Virtual Patching module: guard on the Vulnerability Protection profile and the rule for the panel's FVP demo session (pair with root panel_fvp_demo)."
  type        = bool
  default     = false
}

variable "fvp_demo_targets" {
  description = "Destinations of the panel's FVP demo session (the Spoke 1 Apache server of each region with a panel)."
  type        = list(string)
  default     = ["10.12.0.10/32"]
}

resource "terraform_data" "fvp_guard" {
  count = var.fvp_enabled ? 1 : 0

  lifecycle {
    precondition {
      condition     = var.threat_prevention && var.threat_vulnerability_profile != "best-practice"
      error_message = "fvp_enabled needs threat_prevention = true and threat_vulnerability_profile set to a Vulnerability Protection profile with FVP ticked (made in the SCM UI). The predefined best-practice is read-only and only alerts on FVP detections (mirror mode, nothing blocked); use a UI clone with reset-both."
    }
  }
}

resource "scm_security_rule" "fvp_demo" {
  count      = var.fvp_enabled ? 1 : 0
  depends_on = [scm_security_rule.gp_users_to_internal, terraform_data.fvp_guard]

  name            = "panel-fvp-demo"
  description     = "Admin panel FVP demo session (replayed demo payload) to the Spoke 1 server, inspected"
  folder          = local.folder
  position        = "pre"
  from            = ["trust"]
  to              = ["trust"]
  source          = var.panel_source_cidrs
  destination     = var.fvp_demo_targets
  application     = ["web-browsing"]
  service         = ["application-default"]
  action          = "allow"
  log_end         = true
  profile_setting = local.threat_profile
}

resource "scm_security_rule" "pae_advanced_forwarding" {
  count      = var.fvp_enabled ? 1 : 0
  depends_on = [scm_security_rule.gp_users_to_internal, terraform_data.fvp_guard]

  name        = "pae-advanced-forwarding"
  description = "Advanced Forwarding (PAE) from the management plane to the PANW cloud: FVP, inline cloud analysis"
  folder      = local.folder
  position    = "pre"
  from        = ["any"]
  to          = ["any"]
  source      = ["127.140.0.0/16"]
  destination = ["any"]
  application = ["paloalto-pae-discovery-service", "paloalto-pae-service", "paloalto-chs-service"]
  service     = ["application-default"]
  action      = "allow"
  log_end     = true
}
