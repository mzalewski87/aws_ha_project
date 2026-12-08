###############################################################################
# modules/panel — lab admin panel (read-only), redundant across AZs
#
#   internet -> ALB :443 (ACM) -> panel host :8080 (one per AZ; gunicorn + Flask)
#                                   |-> LDAP :389 -> DC (AD login, panel-admins / panel-operators)
#                                   '-> HTTPS :443 -> firewall mgmt IPs (read-only admin)
#
# Lives in the management VPC, i.e. OUTSIDE the firewall data path it reports on:
# failing a firewall over does not take the panel down. Two hosts in two AZs
# behind one ALB, so losing a host or an AZ keeps the panel reachable.
# Viewers only read (HA state, topology, policy simulation). Operators can run failover
# tests: with enable_failover the hosts' role may stop/start the two firewall instances
# (nothing else in EC2), and the firewall account (role panel-ro, scripts/panel-setup.sh)
# can run XML-API operational commands — which include HA suspend and also restart, so
# treat the panel login like firewall admin access. Secrets come from Secrets Manager.
###############################################################################

terraform {
  required_providers {
    aws    = { source = "hashicorp/aws" }
    random = { source = "hashicorp/random" }
  }
}

data "aws_region" "current" {}

data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

resource "random_password" "session" {
  length  = 48
  special = false
}

resource "random_password" "fw_ro" {
  length  = 24
  special = false
}

resource "aws_secretsmanager_secret" "panel" {
  name                    = "${var.name_prefix}-panel"
  recovery_window_in_days = 0
  tags                    = var.tags
}

resource "aws_secretsmanager_secret_version" "panel" {
  secret_id = aws_secretsmanager_secret.panel.id
  secret_string = jsonencode({
    session_secret = random_password.session.result
    fw_user        = var.fw_readonly_user
    fw_password    = random_password.fw_ro.result
  })
}

# --- Security groups --------------------------------------------------------
resource "aws_security_group" "alb" {
  name        = "${var.name_prefix}-panel-alb"
  description = "Panel ALB: 443 (and 80 for the HTTPS redirect)"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = "${var.name_prefix}-panel-alb" })

  ingress {
    description = "HTTPS"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = var.alb_ingress_cidrs
  }
  ingress {
    description = "HTTP (redirect only)"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = var.alb_ingress_cidrs
  }
  egress {
    description     = "To panel hosts"
    from_port       = 8080
    to_port         = 8080
    protocol        = "tcp"
    security_groups = [aws_security_group.host.id]
  }
}

resource "aws_security_group" "host" {
  name        = "${var.name_prefix}-panel-host"
  description = "Panel host: 8080 from the ALB only; no SSH (SSM)"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = "${var.name_prefix}-panel-host" })

  egress {
    description = "All outbound (package installs, SSM, LDAP to the DC and API to the firewalls via TGW)"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group_rule" "host_from_alb" {
  type                     = "ingress"
  description              = "Panel web from the ALB"
  from_port                = 8080
  to_port                  = 8080
  protocol                 = "tcp"
  security_group_id        = aws_security_group.host.id
  source_security_group_id = aws_security_group.alb.id
}

# --- IAM (SSM + read own secret; nothing else) -------------------------------
data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "host" {
  name               = "${var.name_prefix}-panel"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "ssm" {
  role       = aws_iam_role.host.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "secret" {
  name = "read-panel-secret"
  role = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = ["secretsmanager:GetSecretValue"]
      Resource = concat([aws_secretsmanager_secret.panel.arn, aws_secretsmanager_secret.app.arn, aws_secretsmanager_secret.app_fvp.arn,
        aws_secretsmanager_secret.app_static.arn],
      aws_secretsmanager_secret.threatvault[*].arn)
    }]
  })
}

data "aws_caller_identity" "current" {}

# Failover tests: the ONLY EC2 rights of the panel. Describe is not resource-scoped by AWS;
# stop/start are limited to the firewall instances themselves.
locals {
  all_units = merge([for k, p in var.pairs : { for n, u in p.units : n => merge(u, { region = p.region }) }]...)
}

