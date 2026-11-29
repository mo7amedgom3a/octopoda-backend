resource "aws_db_subnet_group" "orders" {
  name       = "orders-db-subnets"
  subnet_ids = [aws_subnet.private_a.id, aws_subnet.private_b.id]

  tags = local.tags
}

resource "aws_db_parameter_group" "orders" {
  name   = "orders-postgres16"
  family = "postgres16"

  parameter {
    name  = "log_statement"
    value = "all"
  }

  tags = local.tags
}

resource "aws_db_instance" "orders" {
  identifier              = "orders-db"
  engine                  = "postgres"
  engine_version          = "16.4"
  instance_class          = "db.t3.medium"
  allocated_storage       = 20
  storage_encrypted       = true
  multi_az                = true
  username                = "orders"
  password                = "Octopoda-Demo-Passw0rd!"
  db_subnet_group_name    = aws_db_subnet_group.orders.name
  parameter_group_name    = aws_db_parameter_group.orders.name
  vpc_security_group_ids  = [aws_security_group.app.id]
  skip_final_snapshot     = true
  backup_retention_period = 7
  deletion_protection     = false

  tags = merge(local.tags, { Name = "orders-db" })
}
