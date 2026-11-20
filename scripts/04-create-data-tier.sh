#!/usr/bin/env bash
# OPTIONAL — not part of the default deployment sequence.
#
# Create RDS PostgreSQL (pgvector) and ElastiCache Redis inside the EKS VPC.
# About 10 minutes, mostly waiting on RDS. ~$72/month while running.
#
# The demo/POC profile (LLM_PROVIDER=mock, ALLOW_UPLOADS=false) needs
# neither: memory already degrades to an in-process store when Postgres and
# Redis are unreachable, and every assessment result is returned directly
# in the API response and downloaded immediately, so nothing needs to
# persist server-side. Skip straight from 03 to 05.
#
# Run this later if the deployment graduates to real client data and needs
# durable, cross-restart, cross-replica memory — see RUNBOOK-AWS.md
# "Upgrading to a real client engagement" for the full sequence.
set -euo pipefail
source "$(dirname "$0")/env.sh"

VPC_ID=$(aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --query 'cluster.resourcesVpcConfig.vpcId' --output text)
echo "VPC ${VPC_ID}"

# Private subnets only. The data tier must not be internet-reachable.
SUBNETS=$(aws ec2 describe-subnets --region "$AWS_REGION" \
  --filters "Name=vpc-id,Values=${VPC_ID}" "Name=tag:kubernetes.io/role/internal-elb,Values=1" \
  --query 'Subnets[].SubnetId' --output text)
if [[ -z "$SUBNETS" ]]; then
  echo "ERROR: no private subnets found. Was the cluster created by 02-create-cluster.sh?" >&2
  exit 1
fi
echo "Private subnets: ${SUBNETS}"

NODE_SG=$(aws eks describe-cluster --name "$CLUSTER_NAME" --region "$AWS_REGION" \
  --query 'cluster.resourcesVpcConfig.clusterSecurityGroupId' --output text)

# ── Security group: only the cluster may reach the data tier ──────────
echo "── Security group ──"
SG_NAME="${PROJECT}-data-sg"
SG_ID=$(aws ec2 describe-security-groups --region "$AWS_REGION" \
  --filters "Name=vpc-id,Values=${VPC_ID}" "Name=group-name,Values=${SG_NAME}" \
  --query 'SecurityGroups[0].GroupId' --output text 2>/dev/null || echo "None")

if [[ "$SG_ID" == "None" || -z "$SG_ID" ]]; then
  SG_ID=$(aws ec2 create-security-group --region "$AWS_REGION" \
    --group-name "$SG_NAME" --vpc-id "$VPC_ID" \
    --description "RDS and ElastiCache access from the EKS cluster only" \
    --query GroupId --output text)
  # Source is the cluster security group, not a CIDR. Nothing outside the
  # cluster can open a connection, even from inside the VPC.
  aws ec2 authorize-security-group-ingress --region "$AWS_REGION" \
    --group-id "$SG_ID" --protocol tcp --port 5432 --source-group "$NODE_SG" >/dev/null
  aws ec2 authorize-security-group-ingress --region "$AWS_REGION" \
    --group-id "$SG_ID" --protocol tcp --port 6379 --source-group "$NODE_SG" >/dev/null
  echo "  created ${SG_ID}"
else
  echo "  reusing ${SG_ID}"
fi

# ── RDS PostgreSQL ────────────────────────────────────────────────────
echo "── RDS PostgreSQL ──"
if aws rds describe-db-instances --db-instance-identifier "$RDS_IDENTIFIER" --region "$AWS_REGION" >/dev/null 2>&1; then
  echo "  ${RDS_IDENTIFIER} already exists — skipping"
