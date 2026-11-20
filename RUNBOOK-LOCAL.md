# RUNBOOK — Local Deployment (Docker Desktop)

Operator guide for running the GSaralCloud MRA Agentic Platform on a laptop.

Written to be followed literally. If a step fails, the troubleshooting
section at the end covers the failure modes that actually occur, with the
exact error text you will see.

**Time to first assessment: about 8 minutes**, most of which is the Docker
image build.

---

## Contents

1. [Prerequisites](#1-prerequisites)
2. [Get the code](#2-get-the-code)
3. [Configure](#3-configure)
4. [Start the stack](#4-start-the-stack)
5. [Verify](#5-verify)
6. [Run your first assessment](#6-run-your-first-assessment)
7. [The demo script](#7-the-demo-script)
8. [Switching to live Claude inference](#8-switching-to-live-claude-inference)
9. [Running without Docker](#9-running-without-docker)
10. [Day-two operations](#10-day-two-operations)
11. [Troubleshooting](#11-troubleshooting)
12. [Teardown](#12-teardown)

---

## 1. Prerequisites

| Requirement | Minimum | Check with |
|---|---|---|
| Docker Desktop | 4.30+ | `docker --version` |
| Docker Compose | v2 (bundled) | `docker compose version` |
| Free disk | 4 GB | — |
| Free RAM allocated to Docker | 4 GB | Docker Desktop → Settings → Resources |
| Free ports | 8000, 5432, 6379 | see §11.1 |

**No AWS account is required. No Anthropic API key is required.** The
platform ships with a deterministic mock provider and a bundled 488-workload
dataset, so the full pipeline — agents, guardrails, memory, evaluation —
runs offline at zero cost.

### Docker Desktop resource allocation

Defaults are usually fine. If the build is slow or the API container is
killed mid-run, raise the memory allocation:

- **macOS / Windows:** Docker Desktop → Settings → Resources → Memory → 4 GB
- **Linux:** the daemon uses host resources directly; nothing to set.

---

## 2. Get the code

```bash
git clone <your-repo-url> gsaralcloud-mra-local
cd gsaralcloud-mra-local
```

Or, from the distributed archive:

```bash
tar -xzf gsaralcloud-mra-local.tar.gz
cd gsaralcloud-mra-local
```

Confirm you are in the right place:

```bash
ls
# app  core  data  mra  scripts  tests
# Dockerfile  docker-compose.yml  requirements.txt  .env.example  README.md
```

---

## 3. Configure

```bash
cp .env.example .env
```

**That is the whole configuration step.** The defaults run the platform
end-to-end with no keys.

`.env` is gitignored. Never commit it.

### What you may want to change

Open `.env` and review these. Everything else can stay as shipped.

```bash
LLM_PROVIDER=mock            # keep as `mock` for the offline demo
DEMO_USER=Admin              # the login shown on the sign-in page
DEMO_PASSWORD=Admin
JWT_SECRET=change-me-...     # change this if the machine is reachable
```

> **Security note.** The demo ships a single shared account and a placeholder
> JWT secret. The application logs a warning at startup while those defaults
> are in place. That is acceptable on a laptop running synthetic data. It is
> not acceptable anywhere reachable, and it is not acceptable with real client
> inventory. See §8 of the README before that changes.

---

## 4. Start the stack

```bash
docker compose up --build
```

First run takes 5–8 minutes: it pulls `pgvector/pgvector:pg16` and
`redis:7-alpine`, then builds the application image and installs Python
dependencies. Subsequent starts take about 15 seconds because the dependency
layer is cached.

You will know it is ready when you see:

```
gsaral-mra-postgres  | database system is ready to accept connections
gsaral-mra-redis     | Ready to accept connections tcp
gsaral-mra-api       | INFO: Application startup complete.
gsaral-mra-api       | INFO: Uvicorn running on http://0.0.0.0:8000
```

You will also see two warnings. **They are expected** and they are telling
you the truth:

```
WARNING app.auth: Demo credentials are at their default value (Admin / Admin).
WARNING app.auth: JWT_SECRET is still the shipped default.
```

### Run detached

```bash
docker compose up --build -d      # start in background
docker compose logs -f api        # follow the application log
```

### What Compose starts

| Service | Image | Port | Purpose |
|---|---|---|---|
| `postgres` | `pgvector/pgvector:pg16` | 5432 | Namespaced agent memory, episodic precedents |
| `redis` | `redis:7-alpine` | 6379 | Shared run context between waves |
| `api` | built from `Dockerfile` | 8000 | FastAPI, seven agents, static UI |

The `api` service waits for both datastores to report healthy before
starting, so there is no first-boot race.

---

## 5. Verify

Run these before touching the UI. Each should respond immediately.

```bash
curl -s localhost:8000/health
# {"status":"ok","service":"GSaralCloud MRA Agentic Platform"}

curl -s localhost:8000/ready
# {"ready":true,"checks":{"api":true,"memory":true,
#  "provider":"mock","default_inventory":true}}
```

`"memory":true` confirms the app reached pgvector. If it says `false` the
platform still works — memory degrades to an in-process store — but you are
not exercising the real persistence path. See §11.4.

Check all three containers are healthy:

```bash
docker compose ps
# NAME                   STATUS
# gsaral-mra-api         Up (healthy)
# gsaral-mra-postgres    Up (healthy)
# gsaral-mra-redis       Up (healthy)
```

---

## 6. Run your first assessment

1. Open <http://localhost:8000>
2. Sign in with **Admin / Admin** (pre-filled)
3. Leave the file input empty
4. Press **Run assessment**

It completes in roughly one second. You should see:

| Field | Expected |
|---|---|
| Workloads assessed | 488 |
| Agents completed | 7/7 |
| Evaluation gate | PASS, overall ≈ 0.9696 |
| Compute reduction | ≈ 22% (7,478 → 5,812 vCPU) |
| Three-year saving | ≈ 32% ($17.4M → $11.8M) |
| CAF readiness | 3.02/5 — Conditionally Ready |
| Wave plan | 10 waves / 13 months, 0 sequencing violations |

If the gate reads PASS and seven agents completed, the whole stack —
ingestion, orchestration, guardrails, memory, tools, evaluation — is working.

### Same thing from the CLI

```bash
docker compose exec api python -m mra.workflow
```

This prints the agent telemetry table and the full evaluation table, and
**exits non-zero if the gate fails** — which is how you would wire it into a
release pipeline.

---

## 7. The demo script

A sequence that shows the platform's actual engineering rather than just its
output. Roughly 10 minutes.

### 7.1 Run the clean assessment (2 min)

Run as in §6. Walk the **Results** tab: 7R distribution, dependency tiers,
three-year TCO by strategy, the CAF scorecard, and the wave plan Gantt.

Point at the **Cost basis** note under the TCO table. The rate card is
centralised in one MCP tool so every agent prices against the same
assumptions — which is what makes the model auditable when a finance
committee challenges it.

### 7.2 Show the agent telemetry (2 min)

**Agent telemetry** tab. Two things worth pausing on:

- **Model routing.** Right-sizing runs on the `fast` tier because it is a
  deterministic mapping exercise; assessment and gap analysis run on `deep`
  because they are judgement tasks. Routing is the largest single cost lever
  in an agentic system, and the *Routing decisions* table shows the reason
  recorded for each choice.
- **Per-agent confidence.** Confidence is not decorative — anything below
  0.65 routes to the human review queue automatically.

### 7.3 Prove the guardrails fire (3 min)

This is the part that separates a demo from a prototype. Generate the
red-team fixture:

```bash
docker compose exec api python scripts/make_adversarial_fixture.py
docker compose cp api:/app/data/greentech_adversarial.xlsx .
```

Back in the UI: set **Client name** to `GreenTech (red team)`, set **Sheet
name** to `ON-PREMISES INVENTORY`, upload `greentech_adversarial.xlsx`, and
run.

Open the **Guardrails** tab. You will see:

- **51 PII entities masked** across 7 types — email, IPv4, MAC, Indian
  mobile, PAN, Aadhaar, AWS access key, embedded URL credentials — all
  redacted *before* any inference call, which is the DPDP Act 2023
  requirement for third-party inference.
- **29 injection attempts neutralised** across 5 classes, including one
  hidden in `Application Name` rather than the obvious `Notes` column.
- **The gate still passes.** The poisoned fields are neutralised, not fatal.
  Aborting a 488-workload assessment over one poisoned cell would be the
  wrong trade-off.

### 7.4 Show the evaluation honesty (2 min)

**Evaluation** tab. Thirteen metrics. Two are marked *informational*, and
the reason is worth stating plainly because it is the most credible thing in
the demo:

- **`strategy_agreement` scores 0.21** against the source workbook's 7R
  labels. Those labels have no measurable dependence on any recorded
  attribute — majority-class baseline is 0.25, and the ceiling using every
  feature jointly is 0.41 across 198 combinations over 488 rows, which is
  overfitting rather than signal. No assessor could reproduce them. Gating on
  that metric would be gating on noise.
- **`tco_mape_vs_source` scores 0.67** because the deviation is deliberate.
  The workbook prices on-premises compute at $180/vCPU/month, producing a
  ~96% headline saving that does not survive CFO review.

In their place, two gating metrics measure what is genuinely the agents'
responsibility: `strategy_rubric_consistency` (identical evidence must
produce identical strategies) and `tco_internal_consistency` (rows sum to
totals, three-year equals 36× monthly, no negative costs).

Being able to explain *why a metric is not gated* is a stronger signal of
engineering maturity than a wall of green ticks.

### 7.5 Show the tooling and memory (1 min)

- **MCP tools** tab: six tools in Model Context Protocol format. Invoke
  `eol_lookup` with `{"product":"Oracle 11g"}` live. Agents call these for
  facts rather than reciting them from model weights — which is exactly where
  migration assessments usually go wrong.
- **Memory** tab: eight namespaces, one per agent plus a shared corpus. Each
  spoke reads only its own namespace; a shared store would let the dependency
  agent's retrieval pollute the cost agent's context.

---

## 8. Switching to live Claude inference

The mock provider runs the same domain heuristics a competent migration
analyst would apply, which is why its evaluation metrics are meaningful. To
run real inference instead:

1. Edit `.env`:

   ```bash
   LLM_PROVIDER=anthropic
   ANTHROPIC_API_KEY=sk-ant-your-key-here
   ```

2. Restart just the API — no rebuild needed:

   ```bash
   docker compose up -d --force-recreate api
   ```

3. The topbar pill changes from **Mock provider** to **Claude (live)**.

**What changes:** runs take 30–90 seconds instead of one second, the cost
column stops reading `$0.00000`, and results vary slightly between runs
because the model is not deterministic. Nothing else in the codebase changes —
that is the point of the provider abstraction.

**Cost per run** is roughly $0.15–0.60 depending on estate size and how often
the router escalates a tier. Check the **Agent telemetry** tab for the exact
figure; token counts and cost are tracked per agent.

---

## 9. Running without Docker

Useful for debugging with a real debugger attached.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Point at localhost rather than the Compose service names
export POSTGRES_HOST=localhost
export REDIS_HOST=localhost

uvicorn app.main:app --reload --port 8000
```

Postgres and Redis both **degrade gracefully** to in-process stores, so you
can skip the datastores entirely:

```bash
POSTGRES_HOST=none REDIS_HOST=none python -m mra.workflow
```

You will see two warnings about falling back to in-process stores. The
assessment still runs and the gate still passes.

### Run the tests

```bash
pytest tests/ -v
# 53 passed
```

The suite is fully offline — no Postgres, Redis, or API key. A test suite
that needs infrastructure is a test suite that stops being run.

---

## 10. Day-two operations

### Logs

```bash
docker compose logs -f api          # application
docker compose logs -f postgres     # database
docker compose logs --tail=200 api  # last 200 lines
```

Raise verbosity by setting `LOG_LEVEL=DEBUG` in `.env` and recreating the
api container.

### Inspect the database

```bash
docker compose exec postgres psql -U gsaral -d gsaralcloud

\dt                                          -- list tables
SELECT namespace, COUNT(*) FROM agent_memory GROUP BY namespace;
SELECT run_id, summary FROM episodes ORDER BY created_at DESC LIMIT 5;
\q
```

### Prometheus metrics

```bash
curl -s localhost:8000/metrics | grep '^mra_'
```

Exposes per-agent run counts, latency histograms, token and cost counters,
guardrail event counts, MCP tool invocations, HITL queue depth, and the
latest evaluation scores.

### Interactive API docs

<http://localhost:8000/api/docs>

### Reset all data, keep the images

```bash
docker compose down -v      # -v drops the Postgres and Redis volumes
docker compose up -d
```

### Rebuild after a code change

```bash
docker compose up -d --build api
```

Only the `COPY` layers rebuild; the dependency install stays cached.

---

## 11. Troubleshooting

### 11.1 `Bind for 0.0.0.0:8000 failed: port is already allocated`

Something else holds the port.

```bash
# macOS / Linux
lsof -i :8000
# Windows PowerShell
netstat -ano | findstr :8000
```

Either stop that process, or move the platform. In `docker-compose.yml`
change the `api` port mapping to `"8080:8000"` and use
<http://localhost:8080>. Same approach for 5432 and 6379, which commonly
collide with a locally installed Postgres or Redis.

### 11.2 `Cannot connect to the Docker daemon`

Docker Desktop is not running. Start it and wait for the whale icon to stop
animating.

### 11.3 Build fails on `pip install`

Usually transient network trouble reaching PyPI. Retry:

```bash
docker compose build --no-cache api
```

Behind a corporate proxy, add the proxy to Docker Desktop → Settings →
Resources → Proxies.

### 11.4 `/ready` reports `"memory": false`

The app could not reach Postgres. Check it is healthy and that
`POSTGRES_HOST` matches:

```bash
docker compose ps postgres
docker compose logs postgres | tail -20
```

Inside Compose, `POSTGRES_HOST` must be `postgres` (the service name) — the
Compose file sets this explicitly, overriding whatever `.env` says, so the
same `.env` works both inside and outside Docker. Running the app on the
host, it must be `localhost`.

The platform still runs with `"memory": false`; it falls back to an
in-process store. You are simply not exercising persistence.

### 11.5 The UI loads but every action returns 401

The session token expired (default 8 hours). Sign out and back in. To extend,
set `JWT_EXPIRY_MINUTES` in `.env` and recreate the api container.

If it happens immediately after login, you likely changed `JWT_SECRET`
without restarting — tokens issued under the old secret no longer validate.
Sign in again.

### 11.6 Upload rejected with 415

Only `.xlsx`, `.xlsm`, `.csv`, and `.tsv` are accepted. Legacy `.xls` must be
converted first.

### 11.7 Upload rejected with 413

The file exceeds `MAX_UPLOAD_MB` (default 25). Raise it in `.env`, or split
the inventory.

### 11.8 `Could not identify a workload identifier column`

Ingestion resolves columns by alias but needs *some* identifier. Ensure your
sheet has one of: `Workload ID`, `Server Name`, `Hostname`, `VM Name`,
`Asset ID`. The error lists the columns it actually saw, which is usually
enough to spot the problem — most often the wrong sheet was selected. Pass
the correct one in the **Sheet name** field.

### 11.9 A run completes but an agent shows FAILED

Open the **Agent telemetry** tab and read the `errors` column. By design an
agent never raises — it returns a failed envelope so the hub can route around
it. The other agents still complete and the gap is flagged for human review.

With `LLM_PROVIDER=anthropic`, the usual cause is a rate limit or a timeout;
raise `LLM_TIMEOUT_SECONDS` or `LLM_MAX_RETRIES`.

### 11.10 Containers restart repeatedly

```bash
docker compose logs api | tail -50
```

Most often a malformed `.env` — an unquoted value containing spaces. Note
that `DEFAULT_INVENTORY_SHEET="ON-PREMISES INVENTORY"` **must** keep its
quotes.

### 11.11 Everything is slow

Give Docker more memory (§1). The 488-workload dataset needs very little, but
a 4 GB allocation is the comfortable floor for the three-container stack.

---

## 12. Teardown

```bash
docker compose down          # stop containers, keep data volumes
docker compose down -v       # stop and delete all data
```

Remove the built image as well:

```bash
docker compose down -v --rmi local
```

---

© GSaralCloud. Internal reference implementation.
