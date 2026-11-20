#!/usr/bin/env bash
# Install the AWS Load Balancer Controller and metrics-server.
#   - the ALB controller turns the Ingress into a real load balancer
#   - metrics-server supplies the CPU metrics the HPA scales on
set -euo pipefail
source "$(dirname "$0")/env.sh"

echo "── IAM policy for the load balancer controller ──"
POLICY_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:policy/AWSLoadBalancerControllerIAMPolicy"
if ! aws iam get-policy --policy-arn "$POLICY_ARN" >/dev/null 2>&1; then
  curl -fsSL -o /tmp/alb-policy.json \
    https://raw.githubusercontent.com/kubernetes-sigs/aws-load-balancer-controller/v2.8.2/docs/install/iam_policy.json
  aws iam create-policy \
    --policy-name AWSLoadBalancerControllerIAMPolicy \
    --policy-document file:///tmp/alb-policy.json >/dev/null
  echo "  created"
else
  echo "  already exists"
fi

echo "── Service account with IRSA ──"
eksctl create iamserviceaccount \
  --cluster "$CLUSTER_NAME" --region "$AWS_REGION" \
  --namespace kube-system --name aws-load-balancer-controller \
  --attach-policy-arn "$POLICY_ARN" \
  --approve --override-existing-serviceaccounts

echo "── Helm install ──"
helm repo add eks https://aws.github.io/eks-charts >/dev/null 2>&1 || true
helm repo update >/dev/null

VPC_ID=$(aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --query 'cluster.resourcesVpcConfig.vpcId' --output text)

helm upgrade --install aws-load-balancer-controller eks/aws-load-balancer-controller \
  -n kube-system \
  --set clusterName="$CLUSTER_NAME" \
  --set serviceAccount.create=false \
  --set serviceAccount.name=aws-load-balancer-controller \
  --set region="$AWS_REGION" \
  --set vpcId="$VPC_ID" \
  --wait

echo "── metrics-server (required by the HPA) ──"
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl -n kube-system rollout status deploy/metrics-server --timeout=180s

echo
kubectl -n kube-system get deploy aws-load-balancer-controller metrics-server
echo
echo "Next: ./scripts/04-create-data-tier.sh"
