# RUNBOOK — AWS EKS Deployment (Demo / POC Profile)

Operator guide for deploying the GSaralCloud MRA Agentic Platform to Amazon
EKS in `ap-south-1` (Mumbai), configured as a **public, cost-minimised demo**:

- **Mock inference only** (`LLM_PROVIDER=mock`) — identical behaviour to
  running it locally, zero Anthropic spend
- **Fixed dataset** — the bundled 488-workload GreenTech inventory only;
  inventory upload is disabled and enforced server-side, not just hidden in
  the UI
- **Same credentials as local** (`Admin` / `Admin`), reachable at a public
  URL any reviewer can open with no VPN or IP allow-list
- **No database tier** — memory degrades to the same in-process store the
  platform already uses locally without Docker Compose; nothing about a
  fixed-dataset, response-returned-directly demo needs persistence

This is a **manual, one-time deployment**. There is no CI/CD pipeline by
design — you run ordered scripts, and each one tells you what to run next.

**Total time: 30–35 minutes**, most of it waiting on EKS.
**Running cost: roughly $150–160/month** if left running continuously — see
§12 for the breakdown and two cheaper alternatives (hibernate, or full
teardown between demos).

Everything here is toggle-able, not a rewrite: the moment this needs to
handle real client data, §9 covers switching `ALLOW_UPLOADS` to `true` and
also covers enabling live Claude inference — both are a ConfigMap/Secret
change plus a rollout restart, not new code.

---

## Contents

