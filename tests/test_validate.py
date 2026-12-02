import unittest

from cloudmod import validate as v

from .helpers import RepoTestCase

S3_V3 = """
resource "aws_s3_bucket" "logs" {
  bucket = "logs"
  acl    = "private"

  versioning {
    enabled = true
  }
}
"""

S3_V4 = """
resource "aws_s3_bucket" "logs" {
  bucket = "logs"
  tags = {
    policy = "not-an-s3-policy"
  }
}

resource "aws_s3_bucket_versioning" "logs" {
  bucket = aws_s3_bucket.logs.id
  versioning_configuration {
    status = "Enabled"
  }
}
"""

CFN = "AWSTemplateFormatVersion: '2010-09-09'\nResources: {}\n"


class DeprecatedK8sTests(unittest.TestCase):
    def test_finds_deprecated_objects_in_multi_doc_yaml(self):
        text = (
            "apiVersion: extensions/v1beta1\nkind: Ingress\n---\n"
            "apiVersion: apps/v1\nkind: Deployment\n---\n"
            "apiVersion: apps/v1beta2\nkind: StatefulSet\n"
        )
        hits = v.find_deprecated_k8s(text)
        self.assertEqual(
            [(h[0], h[1], h[2]) for h in hits],
            [
                ("extensions/v1beta1", "Ingress", "networking.k8s.io/v1"),
                ("apps/v1beta2", "StatefulSet", "apps/v1"),
            ],
        )

    def test_current_apis_pass(self):
        self.assertEqual(
            v.find_deprecated_k8s("apiVersion: batch/v1\nkind: CronJob\n"),
            [],
        )


class S3PatternTests(RepoTestCase):
    files = {"v3/main.tf": S3_V3, "v4/main.tf": S3_V4}

    def test_flags_inline_v3_arguments_only(self):
        result = v.check_aws_provider_patterns(self.sb)
        self.assertEqual(result.status, v.FAILED)
        self.assertIn("v3/main.tf", result.details)
        self.assertIn("'acl'", result.details)
        self.assertIn("'versioning'", result.details)
        # Nested `policy` in tags and v4 resources are not flagged.
        self.assertNotIn("v4/main.tf", result.details)


class HclStructureTests(RepoTestCase):
    files = {
        "ok.tf": 'locals {\n  a = "{not a brace"  # }\n}\n',
        "bad.tf": 'resource "x" "y" {\n  a = [1, 2\n',
    }

    def test_detects_unbalanced_only_in_bad_file(self):
        result = v.check_hcl_structure(self.sb)
        self.assertEqual(result.status, v.FAILED)
        self.assertIn("bad.tf", result.details)
        self.assertNotIn("ok.tf", result.details)


class CfnMigratedTests(RepoTestCase):
    files = {"stack.yaml": CFN, "terraform/main.tf": "locals {}\n"}

    def test_leftover_template_fails(self):
        result = v.check_no_cloudformation_left(self.sb)
        self.assertEqual(result.status, v.FAILED)
        (self.sb.root / "stack.yaml").unlink()
        result = v.check_no_cloudformation_left(self.sb)
        self.assertEqual(result.status, v.PASSED)


class ReportTests(RepoTestCase):
    files = {"main.tf": S3_V4}

    def test_missing_tools_are_skipped_not_failed(self):
        report = v.run_validation(self.sb)
        self.assertTrue(report.ok, report.render())
        statuses = {r.name: r.status for r in report.results}
        self.assertEqual(statuses["builtin:hcl-structure"], v.PASSED)
        self.assertIn("| Check | Result | Notes |", report.markdown())


if __name__ == "__main__":
    unittest.main()
