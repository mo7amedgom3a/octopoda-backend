resource "aws_s3_bucket" "invoices" {
  bucket        = "orders-invoices-demo"
  force_destroy = true

  tags = merge(local.tags, { Name = "orders-invoices" })
}
