"""Validation gate: work is only proposed if these checks pass.

Two kinds of checks:
* External tools (terraform, tflint, checkov, kubeconform, cfn-lint).
  They run
  inside the sandbox when installed and are reported as "skipped"
  otherwise.
* Built-in checks written in pure Python, so a fresh machine with
  nothing
  installed still gets meaningful validation:
    - HCL structural sanity (balanced braces/brackets/quotes)
    - Deprecated / removed Kubernetes apiVersions
    - Deprecated AWS provider v3 patterns on aws_s3_bucket
    - Leftover CloudFormation templates (for CFN -> Terraform
      migrations)
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .sandbox import Sandbox
from .tools import SKIP_DIRS

PASSED, FAILED, SKIPPED = "passed", "failed", "skipped"


@dataclass
class CheckResult:
    name: str
    status: str
    details: str = ""


@dataclass
class ValidationReport:
    results: list[CheckResult] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(r.status != FAILED for r in self.results)

    @property
    def counts(self) -> dict[str, int]:
        out = {PASSED: 0, FAILED: 0, SKIPPED: 0}
        for r in self.results:
            out[r.status] += 1
        return out

    def render(self, max_detail: int = 1500) -> str:
        """Plain-text report fed back to the agent."""
        lines = [
            f"Validation: {'PASSED' if self.ok else 'FAILED'} {self.counts}"
        ]
        for r in self.results:
            lines.append(f"[{r.status.upper()}] {r.name}")
            if r.details and r.status != PASSED:
                lines.append(
                    "    " + r.details[:max_detail].replace("\n", "\n    ")
                )
        return "\n".join(lines)

    def markdown(self) -> str:
        """Markdown table for the pull request body."""
        icon = {PASSED: "✅", FAILED: "❌", SKIPPED: "⏭️"}
        rows = ["| Check | Result | Notes |", "|---|---|---|"]
        for r in self.results:
            note = (r.details.splitlines()[0] if r.details else "")[
                :120
            ].replace("|", "\\|")
            rows.append(
                f"| `{r.name}` | {icon[r.status]} {r.status} | {note} |"
            )
        return "\n".join(rows)


# ----------------------------------------------------------------------
# ----- helpers


def iter_files(root: Path, suffixes: tuple[str, ...]) -> list[Path]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for f in filenames:
            if f.endswith(suffixes):
                out.append(Path(dirpath) / f)
    return sorted(out)


def terraform_dirs(root: Path) -> list[Path]:
    return sorted({p.parent for p in iter_files(root, (".tf",))})


def is_cloudformation(path: Path) -> bool:
    try:
        head = path.read_text(errors="replace")[:4000]
    except OSError:
        return False
    return (
        "AWSTemplateFormatVersion" in head
        or bool(
            re.search(r"^Resources:\s*$", head, re.M) and "Type: AWS::" in head
        )
        or ('"Resources"' in head and '"AWS::' in head)
    )


def is_kubernetes(path: Path) -> bool:
    try:
        text = path.read_text(errors="replace")[:20000]
    except OSError:
        return False
    return bool(
        re.search(r"^apiVersion:", text, re.M)
        and re.search(r"^kind:", text, re.M)
    )


# ----------------------------------------------------------------------
# ----- built-in checks


def check_hcl_structure(sb: Sandbox) -> CheckResult:
    files = iter_files(sb.root, (".tf",))
    if not files:
        return CheckResult("builtin:hcl-structure", SKIPPED, "no .tf files")
    problems = []
    for f in files:
        text = f.read_text(errors="replace")
        # Strip comments and strings (incl. heredocs) before counting
        # brackets.
        stripped = re.sub(r"<<-?(\w+)\n.*?\n\s*\1", "", text, flags=re.S)
        stripped = re.sub(r'"(?:[^"\\\n]|\\.)*"', '""', stripped)
        stripped = re.sub(r"(#|//)[^\n]*", "", stripped)
        stripped = re.sub(r"/\*.*?\*/", "", stripped, flags=re.S)
        if stripped.count('"') % 2:
            problems.append(f"{sb.relative(f)}: unterminated string")
        for open_c, close_c in ("{}", "[]", "()"):
            diff = stripped.count(open_c) - stripped.count(close_c)
            if diff:
                problems.append(
                    f"{sb.relative(f)}: unbalanced "
                    f"'{open_c}{close_c}' ({diff:+d})"
                )
    return CheckResult(
        "builtin:hcl-structure",
        FAILED if problems else PASSED,
        "\n".join(problems),
    )


# (apiVersion, kind or "*") -> (replacement, removed in)
DEPRECATED_K8S_APIS: dict[tuple[str, str], tuple[str, str]] = {
    ("extensions/v1beta1", "Deployment"): ("apps/v1", "1.16"),
    ("extensions/v1beta1", "DaemonSet"): ("apps/v1", "1.16"),
    ("extensions/v1beta1", "ReplicaSet"): ("apps/v1", "1.16"),
    ("extensions/v1beta1", "Ingress"): ("networking.k8s.io/v1", "1.22"),
    ("extensions/v1beta1", "NetworkPolicy"): ("networking.k8s.io/v1", "1.16"),
    ("extensions/v1beta1", "PodSecurityPolicy"): (
        "(removed; use Pod Security Admission)",
        "1.25",
    ),
    ("apps/v1beta1", "*"): ("apps/v1", "1.16"),
    ("apps/v1beta2", "*"): ("apps/v1", "1.16"),
    ("networking.k8s.io/v1beta1", "Ingress"): ("networking.k8s.io/v1", "1.22"),
    ("networking.k8s.io/v1beta1", "IngressClass"): (
        "networking.k8s.io/v1",
        "1.22",
    ),
    ("batch/v1beta1", "CronJob"): ("batch/v1", "1.25"),
    ("policy/v1beta1", "PodDisruptionBudget"): ("policy/v1", "1.25"),
    ("policy/v1beta1", "PodSecurityPolicy"): (
        "(removed; use Pod Security Admission)",
        "1.25",
    ),
    ("autoscaling/v2beta1", "HorizontalPodAutoscaler"): (
        "autoscaling/v2",
        "1.25",
    ),
    ("autoscaling/v2beta2", "HorizontalPodAutoscaler"): (
        "autoscaling/v2",
        "1.26",
    ),
    ("rbac.authorization.k8s.io/v1beta1", "*"): (
        "rbac.authorization.k8s.io/v1",
        "1.22",
    ),
    ("apiextensions.k8s.io/v1beta1", "CustomResourceDefinition"): (
        "apiextensions.k8s.io/v1",
        "1.22",
    ),
    ("admissionregistration.k8s.io/v1beta1", "*"): (
        "admissionregistration.k8s.io/v1",
        "1.22",
    ),
    ("storage.k8s.io/v1beta1", "CSIStorageCapacity"): (
        "storage.k8s.io/v1",
        "1.27",
    ),
    ("storage.k8s.io/v1beta1", "*"): ("storage.k8s.io/v1", "1.22"),
    ("discovery.k8s.io/v1beta1", "EndpointSlice"): (
        "discovery.k8s.io/v1",
        "1.25",
    ),
    ("events.k8s.io/v1beta1", "Event"): ("events.k8s.io/v1", "1.25"),
    ("flowcontrol.apiserver.k8s.io/v1beta2", "*"): (
        "flowcontrol.apiserver.k8s.io/v1",
        "1.29",
    ),
    ("flowcontrol.apiserver.k8s.io/v1beta3", "*"): (
        "flowcontrol.apiserver.k8s.io/v1",
        "1.32",
    ),
}


def find_deprecated_k8s(text: str) -> list[tuple[str, str, str, str]]:
    """Find deprecated objects in a multi-document YAML stream.

    Returns (apiVersion, kind, replacement, removed_in) per object.
    """
    hits = []
    for doc in re.split(r"^---\s*$", text, flags=re.M):
        api = re.search(r"^apiVersion:\s*['\"]?([\w./-]+)", doc, re.M)
        kind = re.search(r"^kind:\s*['\"]?(\w+)", doc, re.M)
        if not api or not kind:
            continue
        a, k = api.group(1), kind.group(1)
        match = DEPRECATED_K8S_APIS.get((a, k)) or DEPRECATED_K8S_APIS.get(
            (a, "*")
        )
        if match:
            hits.append((a, k, match[0], match[1]))
    return hits


def check_k8s_deprecated_apis(sb: Sandbox) -> CheckResult:
    files = [
        f for f in iter_files(sb.root, (".yaml", ".yml")) if is_kubernetes(f)
    ]
    if not files:
        return CheckResult(
            "builtin:k8s-deprecated-apis", SKIPPED, "no Kubernetes manifests"
        )
    problems = []
    for f in files:
        for api, kind, repl, removed in find_deprecated_k8s(
            f.read_text(errors="replace")
        ):
            problems.append(
                f"{sb.relative(f)}: {kind} {api} removed in {removed} "
                f"-> {repl}"
            )
    return CheckResult(
        "builtin:k8s-deprecated-apis",
        FAILED if problems else PASSED,
        "\n".join(problems),
    )


# Inline arguments/blocks on aws_s3_bucket that AWS provider v4+ split
# into separate resources.
S3_V4_SPLIT = {
    "acl": "aws_s3_bucket_acl",
    "versioning": "aws_s3_bucket_versioning",
    "server_side_encryption_configuration": (
        "aws_s3_bucket_server_side_encryption_configuration"
    ),
    "lifecycle_rule": "aws_s3_bucket_lifecycle_configuration",
    "logging": "aws_s3_bucket_logging",
    "website": "aws_s3_bucket_website_configuration",
    "cors_rule": "aws_s3_bucket_cors_configuration",
    "policy": "aws_s3_bucket_policy",
}


def _resource_bodies(text: str, rtype: str) -> list[tuple[str, str]]:
    out = []
    for m in re.finditer(rf'resource\s+"{rtype}"\s+"([\w-]+)"\s*\{{', text):
        depth, i = 1, m.end()
        while i < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        out.append((m.group(1), text[m.end() : i - 1]))
    return out


def check_aws_provider_patterns(sb: Sandbox) -> CheckResult:
    files = iter_files(sb.root, (".tf",))
    if not files:
        return CheckResult(
            "builtin:aws-provider-v4-patterns", SKIPPED, "no .tf files"
        )
    problems = []
    for f in files:
        text = f.read_text(errors="replace")
        for name, body in _resource_bodies(text, "aws_s3_bucket"):
            # Only look at top-level attributes of the resource body.
            top_level = re.sub(r"\{[^{}]*\}", "{}", body)
            while re.search(r"\{[^{}]*\{\}[^{}]*\}", top_level):
                top_level = re.sub(r"\{[^{}]*\}", "{}", top_level)
            for attr, replacement in S3_V4_SPLIT.items():
                if re.search(rf"^\s*{attr}\s*(=|\{{)", top_level, re.M):
                    problems.append(
                        f"{sb.relative(f)}: aws_s3_bucket.{name} uses inline "
                        f"'{attr}' -> use {replacement}"
                    )
    return CheckResult(
        "builtin:aws-provider-v4-patterns",
        FAILED if problems else PASSED,
        "\n".join(problems),
    )


def check_no_cloudformation_left(sb: Sandbox) -> CheckResult:
    leftovers = [
        sb.relative(f)
        for f in iter_files(sb.root, (".yaml", ".yml", ".json", ".template"))
        if is_cloudformation(f)
    ]
    if not terraform_dirs(sb.root):
        return CheckResult(
            "builtin:cfn-fully-migrated",
            FAILED,
            "no Terraform files were produced",
        )
    return CheckResult(
        "builtin:cfn-fully-migrated",
        FAILED if leftovers else PASSED,
        (
            ("CloudFormation templates still present: " + ", ".join(leftovers))
            if leftovers
            else ""
        ),
    )


# ----------------------------------------------------------------------
# ----- external tools


def _tool_check(
    sb: Sandbox,
    name: str,
    binary: str,
    command: str,
    applies: bool,
    why_not: str,
) -> CheckResult:
    if not applies:
        return CheckResult(name, SKIPPED, why_not)
    if not _available(sb, binary):
        return CheckResult(name, SKIPPED, f"{binary} not installed")
    res = sb.run(command, timeout=300)
    return CheckResult(
        name,
        PASSED if res.ok else FAILED,
        (res.stdout + "\n" + res.stderr).strip()[-3000:],
    )


def _available(sb: Sandbox, binary: str) -> bool:
    # In Docker mode the image decides; probe it. Locally, check PATH.
    if sb.__class__.__name__ == "DockerSandbox":
        return sb.run(f"{binary} --version", timeout=60).ok
    return shutil.which(binary) is not None


def check_terraform(sb: Sandbox) -> list[CheckResult]:
    dirs = terraform_dirs(sb.root)
    if not dirs:
        return [CheckResult("terraform", SKIPPED, "no .tf files")]
    tf = (
        "terraform"
        if _available(sb, "terraform")
        else ("tofu" if _available(sb, "tofu") else None)
    )
    if tf is None:
        return [
            CheckResult(
                "terraform fmt/validate",
                SKIPPED,
                "terraform/tofu not installed",
            )
        ]
    results = []
    fmt = sb.run(f"{tf} fmt -check -recursive -diff", timeout=120)
    results.append(
        CheckResult(
            f"{tf} fmt", PASSED if fmt.ok else FAILED, fmt.stdout[-3000:]
        )
    )
    for d in dirs:
        rel = sb.relative(d)
        init = sb.run(
            f"{tf} -chdir={rel} init -backend=false -input=false -no-color",
            timeout=300,
        )
        if not init.ok:
            # Usually no network for provider download (e.g. docker
            # --network none).
            results.append(
                CheckResult(
                    f"{tf} validate ({rel})",
                    SKIPPED,
                    "init failed (offline? pre-bake providers in the "
                    "sandbox image): " + init.stderr.strip()[-500:],
                )
            )
            continue
        val = sb.run(f"{tf} -chdir={rel} validate -no-color", timeout=300)
        results.append(
            CheckResult(
                f"{tf} validate ({rel})",
                PASSED if val.ok else FAILED,
                (val.stdout + val.stderr).strip()[-3000:],
            )
        )
    return results


# ----------------------------------------------------------------------
# ----- entry point

Check = Callable[[Sandbox], "CheckResult | list[CheckResult]"]


def run_validation(
    sb: Sandbox, extra_checks: list[Check] | None = None
) -> ValidationReport:
    has_tf = bool(terraform_dirs(sb.root))
    yamls = iter_files(sb.root, (".yaml", ".yml"))
    has_k8s = any(is_kubernetes(f) for f in yamls)
    has_cfn = any(
        is_cloudformation(f)
        for f in iter_files(sb.root, (".yaml", ".yml", ".json", ".template"))
    )

    checks: list[Check] = [
        check_hcl_structure,
        check_aws_provider_patterns,
        check_k8s_deprecated_apis,
        check_terraform,
        lambda s: _tool_check(
            s,
            "tflint",
            "tflint",
            "tflint --recursive --no-color",
            has_tf,
            "no .tf files",
        ),
        lambda s: _tool_check(
            s,
            "checkov",
            "checkov",
            "checkov -d . --quiet --compact --framework terraform,kubernetes",
            has_tf or has_k8s,
            "nothing to scan",
        ),
        lambda s: _tool_check(
            s,
            "kubeconform",
            "kubeconform",
            "kubeconform -strict -summary -ignore-missing-schemas .",
            has_k8s,
            "no Kubernetes manifests",
        ),
        lambda s: _tool_check(
            s,
            "cfn-lint",
            "cfn-lint",
            "cfn-lint **/*.yaml",
            has_cfn,
            "no CloudFormation templates",
        ),
    ]
    checks += extra_checks or []

    report = ValidationReport()
    for check in checks:
        res = check(sb)
        report.results.extend(res if isinstance(res, list) else [res])
    return report
