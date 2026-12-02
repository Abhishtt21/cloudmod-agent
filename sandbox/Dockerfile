# Sandbox image for `cloudmod run --sandbox docker`.
#
# Ships the validation toolchain and a local mirror of the AWS provider so
# `terraform init` / `validate` work inside a container started with
# `--network none`.
#
#   docker build -t cloudmod-sandbox:latest sandbox/

FROM python:3.12-slim

ARG TERRAFORM_VERSION=1.9.8
ARG TFLINT_VERSION=0.53.0
ARG KUBECONFORM_VERSION=0.6.7
ARG AWS_PROVIDER_VERSION=5.80.0

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl unzip ca-certificates jq \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL -o /tmp/tf.zip \
      "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/terraform_${TERRAFORM_VERSION}_linux_amd64.zip" \
    && unzip -q /tmp/tf.zip -d /usr/local/bin \
    && curl -fsSL -o /tmp/tflint.zip \
      "https://github.com/terraform-linters/tflint/releases/download/v${TFLINT_VERSION}/tflint_linux_amd64.zip" \
    && unzip -q /tmp/tflint.zip -d /usr/local/bin \
    && curl -fsSL \
      "https://github.com/yannh/kubeconform/releases/download/v${KUBECONFORM_VERSION}/kubeconform-linux-amd64.tar.gz" \
      | tar -xz -C /usr/local/bin kubeconform \
    && rm -f /tmp/*.zip

RUN pip install --no-cache-dir checkov cfn-lint

# Pre-download providers into a filesystem mirror for offline `init`.
RUN mkdir -p /opt/tf-seed /opt/terraform/providers \
    && printf 'terraform {\n  required_providers {\n    aws = {\n      source  = "hashicorp/aws"\n      version = "%s"\n    }\n  }\n}\n' \
         "${AWS_PROVIDER_VERSION}" > /opt/tf-seed/main.tf \
    && terraform -chdir=/opt/tf-seed providers mirror /opt/terraform/providers \
    && rm -rf /opt/tf-seed

COPY terraformrc /etc/terraformrc
ENV TF_CLI_CONFIG_FILE=/etc/terraformrc \
    CHECKPOINT_DISABLE=1

WORKDIR /workspace
