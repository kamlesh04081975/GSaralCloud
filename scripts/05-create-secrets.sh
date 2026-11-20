#!/usr/bin/env bash
# Create the Secrets Manager secret and the IRSA role that reads it.
#
# The application pod reads this secret itself at startup. Nothing sensitive
# is ever written into a Kubernetes Secret, so nothing sensitive sits in etcd
# or shows up in `kubectl get secret -o yaml`.
#
# Runs standalone — it does NOT require 04-create-data-tier.sh. If that
# optional script was run first, its RDS/Redis endpoints are picked up and
# included automatically. If not, POSTGRES_HOST/REDIS_HOST are simply
# omitted from the secret and the application falls back to its in-process
# memory store — the same graceful-degradation path already exercised
# every time this platform runs locally without Docker Compose.
set -euo pipefail
source "$(dirname "$0")/env.sh"
cd "$(dirname "$0")/.."

HAS_DATA_TIER=false
if [[ -f /tmp/gsaral-endpoints.env ]] && grep -q '^RDS_ENDPOINT=' /tmp/gsaral-endpoints.env; then
  source /tmp/gsaral-endpoints.env
  HAS_DATA_TIER=true
  echo "Data tier detected (04 was run) — including RDS and Redis endpoints."
else
  echo "No data tier found — deploying without RDS/ElastiCache."
  echo "(This is the default, cost-minimised demo profile. Run"
  echo " scripts/04-create-data-tier.sh first if you want persistent"
  echo " cross-restart memory — it is optional, not required.)"
fi

# ── Assemble the secret ───────────────────────────────────────────────
JWT_SECRET=$(python3 -c "import secrets;print(secrets.token_urlsafe(48))")
DEMO_PASSWORD="${DEMO_PASSWORD:-Admin}"
ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY:-}"

if [[ -z "$ANTHROPIC_API_KEY" ]]; then
  echo "NOTE: ANTHROPIC_API_KEY not set. Deploying with LLM_PROVIDER=mock,"
  echo "      matching the local mock-data workflow. Add the key later and"
  echo "      restart to switch to live inference — see RUNBOOK-AWS.md."
fi
if [[ "$DEMO_PASSWORD" == "Admin" ]]; then
  echo "NOTE: DEMO_PASSWORD is still the default 'Admin'. This deployment"
  echo "      will be reachable at a public URL with no IP restriction."
  echo "      Consider: export DEMO_PASSWORD='something-longer' before"
  echo "      re-running this script — it costs nothing extra and the"
  echo "      credential mechanism (single shared Admin login) stays"
  echo "      identical either way, only the value changes."
fi

if [[ "$HAS_DATA_TIER" == "true" ]]; then
  PGPASS=$(cat /tmp/.gsaral-pgpass 2>/dev/null || true)
  if [[ -z "$PGPASS" ]]; then
    read -rsp "RDS master password for ${POSTGRES_USER}: " PGPASS; echo
  fi
  PAYLOAD=$(jq -n \
    --arg pg   "$PGPASS" \
    --arg host "$RDS_ENDPOINT" \
    --arg rh   "$REDIS_ENDPOINT" \
    --arg jwt  "$JWT_SECRET" \
    --arg du   "Admin" \
    --arg dp   "$DEMO_PASSWORD" \
    --arg ak   "$ANTHROPIC_API_KEY" \
    --arg pu   "$POSTGRES_USER" \
    --arg pdb  "$POSTGRES_DB" \
    '{POSTGRES_PASSWORD:$pg, POSTGRES_HOST:$host, POSTGRES_USER:$pu, POSTGRES_DB:$pdb,
      REDIS_HOST:$rh, JWT_SECRET:$jwt, DEMO_USER:$du, DEMO_PASSWORD:$dp,
      ANTHROPIC_API_KEY:$ak}')
  rm -f /tmp/.gsaral-pgpass
