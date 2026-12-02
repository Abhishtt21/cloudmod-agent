"""Offline demo: a scripted model migrates the example CFN stack.

Runs the real agent loop, sandbox and validation gate, but replaces the
LLM
with a ScriptedLLM so it needs no API key or network. The script makes a
deliberate mistake (an inline S3 `versioning` block, deprecated since
AWS
provider v4) so you can watch the validation gate reject it and the
agent
fix it.
"""

from __future__ import annotations

import re
from pathlib import Path

from .llm import LLMResponse, ScriptedLLM, ToolCall

DEMO_DATA = Path(__file__).parent / "_demo"
EXAMPLE_REPO = Path(__file__).resolve().parents[1] / "examples" / "legacy-cfn"


def _read(rel: str) -> str:
    return (DEMO_DATA / rel).read_text()


def _with_inline_versioning(main_tf: str) -> str:
    """First draft: inline versioning on aws_s3_bucket (v3 style)."""
    draft = re.sub(
        r'resource "aws_s3_bucket_versioning" "exports" \{.*?\n\}\n\n',
        "",
        main_tf,
        flags=re.S,
    )
    return draft.replace(
        "  tags = {\n    Environment = var.environment\n  }\n}",
        "  versioning {\n    enabled = true\n  }\n\n"
        "  tags = {\n    Environment = var.environment\n  }\n}",
        1,
    ).replace("\n  depends_on = [aws_s3_bucket_versioning.exports]\n", "")


def _call(n: int, name: str, **arguments: object) -> ToolCall:
    return ToolCall(id=f"call_{n}", name=name, arguments=dict(arguments))


def demo_llm() -> ScriptedLLM:
    main_tf = _read("terraform/main.tf")
    script = [
        LLMResponse(
            "Exploring the repository first.",
            [_call(1, "list_files")],
        ),
        LLMResponse(
            "One CloudFormation template. Reading it.",
            [_call(2, "read_file", path="stack.yaml")],
        ),
        LLMResponse(
            "Writing the Terraform layout: versions, variables, main, "
            "outputs.",
            [
                _call(
                    3,
                    "write_file",
                    path="terraform/versions.tf",
                    content=_read("terraform/versions.tf"),
                ),
                _call(
                    4,
                    "write_file",
                    path="terraform/variables.tf",
                    content=_read("terraform/variables.tf"),
                ),
                _call(
                    5,
                    "write_file",
                    path="terraform/main.tf",
                    content=_with_inline_versioning(main_tf),
                ),
                _call(
                    6,
                    "write_file",
                    path="terraform/outputs.tf",
                    content=_read("terraform/outputs.tf"),
                ),
            ],
        ),
        LLMResponse(
            "Running the validation gate.",
            [_call(7, "validate")],
        ),
        LLMResponse(
            "The inline `versioning` block is v3 style; moving it to "
            "aws_s3_bucket_versioning. Then removing the old template and "
            "documenting the migration.",
            [
                _call(
                    8, "write_file", path="terraform/main.tf", content=main_tf
                ),
                _call(9, "delete_file", path="stack.yaml"),
                _call(
                    10,
                    "write_file",
                    path="MIGRATION.md",
                    content=_read("MIGRATION.md"),
                ),
                _call(11, "validate"),
            ],
        ),
        LLMResponse(
            "",
            [
                _call(
                    12,
                    "finish",
                    summary=(
                        "Converted stack.yaml (S3 bucket, SQS queue + DLQ, "
                        "IAM worker role) to Terraform targeting AWS "
                        "provider v5. S3 settings use the dedicated "
                        "aws_s3_bucket_* resources, parameters became "
                        "validated variables, and the IsProduction "
                        "condition became a local. MIGRATION.md maps every "
                        "resource and lists the `terraform import` commands "
                        "needed to adopt the existing stack."
                    ),
                )
            ],
        ),
    ]
    return ScriptedLLM(script, model="scripted-demo")
