# Migration: CloudFormation → Terraform

| CloudFormation resource | Terraform address |
|---|---|
| `ExportsBucket` (AWS::S3::Bucket) | `aws_s3_bucket.exports` + `aws_s3_bucket_versioning.exports`, `aws_s3_bucket_server_side_encryption_configuration.exports`, `aws_s3_bucket_lifecycle_configuration.exports`, `aws_s3_bucket_public_access_block.exports` |
| `OrdersDLQ` (AWS::SQS::Queue) | `aws_sqs_queue.orders_dlq` |
| `OrdersQueue` (AWS::SQS::Queue) | `aws_sqs_queue.orders` |
| `WorkerRole` (AWS::IAM::Role) | `aws_iam_role.worker` + `aws_iam_role_policy.worker` |

Parameters became `var.environment` (with validation) and `var.retention_days`;
the `IsProduction` condition became `local.is_production`.

## Manual follow-up

To adopt the existing stack without recreating resources, import before the
first apply (replace placeholders), then delete the CloudFormation stack with
`DeletionPolicy: Retain` set on every resource:

```sh
terraform import aws_s3_bucket.exports orders-exports-<env>-<account_id>
terraform import aws_sqs_queue.orders_dlq https://sqs.<region>.amazonaws.com/<account_id>/orders-dlq-<env>
terraform import aws_sqs_queue.orders https://sqs.<region>.amazonaws.com/<account_id>/orders-<env>
terraform import aws_iam_role.worker orders-worker-<env>
terraform import aws_iam_role_policy.worker orders-worker-<env>:orders-worker
```
