#!/usr/bin/env bash
# Verify tooling, credentials, quotas, and name collisions BEFORE spending
# 20 minutes on a cluster that was never going to work.
set -euo pipefail
source "$(dirname "$0")/env.sh"

fail=0
ok()   { printf '  \033[32m✓\033[0m %s\n' "$1"; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$1"; fail=1; }
warn() { printf '  \033[33m!\033[0m %s\n' "$1"; }

echo; echo "── Required tooling ──"
for t in aws kubectl eksctl helm docker jq; do
  if command -v "$t" >/dev/null 2>&1; then ok "$t $(command -v $t)"; else bad "$t not found"; fi
done

echo; echo "── AWS credentials ──"
if aws sts get-caller-identity >/dev/null 2>&1; then
  ok "authenticated as $(aws sts get-caller-identity --query Arn --output text)"
else
  bad "aws sts get-caller-identity failed — run 'aws configure'"
fi

echo; echo "── Docker daemon ──"
if docker info >/dev/null 2>&1; then ok "docker daemon reachable"; else bad "docker daemon not running"; fi

echo; echo "── Region and service reachability ──"
if aws ec2 describe-availability-zones --region "$AWS_REGION" >/dev/null 2>&1; then
  ok "region ${AWS_REGION} reachable ($(aws ec2 describe-availability-zones --region $AWS_REGION --query 'length(AvailabilityZones)' --output text) AZs)"
else
  bad "cannot reach region ${AWS_REGION}"
fi

echo; echo "── Existing resources (name collisions) ──"
aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" >/dev/null 2>&1 \
  && warn "EKS cluster ${CLUSTER_NAME} already exists — 02 will skip creation" \
  || ok "no cluster named ${CLUSTER_NAME}"
# RDS is OPTIONAL (scripts/04, not part of the default demo/POC flow) —
# this check only matters if you plan to run it.
aws rds describe-db-instances --db-instance-identifier "$RDS_IDENTIFIER" --region "$AWS_REGION" >/dev/null 2>&1 \
  && warn "RDS ${RDS_IDENTIFIER} already exists — optional 04 will skip creation if you run it" \
  || ok "no RDS instance named ${RDS_IDENTIFIER} (fine — the default flow does not create one)"
aws ecr describe-repositories --repository-names "$ECR_REPO" --region "$AWS_REGION" >/dev/null 2>&1 \
  && warn "ECR repo ${ECR_REPO} already exists — 01 will reuse it" \
  || ok "no ECR repo named ${ECR_REPO}"

echo; echo "── Service quotas ──"
vpcs=$(aws ec2 describe-vpcs --region "$AWS_REGION" --query 'length(Vpcs)' --output text 2>/dev/null || echo "?")
eips=$(aws ec2 describe-addresses --region "$AWS_REGION" --query 'length(Addresses)' --output text 2>/dev/null || echo "?")
echo "  VPCs in region: ${vpcs} (default limit 5 — eksctl needs 1 more)"
echo "  Elastic IPs:    ${eips} (default limit 5 — eksctl needs 1 per AZ NAT)"
[[ "$vpcs" != "?" && "$vpcs" -ge 5 ]] && bad "VPC limit likely reached; delete an unused VPC or raise the quota"
[[ "$eips" != "?" && "$eips" -ge 4 ]] && warn "Elastic IP headroom is thin; eksctl may fail to allocate NAT addresses"

echo
if [[ $fail -eq 0 ]]; then
  echo "Preflight passed. Next: ./scripts/01-build-push.sh"
  echo "(Default flow after that: 02 → 03 → 05 → 06 → 07. 04 is optional —"
  echo " see RUNBOOK-AWS.md if you need a real, persistent data tier.)"
else
  echo "Preflight FAILED. Resolve the items marked ✗ before continuing." >&2
  exit 1
fi
