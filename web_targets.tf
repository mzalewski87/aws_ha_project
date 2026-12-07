###############################################################################
# Web targets (optional, path B, Region A): web1-web4.<subdomain_zone>
#
# Four popular stacks behind an nginx edge in their own spoke, published through the
# firewalls on a second EIP + floating IP (.101 of the untrust subnet), with HTTPS
# decrypted on the firewalls (SSL Inbound Inspection, the zone's Let's Encrypt wildcard).
# Purpose: real internet scanning and exploit traffic against current, patched software,
# so threat prevention / Frontier Virtual Patching have something to catch.
# See modules/web_targets and docs/DEPLOYMENT-SCM.md (web targets) for the steps that are
# not Terraform: floating IP + EIP (scripts/web-floating-ip.sh), certificate import into SCM
# (scripts/scm-web-cert.sh), phase2-scm-config web_targets_enabled / web_decryption_enabled.
###############################################################################

locals {
  web_targets_on = var.enable_web_targets && var.enable_custom_domain && var.custom_domain_cert_mode == "letsencrypt" && var.management_mode == "scm"
  # Static, so the DNS records' for_each is known at plan (modules/web_targets uses the same labels).
  web_sites = local.web_targets_on ? ["web1", "web2", "web3", "web4"] : []
}

resource "terraform_data" "web_targets_guard" {
  lifecycle {
    precondition {
      condition     = !var.enable_web_targets || (var.enable_custom_domain && var.custom_domain_cert_mode == "letsencrypt")
      error_message = "enable_web_targets needs enable_custom_domain = true with custom_domain_cert_mode = \"letsencrypt\": the sites live in that zone, and the edge and the firewalls both present its wildcard certificate."
    }
    precondition {
      condition     = !var.enable_web_targets || var.management_mode == "scm"
      error_message = "enable_web_targets is path B only (management_mode = \"scm\"): the NAT, security and decryption rules exist in phase2-scm-config only."
    }
  }
}

resource "aws_route53_record" "web_targets" {
  for_each = toset(local.web_sites)
  zone_id  = module.custom_domain[0].zone_id
  name     = "${each.key}.${var.custom_domain_subdomain_zone}"
  type     = "A"
  ttl      = 300
  records  = [module.region_a.web_targets.public_ip]
}

output "web_targets" {
  description = "Web targets: site URLs, public IP, and the inputs of scripts/web-floating-ip.sh and phase2-scm-config (null when off)."
  value = local.web_targets_on ? {
    urls               = { for s in local.web_sites : s => "https://${s}.${var.custom_domain_subdomain_zone}/" }
    public_ip          = module.region_a.web_targets.public_ip
    eip_allocation_id  = module.region_a.web_targets.eip_allocation_id
    floating_ip        = module.region_a.web_targets.floating_ip
    anchor_floating_ip = module.region_a.web_targets.anchor_floating_ip
    edge_ip            = module.region_a.web_targets.edge_ip
    vpc_cidr           = module.region_a.web_targets.vpc_cidr
    instance_ids       = module.region_a.web_targets.instance_ids
    fw_untrust_eni_ids = module.region_a.web_targets.fw_untrust_eni_ids
    region             = var.region_a
  } : null
}
