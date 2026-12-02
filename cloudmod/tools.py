"""Tools the agent can call, exposed as OpenAI-style function schemas.

Every tool operates through the Sandbox, so paths are confined to the
workspace
and commands go through the allowlist / container boundary.
"""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .sandbox import MAX_OUTPUT_CHARS, Sandbox, SandboxError, truncate

MAX_FILE_BYTES = 200_000
SKIP_DIRS = {".git", ".terraform", "node_modules", "__pycache__", ".cloudmod"}


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    fn: Callable[..., str]

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass
class ToolRegistry:
    tools: dict[str, Tool] = field(default_factory=dict)

    def register(self, tool: Tool) -> None:
        self.tools[tool.name] = tool

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self.tools.values()]

    def call(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self.tools.get(name)
        if tool is None:
            available = ", ".join(self.tools)
            return f"ERROR: unknown tool '{name}'. Available: {available}"
        if "__invalid_json__" in arguments:
            raw = arguments["__invalid_json__"][:300]
            return f"ERROR: tool arguments were not valid JSON: {raw}"
        try:
            return tool.fn(**arguments)
        except TypeError as exc:
            return f"ERROR: bad arguments for {name}: {exc}"
        except SandboxError as exc:
            return f"ERROR: {exc}"
        except OSError as exc:
            return f"ERROR: {exc.__class__.__name__}: {exc}"


def _obj(props: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required}


def build_file_tools(sandbox: Sandbox) -> list[Tool]:
    """File and shell tools bound to one sandbox."""

    def list_files(
        path: str = ".", pattern: str = "*", max_entries: int = 300
    ) -> str:
        base = sandbox.resolve(path)
        if not base.is_dir():
            return f"ERROR: not a directory: {path}"
        found: list[str] = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for fname in sorted(filenames):
                if fnmatch.fnmatch(fname, pattern):
                    full = os.path.join(dirpath, fname)
                    found.append(
                        f"{os.path.relpath(full, sandbox.root)}  "
                        f"({os.path.getsize(full)} B)"
                    )
                    if len(found) >= max_entries:
                        return (
                            "\n".join(found)
                            + f"\n... (stopped at {max_entries} entries)"
                        )
        return "\n".join(found) or "(no files)"

    def read_file(
        path: str, start_line: int = 1, end_line: int | None = None
    ) -> str:
        target = sandbox.resolve(path)
        if not target.is_file():
            return f"ERROR: file not found: {path}"
        if target.stat().st_size > MAX_FILE_BYTES:
            return (
                f"ERROR: {path} is larger than {MAX_FILE_BYTES} bytes; "
                "read a line range instead."
            )
        lines = target.read_text(errors="replace").splitlines()
        start = max(1, int(start_line))
        end = min(len(lines), int(end_line)) if end_line else len(lines)
        numbered = "\n".join(
            f"{i:>5}  {lines[i - 1]}" for i in range(start, end + 1)
        )
        return truncate(
            f"{path} (lines {start}-{end} of {len(lines)})\n{numbered}",
            MAX_OUTPUT_CHARS,
        )

    def write_file(path: str, content: str) -> str:
        target = sandbox.resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.exists()
        target.write_text(content)
        verb = "Updated" if existed else "Created"
        return f"{verb} {sandbox.relative(target)} ({len(content)} chars)"

    def edit_file(path: str, old: str, new: str) -> str:
        target = sandbox.resolve(path)
        if not target.is_file():
            return f"ERROR: file not found: {path}"
        text = target.read_text()
        count = text.count(old)
        if count == 0:
            return (
                "ERROR: `old` text not found. Read the file again and "
                "copy the exact text."
            )
        if count > 1:
            return (
                f"ERROR: `old` text appears {count} times; include more "
                "surrounding context."
            )
        target.write_text(text.replace(old, new, 1))
        return f"Edited {sandbox.relative(target)}"

    def delete_file(path: str) -> str:
        target = sandbox.resolve(path)
        if not target.is_file():
            return f"ERROR: file not found: {path}"
        target.unlink()
        return f"Deleted {sandbox.relative(target)}"

    def search(pattern: str, path: str = ".", glob: str = "*") -> str:
        base = sandbox.resolve(path)
        try:
            rx = re.compile(pattern)
        except re.error as exc:
            return f"ERROR: invalid regex: {exc}"
        hits: list[str] = []
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for fname in sorted(filenames):
                if not fnmatch.fnmatch(fname, glob):
                    continue
                full = os.path.join(dirpath, fname)
                if os.path.getsize(full) > MAX_FILE_BYTES:
                    continue
                try:
                    with open(full, errors="replace") as fh:
                        for lineno, line in enumerate(fh, 1):
                            if rx.search(line):
                                hits.append(
                                    f"{os.path.relpath(full, sandbox.root)}:"
                                    f"{lineno}: "
                                    f"{line.rstrip()[:200]}"
                                )
                                if len(hits) >= 200:
                                    return (
                                        "\n".join(hits)
                                        + "\n... (stopped at 200 matches)"
                                    )
                except OSError:
                    continue
        return "\n".join(hits) or "(no matches)"

    def run_command(command: str, timeout: int = 120) -> str:
        return sandbox.run(command, timeout=min(int(timeout), 600)).render()

    return [
        Tool(
            "list_files",
            "List files under a directory of the repo (recursively).",
            _obj(
                {
                    "path": {
                        "type": "string",
                        "description": "Directory relative to repo root.",
                    },
                    "pattern": {
                        "type": "string",
                        "description": "Filename glob, e.g. '*.tf'.",
                    },
                },
                [],
            ),
            list_files,
        ),
        Tool(
            "read_file",
            "Read a text file with line numbers. Use start_line/end_line "
            "for big files.",
            _obj(
                {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
                ["path"],
            ),
            read_file,
        ),
        Tool(
            "write_file",
            "Create or overwrite a file with the full content given.",
            _obj(
                {"path": {"type": "string"}, "content": {"type": "string"}},
                ["path", "content"],
            ),
            write_file,
        ),
        Tool(
            "edit_file",
            "Replace one exact, unique occurrence of `old` with `new` in a "
            "file.",
            _obj(
                {
                    "path": {"type": "string"},
                    "old": {"type": "string"},
                    "new": {"type": "string"},
                },
                ["path", "old", "new"],
            ),
            edit_file,
        ),
        Tool(
            "delete_file",
            "Delete a file that the migration makes obsolete.",
            _obj({"path": {"type": "string"}}, ["path"]),
            delete_file,
        ),
        Tool(
            "search",
            "Regex search across files. Returns path:line: text.",
            _obj(
                {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                    "glob": {
                        "type": "string",
                        "description": "Filename glob filter, e.g. '*.yaml'.",
                    },
                },
                ["pattern"],
            ),
            search,
        ),
        Tool(
            "run_command",
            "Run an allowlisted command (terraform, tflint, checkov, "
            "kubeconform, ...) "
            "in the sandboxed workspace. No network, no redirection.",
            _obj(
                {
                    "command": {"type": "string"},
                    "timeout": {"type": "integer"},
                },
                ["command"],
            ),
            run_command,
        ),
    ]
