output "alb_dns_name" {
  value = aws_lb.this.dns_name
}
output "alb_zone_id" {
  value = aws_lb.this.zone_id
}
output "instance_ids" {
  value = aws_instance.panel[*].id
}
output "security_group_id" {
  description = "Host SG — the DC's SG should allow LDAP (TCP 389) from the panel subnets."
  value       = aws_security_group.host.id
}
output "secret_arn" {
  description = "Secrets Manager secret with the panel's session key and the read-only firewall admin password."
  value       = aws_secretsmanager_secret.panel.arn
}
output "alb_arn" {
  description = "Panel ALB ARN (the WAF web ACL is attached to it)."
  value       = aws_lb.this.arn
}

output "threatvault_secret" {
  description = "Secrets Manager secret (name) for the Threat Vault API key of the FVP cloud reports; null without the FVP demo."
  value       = one(aws_secretsmanager_secret.threatvault[*].name)
}

output "log_groups" {
  description = "CloudWatch log groups: audit (every panel audit record) and sessions (shell transcripts, null without the shell)."
  value = {
    audit    = aws_cloudwatch_log_group.audit.name
    sessions = var.web_shell ? aws_cloudwatch_log_group.sessions[0].name : null
  }
}