1. [Prerequisites](#1-prerequisites)
2. [What gets built](#2-what-gets-built)
3. [Configure](#3-configure)
4. [Deploy](#4-deploy-seven-steps)
5. [Verify](#5-verify)
6. [Architecture notes](#6-architecture-notes)
7. [Security posture](#7-security-posture)
8. [Enabling TLS](#8-enabling-tls)
9. [Upgrading to a real client engagement](#9-upgrading-to-a-real-client-engagement)
10. [Day-two operations](#10-day-two-operations)
11. [Troubleshooting](#11-troubleshooting)
12. [Cost, hibernation, and teardown](#12-cost-hibernation-and-teardown)

---

## 1. Prerequisites

| Tool | Minimum | Install |
|---|---|---|
| AWS CLI | v2.15+ | `aws --version` |
| eksctl | 0.190+ | `eksctl version` |
| kubectl | 1.29+ | `kubectl version --client` |
| helm | 3.14+ | `helm version` |
| docker | 24+ | `docker --version` |
| jq | 1.6+ | `jq --version` |

### AWS permissions

The deploying principal needs to create EKS clusters, VPCs, IAM roles and
policies, Secrets Manager secrets, and ECR repositories. In practice that
means an administrator or a role with equivalent scope. This is a one-time
build, not a runtime identity — the *application* holds a far narrower role
(§7).

### Quotas that actually bite

`eksctl` creates a new VPC and one Elastic IP per availability zone for NAT.
The default limits are 5 VPCs and 5 EIPs per region. On a shared or
well-used account, that is the most common reason cluster creation fails
partway through. `00-preflight.sh` checks both before you spend the time.

---

## 2. What gets built

```
                          Internet (anyone with the URL)
                              │
                    ┌─────────▼──────────┐
                    │  ALB (public)      │  ← AWS Load Balancer Controller
                    │  ip target mode    │     provisions this from the
                    └─────────┬──────────┘     Ingress resource
                              │
   ┌──────────────────────────▼───────────────────────────────┐
   │  VPC 10.0.0.0/16                                          │
   │                                                           │
   │  Public subnets   ── ALB, NAT gateways                    │
   │                                                           │
   │  Private subnets  ── EKS managed node group                │
   │                       1 × t3.medium (min 1, max 2)         │
   │                       └─ namespace: gsaral-mra              │
   │                          └─ Deployment × 1 replica           │
   │                             ServiceAccount (IRSA)             │
   │                                    │                        │
   │                                    ▼                        │
   │                            Secrets Manager                  │
   │                            (JWT_SECRET, DEMO_USER,           │
   │                             DEMO_PASSWORD — via IRSA)         │
   │                                                              │
   │  No RDS. No ElastiCache. No S3 bucket. — see §6, §9 to add.  │
   └───────────────────────────────────────────────────────────┘
```

| Resource | Spec | Purpose |
|---|---|---|
| EKS cluster | 1.31, managed node group | Control plane and workers |
| Nodes | 1 × `t3.medium`, autoscale 1–2 | Application pod(s) |
| ALB | internet-facing, ip targets | Public entry point |
| Secrets Manager | one JSON secret | `JWT_SECRET`, `DEMO_USER`, `DEMO_PASSWORD`, empty `ANTHROPIC_API_KEY` |
| ECR | scan-on-push, 10-image lifecycle | Application image |

Deliberately **not** created by the default flow: RDS PostgreSQL,
ElastiCache Redis, an S3 reports bucket. `scripts/04-create-data-tier.sh`
still exists and still works — it is simply optional, for the day this
graduates past demo use (§9).

---

## 3. Configure

```bash
source scripts/env.sh
```

Prints the region, account, cluster name, and image URI. Confirm the
**account ID is the one you intend to bill** before continuing.

Defaults need no editing for a straight demo deployment:

```bash
export NODE_TYPE="${NODE_TYPE:-t3.medium}"   # sized for the mock provider
export NODE_MIN="${NODE_MIN:-1}"
export NODE_MAX="${NODE_MAX:-2}"
export NODE_DESIRED="${NODE_DESIRED:-1}"
```

Two things worth setting before `05-create-secrets.sh` runs, though neither
is required:

```bash
# Optional — the shared login stays Admin/<this value>. Costs nothing extra
# and the mechanism is identical either way; only the value changes. Since
# this deployment is reachable by anyone with the URL, changing it away
# from the default is worth the ten seconds.
export DEMO_PASSWORD="something-longer-than-Admin"

# Optional — leave unset to stay on the mock provider (recommended for a
# cost-minimised demo). Set it later via §9 instead if you are not sure yet.
export ANTHROPIC_API_KEY=
```

---

## 4. Deploy (seven steps)

Run these in order, from the repository root. Each finishes by naming the
next one. Note that **04 is skipped** — it is optional, not part of this
sequence (see §9 for when to add it back).

### 00 — Preflight (30 seconds)

```bash
./scripts/00-preflight.sh
```

Checks tooling, credentials, Docker, region reachability, name collisions,
and VPC/EIP quota headroom.

### 01 — Build and push the image (3–5 minutes)

```bash
./scripts/01-build-push.sh
```

Creates the ECR repository with scan-on-push, builds
`--platform linux/amd64`, and pushes.

> The explicit platform flag matters. An image built on an Apple Silicon Mac
> defaults to `arm64` and will `CrashLoopBackOff` on x86 nodes with
> `exec format error` — a failure that looks like an application bug and is
> not.

### 02 — Create the EKS cluster (15–20 minutes)

```bash
./scripts/02-create-cluster.sh
```

Creates the VPC, subnets, NAT gateways, cluster, a single-node managed node
group sized for the mock provider, and the **OIDC provider** — what makes
IRSA possible.

### 03 — Install cluster controllers (3–4 minutes)

```bash
./scripts/03-install-controllers.sh
```

Installs the AWS Load Balancer Controller (turns the Ingress into a real
ALB) and metrics-server (supplies the CPU metrics the HPA scales on).

### 05 — Create secrets and the IRSA role (1–2 minutes)

```bash
./scripts/05-create-secrets.sh
```

Runs standalone — it does **not** require step 04. It detects that no data
tier exists, omits `POSTGRES_HOST`/`REDIS_HOST` from the secret entirely
(the application's built-in defaults are then unreachable and it falls back
to the in-process store, the same path already exercised every time this
platform runs locally without Docker Compose), and attaches the narrower
`iam/irsa-policy.json` (Secrets Manager only, no S3).

If `DEMO_PASSWORD` is still `Admin` when this runs, it prints a reminder —
not a blocker, a reminder.

### 06 — Deploy the application (4–6 minutes)

```bash
./scripts/06-deploy.sh
```

Substitutes the image URI, secret ID, and role ARN into the manifests,
applies them with `kubectl apply -k`, waits for the rollout, then waits for
the ALB to provision and its target to become healthy. On failure it prints
pod status, describe output, and logs before exiting.

Finishes by printing the URL and login.

### 07 — Verify (1 minute)

```bash
./scripts/07-verify.sh
```

See §5.

---

## 5. Verify

`07-verify.sh` runs a **real 488-workload assessment through the public
ALB** and asserts the result — a genuine end-to-end test, not a health ping.

Expected output on this profile:

```
── Platform health ──
  ✓ health
  ✓ ready
  ✓ in-process memory fallback active (expected — no data tier deployed)

── Authentication ──
  ✓ unauthenticated requests rejected
  ✓ login

── Full assessment through the ALB ──
  ✓ 488 workloads ingested
  ✓ 7/7 agents completed
  ✓ evaluation gate passed
     duration 1.2s, overall 0.9696

── Inventory upload is locked (demo/POC posture) ──
  ✓ uploaded file rejected with 403 (ALLOW_UPLOADS=false enforced)

── Agent memory (in-process, per pod) ──
  ✓ 8 in-process memory namespaces (this pod only, resets on restart)

── MCP tools ──
  ✓ 6 MCP tools registered

── Prometheus ──
  ✓ metrics exposed

All checks passed.
```

Three checks are specific to this profile and worth understanding rather
than skimming past:

- **`in-process memory fallback active`** is the *correct* result, not a
  degraded one. It confirms the pod tried the configured store, found it
  unreachable (there is none, by design), and fell back cleanly — the exact
  behaviour already covered by the platform's test suite.
- **`uploaded file rejected with 403`** is the actual proof that
  `ALLOW_UPLOADS=false` is enforced on the running deployment, not just in
  local tests. It POSTs a real file to the live ALB and checks the response.
- **`in-process memory namespaces (this pod only)`** — with one replica and
  no shared store, this is exactly the right number for a single pod's
  single run. It would read differently (and mean something different) with
  more than one replica; see §6.

Then open the URL in a browser and run an assessment from the UI to see it
end to end.

---

## 6. Architecture notes

### Why there is no data tier by default

A fixed-dataset, mock-inference demo has nothing that needs to persist
across restarts or be shared across replicas: every assessment result is
computed fresh and returned directly in the API response, then downloaded
immediately as a report. Standing up RDS and ElastiCache for that would be
provisioning infrastructure with no job to do. The platform's memory and
context layers already have a tested, production-code fallback for exactly
this situation (`core/memory/store.py`) — this deployment simply uses that
path on purpose instead of by accident.

### Why one replica

With no shared store, two replicas would each keep an independent
in-process memory — a visitor's "Memory" tab would show different data
depending on which pod the ALB happened to route them to, which is more
confusing than informative for a demo. One replica keeps that view
consistent. It also halves the baseline compute cost. Raise it, and bring
back the data tier (§9) so replicas share state coherently, once this is
more than a demo.

### Why the node is small

No LLM network calls, no database round-trips — a 488-workload mock-provider
assessment is about a second of in-process JSON/Pydantic work. A single
`t3.medium` (2 vCPU / 4 GiB) comfortably hosts the pod alongside the
cluster's own system pods (CoreDNS, kube-proxy, the VPC CNI). This is
**not** sized for `LLM_PROVIDER=anthropic`, where each agent call holds the
event loop for 30–90 seconds — raise node size and count together with the
provider switch (§9).

### Why the PodDisruptionBudget uses `maxUnavailable` instead of `minAvailable`

At replicas=1, `minAvailable: 1` (the original setting) would mean *zero*
pods may ever be evicted — permanently blocking routine node drains for AWS
maintenance, silently, with no error until something needed to happen and
couldn't. `maxUnavailable: 1` expresses the same intent without that trap,
and continues to mean something sensible if replicas are later increased.

### Why the ALB is open to the internet

This is intentional, not an oversight left for later: the goal stated for
this deployment is a URL any reviewer can open with the same credentials
used locally, no VPN or CIDR allow-list required. That is a reasonable
trade *specifically because* there is no real data behind the URL —
`ALLOW_UPLOADS=false` means there is nothing for an anonymous visitor to
feed it, and the assessment output is the same publicly-shareable synthetic
GreenTech scenario either way. It stops being reasonable the instant real
client data is involved (§9).

---

## 7. Security posture

### What is done well

| Control | Implementation |
|---|---|
| No long-lived AWS credentials | IRSA; no keys in the cluster or on nodes |
| Least-privilege IAM | Scoped to `secretsmanager:GetSecretValue` on one ARN prefix + a `kms:ViaService`-constrained decrypt; no `rds:*`, no `elasticache:*`, no `s3:*` in the default policy |
| Secrets never in etcd | Pod reads Secrets Manager directly |
| Server-enforced dataset lockdown | `ALLOW_UPLOADS=false` is checked in the request handler, independent of the UI — a crafted request is rejected exactly like a UI-driven one |
| Non-root container | UID 10001, read-only root filesystem, all capabilities dropped |
| Network policy | Default-deny ingress; only the VPC on 8000 |
| Image scanning | ECR scan-on-push |
| Data residency | `ap-south-1` throughout, for DPDP Act 2023 |

### What is intentionally relaxed for this profile, and why it's still fine

1. **Single shared login, `Admin`/`Admin` by default.** No user store, no
   rotation, no MFA, no per-user audit trail — same posture as running it
   locally. Acceptable here specifically because there is no real data
   behind the login and nothing an anonymous visitor can change persists.
   Cheap improvement available for free: set `DEMO_PASSWORD` before running
   `05-create-secrets.sh` (§3).
2. **No TLS.** Ships HTTP-only so the stack comes up without a certificate.
   Fine for a demo URL shared informally; see §8 to add it.
3. **ALB open to `0.0.0.0/0`.** By design (§6) — narrow this in
   `k8s/base/ingress.yaml` the moment real data is involved.

### What must change before real client data (see §9 for the full sequence)

1. Set `ALLOW_UPLOADS=true`.
2. Replace the single shared login with Cognito or your identity provider.
3. Enable TLS (§8).
4. Restrict the ALB's `inbound-cidrs`.
5. Run `04-create-data-tier.sh` for durable, shared memory across replicas.
6. Switch to the wider `iam/irsa-policy-full.json`.
7. Consider RDS Multi-AZ and a WAF in front of the ALB.

The app logs a warning at startup while the credentials or JWT secret are
at their shipped defaults, regardless of profile.

---

## 8. Enabling TLS

1. Request a certificate in ACM **in `ap-south-1`** (the ALB requires the
   certificate in its own region):

   ```bash
   aws acm request-certificate \
     --domain-name mra.yourdomain.com \
     --validation-method DNS --region ap-south-1
   ```

2. Complete DNS validation, then note the certificate ARN.

3. In `k8s/base/ingress.yaml`, uncomment the three TLS annotations and set
   the ARN. The `ssl-redirect` annotation sends HTTP to HTTPS.

4. Re-apply:

   ```bash
   ./scripts/06-deploy.sh
   ```

5. Point a Route 53 alias record at the ALB hostname.

---

## 9. Upgrading to a real client engagement

Everything in this section is a **configuration change**, not a code
change — the two flags that define the demo profile
(`LLM_PROVIDER=mock`, `ALLOW_UPLOADS=false`) were built to be flipped
without a rebuild.

### 9.1 Allow real inventory uploads

```bash
kubectl -n gsaral-mra patch configmap gsaral-mra-config \
  --type merge -p '{"data":{"ALLOW_UPLOADS":"true"}}'
kubectl -n gsaral-mra rollout restart deploy/gsaral-mra-api
kubectl -n gsaral-mra rollout status deploy/gsaral-mra-api
```

The UI's file-upload control reappears (it reads this flag from
`/api/config`), and the server stops rejecting uploaded files. Do this
**together with** narrowing the ALB's `inbound-cidrs` and adding TLS (§8) —
an upload endpoint open to the internet is a different risk posture than a
read-only demo.

### 9.2 Enable live Claude inference

```bash
# Add the key to the existing secret
CURRENT=$(aws secretsmanager get-secret-value --secret-id gsaral-mra/app \
  --region ap-south-1 --query SecretString --output text)
UPDATED=$(echo "$CURRENT" | jq --arg k "sk-ant-your-key" '.ANTHROPIC_API_KEY = $k')
aws secretsmanager put-secret-value --secret-id gsaral-mra/app \
  --region ap-south-1 --secret-string "$UPDATED"

# Flip the provider
kubectl -n gsaral-mra patch configmap gsaral-mra-config \
  --type merge -p '{"data":{"LLM_PROVIDER":"anthropic"}}'

# Restart so pods re-read both
kubectl -n gsaral-mra rollout restart deploy/gsaral-mra-api
kubectl -n gsaral-mra rollout status deploy/gsaral-mra-api
```

The topbar pill changes from **Mock provider** to **Claude (live)**. Runs
take 30–90 seconds instead of one, and the cost column stops reading zero.
Expect roughly **$0.15–0.60 per assessment**; consider also raising
`NODE_TYPE`/`NODE_DESIRED` in `env.sh` and redeploying, since live inference
holds the event loop far longer per request than the mock provider (§6).

### 9.3 Add a real, shared data tier

```bash
./scripts/04-create-data-tier.sh     # ~10-12 minutes, ~$72/month
./scripts/05-create-secrets.sh       # re-run: detects the new endpoints,
                                      # switches to iam/irsa-policy-full.json
                                      # automatically if the reports bucket
                                      # exists
kubectl -n gsaral-mra rollout restart deploy/gsaral-mra-api
```

`07-verify.sh` will then report `RDS reachable (pgvector)` instead of the
in-process fallback message. At this point it's also reasonable to raise
`replicas` in `k8s/base/deployment.yaml` back to 2+ — with a shared store,
every replica now sees the same memory state (§6).

### 9.4 Replace the shared login

Not scriptable here — depends on your identity provider. At minimum, rotate
`DEMO_PASSWORD` via Secrets Manager (§3) as an immediate stopgap while a
proper IdP integration is planned.

---

## 10. Day-two operations

```bash
# Status
kubectl -n gsaral-mra get pods,svc,ingress,hpa

# Logs
kubectl -n gsaral-mra logs -l app=gsaral-mra-api -f --tail=100

# Shell into the pod
kubectl -n gsaral-mra exec -it deploy/gsaral-mra-api -- /bin/bash

# Run an assessment from inside the cluster
kubectl -n gsaral-mra exec deploy/gsaral-mra-api -- python -m mra.workflow

# Confirm IRSA is actually attached
kubectl -n gsaral-mra describe sa gsaral-mra | grep role-arn

# Confirm the demo lockdown is active
kubectl -n gsaral-mra get configmap gsaral-mra-config -o jsonpath='{.data.ALLOW_UPLOADS}'

# Pause between demos (keeps the URL, stops paying for nodes)
./scripts/08-hibernate.sh
./scripts/09-resume.sh

# Deploy a new image version
IMAGE_TAG=v1.1.0 ./scripts/01-build-push.sh
kubectl -n gsaral-mra set image deploy/gsaral-mra-api \
  api=$(aws sts get-caller-identity --query Account --output text).dkr.ecr.ap-south-1.amazonaws.com/gsaral-mra:v1.1.0
kubectl -n gsaral-mra rollout status deploy/gsaral-mra-api

# Roll back
kubectl -n gsaral-mra rollout undo deploy/gsaral-mra-api
```

---

## 11. Troubleshooting

### 11.1 Pods stuck `Pending`

```bash
kubectl -n gsaral-mra describe pod -l app=gsaral-mra-api | tail -20
```

`Insufficient cpu` on a fresh deploy is unusual at these resource requests
(250m) on a `t3.medium`, but check `NODE_DESIRED` in `env.sh` reflects at
least 1. If you just ran `08-hibernate.sh` and forgot to resume, this is
expected — run `09-resume.sh`.

### 11.2 `CrashLoopBackOff` with `exec format error`

The image was built for the wrong architecture. Rebuild:

```bash
docker build --platform linux/amd64 -t ... .
```

`01-build-push.sh` already passes the flag; this only bites if you built by
hand.

### 11.3 `CrashLoopBackOff` with a Secrets Manager error

```bash
kubectl -n gsaral-mra logs -l app=gsaral-mra-api --tail=30
```

Check in order:

```bash
# Is the role annotation present?
kubectl -n gsaral-mra describe sa gsaral-mra | grep role-arn

# Does the secret exist and parse as JSON?
aws secretsmanager get-secret-value --secret-id gsaral-mra/app \
  --region ap-south-1 --query SecretString --output text | jq .
```

The usual cause is a pod started **before** `05-create-secrets.sh` ran.
`kubectl rollout restart` fixes it.

### 11.4 `/ready` reports `"memory": false`

**This is expected and correct on the default profile** — see §5 and §6.
It is only a problem if you ran `04-create-data-tier.sh` and expect a real
database; in that case, check the RDS security group allows the cluster
security group on 5432, and confirm the RDS instance is `available`.

### 11.5 Ingress has no ALB hostname after 5 minutes

```bash
kubectl -n kube-system logs deploy/aws-load-balancer-controller --tail=50
kubectl -n gsaral-mra describe ingress gsaral-mra
```

Common cause: step 03 was skipped.

### 11.6 ALB returns 503

Targets are unhealthy. The health check path is `/health` and must return
200. Confirm the pod is `Running` and `Ready` — give it two minutes after a
rollout; target registration is not instant. If you just ran
`08-hibernate.sh`, this is expected until `09-resume.sh` completes.

### 11.7 Upload attempts return 403 even though I want them to succeed

That is `ALLOW_UPLOADS=false` working as designed (§5, §7). See §9.1 to
enable uploads.

### 11.8 `eksctl create cluster` fails partway

```bash
aws cloudformation describe-stack-events \
  --stack-name eksctl-gsaral-mra-cluster-cluster \
  --region ap-south-1 --max-items 10
```

Usually a VPC or Elastic IP quota (§1). Clean up the partial stack before
retrying:

```bash
eksctl delete cluster --name gsaral-mra-cluster --region ap-south-1 --wait
```

### 11.9 HPA shows `<unknown>` for CPU

metrics-server is not ready:

```bash
kubectl -n kube-system rollout status deploy/metrics-server
kubectl top pods -n gsaral-mra
```

---

## 12. Cost, hibernation, and teardown

### Approximate monthly cost, `ap-south-1`, left running continuously

| Item | Monthly (USD) | vs. a full data-tier deployment |
|---|---|---|
| EKS control plane | $73 | unchanged — flat regardless of profile |
| 1 × `t3.medium` node | ~$30 | was 2 × `t3.large` (~$120) |
| ALB | ~$20 | unchanged |
| NAT gateways | ~$32 | unchanged |
| RDS `db.t4g.medium` | $0 | was ~$60 — not deployed |
| ElastiCache `cache.t4g.micro` | $0 | was ~$12 — not deployed |
| S3 / ECR / Secrets Manager | ~$1 | roughly unchanged |
| **Total** | **~$156/month** | was ~$320/month |

With live Claude inference (§9.2) enabled on top: add roughly $0.15–0.60 per
assessment run.

### Three ways to spend less, in order of effort

**1. Do nothing differently — ~$156/month.** Reasonable if the URL needs to
be reliably available at any moment for unscheduled demos.

**2. Hibernate between demos.**

```bash
./scripts/08-hibernate.sh    # before you're done for the day
./scripts/09-resume.sh       # a few minutes before the next demo
```

Scales the node group to zero. Saves the node cost (~$30/month if run
continuously, i.e., most of the variable cost) but **not** the EKS control
plane ($73/month flat, bills whether or not any node exists) or the ALB
(~$20/month, bills whether or not a target is healthy). The URL keeps its
DNS name; it simply returns connection errors while hibernated rather than
serving a page.

**3. Full teardown between demos — the only way to approach $0.**

```bash
./scripts/99-teardown.sh
```

Detects what actually exists (correctly skipping RDS/ElastiCache/S3
deletion on the default profile — nothing to delete there) and removes the
rest. Redeploying afterward is `01 → 02 → 03 → 05 → 06 → 07`, about
25–30 minutes on this profile — faster than the original data-tier flow's
45–60 minutes, since there is no RDS or ElastiCache provisioning to wait on.

Deletion order matters and the script enforces it: **the Ingress goes
first** so the controller deletes the ALB before the cluster does, avoiding
an orphaned load balancer and a VPC delete that fails with a dependency
error.

Confirm nothing is still billing after teardown:

```bash
aws ec2 describe-vpcs --region ap-south-1 --query 'Vpcs[].VpcId'
aws elbv2 describe-load-balancers --region ap-south-1 --query 'LoadBalancers[].LoadBalancerName'
```

---

© GSaralCloud. Internal reference implementation.
