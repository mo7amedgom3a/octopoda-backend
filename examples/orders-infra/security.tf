resource "aws_security_group" "alb" {
  name        = "orders-alb"
  description = "Public entry point for the orders API"
  vpc_id      = aws_vpc.main.id

  tags = merge(local.tags, { Name = "orders-alb" })
}

resource "aws_security_group" "app" {
  name        = "orders-app"
  description = "Application tier: lambda and database"
  vpc_id      = aws_vpc.main.id

  tags = merge(local.tags, { Name = "orders-app" })
}

resource "aws_security_group_rule" "alb_https" {
  type              = "ingress"
  description       = "Public HTTPS"
  security_group_id = aws_security_group.alb.id
  from_port         = 443
  to_port           = 443
  protocol          = "tcp"
  cidr_blocks       = ["0.0.0.0/0"]
}

resource "aws_security_group_rule" "app_from_alb" {
  type                     = "ingress"
  description              = "Application traffic from the load balancer"
  security_group_id        = aws_security_group.app.id
  from_port                = 8080
  to_port                  = 8080
  protocol                 = "tcp"
  source_security_group_id = aws_security_group.alb.id
}
