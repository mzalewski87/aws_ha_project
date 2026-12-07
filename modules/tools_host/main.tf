###############################################################################
# modules/tools_host — a PERSISTENT Kali Linux tools host in the management VPC
#
# For hands-on testing (nmap, wpscan, nikto, sqlmap, nuclei, Metasploit, ...) against the
# lab's own targets. Unlike the panel hosts (rebuilt on every panel code change), this host
# is never replaced by Terraform: AMI and user_data changes are ignored, and EC2 termination
# protection is on. Whatever is installed on it stays until someone removes the instance.
#
# Image: the official "Kali Linux by Kali" AWS Marketplace listing (free; one-time
# subscription per account: https://aws.amazon.com/marketplace/pp?sku=7lgvy7mt78lgoi4lant0znp5h).
# The image ships without the SSM agent and without the tools; user_data installs both once,
# at first boot. Access: Session Manager only (no inbound rule), e.g. the panel's Shell tab.
###############################################################################

data "aws_ami" "kali" {
  most_recent = true
  owners      = ["aws-marketplace"]
  filter {
    name   = "product-code"
    values = ["7lgvy7mt78lgoi4lant0znp5h"]
  }
  filter {
    name   = "name"
    values = ["debian-kali-last-snapshot-amd64-*"]
  }
  filter {
    name   = "architecture"
    values = ["x86_64"]
  }
}

resource "aws_security_group" "tools" {
  name        = "${var.name_prefix}-tools"
  description = "Kali tools host: no inbound, all outbound"
  vpc_id      = var.vpc_id
  egress {
    description = "All outbound (scans go out through the NAT gateway)"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
  tags = merge(var.tags, { Name = "${var.name_prefix}-tools" })
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "tools" {
  name               = "${var.name_prefix}-tools"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.tools.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

# Panel shell sessions stream their transcript to CloudWatch Logs; the SSM agent on THIS host
# writes it. Group /panel/<prefix>/shell-sessions is created by modules/panel (same naming rule).
resource "aws_iam_role_policy" "session_logs" {
  count = var.web_shell ? 1 : 0
  name  = "panel-shell-session-logs"
  role  = aws_iam_role.tools.id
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

resource "aws_iam_instance_profile" "tools" {
  name = "${var.name_prefix}-tools"
  role = aws_iam_role.tools.name
}

resource "aws_instance" "tools" {
  ami                     = data.aws_ami.kali.id
  instance_type           = var.instance_type
  subnet_id               = var.subnet_id
  vpc_security_group_ids  = [aws_security_group.tools.id]
  iam_instance_profile    = aws_iam_instance_profile.tools.name
  key_name                = var.key_name
  disable_api_termination = var.termination_protection

  user_data = templatefile("${path.module}/templates/user-data.sh.tpl", {
    region   = var.region
    hostname = "${var.name_prefix}-tools"
  })

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required"
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = var.volume_size
    encrypted   = true
  }

  tags = merge(var.tags, { Name = "${var.name_prefix}-tools", Role = "tools" },
  var.web_shell ? { PanelShell = var.name_prefix, PanelShellRole = "tools: Kali Linux" } : {})

  lifecycle {
    # Never rebuild the host: a newer Kali image or an edited install script must not wipe
    # what the operator installed. Changes to user_data apply only to a host built from scratch.
    ignore_changes = [ami, user_data, user_data_base64]
  }
}
