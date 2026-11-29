# Deliberately unsupported by the catalog: it is the `generic` case the import report must list.
resource "aws_cloudwatch_dashboard" "orders" {
  dashboard_name = "orders-ops"

  dashboard_body = jsonencode({
    widgets = [
      {
        type   = "metric"
        width  = 12
        height = 6
        properties = {
          title   = "Orders queue depth"
          region  = "me-central-1"
          metrics = [["AWS/SQS", "ApproximateNumberOfMessagesVisible", "QueueName", "orders-queue"]]
        }
      }
    ]
  })
}
