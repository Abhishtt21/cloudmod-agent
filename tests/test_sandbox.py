import os
import unittest
from unittest import mock

from cloudmod.sandbox import SandboxError, truncate

from .helpers import RepoTestCase


class SandboxTests(RepoTestCase):
    files = {"main.tf": 'resource "null_resource" "x" {}\n', ".git/HEAD": ""}

    def test_workspace_is_a_copy_without_git_dir(self):
        self.assertTrue((self.sb.root / "main.tf").exists())
        self.assertFalse((self.sb.root / ".git").exists())
        (self.sb.root / "main.tf").write_text("changed")
        self.assertNotEqual((self.repo / "main.tf").read_text(), "changed")

    def test_path_escape_is_refused(self):
        for bad in ("../outside", "../../etc/passwd", "a/../../x"):
            with self.assertRaises(SandboxError):
                self.sb.resolve(bad)

    def test_absolute_paths_are_rooted_in_workspace(self):
        self.assertEqual(self.sb.resolve("/main.tf"), self.sb.root / "main.tf")

    def test_allowlist(self):
        self.sb.check_command("ls | grep tf && wc -l main.tf")
        self.sb.check_command("echo 'a > b'")
        for bad in ("rm -rf /", "curl http://x", "python -c 1", "ls; sh"):
            with self.assertRaises(SandboxError, msg=bad):
                self.sb.check_command(bad)

    def test_redirection_and_substitution_are_refused(self):
        for bad in (
            "ls > out",
            "cat < x",
            "ls &",
            "echo $(id)",
            "echo `id`",
            "echo ${HOME}",
        ):
            with self.assertRaises(SandboxError, msg=bad):
                self.sb.check_command(bad)

    def test_commands_run_in_workspace(self):
        result = self.sb.run("ls")
        self.assertTrue(result.ok)
        self.assertIn("main.tf", result.stdout)

    def test_secrets_are_not_passed_to_commands(self):
        with mock.patch.dict(os.environ, {"AWS_SECRET_ACCESS_KEY": "s3cr3t"}):
            result = self.sb.run("echo $AWS_SECRET_ACCESS_KEY")
        self.assertNotIn("s3cr3t", result.stdout)

    def test_truncate_keeps_head_and_tail(self):
        text = "A" * 100 + "B" * 100
        out = truncate(text, 50)
        self.assertTrue(out.startswith("A"))
        self.assertTrue(out.endswith("B"))
        self.assertIn("truncated", out)


if __name__ == "__main__":
    unittest.main()
