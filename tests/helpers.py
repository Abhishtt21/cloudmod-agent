"""Shared test helpers."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from cloudmod.llm import LLMResponse, ToolCall
from cloudmod.sandbox import LocalSandbox


class RepoTestCase(unittest.TestCase):
    """Creates a throwaway source repo and a LocalSandbox over it."""

    files: dict[str, str] = {}

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cloudmod-test-"))
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        for rel, content in self.files.items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        self.sb = LocalSandbox(self.repo, workdir=self.tmp / "run")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


def call(name: str, n: int = 0, **arguments: object) -> LLMResponse:
    """A model turn that makes a single tool call."""
    return LLMResponse("", [ToolCall(f"c{n}", name, dict(arguments))])