resource "aws_iam_role_policy" "topology" {
  count = length(var.pairs) > 0 ? 1 : 0
  name  = "read-topology-and-runs"
  role  = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # Read-only; AWS does not scope these Describe calls to resources.
        Effect   = "Allow"
        Action   = ["ec2:DescribeInstances", "ec2:DescribeAddresses", "ec2:DescribeRouteTables"]
        Resource = "*"
      },
      {
        # Read-only: which region's portal Global Accelerator considers healthy.
        Effect   = "Allow"
        Action   = ["globalaccelerator:ListListeners", "globalaccelerator:ListEndpointGroups", "globalaccelerator:DescribeAccelerator"]
        Resource = var.ga_arn != "" ? [var.ga_arn, "${var.ga_arn}/*"] : ["*"]
      },
      {
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem", "dynamodb:GetItem", "dynamodb:Scan", "dynamodb:UpdateItem", "dynamodb:DeleteItem"]
        Resource = aws_dynamodb_table.runs.arn
      }
    ]
  })
}

resource "aws_iam_role_policy" "failover" {
  count = var.enable_failover ? 1 : 0
  name  = "failover-tests-firewalls-only"
  role  = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = ["ec2:StopInstances", "ec2:StartInstances"]
        Resource = [
          for u in values(local.all_units) :
          "arn:aws:ec2:${u.region}:${data.aws_caller_identity.current.account_id}:instance/${u.id}"
        ]
      }
    ]
  })
}

# Topology (firewall pairs of every region, their mgmt IPs / instance and ENI ids, the GA ARN)
# lives in an SSM parameter the app re-reads every minute — NOT in user_data. The hosts are
# create_before_destroy; anything their user_data references is forced into
# create_before_destroy too, and with firewall ENI ids in it a firewall rebuild failed with
# "InvalidIPAddress.InUse" (seen live). Now a firewall change only rewrites this parameter.
# Name starts with /panel/, not with the prefix: SSM reserves names beginning with "aws" or "ssm"
# (any case), and the lab prefix is "awsscm" ("No access to reserved parameter name", seen live).
resource "aws_ssm_parameter" "topology" {
  name = "/panel/${var.name_prefix}/topology"
  type = "String"
  tier = "Standard"
  # The "fvp" key only exists when the demo is on, so the value is unchanged without it.
  value = jsonencode(merge({
    pairs  = var.pairs
    ga_arn = var.ga_arn
    fw_ips = var.fw_mgmt_ips
    }, var.fvp_demo_target == "" ? {} : { fvp = { enabled = true, target = var.fvp_demo_target, port = 80, tv_secret = aws_secretsmanager_secret.threatvault[0].name } },
    var.web_shell ? { shell = { tag = var.name_prefix, document = aws_ssm_document.shell[0].name } } : {},
    { audit_log_group = aws_cloudwatch_log_group.audit.name },
  length(var.web_sites) > 0 ? { web = var.web_sites } : {}))
  tags = var.tags
}

# FVP demo: the organisation's Threat Vault API key, for the cloud analysis reports behind a threat
# log's Cloud Report ID (a firewall cannot fetch them itself). Created EMPTY: the value is put in
# out of band with scripts/panel-threatvault-key.sh, so the key never reaches Terraform state.
resource "aws_secretsmanager_secret" "threatvault" {
  count                   = var.fvp_demo_target == "" ? 0 : 1
  name                    = "${var.name_prefix}-panel-threatvault"
  description             = "Threat Vault API key for the admin panel's FVP cloud reports (set with scripts/panel-threatvault-key.sh)."
  recovery_window_in_days = 0
  tags                    = var.tags
}

