"""Isolated workspaces for the agent.

The agent never touches the source repo directly. Each run copies the
repo into
a fresh workspace and every file operation and command is confined to
it:

* LocalSandbox: subprocesses in the workspace with a scrubbed
  environment,
  a timeout and a command allowlist. Good for development.
* DockerSandbox: each command runs in a throwaway container with no
  network,
  capped CPU and memory, a read-only root filesystem, and only the
  workspace
  mounted. Use this for anything untrusted.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

# Directories never copied into the workspace.
COPY_IGNORE = shutil.ignore_patterns(
    ".git",
    ".terraform",
    "node_modules",
    "__pycache__",
    ".cloudmod",
    "*.tfstate*",
)

# Binaries the agent may invoke in LocalSandbox. Docker mode relies on
# the
# container boundary instead, but still applies this list by default.
DEFAULT_ALLOWED_COMMANDS = frozenset(
    {
        "terraform",
        "tofu",
        "tflint",
        "checkov",
        "conftest",
        "kubectl",
        "kubeconform",
        "cfn-lint",
        "helm",
        "yamllint",
        "ls",
        "cat",
        "head",
        "tail",
        "grep",
        "wc",
        "diff",
        "jq",
        "yq",
        "echo",
        "true",
    }
)
# Deliberately absent: interpreters (python, node, sh), find (-exec),
# rm, curl/wget.
# The agent edits files through the file tools, which are path-confined.

# Env vars passed through to commands; everything else (tokens, cloud
# creds) is dropped.
SAFE_ENV_KEYS = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TERM",
    "TF_PLUGIN_CACHE_DIR",
)

MAX_OUTPUT_CHARS = 12_000


class SandboxError(RuntimeError):
    pass


@dataclass
class CommandResult:
    command: str
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    def render(self, limit: int = MAX_OUTPUT_CHARS) -> str:
        timed_out = " (timed out)" if self.timed_out else ""
        out = f"$ {self.command}\nexit_code: {self.exit_code}{timed_out}\n"
        if self.stdout:
            out += f"--- stdout ---\n{self.stdout}\n"
        if self.stderr:
            out += f"--- stderr ---\n{self.stderr}\n"
        return truncate(out, limit)


def truncate(text: str, limit: int) -> str:
    """Keep the head and tail of long output."""
    if len(text) <= limit:
        return text
    half = limit // 2
    cut = len(text) - limit
    return f"{text[:half]}\n... [{cut} chars truncated] ...\n{text[-half:]}"


class Sandbox:
    """Base class: owns the workspace and path confinement."""

    def __init__(
        self,
        source: str | os.PathLike[str],
        workdir: str | os.PathLike[str] | None = None,
        timeout: int = 120,
        allowed_commands: frozenset[str] | None = DEFAULT_ALLOWED_COMMANDS,
    ) -> None:
        self.source = Path(source).resolve()
        if not self.source.is_dir():
            raise SandboxError(f"Source repo not found: {self.source}")
        base = (
            Path(workdir)
            if workdir
            else Path(tempfile.mkdtemp(prefix="cloudmod-"))
        )
        self.root = (base / "workspace").resolve()
        if self.root.exists():
            shutil.rmtree(self.root)
        shutil.copytree(self.source, self.root, ignore=COPY_IGNORE)
        self.timeout = timeout
        self.allowed_commands = allowed_commands

    # -- paths
    # -------------------------------------------------------------
    def resolve(self, rel_path: str) -> Path:
        """Resolve a model-supplied path inside the workspace."""
        rel_path = (rel_path or ".").strip()
        candidate = (self.root / rel_path.lstrip("/")).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise SandboxError(f"Path escapes the workspace: {rel_path}")
        return candidate

    def relative(self, path: Path) -> str:
        return str(path.relative_to(self.root)) or "."

    # -- commands
    # ----------------------------------------------------------
    def check_command(self, command: str) -> None:
        if self.allowed_commands is None:
            return
        if "`" in command or "$(" in command or "${" in command:
            raise SandboxError("Shell substitution is not allowed.")
        try:
            lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
            lexer.whitespace_split = True
            tokens = list(lexer)
        except ValueError as exc:
            raise SandboxError(f"Could not parse command: {exc}") from exc
        if not tokens:
            raise SandboxError("Empty command")
        # Every segment of a pipeline/chain must start with an allowed
        # binary.
        segments: list[list[str]] = [[]]
        for tok in tokens:
            if tok in ("|", "&&", "||", ";"):
                segments.append([])
            elif tok and set(tok) <= set("<>&|;()"):
                raise SandboxError(
                    f"Operator '{tok}' is not allowed (no redirection or "
                    "backgrounding); use write_file instead."
                )
            else:
                segments[-1].append(tok)
        for seg in segments:
            if not seg:
                continue
            binary = os.path.basename(seg[0])
            if binary not in self.allowed_commands:
                raise SandboxError(
                    f"Command '{binary}' is not allowed. Allowed: "
                    + ", ".join(sorted(self.allowed_commands))
                )

    def run(self, command: str, timeout: int | None = None) -> CommandResult:
        raise NotImplementedError

    def cleanup(self) -> None:
        shutil.rmtree(self.root.parent, ignore_errors=True)


class LocalSandbox(Sandbox):
    def run(self, command: str, timeout: int | None = None) -> CommandResult:
        self.check_command(command)
        env = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
        env["CHECKPOINT_DISABLE"] = "1"  # stop terraform phoning home
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=self.root,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout or self.timeout,
            )
            return CommandResult(
                command, proc.returncode, proc.stdout, proc.stderr
            )
        except subprocess.TimeoutExpired:
            return CommandResult(
                command, 124, "", "command timed out", timed_out=True
            )


class DockerSandbox(Sandbox):
    """Run each command in a disposable, network-less container."""

    def __init__(
        self,
        source: str | os.PathLike[str],
        image: str = "cloudmod-sandbox:latest",
        cpus: str = "1",
        memory: str = "1g",
        network: str = "none",
        **kwargs,
    ) -> None:
        super().__init__(source, **kwargs)
        if not shutil.which("docker"):
            raise SandboxError(
                "docker not found on PATH; use --sandbox local or install "
                "Docker."
            )
        self.image = image
        self.cpus = cpus
        self.memory = memory
        self.network = network

    def docker_argv(self, command: str) -> list[str]:
        return [
            "docker",
            "run",
            "--rm",
            "--network",
            self.network,
            "--cpus",
            self.cpus,
            "--memory",
            self.memory,
            "--pids-limit",
            "256",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,size=256m",
            "--security-opt",
            "no-new-privileges",
            "--cap-drop",
            "ALL",
            "--user",
            (
                f"{os.getuid()}:{os.getgid()}"
                if hasattr(os, "getuid")
                else "1000:1000"
            ),
            "-e",
            "CHECKPOINT_DISABLE=1",
            "-e",
            "HOME=/tmp",
            "-v",
            f"{self.root}:/workspace:rw",
            "-w",
            "/workspace",
            self.image,
            "sh",
            "-c",
            command,
        ]

    def run(self, command: str, timeout: int | None = None) -> CommandResult:
        self.check_command(command)
        try:
            proc = subprocess.run(
                self.docker_argv(command),
                capture_output=True,
                text=True,
                timeout=timeout or self.timeout,
            )
            return CommandResult(
                command, proc.returncode, proc.stdout, proc.stderr
            )
        except subprocess.TimeoutExpired:
            return CommandResult(
                command, 124, "", "command timed out", timed_out=True
            )


def make_sandbox(
    kind: str, source: str | os.PathLike[str], **kwargs
) -> Sandbox:
    if kind == "local":
        kwargs.pop("image", None)
        return LocalSandbox(source, **kwargs)
    if kind == "docker":
        return DockerSandbox(source, **kwargs)
    raise SandboxError(
        f"Unknown sandbox kind: {kind} (use 'local' or 'docker')"
    )
