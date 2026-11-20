# IAM

## `irsa-policy.json` — the default policy

The IAM policy the application pod holds in the **demo/POC deployment**
(mock inference, fixed inventory, no data tier). Deliberately narrow.

| Statement | Grants | Why it is scoped this way |
|---|---|---|
| `ReadOwnSecretOnly` | `GetSecretValue`, `DescribeSecret` | Restricted by ARN prefix to `gsaral-mra/app-*`. The pod cannot enumerate or read any other secret in the account. |
| `DecryptSecretWithSecretsManagerKmsKey` | `kms:Decrypt` | Required to decrypt the secret. The `kms:ViaService` condition means this key may only be used *through Secrets Manager* — it cannot be used to decrypt anything else. |

That secret carries only `JWT_SECRET`, `DEMO_USER`, `DEMO_PASSWORD`, and an
empty `ANTHROPIC_API_KEY` placeholder. Nothing else, because the demo
profile needs nothing else — no database endpoint, no reports bucket.

Notably **absent**: no `rds:*`, no `elasticache:*`, no `s3:*`. Database
access is by network path and password, not by IAM, and this profile has no
database at all. Granting a workload IAM control-plane permissions over its
own datastore is how a compromised pod turns into a deleted database.

## `irsa-policy-full.json` — the upgrade path

Adds one statement, `WriteGeneratedReportsOnly`
(`s3:PutObject`/`s3:GetObject` confined to one bucket's `reports/` prefix,
no `ListBucket`, no `DeleteObject`). Use this when the deployment graduates
to real client data and `scripts/04-create-data-tier.sh` has been run to
provision RDS, ElastiCache, and the reports bucket — see
`RUNBOOK-AWS.md` → "Upgrading to a real client engagement".

To switch: point `scripts/05-create-secrets.sh` at
`iam/irsa-policy-full.json` instead of `iam/irsa-policy.json` (one line),
re-run it, then restart the pods so they pick up the wider policy and the
real database endpoints.

`scripts/05-create-secrets.sh` substitutes `REGION`, `ACCOUNT_ID`, and (for
the full policy) `REPORTS_BUCKET` before creating the role, so neither file
carries account-specific values and both stay safe to commit.

## Roles created during deployment

| Role | Created by | Purpose |
|---|---|---|
| EKS cluster role | `eksctl` | Control plane |
| Node group role | `eksctl` | Worker nodes: ECR pull, CNI, CloudWatch |
| `AmazonEKSLoadBalancerControllerRole` | `03-install-controllers.sh` | The ALB controller provisions load balancers |
| `gsaral-mra-irsa` | `05-create-secrets.sh` | The application pod, using the policy above |
