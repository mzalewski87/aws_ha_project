###############################################################################
# modules/tools_host — outputs
###############################################################################

output "instance_id" {
  description = "Tools host instance id (aws ssm start-session --target <id>)."
  value       = aws_instance.tools.id
}

output "private_ip" {
  description = "Private address of the tools host."
  value       = aws_instance.tools.private_ip
}

output "ami_id" {
  description = "Kali image the host was launched from (later images are ignored: the host is never replaced)."
  value       = aws_instance.tools.ami
}