else
  # No POSTGRES_HOST/POSTGRES_PASSWORD/REDIS_HOST keys at all — Settings
  # falls back to its built-in defaults, which are unreachable in this
  # network and fail fast into the in-process store. See
  # core/memory/store.py and core/aws/secrets.py::ALLOWED_KEYS.
  PAYLOAD=$(jq -n \
    --arg jwt "$JWT_SECRET" \
    --arg du  "Admin" \
    --arg dp  "$DEMO_PASSWORD" \
    --arg ak  "$ANTHROPIC_API_KEY" \
    '{JWT_SECRET:$jwt, DEMO_USER:$du, DEMO_PASSWORD:$dp, ANTHROPIC_API_KEY:$ak}')
fi

echo "── Secrets Manager ──"
if aws secretsmanager describe-secret --secret-id "$SECRET_ID" --region "$AWS_REGION" >/dev/null 2>&1; then
  aws secretsmanager put-secret-value --secret-id "$SECRET_ID" --region "$AWS_REGION" \
    --secret-string "$PAYLOAD" >/dev/null
  echo "  updated ${SECRET_ID}"
else
  aws secretsmanager create-secret --name "$SECRET_ID" --region "$AWS_REGION" \
    --description "GSaralCloud MRA application secrets" \
    --secret-string "$PAYLOAD" >/dev/null
  echo "  created ${SECRET_ID}"
fi
SECRET_ARN=$(aws secretsmanager describe-secret --secret-id "$SECRET_ID" --region "$AWS_REGION" --query ARN --output text)

# ── IRSA role ─────────────────────────────────────────────────────────
# The default (no-S3) policy — see iam/README.md for the wider
# iam/irsa-policy-full.json used once a real data tier and reports bucket
# exist (04 was run).
echo "── IRSA policy and role ──"
IRSA_POLICY_FILE="iam/irsa-policy.json"
if [[ "$HAS_DATA_TIER" == "true" ]] && aws s3api head-bucket --bucket "$REPORTS_BUCKET" 2>/dev/null; then
  IRSA_POLICY_FILE="iam/irsa-policy-full.json"
  echo "  reports bucket found — using the wider iam/irsa-policy-full.json"
fi
sed -e "s|REGION|${AWS_REGION}|g" \
    -e "s|ACCOUNT_ID|${AWS_ACCOUNT_ID}|g" \
    -e "s|REPORTS_BUCKET|${REPORTS_BUCKET}|g" \
    "$IRSA_POLICY_FILE" > /tmp/gsaral-irsa-policy.json

POLICY_ARN="arn:aws:iam::${AWS_ACCOUNT_ID}:policy/${PROJECT}-irsa-policy"
if aws iam get-policy --policy-arn "$POLICY_ARN" >/dev/null 2>&1; then
  VER=$(aws iam create-policy-version --policy-arn "$POLICY_ARN" \
        --policy-document file:///tmp/gsaral-irsa-policy.json --set-as-default \
        --query 'PolicyVersion.VersionId' --output text)
  echo "  policy updated to ${VER}"
else
  aws iam create-policy --policy-name "${PROJECT}-irsa-policy" \
    --policy-document file:///tmp/gsaral-irsa-policy.json >/dev/null
  echo "  policy created"
fi

# eksctl creates the role, the trust policy against the cluster OIDC
# provider, AND the annotated service account in one step.
kubectl create namespace "$K8S_NAMESPACE" --dry-run=client -o yaml | kubectl apply -f -
eksctl create iamserviceaccount \
  --cluster "$CLUSTER_NAME" --region "$AWS_REGION" \
  --namespace "$K8S_NAMESPACE" --name "$SERVICE_ACCOUNT" \
  --role-name "$IRSA_ROLE_NAME" \
  --attach-policy-arn "$POLICY_ARN" \
  --approve --override-existing-serviceaccounts

IRSA_ROLE_ARN=$(aws iam get-role --role-name "$IRSA_ROLE_NAME" --query 'Role.Arn' --output text)

cat >> /tmp/gsaral-endpoints.env <<EOP
SECRET_ARN=${SECRET_ARN}
IRSA_ROLE_ARN=${IRSA_ROLE_ARN}
EOP

echo
echo "  secret   ${SECRET_ARN}"
echo "  role     ${IRSA_ROLE_ARN}"
echo "Next: ./scripts/06-deploy.sh"
