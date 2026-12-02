"""The agent loop.

    explore -> edit -> validate -> fix -> ... -> finish (gated by
    validation)

Design notes
* The model only acts through tools; all of them are confined to the
  sandbox.
* `finish` is gated: the run only succeeds if the validation report
  passes. A
  failed gate is fed back to the model so it can fix the problem.
* Context is kept under a budget by eliding old tool outputs (the model
  can
  always re-read a file), which keeps long runs cheap on free-tier
  models.
* Every step is logged to a JSONL transcript with token counts for later
  analysis.
"""

from __future__ import annotations

import difflib
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .llm import LLM, LLMError
from .sandbox import Sandbox
from .tasks import Task
from .tools import SKIP_DIRS, Tool, ToolRegistry, build_file_tools
from .validate import ValidationReport, run_validation

SYSTEM_PROMPT = """\
You are cloudmod, an autonomous cloud-infrastructure modernization
engineer.
You work inside a sandboxed copy of a repository and can only act
through tools.

How to work:
1. Explore first: list files and read the relevant ones before changing
   anything.
2. Make the changes with write_file / edit_file / delete_file. Write
   complete, production-quality code.
3. Call `validate` to run the validation gate (linters, deprecated-API
   checks, terraform validate, ...).
4. Fix every FAILED check and validate again. SKIPPED checks are fine.
5. When validation passes, call `finish` with a concise summary of what
   changed and any manual follow-ups.

Rules:
- Never invent resources or settings that are not implied by the source.
- Keep edits minimal and focused on the task.
- You have no network access; do not try to download anything.
- If something cannot be done safely, explain why in `finish` instead of
  guessing."""


@dataclass
class StepLog:
    step: int
    tool: str
    arguments: dict[str, Any]
    result_preview: str
    seconds: float


@dataclass
class AgentResult:
    status: str  # "success" | "validation_failed" | "max_steps" | "error"
    summary: str
    steps: int
    prompt_tokens: int
    completion_tokens: int
    validation: ValidationReport | None
    changed_files: list[str]
    diff: str
    workspace: str
    transcript_path: str | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "success"


@dataclass
class AgentConfig:
    max_steps: int = 40
    max_finish_attempts: int = 3
    context_char_budget: int = 120_000  # ~30k tokens
    keep_recent_messages: int = 8
    run_dir: str | None = None


