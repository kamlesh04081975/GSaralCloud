#!/usr/bin/env bash
# Create the EKS cluster. This is the long step: 15-20 minutes.
set -euo pipefail
source "$(dirname "$0")/env.sh"

if aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" >/dev/null 2>&1; then
  echo "Cluster ${CLUSTER_NAME} already exists — skipping creation."
else
  echo "── Creating EKS cluster (15-20 minutes) ──"
  # --with-oidc is what makes IRSA possible. Without the OIDC provider the
  # pod cannot assume an IAM role and 05 will fail.
  eksctl create cluster \
    --name "$CLUSTER_NAME" \
    --region "$AWS_REGION" \
    --version 1.31 \
    --vpc-cidr "$VPC_CIDR" \
    --nodegroup-name "${PROJECT}-nodes" \
    --node-type "$NODE_TYPE" \
    --nodes "$NODE_DESIRED" \
    --nodes-min "$NODE_MIN" \
    --nodes-max "$NODE_MAX" \
    --node-volume-size 40 \
    --managed \
    --with-oidc \
    --alb-ingress-access \
    --full-ecr-access
fi

aws eks update-kubeconfig --name "$CLUSTER_NAME" --region "$AWS_REGION"

echo "── Cluster nodes ──"
kubectl get nodes -o wide

echo
echo "Next: ./scripts/03-install-controllers.sh"
