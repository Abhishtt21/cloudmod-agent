import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from cloudmod.agent import Agent
from cloudmod.demo import EXAMPLE_REPO, demo_llm
from cloudmod.github import open_pull_request, parse_github_remote
from cloudmod.llm import ScriptedLLM
from cloudmod.sandbox import LocalSandbox
from cloudmod.tasks import TASKS, get_task

from .helpers import call

GIT_ENV = {
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


class RemoteParsingTests(unittest.TestCase):
    def test_https_and_ssh(self):
        for url in (
            "https://github.com/acme/infra.git",
            "https://github.com/acme/infra",
            "git@github.com:acme/infra.git",
        ):
            self.assertEqual(parse_github_remote(url), ("acme", "infra"))


@unittest.skipUnless(shutil.which("git"), "git not installed")
class PullRequestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        (self.repo / "ing.yaml").write_text(
            "apiVersion: extensions/v1beta1\nkind: Ingress\n"
        )
        (self.repo / "obsolete.yaml").write_text("x: 1\n")
        self.env = mock.patch.dict(os.environ, GIT_ENV)
        self.env.start()
        for args in (
            ["init", "-q", "-b", "main"],
            ["add", "-A"],
            ["commit", "-q", "-m", "init"],
        ):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_commits_on_new_branch_without_touching_checkout(self):
        task = get_task("k8s-api-upgrade")
        llm = ScriptedLLM(
            [
                call(
                    "edit_file",
                    1,
                    path="ing.yaml",
                    old="extensions/v1beta1",
                    new="networking.k8s.io/v1",
                ),
                call("delete_file", 2, path="obsolete.yaml"),
                call("finish", 3, summary="Upgraded Ingress"),
            ]
        )
        sb = LocalSandbox(self.repo, workdir=self.tmp / "run")
        result = Agent(llm, sb, task).run()
        pr = open_pull_request(self.repo, result, task, "scripted", push=False)

        self.assertTrue(pr.branch.startswith("cloudmod/k8s-api-upgrade-"))
        files = subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "show",
                "--name-status",
                "--format=",
                pr.branch,
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split("\n")
        self.assertIn("M\ting.yaml", files)
        self.assertIn("D\tobsolete.yaml", files)
        # The user's checkout is unchanged and still on main.
        self.assertIn("v1beta1", (self.repo / "ing.yaml").read_text())
        head = subprocess.run(
            ["git", "-C", str(self.repo), "branch", "--show-current"],
            capture_output=True,
            text=True,
        ).stdout.strip()
        self.assertEqual(head, "main")


@unittest.skipUnless(EXAMPLE_REPO.is_dir(), "needs a source checkout")
class DemoTests(unittest.TestCase):
    def test_demo_recovers_from_failed_validation_and_succeeds(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            sb = LocalSandbox(EXAMPLE_REPO, workdir=tmp)
            result = Agent(demo_llm(), sb, TASKS["cfn-to-terraform"]).run()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        self.assertEqual(result.status, "success", result.error)
        self.assertIn("stack.yaml", result.changed_files)
        self.assertIn("terraform/main.tf", result.changed_files)
        self.assertIn("-AWSTemplateFormatVersion", result.diff)


if __name__ == "__main__":
    unittest.main()