class Agent:
    def __init__(
        self,
        llm: LLM,
        sandbox: Sandbox,
        task: Task,
        config: AgentConfig | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.llm = llm
        self.sb = sandbox
        self.task = task
        self.cfg = config or AgentConfig()
        self.on_event = on_event or (lambda kind, data: None)
        self.registry = ToolRegistry()
        for tool in build_file_tools(sandbox):
            self.registry.register(tool)
        self._finished: dict[str, Any] | None = None
        self._last_report: ValidationReport | None = None
        self.registry.register(
            Tool(
                "validate",
                "Run the validation gate on the current workspace and return "
                "the report.",
                {"type": "object", "properties": {}, "required": []},
                self._validate_tool,
            )
        )
        self.registry.register(
            Tool(
                "finish",
                "Finish the task. Only succeeds if validation passes.",
                {
                    "type": "object",
                    "properties": {
                        "summary": {
                            "type": "string",
                            "description": (
                                "What changed and any manual follow-ups."
                            ),
                        }
                    },
                    "required": ["summary"],
                },
                self._finish_tool,
            )
        )
        self.messages: list[dict[str, Any]] = []
        self.steps: list[StepLog] = []
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self._transcript = None

    # -- tools bound to the agent
    # ------------------------------------------
    def _validate_tool(self) -> str:
        self._last_report = run_validation(self.sb, self.task.extra_checks)
        return self._last_report.render()

    def _finish_tool(self, summary: str) -> str:
        report = run_validation(self.sb, self.task.extra_checks)
        self._last_report = report
        if report.ok:
            self._finished = {"summary": summary}
            return "Finished. Validation passed."
        return (
            "Cannot finish yet: validation failed. Fix these issues, then "
            "call finish again.\n\n" + report.render()
        )

    # -- main loop
    # -----------------------------------------------------------
    def run(self) -> AgentResult:
        self._open_transcript()
        self.messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"Task: {self.task.title}\n\n"
                f"{self.task.instructions}\n\n"
                f"Start by exploring the repository.",
            },
        ]
        finish_attempts = 0
        idle_turns = 0
        status, error = "max_steps", None

        try:
            for step in range(1, self.cfg.max_steps + 1):
                self._compact_context()
                resp = self.llm.chat(self.messages, self.registry.schemas())
                self.prompt_tokens += resp.prompt_tokens
                self.completion_tokens += resp.completion_tokens
                self.messages.append(resp.as_message())
                self._log(
                    {
                        "type": "llm",
                        "step": step,
                        "content": resp.content,
                        "tool_calls": [tc.name for tc in resp.tool_calls],
                        "prompt_tokens": resp.prompt_tokens,
                        "completion_tokens": resp.completion_tokens,
                    }
                )
                if resp.content:
                    self.on_event(
                        "thought", {"step": step, "text": resp.content}
                    )

                if not resp.tool_calls:
                    idle_turns += 1
                    if idle_turns > 2:
                        status, error = "error", "Model stopped calling tools."
                        break
                    self.messages.append(
                        {
                            "role": "user",
                            "content": (
                                "Continue using the tools. When the work is "
                                "validated, call `finish`."
                            ),
                        }
                    )
                    continue
                idle_turns = 0

                for tc in resp.tool_calls:
                    started = time.time()
                    self.on_event(
                        "tool",
                        {
                            "step": step,
                            "name": tc.name,
                            "arguments": tc.arguments,
                        },
                    )
                    output = self.registry.call(tc.name, tc.arguments)
                    elapsed = time.time() - started
                    self.steps.append(
                        StepLog(
                            step,
                            tc.name,
                            _redact_args(tc.arguments),
                            output[:300],
                            elapsed,
                        )
                    )
                    self._log(
                        {
                            "type": "tool",
                            "step": step,
                            "name": tc.name,
                            "arguments": _redact_args(tc.arguments),
                            "output": output[:4000],
                            "seconds": round(elapsed, 3),
                        }
                    )
                    self.on_event(
                        "tool_result",
                        {"step": step, "name": tc.name, "output": output},
                    )
                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": output,
                        }
                    )
                    if tc.name == "finish":
                        finish_attempts += 1

                if self._finished:
                    status = "success"
                    break
                if finish_attempts >= self.cfg.max_finish_attempts:
                    status = "validation_failed"
                    break
        except LLMError as exc:
            status, error = "error", str(exc)

        if status != "success":
            # Always report the final state of the workspace, not a
            # stale mid-run report.
            self._last_report = run_validation(self.sb, self.task.extra_checks)

        changed, diff = workspace_diff(self.sb.source, self.sb.root)
        result = AgentResult(
            status=status,
            summary=(self._finished or {}).get("summary", ""),
            steps=len({s.step for s in self.steps}),
            prompt_tokens=self.prompt_tokens,
            completion_tokens=self.completion_tokens,
            validation=self._last_report,
            changed_files=changed,
            diff=diff,
            workspace=str(self.sb.root),
            transcript_path=(
                self._transcript.name if self._transcript else None
            ),
            error=error,
        )
        self._log(
            {
                "type": "result",
                "status": status,
                "changed_files": changed,
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
            }
        )
        if self._transcript:
            self._transcript.close()
        return result

    # -- context management
    # --------------------------------------------------
    def _context_chars(self) -> int:
        return sum(len(json.dumps(m)) for m in self.messages)

    def _compact_context(self) -> None:
        """Elide old tool outputs, oldest first, until under budget."""
        if self._context_chars() <= self.cfg.context_char_budget:
            return
        cutoff = len(self.messages) - self.cfg.keep_recent_messages
        for msg in self.messages[:cutoff]:
            if msg.get("role") == "tool" and not msg["content"].startswith(
                "[elided"
            ):
                msg["content"] = (
                    f"[elided {len(msg['content'])} chars of "
                    f"`{msg.get('name')}` output to save "
                    f"context; call the tool again if you need it]"
                )
                if self._context_chars() <= self.cfg.context_char_budget:
                    break
        self._log({"type": "compact", "context_chars": self._context_chars()})

    # -- transcript
    # ----------------------------------------------------------
    def _open_transcript(self) -> None:
        if not self.cfg.run_dir:
            return
        Path(self.cfg.run_dir).mkdir(parents=True, exist_ok=True)
        self._transcript = open(
            Path(self.cfg.run_dir) / "transcript.jsonl", "w"
        )
        self._log(
            {
                "type": "start",
                "task": self.task.name,
                "model": getattr(self.llm, "model", "?"),
                "source": str(self.sb.source),
            }
        )

    def _log(self, record: dict[str, Any]) -> None:
        if self._transcript:
            record["ts"] = round(time.time(), 3)
            self._transcript.write(json.dumps(record) + "\n")
            self._transcript.flush()


def _redact_args(args: dict[str, Any]) -> dict[str, Any]:
    """Keep transcripts small: don't log full file bodies."""
    return {
        k: (f"<{len(v)} chars>" if isinstance(v, str) and len(v) > 400 else v)
        for k, v in args.items()
    }


def _walk(root: Path) -> dict[str, Path]:
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for f in filenames:
            if ".tfstate" in f:
                # Never copied into the workspace, so not in the diff.
                continue
            p = Path(dirpath) / f
            out[str(p.relative_to(root))] = p
    return out


def workspace_diff(source: Path, workspace: Path) -> tuple[list[str], str]:
    """Unified diff between the original repo and the workspace."""
    before, after = _walk(Path(source)), _walk(Path(workspace))
    changed, chunks = [], []
    for rel in sorted(set(before) | set(after)):
        a = (
            before[rel].read_text(errors="replace").splitlines(keepends=True)
            if rel in before
            else []
        )
        b = (
            after[rel].read_text(errors="replace").splitlines(keepends=True)
            if rel in after
            else []
        )
        if a == b:
            continue
        changed.append(rel)
        chunks.extend(
            difflib.unified_diff(
                a,
                b,
                fromfile=f"a/{rel}" if a else "/dev/null",
                tofile=f"b/{rel}" if b else "/dev/null",
            )
        )
    return changed, "".join(chunks)
