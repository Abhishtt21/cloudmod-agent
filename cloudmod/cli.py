"""Command-line interface.

cloudmod run REPO --task cfn-to-terraform [--pr]
cloudmod validate REPO
cloudmod tasks
cloudmod demo
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__
from .agent import Agent, AgentConfig, AgentResult
from .github import GitHubError, open_pull_request, pr_body
from .llm import PROVIDERS, LLMError, OpenAICompatibleLLM
from .sandbox import SandboxError, make_sandbox
from .tasks import TASKS, Task, get_task
from .validate import run_validation

RUNS_DIR = Path(".cloudmod") / "runs"


def _print_event(kind: str, data: dict[str, Any]) -> None:
    if kind == "thought":
        text = data["text"].strip().replace("\n", " ")
        print(f"  [{data['step']:>2}] {text[:110]}")
    elif kind == "tool":
        args = data["arguments"]
        hint = args.get("path") or args.get("command") or args.get("pattern")
        hint = f" {hint}" if hint else ""
        print(f"       -> {data['name']}{hint}")
    elif kind == "tool_result" and data["name"] in ("validate", "finish"):
        # Surface what the gate rejected; passing runs stay quiet.
        lines = data["output"].splitlines()
        for i, line in enumerate(lines):
            if line.startswith("[FAILED]"):
                print(f"            {line}")
                if i + 1 < len(lines) and lines[i + 1].startswith("    "):
                    print(f"            {lines[i + 1].strip()[:100]}")


def _save_run(
    run_dir: Path, task: Task, model: str, result: AgentResult
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "changes.patch").write_text(result.diff)
    (run_dir / "report.md").write_text(pr_body(task, result, model))
    summary = {
        "status": result.status,
        "task": task.name,
        "model": model,
        "steps": result.steps,
        "prompt_tokens": result.prompt_tokens,
        "completion_tokens": result.completion_tokens,
        "changed_files": result.changed_files,
        "validation": (
            result.validation.counts if result.validation else None
        ),
        "workspace": result.workspace,
        "error": result.error,
    }
    (run_dir / "result.json").write_text(json.dumps(summary, indent=2))


def _print_result(result: AgentResult, run_dir: Path) -> None:
    print()
    if result.validation:
        print(result.validation.render())
    print()
    print(f"Status:        {result.status}")
    print(f"Steps:         {result.steps}")
    print(
        f"Tokens:        {result.prompt_tokens:,} prompt / "
        f"{result.completion_tokens:,} completion"
    )
    print(f"Changed files: {', '.join(result.changed_files) or '(none)'}")
    if result.summary:
        print(f"Summary:       {result.summary}")
    if result.error:
        print(f"Error:         {result.error}")
    print(
        f"Run artifacts: {run_dir}/ (changes.patch, report.md, "
        f"transcript.jsonl)"
    )


def _execute(args: argparse.Namespace, llm, task: Task) -> int:
    run_dir = RUNS_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{task.name}"
    sandbox = make_sandbox(
        args.sandbox,
        args.repo,
        workdir=run_dir,
        timeout=args.command_timeout,
        image=args.image,
    )
    print(
        f"cloudmod {__version__} | task: {task.title} | "
        f"model: {llm.model} | sandbox: {args.sandbox}"
    )
    print(f"Workspace: {sandbox.root}\n")

    agent = Agent(
        llm,
        sandbox,
        task,
        AgentConfig(max_steps=args.max_steps, run_dir=str(run_dir)),
        on_event=_print_event,
    )
    result = agent.run()
    _save_run(run_dir, task, llm.model, result)
    _print_result(result, run_dir)

    if not result.ok:
        return 1
    if getattr(args, "pr", False):
        try:
            pr = open_pull_request(
                args.repo,
                result,
                task,
                llm.model,
                base=args.base,
                push=not args.no_push,
                draft=args.draft,
            )
        except GitHubError as exc:
            print(f"\nPull request not opened: {exc}", file=sys.stderr)
            return 1
        print(f"\nBranch: {pr.branch} ({pr.commit[:8]})")
        if pr.url:
            print(f"Pull request: {pr.url}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    task = get_task(args.task)
    llm = OpenAICompatibleLLM.from_env(args.provider, args.model)
    return _execute(args, llm, task)


def cmd_demo(args: argparse.Namespace) -> int:
    from .demo import EXAMPLE_REPO, demo_llm

    if not EXAMPLE_REPO.is_dir():
        print(
            "The demo needs a source checkout (examples/legacy-cfn).",
            file=sys.stderr,
        )
        return 2
    args.repo = str(EXAMPLE_REPO)
    args.pr = False
    return _execute(args, demo_llm(), TASKS["cfn-to-terraform"])


def cmd_validate(args: argparse.Namespace) -> int:
    sandbox = make_sandbox("local", args.repo)
    try:
        report = run_validation(sandbox)
    finally:
        sandbox.cleanup()
    print(report.render())
    return 0 if report.ok else 1


def cmd_tasks(args: argparse.Namespace) -> int:
    for task in TASKS.values():
        print(f"{task.name:<20} {task.title}")
    print(
        f"{'(any text)':<20} Custom instructions, e.g. "
        f'--task "Pin all module versions"'
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cloudmod",
        description="Sandboxed AI agent for cloud infra modernization.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_exec_options(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--sandbox",
            choices=["local", "docker"],
            default="local",
            help="Where commands run (default: local).",
        )
        p.add_argument(
            "--image",
            default="cloudmod-sandbox:latest",
            help="Docker image for --sandbox docker.",
        )
        p.add_argument("--max-steps", type=int, default=40)
        p.add_argument(
            "--command-timeout",
            type=int,
            default=120,
            help="Per-command timeout in seconds.",
        )

    run = sub.add_parser("run", help="Run the agent on a repository.")
    run.add_argument("repo", help="Path to the repository to modernize.")
    run.add_argument(
        "--task",
        required=True,
        help=f"Preset ({', '.join(TASKS)}) or free text.",
    )
    run.add_argument(
        "--provider",
        choices=sorted(PROVIDERS),
        help="LLM provider preset (default: $CLOUDMOD_PROVIDER " "or gemini).",
    )
    run.add_argument("--model", help="Model name (overrides the preset).")
    run.add_argument(
        "--pr",
        action="store_true",
        help="Open a pull request if validation passes.",
    )
    run.add_argument("--base", help="Base branch for the PR.")
    run.add_argument(
        "--draft", action="store_true", help="Open the PR as a draft."
    )
    run.add_argument(
        "--no-push", action="store_true", help="Commit on a local branch only."
    )
    add_exec_options(run)
    run.set_defaults(func=cmd_run)

    demo = sub.add_parser(
        "demo", help="Offline scripted run on examples/legacy-cfn."
    )
    add_exec_options(demo)
    demo.set_defaults(func=cmd_demo)

    val = sub.add_parser("validate", help="Run only the validation gate.")
    val.add_argument("repo")
    val.set_defaults(func=cmd_validate)

    tasks = sub.add_parser("tasks", help="List built-in task presets.")
    tasks.set_defaults(func=cmd_tasks)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (LLMError, SandboxError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
