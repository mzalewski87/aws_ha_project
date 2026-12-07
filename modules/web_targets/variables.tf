###############################################################################
# modules/web_targets — variables
#
# Public web targets for Frontier Virtual Patching / threat prevention demos:
# an nginx edge plus four common stacks (WordPress, Drupal, Tomcat + Jenkins,
# Next.js) in their own spoke VPC, published through the firewalls on a second
# floating IP. See main.tf for the traffic path.
###############################################################################

variable "name_prefix" {
  description = "Name prefix, e.g. \"awsha-a\"."
  type        = string
}

variable "region" {
  description = "AWS region (the edge reads its TLS secret here)."
  type        = string
}

variable "vpc_id" {
  description = "Web spoke VPC ID."
  type        = string
}

variable "subnet_id" {
  description = "Web spoke workload subnet (all five hosts sit in it, fixed addresses)."
  type        = string
}

variable "subnet_cidr" {
  description = "CIDR of subnet_id; host addresses are cidrhost(subnet_cidr, 10..14)."
  type        = string
}

variable "zone" {
  description = "DNS zone the sites live in: web1.<zone> .. web4.<zone>."
  type        = string
}

variable "tls_cert_pem" {
  description = "Certificate (leaf + chain, PEM) the edge serves; the Let's Encrypt wildcard of the zone. The firewall decrypts with the same certificate (SSL Inbound Inspection), so both ends present it."
  type        = string
  sensitive   = true
  default     = ""
}

variable "tls_key_pem" {
  description = "Private key of tls_cert_pem."
  type        = string
  sensitive   = true
  default     = ""
}

variable "instance_types" {
  description = "Instance type per role. Jenkins on Tomcat needs the memory of a t3.medium."
  type        = map(string)
  default = {
    edge      = "t3.small"
    wordpress = "t3.small"
    drupal    = "t3.small"
    tomcat    = "t3.medium"
    nextjs    = "t3.small"
  }
}

variable "web_shell" {
  description = "Tag the hosts PanelShell=<name_prefix> so the panel's Shell tab can open a terminal on them."
  type        = bool
  default     = false
}

variable "key_name" {
  description = "Optional EC2 key pair name."
  type        = string
  default     = null
}

variable "tags" {
  description = "Extra tags merged onto every resource."
  type        = map(string)
  default     = {}
}
