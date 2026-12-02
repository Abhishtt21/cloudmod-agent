output "bucket_name" {
  value = aws_s3_bucket.exports.id
}

output "queue_url" {
  value = aws_sqs_queue.orders.url
}

output "worker_role_arn" {
  value = aws_iam_role.worker.arn
}