# Web shell session document: like the default SSM-SessionManagerRunShell, but the session starts
# bash as a login shell in the home directory instead of plain sh. Own document, so the account's
# Session Manager preferences stay untouched. Names starting with "aws" are reserved, hence the
# prefix at the end.
resource "aws_ssm_document" "shell" {
  count           = var.web_shell ? 1 : 0
  name            = "PanelShell-${var.name_prefix}"
  document_type   = "Session"
  document_format = "JSON"
  content = jsonencode({
    schemaVersion = "1.0"
    description   = "Admin panel web shell: bash login shell"
    sessionType   = "Standard_Stream"
    inputs = {
      s3BucketName        = ""
      s3KeyPrefix         = ""
      s3EncryptionEnabled = true
      # Full session transcript, streamed while the session runs (survives the host it ran on).
      # Encryption flag false: true would demand a KMS-encrypted log group.
      cloudWatchLogGroupName      = aws_cloudwatch_log_group.sessions[0].name
      cloudWatchEncryptionEnabled = false
      cloudWatchStreamingEnabled  = true
      kmsKeyId                    = ""
      runAsEnabled                = false
      runAsDefaultUser            = ""
      idleSessionTimeout          = "20"
      maxSessionDuration          = ""
      shellProfile = {
        windows = ""
        linux   = "cd ~ && exec bash -l"
      }
    }
  })
  tags = var.tags
}

# Web shell: Session Manager sessions ONLY on instances tagged PanelShell=<prefix> (the panel hosts
# themselves and, with the web targets, web1-web4), with the default shell document, and ending
# only the role's own sessions. Describe is needed to list the tagged hosts.
resource "aws_iam_role_policy" "shell" {
  count = var.web_shell ? 1 : 0
  name  = "web-shell-tagged-hosts-only"
  role  = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Allow"
        Action    = ["ssm:StartSession"]
        Resource  = ["arn:aws:ec2:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:instance/*"]
        Condition = { StringEquals = { "ssm:resourceTag/PanelShell" = var.name_prefix } }
      },
      {
        Effect = "Allow"
        Action = ["ssm:StartSession"]
        # Only the panel's own session document (bash). Account-scoped ARN: the AWS-owned form
        # "...::document/..." was refused live (AccessDenied).
        Resource = [aws_ssm_document.shell[0].arn]
      },
      {
        Effect   = "Allow"
        Action   = ["ssm:TerminateSession", "ssm:ResumeSession"]
        Resource = ["arn:aws:ssm:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:session/*"] # session ids of an instance role do not carry a predictable prefix
      },
      {
        Effect   = "Allow"
        Action   = ["ec2:DescribeInstances"]
        Resource = "*"
      }
    ]
  })
}

# ---- Logs that outlive the hosts ------------------------------------------------------------
# The panel hosts are rebuilt on every panel change; journald went with them, and so did the audit
# trail. The app now also ships every audit record to CloudWatch Logs (auditlog.py), and the shell
# document streams each session's full transcript (on whichever tagged host it ran).
# Names under /panel/<prefix>/: web_targets and tools_host derive the sessions group by the same rule.
resource "aws_cloudwatch_log_group" "audit" {
  name              = "/panel/${var.name_prefix}/audit"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

resource "aws_cloudwatch_log_group" "sessions" {
  count             = var.web_shell ? 1 : 0
  name              = "/panel/${var.name_prefix}/shell-sessions"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

resource "aws_iam_role_policy" "logs" {
  name = "panel-audit-and-session-logs"
  role = aws_iam_role.host.id
  policy = jsonencode({
    Version = "2012-10-17"
    # Statements 2-3 only with the shell: the panel hosts are shell targets too, and their SSM agent
    # writes the session transcripts (DescribeLogGroups has no resource scoping).
    Statement = slice([
      { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"], Resource = ["${aws_cloudwatch_log_group.audit.arn}:*"] },
      { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"], Resource = ["arn:aws:logs:*:*:log-group:/panel/${var.name_prefix}/shell-sessions:*"] },
      { Effect = "Allow", Action = ["logs:DescribeLogGroups"], Resource = ["*"] },
    ], 0, var.web_shell ? 3 : 1)
  })
}

resource "aws_iam_role_policy" "topology_param" {
  name = "read-panel-topology"
  role = aws_iam_role.host.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = ["ssm:GetParameter"], Resource = aws_ssm_parameter.topology.arn }]
  })
}

