#!/usr/bin/env bash
# Apply the Kubernetes manifests and wait for the ALB to come up.
set -euo pipefail
source "$(dirname "$0")/env.sh"
cd "$(dirname "$0")/.."

[[ -f /tmp/gsaral-endpoints.env ]] || { echo "Run 05-create-secrets.sh first." >&2; exit 1; }
source /tmp/gsaral-endpoints.env
[[ -n "${IRSA_ROLE_ARN:-}" ]] || { echo "IRSA_ROLE_ARN missing — re-run 05-create-secrets.sh." >&2; exit 1; }

WORK=$(mktemp -d)
cp -r k8s/base/* "$WORK/"

# Substitute the values the manifests hold as placeholders.
sed -i.bak "s|PLACEHOLDER_IMAGE_URI|${IMAGE_URI}|g"        "$WORK/deployment.yaml"
sed -i.bak "s|PLACEHOLDER_SECRET_ID|${SECRET_ID}|g"        "$WORK/deployment.yaml"
sed -i.bak "s|PLACEHOLDER_IRSA_ROLE_ARN|${IRSA_ROLE_ARN}|g" "$WORK/serviceaccount.yaml"
rm -f "$WORK"/*.bak

echo "── Applying manifests ──"
kubectl apply -k "$WORK"

echo "── Waiting for rollout ──"
if ! kubectl -n "$K8S_NAMESPACE" rollout status deploy/gsaral-mra-api --timeout=300s; then
  echo
  echo "Rollout failed. Diagnostics:" >&2
  kubectl -n "$K8S_NAMESPACE" get pods
  kubectl -n "$K8S_NAMESPACE" describe pods -l app=gsaral-mra-api | tail -40
  kubectl -n "$K8S_NAMESPACE" logs -l app=gsaral-mra-api --tail=60 || true
  exit 1
fi

echo "── Waiting for the ALB (2-4 minutes) ──"
for i in $(seq 1 60); do
  ALB=$(kubectl -n "$K8S_NAMESPACE" get ingress gsaral-mra \
        -o jsonpath='{.status.loadBalancer.ingress[0].hostname}' 2>/dev/null || true)
  [[ -n "$ALB" ]] && break
  sleep 10
done

if [[ -z "${ALB:-}" ]]; then
  echo "ALB not provisioned yet. Check the controller:" >&2
  echo "  kubectl -n kube-system logs deploy/aws-load-balancer-controller --tail=50" >&2
  exit 1
fi

echo "── Waiting for target health ──"
for i in $(seq 1 40); do
  code=$(curl -s -o /dev/null -w '%{http_code}' "http://${ALB}/health" || echo 000)
  [[ "$code" == "200" ]] && break
  sleep 15
done

echo
kubectl -n "$K8S_NAMESPACE" get pods,svc,ingress
echo
echo "════════════════════════════════════════════════════════════════"
echo "  URL       http://${ALB}"
echo "  Login     Admin / ${DEMO_PASSWORD:-Admin}"
echo "  Health    $(curl -s http://${ALB}/health || echo 'not ready yet')"
echo "════════════════════════════════════════════════════════════════"
echo
echo "Verify with: ./scripts/07-verify.sh"
