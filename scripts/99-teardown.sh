#!/usr/bin/env bash
# Destroy everything created by scripts 01, 02, 03, 05, 06 (and, if it was
# run, the optional 04). Detects what actually exists before deleting, so
# the output tells the truth rather than narrating deletions that never
# happened in the default (no data tier, no S3 bucket) profile.
#
# Order matters: the Ingress must go first so the load balancer controller
# deletes the ALB. Deleting the cluster first orphans the ALB and its
# security groups, and the VPC delete then fails with a dependency error
# that is genuinely unpleasant to unpick by hand.
set -euo pipefail
source "$(dirname "$0")/env.sh"

HAS_RDS=false
aws rds describe-db-instances --db-instance-identifier "$RDS_IDENTIFIER" \
  --region "$AWS_REGION" >/dev/null 2>&1 && HAS_RDS=true
HAS_REDIS=false
aws elasticache describe-cache-clusters --cache-cluster-id "$REDIS_CLUSTER_ID" \
  --region "$AWS_REGION" >/dev/null 2>&1 && HAS_REDIS=true
HAS_BUCKET=false
aws s3api head-bucket --bucket "$REPORTS_BUCKET" 2>/dev/null && HAS_BUCKET=true

echo "This will DELETE:"
echo "  EKS cluster        ${CLUSTER_NAME}"
$HAS_RDS    && echo "  RDS instance       ${RDS_IDENTIFIER}   (final snapshot skipped)"
$HAS_REDIS  && echo "  ElastiCache        ${REDIS_CLUSTER_ID}"
echo "  Secret             ${SECRET_ID}"
$HAS_BUCKET && echo "  S3 bucket          ${REPORTS_BUCKET}   (and its contents)"
echo "  ECR repository     ${ECR_REPO}         (and all images)"
if ! $HAS_RDS && ! $HAS_REDIS && ! $HAS_BUCKET; then
  echo "  (no optional data tier or reports bucket was ever created — nothing"
  echo "   to clean up there; this is the default cost-minimised profile)"
fi
echo
read -rp "Type 'destroy' to confirm: " C
[[ "$C" == "destroy" ]] || { echo "Aborted."; exit 1; }

echo "── 1/6 Ingress (releases the ALB) ──"
kubectl -n "$K8S_NAMESPACE" delete ingress gsaral-mra --ignore-not-found
echo "  waiting 60s for the controller to delete the load balancer"
sleep 60

echo "── 2/6 Application namespace ──"
kubectl delete namespace "$K8S_NAMESPACE" --ignore-not-found --timeout=180s || true

echo "── 3/6 Data tier ──"
if $HAS_RDS; then
  aws rds delete-db-instance --db-instance-identifier "$RDS_IDENTIFIER" \
    --skip-final-snapshot --delete-automated-backups --region "$AWS_REGION" >/dev/null 2>&1 || true
  echo "  waiting for RDS deletion"
  aws rds wait db-instance-deleted --db-instance-identifier "$RDS_IDENTIFIER" --region "$AWS_REGION" 2>/dev/null || true
else
  echo "  RDS: nothing to delete"
fi
if $HAS_REDIS; then
  aws elasticache delete-cache-cluster --cache-cluster-id "$REDIS_CLUSTER_ID" \
    --region "$AWS_REGION" >/dev/null 2>&1 || true
else
  echo "  ElastiCache: nothing to delete"
fi

echo "── 4/6 Secret, bucket, registry ──"
aws secretsmanager delete-secret --secret-id "$SECRET_ID" \
  --force-delete-without-recovery --region "$AWS_REGION" >/dev/null 2>&1 || true
if $HAS_BUCKET; then
  aws s3 rb "s3://${REPORTS_BUCKET}" --force >/dev/null 2>&1 || true
else
  echo "  S3 bucket: nothing to delete"
fi
aws ecr delete-repository --repository-name "$ECR_REPO" --force --region "$AWS_REGION" >/dev/null 2>&1 || true

echo "── 5/6 EKS cluster (10-15 minutes) ──"
eksctl delete cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" --wait || true

echo "── 6/6 IAM policy ──"
aws iam delete-policy --policy-arn "arn:aws:iam::${AWS_ACCOUNT_ID}:policy/${PROJECT}-irsa-policy" >/dev/null 2>&1 || true

rm -f /tmp/gsaral-endpoints.env /tmp/.gsaral-pgpass /tmp/gsaral-irsa-policy.json

echo
echo "Teardown complete. Confirm nothing is still billing:"
echo "  aws ec2 describe-vpcs --region ${AWS_REGION} --query 'Vpcs[].VpcId'"
echo "  aws elbv2 describe-load-balancers --region ${AWS_REGION} --query 'LoadBalancers[].LoadBalancerName'"