resource "aws_iam_instance_profile" "host" {
  name = "${var.name_prefix}-panel"
  role = aws_iam_role.host.name
  tags = var.tags
}

# --- Hosts: one per AZ -------------------------------------------------------
locals {
  base_dn = join(",", [for p in split(".", var.domain_name) : "DC=${p}"])

  # The application code travels in a second secret, not in user_data: EC2 caps user_data at
  # 16 KB and the Python files alone exceed it. The host fetches it with its instance role.
  # Every .py/.js/.css under app/ except the unit tests, gzipped. A secret holds at most 64 KB, so
  # the code travels in three secrets: the panel's Python core, the FVP demo's Python modules
  # (fvp_*.py, threatvault.py) and the static files (app/static/).
  app_files = {
    for f in fileset("${path.module}/app", "**") : f => file("${path.module}/app/${f}")
    if !startswith(basename(f), "test_") && length(regexall("\\.(py|js|css)$", f)) > 0
  }
  # Second secret: the FVP modules plus self-contained helpers (shell, CloudWatch audit sink,
  # stale-while-revalidate snapshots), moved there to keep the core below the 64 KB limit. The host
  # unpacks all three into one dir.
  fvp_files      = [for f in keys(local.app_files) : f if startswith(f, "fvp_") || contains(["threatvault.py", "shell_core.py", "auditlog.py", "swr.py"], f)]
  app_bundle     = base64gzip(jsonencode({ for f, c in local.app_files : f => c if !startswith(f, "static/") && !contains(local.fvp_files, f) }))
  app_fvp_bundle = base64gzip(jsonencode({ for f, c in local.app_files : f => c if contains(local.fvp_files, f) }))
  # The optional logo (var.logo_svg, supplied from outside the repo) rides with the static files.
  app_static_bundle = base64gzip(jsonencode(merge({ for f, c in local.app_files : f => c if startswith(f, "static/") },
  var.logo_svg == "" ? {} : { "brand/logo.svg" = var.logo_svg })))
}

# Failover runs (progress + history), shared by both hosts.
resource "aws_dynamodb_table" "runs" {
  name         = "${var.name_prefix}-panel-runs"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "id"

  attribute {
    name = "id"
    type = "S"
  }
  point_in_time_recovery {
    enabled = false
  }
  tags = var.tags
}

resource "aws_secretsmanager_secret" "app" {
  name                    = "${var.name_prefix}-panel-app"
  recovery_window_in_days = 0
  tags                    = var.tags
}

resource "aws_secretsmanager_secret_version" "app" {
  secret_id     = aws_secretsmanager_secret.app.id
  secret_string = local.app_bundle

  lifecycle {
    precondition {
      condition     = length(local.app_bundle) <= 65536
      error_message = "The panel's Python bundle exceeds the 64 KB secret limit; split it further."
    }
  }
}

resource "aws_secretsmanager_secret" "app_fvp" {
  name                    = "${var.name_prefix}-panel-fvp"
  recovery_window_in_days = 0
  tags                    = var.tags
}

resource "aws_secretsmanager_secret_version" "app_fvp" {
  secret_id     = aws_secretsmanager_secret.app_fvp.id
  secret_string = local.app_fvp_bundle

  lifecycle {
    precondition {
      condition     = length(local.app_fvp_bundle) <= 65536
      error_message = "The panel's FVP bundle exceeds the 64 KB secret limit; split it further."
    }
  }
}

resource "aws_secretsmanager_secret" "app_static" {
  name                    = "${var.name_prefix}-panel-static"
  recovery_window_in_days = 0
  tags                    = var.tags
}

resource "aws_secretsmanager_secret_version" "app_static" {
  secret_id     = aws_secretsmanager_secret.app_static.id
  secret_string = local.app_static_bundle

  lifecycle {
    precondition {
      condition     = length(local.app_static_bundle) <= 65536
      error_message = "The panel's static bundle exceeds the 64 KB secret limit; split it further."
    }
  }
}

