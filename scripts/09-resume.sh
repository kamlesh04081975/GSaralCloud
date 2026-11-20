#!/usr/bin/env bash
# Reverse of 08-hibernate.sh: scale the node group back up and wait for
# the application pod to become healthy again behind the existing ALB.
# No image rebuild, no secret recreation, no new URL — the DNS name from
# the original 06-deploy.sh keeps working once this completes.
set -euo pipefail
source "$(dirname "$0")/env.sh"

NG_NAME="${PROJECT}-nodes"
echo "Scaling node group ${NG_NAME} back to ${NODE_DESIRED} (min ${NODE_MIN}, max ${NODE_MAX})..."
eksctl scale nodegroup --cluster "$CLUSTER_NAME" --name "$NG_NAME" \
  --region "$AWS_REGION" --nodes "$NODE_DESIRED" --nodes-min "$NODE_MIN" --nodes-max "$NODE_MAX"

echo "── Waiting for a node to join ──"
for i in $(seq 1 30); do
  READY=$(kubectl get nodes --no-headers 2>/dev/null | grep -c " Ready " || echo 0)
  [[ "$READY" -ge 1 ]] && break
  sleep 10
done

echo "── Waiting for the pod to become ready ──"
kubectl -n "$K8S_NAMESPACE" rollout status deploy/gsaral-mra-api --timeout=180s

ALB=$(kubectl -n "$K8S_NAMESPACE" get ingress gsaral-mra \
      -o jsonpath='{.status.loadBalancer.ingress[0].hostname}' 2>/dev/null || true)

echo
echo "Resumed."
if [[ -n "$ALB" ]]; then
  echo "  URL    http://${ALB}"
  for i in $(seq 1 12); do
    code=$(curl -s -o /dev/null -w '%{http_code}' "http://${ALB}/health" 2>/dev/null || echo 000)
    [[ "$code" == "200" ]] && { echo "  Health $code — ready"; break; }
    sleep 10
  done
fi
echo "Verify fully with: ./scripts/07-verify.sh"
