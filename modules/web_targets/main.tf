###############################################################################
# modules/web_targets — main
#
# Five Ubuntu 24.04 hosts in the web spoke, published to the internet through the
# firewall pair so threat prevention (and Frontier Virtual Patching, when it is on)
# sees real-world scanning and exploit attempts against popular stacks:
#
#   web1.<zone>  WordPress (nginx + PHP-FPM + MariaDB)        cidrhost(subnet, 11)
#   web2.<zone>  Drupal (Apache + mod_php + MariaDB)          cidrhost(subnet, 12)
#   web3.<zone>  Tomcat 10.1, Jenkins LTS as /jenkins          cidrhost(subnet, 13)
#   web4.<zone>  Next.js (App Router, server actions)          cidrhost(subnet, 14)
#   edge         nginx: TLS + routing by Host to the four      cidrhost(subnet, 10)
#
# Path: client -> web EIP -> firewall untrust (second floating IP, .101) -> DNAT to the
# edge WITHOUT source NAT -> edge -> backend. The firewall decrypts HTTPS with the same
# Let's Encrypt wildcard the edge serves (SSL Inbound Inspection), so it inspects the
# cleartext, and every log (firewall, edge, apps) carries the real client address.
# Return traffic leaves the spoke through the TGW and the firewall like any spoke traffic.
#
# Nothing here is deliberately vulnerable: current packages, unattended-upgrades, weekly
# application updates (web-update.timer). The point is the attack surface that tomorrow's
# vulnerability will hit, not a known hole. Credentials are generated on each host
# (/root/web-credentials), never in Terraform.
#
# The installers run from a systemd unit that retries every 60 s (egress goes through the
# firewall, whose policy may arrive later; see modules/spoke1_app for the same pattern).
###############################################################################

terraform {
  required_providers {
    aws = { source = "hashicorp/aws" }
  }
}

locals {
  hosts = {
    # short: tag-safe (AWS tag values allow letters, digits, spaces and + - = . _ : / @ only).
    # login: where to sign in (shown in the panel); passwords are in /root/web-credentials.
    edge      = { site = "edge", offset = 10, port = 443, what = "nginx edge (TLS, routing by Host)", short = "nginx edge", login = "" }
    wordpress = { site = "web1", offset = 11, port = 80, what = "WordPress (nginx + PHP-FPM)", short = "WordPress", login = "/wp-admin/ as labadmin" }
    drupal    = { site = "web2", offset = 12, port = 80, what = "Drupal (Apache + PHP)", short = "Drupal", login = "/user/login as labadmin" }
    tomcat    = { site = "web3", offset = 13, port = 8080, what = "Tomcat 10.1 + Jenkins", short = "Tomcat + Jenkins", login = "/jenkins/ as labadmin" }
    nextjs    = { site = "web4", offset = 14, port = 3000, what = "Next.js", short = "Next.js", login = "no sign-in (public app)" }
  }
  ip = { for k, h in local.hosts : k => cidrhost(var.subnet_cidr, h.offset) }

  # Read by every role script from /etc/web-target/env.
  env = join("\n", [
    "ZONE=${var.zone}",
    "REGION=${var.region}",
    "EDGE_IP=${local.ip.edge}",
    "WEB1_IP=${local.ip.wordpress}",
    "WEB2_IP=${local.ip.drupal}",
    "WEB3_IP=${local.ip.tomcat}",
    "WEB4_IP=${local.ip.nextjs}",
    "TLS_SECRET=${aws_secretsmanager_secret.tls.name}",
  ])
}

data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]
  }
  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

