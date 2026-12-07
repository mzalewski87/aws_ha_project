variable "name_prefix" {
  type = string
}
variable "vpc_id" {
  description = "Management VPC (outside the firewall data path under test)."
  type        = string
}
variable "alb_subnet_ids" {
  description = "Public subnets (>= 2 AZs) for the internet-facing ALB."
  type        = list(string)
}
variable "host_subnet_ids" {
  description = "Private subnets (NAT egress for pip/dnf), one per AZ; one panel host is created in each."
  type        = list(string)
}
variable "certificate_arn" {
  description = "Issued ACM certificate (same region as the ALB) for the panel hostname."
  type        = string
}
variable "instance_type" {
  type    = string
  default = "t3.small"
}
variable "key_name" {
  type = string
}
variable "alb_ingress_cidrs" {
  description = "CIDRs allowed to reach the ALB. The AD login (group-gated, rate-limited) is the control; narrow this to harden."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}
variable "ldap_host" {
  description = "Domain controller IP used for the AD login bind."
  type        = string
}
variable "domain_name" {
  description = "AD DNS domain, e.g. panw.labs."
  type        = string
}
variable "admin_group" {
  description = "AD group whose members may sign in read-only (viewer). Members of operator_group sign in without it."
  type        = string
  default     = "panel-admins"
}
variable "fw_mgmt_ips" {
  description = "Management IPs of the firewall pair (XML API, read-only admin)."
  type        = list(string)
}
variable "fw_readonly_user" {
  description = "Restricted firewall admin the panel uses (custom role panel-ro, created by scripts/panel-setup.sh)."
  type        = string
  default     = "panelro"
}
variable "spoke_host" {
  description = "Default source address pre-filled in the simulation form (a spoke workload)."
  type        = string
  default     = "10.12.0.10"
}
variable "tags" {
  type    = map(string)
  default = {}
}
variable "enable_failover" {
  description = "Allow operators to run failover tests from the panel. Gives the hosts an IAM role that can stop/start ONLY the firewall instances in fw_map."
  type        = bool
  default     = false
}
variable "pairs" {
  description = "Firewall pairs, one per region: key => {label, region, eip_allocation_id, public_ip, units = {name => {ip (XML API), id (EC2, failover tests), untrust_eni / trust_eni (topology: who holds the EIP, who gets the routes)}}}. Unit names unique across pairs."
  type = map(object({
    label             = string
    region            = string
    eip_allocation_id = string
    public_ip         = string
    units = map(object({
      ip          = string
      id          = string
      untrust_eni = string
      trust_eni   = string
    }))
  }))
  default = {}
}
variable "operator_group" {
  description = "AD group whose members may sign in and run failover tests (admin_group membership not needed)."
  type        = string
  default     = "panel-operators"
}
variable "gp_portal_fqdn" {
  description = "GlobalProtect portal FQDN probed during failover tests to measure the outage. Empty = no probe."
  type        = string
  default     = ""
}
variable "fvp_demo_target" {
  description = "Frontier Virtual Patching demo: lab server (IPv4) the panel sends the demo session to, through the firewalls (port 80). Empty = no FVP page. Travels in the topology parameter, so toggling it never replaces the hosts."
  type        = string
  default     = ""
}
variable "web_shell" {
  description = "Web shell tab: an interactive terminal (xterm.js over a WebSocket, AWS Session Manager behind it) with sudo on the hosts tagged PanelShell=<name_prefix> (both panel hosts, plus the web targets when they exist). Only for members of shell_group, with a sign-in in the last 30 minutes; every session and typed line is audited. Off by default: the panel ALB is internet-facing."
  type        = bool
  default     = false
}
variable "web_sites" {
  description = "Web targets shown on the Shell page: site -> {url, what, login}. Empty = no card."
  type        = map(object({ url = string, what = string, login = string }))
  default     = {}
}

variable "shell_group" {
  description = "AD group (in CN=Users) whose members may open the web shell (in addition to being able to sign in)."
  type        = string
  default     = "panel-shell"
}
variable "logo_svg" {
  description = "Contents of the official Palo Alto Networks logo (SVG, positive variant) for the header and the PDF reports. Supplied at deploy time from outside the repo (root panel_logo_file); empty = the text \"Palo Alto Networks\". It travels in the static-files secret as brand/logo.svg; the panel only re-emits its plain shapes (brand.py)."
  type        = string
  default     = ""
  validation {
    condition     = var.logo_svg == "" || (length(var.logo_svg) <= 32768 && can(regex("<svg[\\s>]", var.logo_svg)))
    error_message = "logo_svg must be an SVG document of at most 32 KB."
  }
}
variable "ga_arn" {
  description = "Global Accelerator ARN in front of the portal (topology: endpoint health per region). Empty = no GA."
  type        = string
  default     = ""
}

variable "log_retention_days" {
  description = "Retention of the panel's audit log and the shell session transcripts in CloudWatch Logs."
  type        = number
  default     = 365
}
