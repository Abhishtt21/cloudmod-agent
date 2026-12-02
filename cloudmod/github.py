"""Turn a validated agent run into a GitHub pull request.

The user's checkout is never modified: changes are applied in a
temporary
`git worktree` on a new branch, committed, pushed, and the PR is opened
through
the GitHub REST API (GITHUB_TOKEN) or the `gh` CLI if it's installed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .agent import AgentResult
from .tasks import Task


class GitHubError(RuntimeError):
    pass


@dataclass
class PullRequest:
    branch: str
    url: str | None
    commit: str


def _git(repo: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True
    )
    if check and proc.returncode != 0:
        raise GitHubError(
            f"git {' '.join(args)} failed: {proc.stderr.strip()}"
        )
    return proc.stdout.strip()


def parse_github_remote(url: str) -> tuple[str, str]:
    """Return (owner, repo) from an https or ssh GitHub remote URL."""
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", url.strip())
    if not m:
        raise GitHubError(f"Not a GitHub remote: {url}")
    return m.group(1), m.group(2)


def pr_body(task: Task, result: AgentResult, model: str) -> str:
    files = "\n".join(f"- `{f}`" for f in result.changed_files) or "- (none)"
    report = result.validation.markdown() if result.validation else "_not run_"
    return f"""## {task.title}

{result.summary or '_No summary provided._'}

### Validation gate
{report}

### Files changed
{files}

<details><summary>Run details</summary>

| | |
|---|---|
| Task | `{task.name}` |
| Model | `{model}` |
| Agent steps | {result.steps} |
| Tokens (prompt / completion) | {result.prompt_tokens:,} /
{result.completion_tokens:,} |

</details>

_Opened by
[cloudmod-agent](https://github.com/Abhishtt21/cloudmod-agent). Review
before merging._
"""


def apply_workspace(
    workspace: Path, target: Path, changed_files: list[str]
) -> None:
    """Copy changed files into target and delete removed ones."""
    for rel in changed_files:
        src, dst = workspace / rel, target / rel
        if src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        elif dst.exists():
            dst.unlink()


def open_pull_request(
    repo: str | os.PathLike[str],
    result: AgentResult,
    task: Task,
    model: str,
    base: str | None = None,
    push: bool = True,
    draft: bool = False,
) -> PullRequest:
    repo = Path(repo).resolve()
    if not result.changed_files:
        raise GitHubError("Nothing to commit: the agent made no changes.")
    _git(repo, "rev-parse", "--git-dir")
    base = base or _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    branch = f"cloudmod/{task.name}-{time.strftime('%Y%m%d-%H%M%S')}"

    worktree = Path(tempfile.mkdtemp(prefix="cloudmod-wt-")) / "wt"
    _git(repo, "worktree", "add", "-q", "-b", branch, str(worktree), base)
    try:
        apply_workspace(Path(result.workspace), worktree, result.changed_files)
        _git(worktree, "add", "-A")
        message = f"{task.title}\n\n{result.summary}".strip()
        _git(worktree, "commit", "-q", "-m", message)
        commit = _git(worktree, "rev-parse", "HEAD")
        url = None
        if push:
            _git(worktree, "push", "-q", "-u", "origin", branch)
            owner, name = parse_github_remote(
                _git(repo, "remote", "get-url", "origin")
            )
            url = _create_pr(
                owner,
                name,
                branch,
                base,
                task.title,
                pr_body(task, result, model),
                draft,
                worktree,
            )
        return PullRequest(branch=branch, url=url, commit=commit)
    finally:
        _git(repo, "worktree", "remove", "--force", str(worktree), check=False)


def _create_pr(
    owner: str,
    repo: str,
    head: str,
    base: str,
    title: str,
    body: str,
    draft: bool,
    cwd: Path,
) -> str:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        payload = json.dumps(
            {
                "title": title,
                "head": head,
                "base": base,
                "body": body,
                "draft": draft,
            }
        ).encode()
        req = urllib.request.Request(
            f"https://api.github.com/repos/{owner}/{repo}/pulls",
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read())["html_url"]
        except urllib.error.HTTPError as exc:
            raise GitHubError(
                f"GitHub API {exc.code}: "
                f"{exc.read().decode(errors='replace')[:400]}"
            ) from exc
    if shutil.which("gh"):
        args = [
            "gh",
            "pr",
            "create",
            "--head",
            head,
            "--base",
            base,
            "--title",
            title,
            "--body",
            body,
        ]
        if draft:
            args.append("--draft")
        proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise GitHubError(f"gh pr create failed: {proc.stderr.strip()}")
        return proc.stdout.strip().splitlines()[-1]
    raise GitHubError(
        f"Branch '{head}' pushed, but set GITHUB_TOKEN or install gh to "
        "open the PR."
    )
