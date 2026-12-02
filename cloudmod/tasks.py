"""Built-in modernization task presets.

A task is an instruction for the agent plus any task-specific checks
that must
pass before the result is proposed as a pull request.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import validate as v


@dataclass
class Task:
    name: str
    title: str
    instructions: str
    extra_checks: list = field(default_factory=list)


TASKS: dict[str, Task] = {
    "cfn-to-terraform": Task(
        name="cfn-to-terraform",
        title="Migrate CloudFormation to Terraform",
        instructions="""\
Convert every AWS CloudFormation template in the repository to
equivalent Terraform (HCL).

Requirements:
- Preserve behaviour: same resources, properties, dependencies and
  outputs.
- Map Parameters to `variable` blocks (keep defaults and descriptions),
  Outputs to `output` blocks,
  Conditions to `count`/conditional expressions, and intrinsic functions
  (!Ref, !GetAtt, !Sub,
  !Join, !If) to Terraform references and expressions.
- Target AWS provider v5: never use inline `acl`, `versioning`,
  `server_side_encryption_configuration`,
  `lifecycle_rule`, `logging`, `website`, `cors_rule` or `policy` on
  `aws_s3_bucket`; use the
  dedicated `aws_s3_bucket_*` resources instead.
- Organise the output as versions.tf (terraform + required_providers
  pinned with ~>), variables.tf,
  main.tf (or one file per logical component) and outputs.tf, in a
  `terraform/` directory unless
  the repo already has a Terraform layout.
- Delete the original CloudFormation templates once converted.
- Add a short MIGRATION.md listing each CloudFormation resource and its
  Terraform address, plus
  anything that needs manual follow-up (e.g. `terraform import` commands
  for existing stacks).""",
        extra_checks=[v.check_no_cloudformation_left],
    ),
    "k8s-api-upgrade": Task(
        name="k8s-api-upgrade",
        title="Upgrade deprecated Kubernetes APIs",
        instructions="""\
Upgrade every Kubernetes manifest that uses a deprecated or removed
apiVersion so it works on
Kubernetes 1.30+.

Requirements:
- Change apiVersion AND any schema changes the new version requires. For
  example,
  networking.k8s.io/v1 Ingress needs `pathType` and
  `backend.service.name/port.number`;
  apps/v1 Deployments need `spec.selector` matching the pod template
  labels;
  autoscaling/v2 HPAs use `metrics[].resource.target`.
- PodSecurityPolicy has no replacement object: remove it and note Pod
  Security Admission
  namespace labels to apply instead.
- Do not change anything else (images, replicas, resources).
- Add a short MIGRATION.md listing each object changed.""",
    ),
    "aws-provider-v4": Task(
        name="aws-provider-v4",
        title="Refactor Terraform for AWS provider v4+",
        instructions="""\
Refactor the Terraform code so it is compatible with AWS provider v5.

Requirements:
- Split inline `aws_s3_bucket` arguments and blocks (acl, versioning,
  server_side_encryption_configuration, lifecycle_rule, logging,
  website, cors_rule, policy)
  into their dedicated `aws_s3_bucket_*` resources.
- Pin the provider in required_providers to `~> 5.0`.
- Add `moved`/`import` guidance in MIGRATION.md so existing state is not
  destroyed.
- Keep behaviour identical.""",
    ),
}


def custom_task(instructions: str) -> Task:
    return Task(
        name="custom",
        title=instructions.strip().splitlines()[0][:72],
        instructions=instructions,
    )


def get_task(name_or_instructions: str) -> Task:
    return TASKS.get(name_or_instructions) or custom_task(name_or_instructions)
