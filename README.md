# cloudmod-agent

[![CI](https://github.com/Abhishtt21/cloudmod-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/Abhishtt21/cloudmod-agent/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen)
![License](https://img.shields.io/badge/license-MIT-lightgrey)

A sandboxed AI agent that modernizes cloud infrastructure code and opens
**validated** pull requests.

Point it at a repo and a task: migrate CloudFormation to Terraform, upgrade
deprecated Kubernetes APIs, or refactor Terraform for AWS provider v5. The
agent explores the code, edits it in an isolated workspace, runs a validation
gate (terraform, tflint, checkov, kubeconform and built-in checks), fixes what
fails, and only then opens a PR.

- **No framework, no dependencies.** The agent loop, tool calling and LLM
  client are plain Python (stdlib only).
- **Any model.** Speaks the OpenAI-compatible API: Gemini, Groq, OpenRouter
  free models, a local Ollama model, or OpenAI.
- **Validation-gated.** `finish` is rejected until every check passes; the
  failure report goes back to the model so it can fix its own mistakes.
- **Sandboxed.** Works on a copy of the repo; commands run under an allowlist
  with secrets stripped, or in a network-less, read-only Docker container.
- **Never touches your checkout.** PRs are built in a temporary `git worktree`.

## Try it in 10 seconds (no API key)

```sh
git clone https://github.com/Abhishtt21/cloudmod-agent && cd cloudmod-agent
python -m cloudmod demo
```

The demo runs the real agent loop, sandbox and validation gate with a scripted
model on [`examples/legacy-cfn`](examples/legacy-cfn). The script makes a
deliberate mistake, so you can watch the gate catch it:

```text
  [ 2] One CloudFormation template. Reading it.
       -> read_file stack.yaml
  [ 3] Writing the Terraform layout: versions, variables, main, outputs.
       -> write_file terraform/versions.tf
       -> write_file terraform/variables.tf
       -> write_file terraform/main.tf
       -> write_file terraform/outputs.tf
  [ 4] Running the validation gate.
       -> validate
            [FAILED] builtin:aws-provider-v4-patterns
            terraform/main.tf: aws_s3_bucket.exports uses inline 'versioning' -> use aws_s3_bucket_versioning
            [FAILED] builtin:cfn-fully-migrated
            CloudFormation templates still present: stack.yaml
  [ 5] The inline `versioning` block is v3 style; moving it to aws_s3_bucket_versioning. ...
       -> write_file terraform/main.tf
       -> delete_file stack.yaml
       -> write_file MIGRATION.md
       -> validate
       -> finish

Validation: PASSED {'passed': 3, 'failed': 0, 'skipped': 6}
Status:        success
```

## How it works

```mermaid
flowchart LR
    A[Source repo] -->|copy| B[Sandbox workspace]
    B --> C{Agent loop}
    C -->|list / read / search| B
    C -->|write / edit / delete| B
    C -->|run_command| D[Allowlisted tools<br/>or Docker container]
    C -->|validate / finish| E[Validation gate]
    E -->|FAILED: report| C
    E -->|PASSED| F[git worktree<br/>new branch]
    F --> G[Pull request<br/>summary + checks table]
```

| Module | Responsibility |
|---|---|
| [`llm.py`](cloudmod/llm.py) | OpenAI-compatible client with tool calling, provider presets, retry with backoff for free-tier rate limits |
| [`sandbox.py`](cloudmod/sandbox.py) | Workspace copy, path confinement, command allowlist, env scrubbing, Docker isolation |
| [`tools.py`](cloudmod/tools.py) | `list_files`, `read_file`, `write_file`, `edit_file`, `delete_file`, `search`, `run_command` |
| [`validate.py`](cloudmod/validate.py) | Validation gate: built-in checks plus external linters |
| [`agent.py`](cloudmod/agent.py) | Agent loop, gated `finish`, context compaction, JSONL transcripts, diffing |
| [`tasks.py`](cloudmod/tasks.py) | Task presets and their task-specific checks |
| [`github.py`](cloudmod/github.py) | Branch, commit, push and open the PR |

### The validation gate

| Check | Needs | What it catches |
|---|---|---|
| `builtin:hcl-structure` | nothing | Unbalanced braces/brackets, unterminated strings |
| `builtin:aws-provider-v4-patterns` | nothing | Inline `acl`, `versioning`, `lifecycle_rule`, ... on `aws_s3_bucket` |
| `builtin:k8s-deprecated-apis` | nothing | apiVersions removed in Kubernetes 1.16 to 1.32 |
| `builtin:cfn-fully-migrated` | nothing | Leftover CloudFormation after a migration |
| `terraform fmt` / `validate` | terraform or tofu | Formatting, invalid references and arguments |
| `tflint`, `checkov` | the tool | Provider lint rules, security misconfigurations |
| `kubeconform`, `cfn-lint` | the tool | Schema errors |

The built-in checks are pure Python, so the gate does something useful on a
machine with nothing installed. External tools are reported as `skipped`
when missing rather than failing the run.

### Context management

Long migrations blow past small context windows. Before each model call, the
agent elides the oldest tool outputs (keeping the most recent messages
intact) until the conversation fits the budget. The model can always re-read
a file, so nothing is lost; it just isn't paid for twice.

## Running it on a real model (free options)

```sh
# Gemini free tier (default provider)
export GEMINI_API_KEY=...
python -m cloudmod run examples/legacy-k8s --task k8s-api-upgrade

# Groq or OpenRouter free models
export GROQ_API_KEY=...
python -m cloudmod run ./my-infra --task cfn-to-terraform --provider groq

# Fully local, no key, no cost
ollama pull qwen2.5-coder:7b
python -m cloudmod run ./my-infra --task aws-provider-v4 --provider ollama

# Any other OpenAI-compatible endpoint
export CLOUDMOD_BASE_URL=http://localhost:8000/v1 CLOUDMOD_MODEL=my-model
```

Free tiers and default model names change often; override with `--model`.

### Opening a pull request

```sh
export GITHUB_TOKEN=...   # or have the gh CLI logged in
python -m cloudmod run ./my-infra --task cfn-to-terraform --pr --draft
```

The PR body contains the agent's summary, the validation table, the changed
files and token usage. Use `--no-push` to only create the local branch.

### Commands

```text
cloudmod run REPO --task TASK [--provider P] [--model M] [--pr] [--draft]
                              [--sandbox local|docker] [--max-steps N]
cloudmod validate REPO        # run only the validation gate
cloudmod tasks                # list presets
cloudmod demo                 # offline scripted run
```

Built-in tasks: `cfn-to-terraform`, `k8s-api-upgrade`, `aws-provider-v4`.
Any other text is treated as custom instructions:
`--task "Pin every module source to a tagged version"`.

Every run writes to `.cloudmod/runs/<timestamp>-<task>/`:
`changes.patch`, `report.md` (the PR body), `result.json` and
`transcript.jsonl` (every model turn and tool call, with token counts).

## Security model

The agent runs model-generated actions, so it is built to assume the model
can be wrong or manipulated:

- It only ever edits a **copy** of the repo; paths outside it are refused.
- `run_command` accepts only allowlisted binaries (terraform, tflint,
  checkov, kubectl, grep, ...). Interpreters, `rm`, `find`, `curl`,
  redirection, backgrounding and `$(...)` substitution are rejected.
- Commands get a **scrubbed environment**: cloud credentials and tokens in
  your shell are not visible to them.
- `--sandbox docker` runs each command with `--network none`, a read-only
  root filesystem, all capabilities dropped, `no-new-privileges`, and CPU,
  memory and PID limits.

Build the sandbox image (it mirrors the AWS provider so `terraform init`
works without network):

```sh
docker build -t cloudmod-sandbox:latest sandbox/
python -m cloudmod run ./my-infra --task cfn-to-terraform --sandbox docker
```

## Development

```sh
python -m unittest discover -s tests -t .   # 35 tests, no installs needed
black --check cloudmod tests && ruff check cloudmod tests   # PEP 8
```

CI runs the linters, the test suite on Python 3.10 to 3.13, and the offline
demo on every push.

## Roadmap

- [ ] Migration benchmark: a set of real-world modernization tasks with
      graders, to measure pass rate and cost per model
- [ ] `terraform plan` against LocalStack as an additional gate
- [ ] Sub-agents per stack for large repositories
- [ ] GitHub App mode: run on issues labelled `cloudmod`

## License

MIT
