#!/usr/bin/env bash
# Scale the node group to zero. The cheaper alternative to full teardown
# between demos — nothing to rebuild, no image repush, no secret
# recreation, no waiting on a fresh ALB or DNS propagation.
#
# WHAT THIS SAVES:  the node group's EC2 cost (the single largest
#   recurring charge in this profile — see RUNBOOK-AWS.md's cost table).
# WHAT THIS DOES NOT SAVE:  the EKS control plane ($73/month flat, bills
#   whether or not any nodes exist) and the ALB (~$20/month, bills whether
#   or not any pod is healthy behind it). For a true near-zero pause
#   between demos, use 99-teardown.sh and redeploy with 01→02→03→05→06
#   (skipping optional 04) — about 25-30 minutes without the data tier.
#
# The demo URL will return connection errors (not a clean "down for
# maintenance" page) while hibernated — the ALB has no healthy targets to
# route to. Resume with 09-resume.sh before sharing the URL again.
set -euo pipefail
source "$(dirname "$0")/env.sh"

NG_NAME="${PROJECT}-nodes"
CURRENT=$(eksctl get nodegroup --cluster "$CLUSTER_NAME" --name "$NG_NAME" \
  --region "$AWS_REGION" -o json 2>/dev/null | python3 -c \
  "import json,sys; d=json.load(sys.stdin); print(d[0]['DesiredCapacity'] if d else 0)" 2>/dev/null || echo "0")

if [[ "$CURRENT" == "0" ]]; then
  echo "Already hibernated (desired capacity 0)."
  exit 0
fi

echo "Scaling node group ${NG_NAME} to 0 (currently ${CURRENT})..."
eksctl scale nodegroup --cluster "$CLUSTER_NAME" --name "$NG_NAME" \
  --region "$AWS_REGION" --nodes 0 --nodes-min 0 --nodes-max "$NODE_MAX"

echo
echo "Hibernated. Pods will show Pending until you run ./scripts/09-resume.sh"
echo "Still billing while hibernated: EKS control plane (~\$73/mo) + ALB (~\$20/mo)."
echo "For zero billing, run ./scripts/99-teardown.sh instead."