else
  aws rds create-db-subnet-group --region "$AWS_REGION" \
    --db-subnet-group-name "${PROJECT}-db-subnets" \
    --db-subnet-group-description "Private subnets for ${PROJECT}" \
    --subnet-ids $SUBNETS >/dev/null 2>&1 || true

  # Generated here, stored only in Secrets Manager by 05. It is never
  # echoed and never written to disk.
  PGPASS=$(python3 -c "import secrets,string;print(''.join(secrets.choice(string.ascii_letters+string.digits) for _ in range(32)))")
  echo "$PGPASS" > /tmp/.gsaral-pgpass && chmod 600 /tmp/.gsaral-pgpass

  aws rds create-db-instance --region "$AWS_REGION" \
    --db-instance-identifier "$RDS_IDENTIFIER" \
    --db-instance-class "$RDS_INSTANCE_CLASS" \
    --engine postgres --engine-version "$RDS_ENGINE_VERSION" \
    --master-username "$POSTGRES_USER" \
    --master-user-password "$PGPASS" \
    --db-name "$POSTGRES_DB" \
    --allocated-storage "$RDS_STORAGE_GB" --storage-type gp3 --storage-encrypted \
    --db-subnet-group-name "${PROJECT}-db-subnets" \
    --vpc-security-group-ids "$SG_ID" \
    --backup-retention-period 7 \
    --no-publicly-accessible \
    --no-multi-az \
    --tag-key-value "Key=Project,Value=${PROJECT}" >/dev/null
  echo "  creating (this takes ~8 minutes)"
  aws rds wait db-instance-available --db-instance-identifier "$RDS_IDENTIFIER" --region "$AWS_REGION"
  echo "  available"
fi

RDS_ENDPOINT=$(aws rds describe-db-instances --db-instance-identifier "$RDS_IDENTIFIER" \
  --region "$AWS_REGION" --query 'DBInstances[0].Endpoint.Address' --output text)
echo "  endpoint ${RDS_ENDPOINT}"

# ── ElastiCache Redis ─────────────────────────────────────────────────
echo "── ElastiCache Redis ──"
if aws elasticache describe-cache-clusters --cache-cluster-id "$REDIS_CLUSTER_ID" --region "$AWS_REGION" >/dev/null 2>&1; then
  echo "  ${REDIS_CLUSTER_ID} already exists — skipping"
else
  aws elasticache create-cache-subnet-group --region "$AWS_REGION" \
    --cache-subnet-group-name "${PROJECT}-cache-subnets" \
    --cache-subnet-group-description "Private subnets for ${PROJECT}" \
    --subnet-ids $SUBNETS >/dev/null 2>&1 || true

  aws elasticache create-cache-cluster --region "$AWS_REGION" \
    --cache-cluster-id "$REDIS_CLUSTER_ID" \
    --engine redis --cache-node-type "$REDIS_NODE_TYPE" --num-cache-nodes 1 \
    --cache-subnet-group-name "${PROJECT}-cache-subnets" \
    --security-group-ids "$SG_ID" >/dev/null
  echo "  creating (~5 minutes)"
  aws elasticache wait cache-cluster-available --cache-cluster-id "$REDIS_CLUSTER_ID" --region "$AWS_REGION"
  echo "  available"
fi

REDIS_ENDPOINT=$(aws elasticache describe-cache-clusters --cache-cluster-id "$REDIS_CLUSTER_ID" \
  --region "$AWS_REGION" --show-cache-node-info \
  --query 'CacheClusters[0].CacheNodes[0].Endpoint.Address' --output text)
echo "  endpoint ${REDIS_ENDPOINT}"

# ── Reports bucket ────────────────────────────────────────────────────
echo "── S3 reports bucket ──"
if aws s3api head-bucket --bucket "$REPORTS_BUCKET" 2>/dev/null; then
  echo "  ${REPORTS_BUCKET} already exists"
else
  aws s3api create-bucket --bucket "$REPORTS_BUCKET" --region "$AWS_REGION" \
    --create-bucket-configuration LocationConstraint="$AWS_REGION" >/dev/null
  aws s3api put-public-access-block --bucket "$REPORTS_BUCKET" \
    --public-access-block-configuration \
    "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"
  aws s3api put-bucket-encryption --bucket "$REPORTS_BUCKET" \
    --server-side-encryption-configuration \
    '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
  echo "  created ${REPORTS_BUCKET}"
fi

cat > /tmp/gsaral-endpoints.env <<EOP
RDS_ENDPOINT=${RDS_ENDPOINT}
REDIS_ENDPOINT=${REDIS_ENDPOINT}
DATA_SG_ID=${SG_ID}
EOP

echo
echo "Endpoints written to /tmp/gsaral-endpoints.env"
echo "Next: ./scripts/05-create-secrets.sh"