resource "aws_instance" "panel" {
  count                  = length(var.host_subnet_ids)
  ami                    = data.aws_ssm_parameter.al2023.value
  instance_type          = var.instance_type
  subnet_id              = var.host_subnet_ids[count.index]
  vpc_security_group_ids = [aws_security_group.host.id]
  iam_instance_profile   = aws_iam_instance_profile.host.name
  key_name               = var.key_name

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required"
  }
  root_block_device {
    volume_size = 20
    encrypted   = true
  }

  # No secrets here: the host fetches them from Secrets Manager with its role.
  user_data = templatefile("${path.module}/templates/user-data.sh.tpl", {
    region      = data.aws_region.current.region
    secret_id   = aws_secretsmanager_secret.panel.id
    ldap_host   = var.ldap_host
    domain      = var.domain_name
    netbios     = upper(split(".", var.domain_name)[0])
    base_dn     = local.base_dn
    admin_group = var.admin_group
    spoke_host  = var.spoke_host
    # Failover tests (empty map = disabled; the app then hides the controls).
    # The NAME as a plain string, not aws_ssm_parameter.topology.name: a reference would make the
    # hosts depend on the parameter and, through it, on the firewall ENIs again.
    topo_param       = "/panel/${var.name_prefix}/topology"
    failover_enabled = var.enable_failover ? "1" : "0"
    runs_table       = aws_dynamodb_table.runs.name
    operator_group   = var.operator_group
    shell_group      = var.shell_group
    gp_fqdn          = var.gp_portal_fqdn
    app_secret_ids   = "${aws_secretsmanager_secret.app.id} ${aws_secretsmanager_secret.app_fvp.id} ${aws_secretsmanager_secret.app_static.id}"
    app_sha          = sha256("${local.app_bundle}${local.app_fvp_bundle}${local.app_static_bundle}") # new code => new user_data => the hosts are replaced
  })
  user_data_replace_on_change = true

  # A new AL2023 release must not replace the hosts (code/config changes still do, through
  # user_data). New hosts come up before the old ones go, so the panel stays reachable.
  lifecycle {
    ignore_changes        = [ami]
    create_before_destroy = true
  }

  # PanelShell: the web shell may open a session on this host (IAM is scoped to the tag).
  tags = merge(var.tags, { Name = "${var.name_prefix}-panel-${count.index + 1}" },
  var.web_shell ? { PanelShell = var.name_prefix, PanelShellRole = "panel host" } : {})

  depends_on = [aws_secretsmanager_secret_version.panel, aws_secretsmanager_secret_version.app, aws_secretsmanager_secret_version.app_fvp,
  aws_secretsmanager_secret_version.app_static]
}

# --- ALB --------------------------------------------------------------------
resource "aws_lb" "this" {
  name                       = "${var.name_prefix}-panel"
  load_balancer_type         = "application"
  internal                   = false
  subnets                    = var.alb_subnet_ids
  security_groups            = [aws_security_group.alb.id]
  idle_timeout               = 3600 # web shell WebSockets (the page also sends a keep-alive every 25 s)
  drop_invalid_header_fields = true
  tags                       = var.tags
}

resource "aws_lb_target_group" "this" {
  name     = "${var.name_prefix}-panel"
  port     = 8080
  protocol = "HTTP"
  vpc_id   = var.vpc_id

  health_check {
    path                = "/health"
    matcher             = "200"
    interval            = 15
    healthy_threshold   = 2
    unhealthy_threshold = 2
  }
  stickiness {
    type    = "lb_cookie"
    enabled = true
  }
  tags = var.tags
}

resource "aws_lb_target_group_attachment" "this" {
  count            = length(aws_instance.panel)
  target_group_arn = aws_lb_target_group.this.arn
  target_id        = aws_instance.panel[count.index].id
  port             = 8080
}

resource "aws_lb_listener" "https" {
  load_balancer_arn = aws_lb.this.arn
  port              = 443
  protocol          = "HTTPS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = var.certificate_arn

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.this.arn
  }
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.this.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type = "redirect"
    redirect {
      status_code = "HTTP_301"
      port        = "443"
      protocol    = "HTTPS"
    }
  }
}
