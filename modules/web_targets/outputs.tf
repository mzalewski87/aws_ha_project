###############################################################################
# modules/web_targets — outputs
###############################################################################

output "public_ip" {
  description = "Public address of the sites (web1-web4 resolve here)."
  value       = aws_eip.web.public_ip
}

output "eip_allocation_id" {
  description = "Allocation id of the web EIP (scripts/web-floating-ip.sh associates it)."
  value       = aws_eip.web.id
}

output "edge_ip" {
  description = "Private address of the nginx edge (DNAT target on the firewalls)."
  value       = local.ip.edge
}

output "sites" {
  description = "Site label -> {ip, url, what, login}."
  value = { for k, h in local.hosts : h.site => {
    ip = local.ip[k], url = "https://${h.site}.${var.zone}/", what = h.what, login = h.login
  } if k != "edge" }
}

output "instance_ids" {
  description = "Role -> instance id."
  value       = { for k, i in aws_instance.web : k => i.id }
}