# ---- Security groups ------------------------------------------------------------
# The edge sees internet source addresses (no source NAT on the firewall), so it admits
# 80/443 from anywhere; the firewall in front decides what actually reaches it.
resource "aws_security_group" "edge" {
  name        = "${var.name_prefix}-web-edge"
  description = "Web edge - HTTP/HTTPS from the internet via the firewalls (no SNAT)"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = "${var.name_prefix}-web-edge" })

  ingress {
    description = "HTTP"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  ingress {
    description = "HTTPS"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
  egress {
    description = "All outbound (backends; internet via TGW and the firewalls)"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "backend" {
  for_each = { for k, h in local.hosts : k => h if k != "edge" }

  name        = "${var.name_prefix}-${each.value.site}"
  description = "${each.value.short} - app port from the web edge only"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = "${var.name_prefix}-${each.value.site}" })

  ingress {
    description     = "App port from the edge"
    from_port       = each.value.port
    to_port         = each.value.port
    protocol        = "tcp"
    security_groups = [aws_security_group.edge.id]
  }
  egress {
    description = "All outbound (internet via TGW and the firewalls)"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

# ---- TLS certificate for the edge -----------------------------------------------------
# The edge fetches it at boot and daily (web-tls-refresh.timer), so a renewed Let's Encrypt
# certificate reaches nginx after the next `terraform apply` without replacing the host.
resource "aws_secretsmanager_secret" "tls" {
  name                    = "${var.name_prefix}-web-tls"
  description             = "TLS certificate + key of the web edge (Let's Encrypt wildcard)"
  recovery_window_in_days = 0
  tags                    = var.tags
}

resource "aws_secretsmanager_secret_version" "tls" {
  secret_id     = aws_secretsmanager_secret.tls.id
  secret_string = jsonencode({ cert = var.tls_cert_pem, key = var.tls_key_pem })
}

# ---- IAM: SSM for every host; the TLS secret for the edge only ---------------------------
data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "web" {
  for_each           = toset(["edge", "backend"])
  name               = "${var.name_prefix}-web-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "ssm" {
  for_each   = aws_iam_role.web
  role       = each.value.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# Panel shell sessions stream their transcript to CloudWatch Logs; the SSM agent on THIS host
# writes it. Group /panel/<prefix>/shell-sessions is created by modules/panel (same naming rule).
resource "aws_iam_role_policy" "session_logs" {
  for_each = var.web_shell ? aws_iam_role.web : {}
  name     = "panel-shell-session-logs"
  role     = each.value.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
      Resource = ["arn:aws:logs:*:*:log-group:/panel/${var.name_prefix}/shell-sessions:*"]
      }, {
      Effect   = "Allow"
      Action   = ["logs:DescribeLogGroups"]
      Resource = "*"
    }]
  })
}

resource "aws_iam_role_policy" "edge_tls" {
  name = "web-tls-secret"
  role = aws_iam_role.web["edge"].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["secretsmanager:GetSecretValue"]
      Resource = aws_secretsmanager_secret.tls.arn
    }]
  })
}

resource "aws_iam_instance_profile" "web" {
  for_each = aws_iam_role.web
  name     = each.value.name
  role     = each.value.name
  tags     = var.tags
}

# ---- Hosts ---------------------------------------------------------------------------------
resource "aws_instance" "web" {
  for_each = local.hosts

  # A newer Ubuntu AMI would otherwise replace every host on an unrelated apply (and wipe
  # the sites). unattended-upgrades keeps the running hosts current; recycle with -replace.
  lifecycle {
    ignore_changes = [ami]
  }
  # The installers run on the first boot only; a changed script means a new host.
  user_data_replace_on_change = true

  ami                    = data.aws_ami.ubuntu.id
  instance_type          = var.instance_types[each.key]
  subnet_id              = var.subnet_id
  private_ip             = local.ip[each.key]
  vpc_security_group_ids = [each.key == "edge" ? aws_security_group.edge.id : aws_security_group.backend[each.key].id]
  iam_instance_profile   = aws_iam_instance_profile.web[each.key == "edge" ? "edge" : "backend"].name
  key_name               = var.key_name

  user_data = templatefile("${path.module}/templates/bootstrap.sh.tpl", {
    role     = each.key
    hostname = "${var.name_prefix}-${each.value.site}"
    env      = local.env
    script   = file("${path.module}/templates/${each.key}.sh")
  })

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required"
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 20
    encrypted   = true
  }

  tags = merge(var.tags, { Name = "${var.name_prefix}-${each.value.site}", Role = "web-target-${each.key}" },
    # PanelShell: the panel's Shell tab may open a session here (its IAM is scoped to the tag).
  var.web_shell ? { PanelShell = var.name_prefix, PanelShellRole = "${each.value.site}: ${each.value.short}" } : {})

  # The secret must hold the certificate before the edge's first fetch.
  depends_on = [aws_secretsmanager_secret_version.tls, aws_iam_role_policy.edge_tls]
}

# ---- Public address ---------------------------------------------------------------------
# Associated by scripts/web-floating-ip.sh, not here: the second floating IP (.101) has to
# be on the untrust ENI of whichever firewall is ACTIVE, which Terraform cannot know (the
# HA plugin moves the addresses on failover, and the ENI lists are ignore_changes).
resource "aws_eip" "web" {
  domain = "vpc"
  tags   = merge(var.tags, { Name = "${var.name_prefix}-web-public" })
}
