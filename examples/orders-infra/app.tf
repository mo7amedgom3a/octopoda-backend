resource "aws_iam_role" "lambda" {
  name = "orders-lambda-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Allow"
        Principal = { Service = "lambda.amazonaws.com" }
        Action    = "sts:AssumeRole"
      }
    ]
  })

  tags = local.tags
}

resource "aws_cloudwatch_log_group" "lambda" {
  name              = "/aws/lambda/orders"
  retention_in_days = 14

  tags = local.tags
}

resource "aws_sqs_queue" "orders" {
  name                       = "orders-queue"
  visibility_timeout_seconds = 60
  message_retention_seconds  = 345600

  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.orders_dlq.arn
    maxReceiveCount     = 5
  })

  tags = local.tags
}

resource "aws_sqs_queue" "orders_dlq" {
  name                      = "orders-queue-dlq"
  message_retention_seconds = 1209600

  tags = local.tags
}

resource "aws_lambda_function" "orders" {
  function_name = "orders"
  description   = "Orders service: consumes the orders queue and writes invoices"
  role          = aws_iam_role.lambda.arn
  handler       = "app.handler"
  runtime       = "python3.13"
  memory_size   = 1024
  timeout       = 30

  s3_bucket = aws_s3_bucket.invoices.id
  s3_key    = "orders/function.zip"

  environment {
    variables = {
      QUEUE_URL       = aws_sqs_queue.orders.url
      INVOICES_BUCKET = aws_s3_bucket.invoices.id
      LOG_LEVEL       = "info"
    }
  }

  vpc_config {
    subnet_ids         = [aws_subnet.private_a.id, aws_subnet.private_b.id]
    security_group_ids = [aws_security_group.app.id]
  }

  tags = local.tags
}
