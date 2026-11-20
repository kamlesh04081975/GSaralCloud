#!/usr/bin/env bash
# Shared configuration for every deployment script. Edit this file first.
#
#   source scripts/env.sh
#
# Nothing secret belongs here. Passwords are generated at deploy time and
# stored in Secrets Manager (see 05-create-secrets.sh).

# ── Identity ──────────────────────────────────────────────────────────
export AWS_REGION="${AWS_REGION:-ap-south-1}"       # Mumbai — DPDP residency
export AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-$(aws sts get-caller-identity --query Account --output text 2>/dev/null)}"

# ── Naming ────────────────────────────────────────────────────────────
export PROJECT="gsaral-mra"
export CLUSTER_NAME="${CLUSTER_NAME:-${PROJECT}-cluster}"
export K8S_NAMESPACE="gsaral-mra"
export ECR_REPO="${PROJECT}"
export IMAGE_TAG="${IMAGE_TAG:-v1.0.0}"

# ── Networking ────────────────────────────────────────────────────────
export VPC_CIDR="10.0.0.0/16"

# ── Data tier (OPTIONAL — not created by the default deployment) ──────
# The demo/POC profile runs LLM_PROVIDER=mock against the bundled inventory
# only, with uploads disabled. Nothing about that needs a database: memory
# and context already degrade to an in-process store when Postgres/Redis
# are unreachable (see core/memory/store.py), and every assessment result
# is returned directly in the API response and downloaded immediately, so
# nothing needs to persist server-side either. Skipping RDS + ElastiCache
# removes ~$72/month and ~10-12 minutes of deploy time.
#
# These variables are only read by the OPTIONAL scripts/04-create-data-tier.sh
# — run it later if this deployment graduates to real client data and needs
# durable cross-restart memory. See RUNBOOK-AWS.md "Upgrading to a real
# client engagement".
export RDS_IDENTIFIER="${PROJECT}-postgres"
export RDS_INSTANCE_CLASS="${RDS_INSTANCE_CLASS:-db.t4g.medium}"
export RDS_STORAGE_GB="${RDS_STORAGE_GB:-50}"
export RDS_ENGINE_VERSION="${RDS_ENGINE_VERSION:-16.4}"
export POSTGRES_DB="gsaralcloud"
export POSTGRES_USER="gsaral"

export REDIS_CLUSTER_ID="${PROJECT}-redis"
export REDIS_NODE_TYPE="${REDIS_NODE_TYPE:-cache.t4g.micro}"

# ── EKS node group ────────────────────────────────────────────────────
# Sized for a mock-provider demo, not a production workload: no LLM network
# calls, no database round-trips, a 488-workload assessment completes in
# about a second of CPU time. One small node comfortably runs the pod plus
# cluster system pods (CoreDNS, kube-proxy, the VPC CNI, aws-node).
# Raise these when uploads/live inference are re-enabled for real use.
export NODE_TYPE="${NODE_TYPE:-t3.medium}"
export NODE_MIN="${NODE_MIN:-1}"
export NODE_MAX="${NODE_MAX:-2}"
export NODE_DESIRED="${NODE_DESIRED:-1}"

# ── Application ───────────────────────────────────────────────────────
export SECRET_ID="${PROJECT}/app"
# Only used if scripts/04-create-data-tier.sh is run for the optional S3
# reports bucket — see iam/README.md. Not created by the default flow.
export REPORTS_BUCKET="${PROJECT}-reports-${AWS_ACCOUNT_ID}"
export IRSA_ROLE_NAME="${PROJECT}-irsa"
export SERVICE_ACCOUNT="gsaral-mra"

export ECR_URI="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com/${ECR_REPO}"
export IMAGE_URI="${ECR_URI}:${IMAGE_TAG}"

# ── Guard ─────────────────────────────────────────────────────────────
if [[ -z "$AWS_ACCOUNT_ID" ]]; then
  echo "ERROR: could not resolve AWS_ACCOUNT_ID." >&2
  echo "Run 'aws configure' or export AWS_ACCOUNT_ID manually." >&2
  return 1 2>/dev/null || exit 1
fi

echo "Region      ${AWS_REGION}"
echo "Account     ${AWS_ACCOUNT_ID}"
echo "Cluster     ${CLUSTER_NAME}"
echo "Image       ${IMAGE_URI}"
