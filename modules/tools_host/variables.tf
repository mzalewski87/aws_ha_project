###############################################################################
# modules/tools_host — inputs
###############################################################################

variable "name_prefix" {
  description = "Prefix for every resource name."
  type        = string
}

variable "region" {
  description = "AWS region (SSM agent download)."
  type        = string
}

variable "vpc_id" {
  description = "Management VPC."
  type        = string
}

variable "subnet_id" {
  description = "Private subnet with NAT egress (no inbound from the internet)."
  type        = string
}

variable "instance_type" {
  description = "Instance size (Metasploit wants 4+ GB of memory)."
  type        = string
  default     = "t3.large"
}

variable "volume_size" {
  description = "Root disk in GB (the toolset with Metasploit and SecLists takes ~15 GB)."
  type        = number
  default     = 60
}

variable "termination_protection" {
  description = "EC2 termination protection. Set to false (apply) before a teardown that removes the host."
  type        = bool
  default     = true
}

variable "web_shell" {
  description = "Tag the host PanelShell=<name_prefix> so the panel's Shell tab can open a terminal on it."
  type        = bool
  default     = false
}

variable "key_name" {
  description = "EC2 key pair (optional; access is through Session Manager)."
  type        = string
  default     = null
}

variable "tags" {
  description = "Common tags."
  type        = map(string)
  default     = {}
}
