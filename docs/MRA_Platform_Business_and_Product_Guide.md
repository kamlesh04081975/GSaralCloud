# GSaralCloud MRA Agentic Platform
## Business and Product Guide

**Automating the Migration Readiness Assessment for AWS cloud migration**

| | |
|---|---|
| Document type | Business, domain and product guide |
| Audience | Business leaders, cloud migration consultants, pre-sales and delivery teams, product owners, new team members |
| Product | GSaralCloud MRA Agentic Platform (reference implementation) |
| Version | 1.0, November 2026 |

---

## Contents

1. [Executive summary](#1-executive-summary)
2. [The problem: why this application exists](#2-the-problem-why-this-application-exists)
3. [What a Migration Readiness Assessment is](#3-what-a-migration-readiness-assessment-is)
4. [Who should use this application](#4-who-should-use-this-application)
5. [Business purpose and value](#5-business-purpose-and-value)
6. [How cloud migration is delivered today](#6-how-cloud-migration-is-delivered-today)
7. [The MRA team: roles, stakeholders and size](#7-the-mra-team-roles-stakeholders-and-size)
8. [MRA workshops](#8-mra-workshops)
9. [MRA activities in detail](#9-mra-activities-in-detail)
10. [The end products of an MRA](#10-the-end-products-of-an-mra)
11. [How the platform automates the MRA](#11-how-the-platform-automates-the-mra)
12. [Application tour: every menu explained](#12-application-tour-every-menu-explained)
13. [The seven agents](#13-the-seven-agents)
14. [Running the platform](#14-running-the-platform)
15. [Quality, governance and trust](#15-quality-governance-and-trust)
16. [Current limitations](#16-current-limitations)
17. [Roadmap: from tool to product to SaaS](#17-roadmap-from-tool-to-product-to-saas)
18. [Glossary](#18-glossary)

---

## 1. Executive summary

Moving an enterprise's applications from its own data centres to AWS is a
multi-year, multi-million-dollar programme. Before any server moves, the
organisation has to answer a set of hard questions:

- What exactly do we run, and how is it connected?
- What should happen to each application: move it as is, modernise it,
  replace it, or switch it off?
- What will it cost on AWS compared with today?
- Are our people, processes and security ready?
- In what order should we move things, and how long will it take?

The structured exercise that answers these questions is the **Migration
Readiness Assessment (MRA)**. Done traditionally, an MRA takes a team of 4 to
20+ consultants between 3 weeks and 6 months, depending on estate size, and
most of that time goes into collecting, cleaning, cross-referencing and
analysing spreadsheets.

The **GSaralCloud MRA Agentic Platform** automates the analytical core of the
MRA. A consultant uploads the client's server inventory; seven specialist AI
agents produce, in minutes:

- right-sized AWS targets for every server
- a 7R migration strategy for every workload
- dependency tiers and a dependency-ordered wave plan
- a three-year Total Cost of Ownership (TCO) model
- an AWS Cloud Adoption Framework (CAF) readiness score
- a current-versus-target gap register
- a client-ready Excel workbook and executive summary

Measured on a 156-server sample estate, a full live run took under six minutes
and cost about USD 0.17 in model usage.

The platform does not replace the consultant. Workshops, stakeholder
alignment, architecture decisions and final sign-off stay human. What it
removes is the bulk of the analysis and documentation effort. Our working
estimate, set out in [Section 11](#11-how-the-platform-automates-the-mra), is
that **the analytical and documentation activities of an MRA can be 70–75%
automated**; on the overall engagement, including workshops and governance,
the saving is lower but still substantial.

---

## 2. The problem: why this application exists

### 2.1 The business problem

Enterprises move to the cloud to cut infrastructure cost, exit data-centre
contracts, retire end-of-life hardware and software, improve resilience, and
gain speed. Yet a large share of migration programmes run over budget or over
time, and the root cause is usually found at the start: **an incomplete or
inaccurate assessment**.

| Symptom later in the programme | Root cause in the assessment |
|---|---|
| Cutover fails because an undocumented dependency breaks | Dependency mapping was incomplete |
| AWS bill is far above the business case | Servers were moved at on-premises size; no right-sizing; wrong pricing assumptions |
| Waves stall on unsupported operating systems or databases | End-of-support status was not assessed |
| Security or compliance blocks go-live | Security and compliance gaps were not identified early |
| Business confidence is lost | The business case was built on optimistic, unverifiable numbers |

### 2.2 The delivery problem

For a consulting or IT services company, the MRA is the front door to a large
migration deal, and it is expensive to deliver:

- **Slow.** Weeks of data collection and spreadsheet work before the first
  meaningful recommendation.
- **Expert-dependent.** Quality depends on which architects are available;
  results vary between teams and engagements.
- **Repetitive.** The same analysis (sizing, 7R, TCO, wave planning) is
  rebuilt by hand for every client.
- **Error-prone.** Large spreadsheets with manual lookups and formulas break
  silently.
- **Hard to scale.** A firm can only run as many MRAs as it has senior
  architects.
- **Often unpaid or discounted.** MRAs are frequently delivered as pre-sales,
  so their cost erodes deal margin.

### 2.3 What this application solves

The platform turns the analytical part of the MRA into a repeatable,
minutes-long, auditable process:

| Problem | How the platform addresses it |
|---|---|
| Weeks of analysis | Full assessment of hundreds of servers in minutes |
| Inconsistent quality | The same rubric, rules and validation applied to every client |
| Spreadsheet errors | Typed schemas, internal-consistency checks and live-formula workbooks |
| Expert bottleneck | Junior consultants produce a first-cut assessment; seniors review and refine |
| Unverifiable numbers | Every figure traceable to input data; built-in evaluation scores the output |
| Pre-sales cost | Assessment cost drops to model usage plus consultant review time |

---

## 3. What a Migration Readiness Assessment is

### 3.1 Definition

A **Migration Readiness Assessment** evaluates an organisation's estate and
operating model to decide **whether, what, how and when** to migrate to the
cloud. AWS uses the term for the first phase of its migration methodology and
its Migration Acceleration Program (MAP). The MRA combines two views:

- **Organisational readiness:** are the business, people, governance, platform,
  security and operations capabilities in place? Measured with the AWS Cloud
  Adoption Framework (CAF).
- **Technical readiness of the portfolio:** what is in the estate, how is it
  connected, what should happen to each workload, what will it cost, and in
  what sequence should it move?

### 3.2 Why an MRA is necessary

- **It de-risks the programme.** Problems found on paper are far cheaper than
  problems found during cutover.
- **It builds the business case.** Leadership funds a migration on the basis
  of the TCO and the roadmap the MRA produces.
- **It unlocks funding.** Cloud provider programmes such as AWS MAP typically
  require an assessment before migration incentives are approved.
- **It aligns stakeholders.** Business, IT, security, finance and operations
  agree on goals, constraints and priorities before work starts.
- **It sets the plan.** The wave plan and roadmap become the backbone of the
  programme and project plans.

### 3.3 The 7Rs of migration

Every workload gets one of seven dispositions:

| Strategy | Meaning | Typical case |
|---|---|---|
| **Rehost** (lift and shift) | Move as is to EC2 | Stable workload, supported OS, no modernisation case |
| **Relocate** | Move the VMware environment as is (e.g. VMware Cloud on AWS) | Large VMware estates with a tight exit deadline |
| **Replatform** (lift, tinker and shift) | Small changes to use managed services | Databases to Amazon RDS/Aurora, app servers to managed runtimes |
| **Refactor / Re-architect** | Redesign as cloud-native | High-value, high-change applications; containers or serverless |
| **Repurchase** | Replace with SaaS | Commodity functions such as HR, CRM, email |
| **Retire** | Switch off | Redundant, unused or superseded systems |
| **Retain** | Keep on-premises for now | Hard constraints, recent investment, or not yet ready |

---

## 4. Who should use this application

| User | How they use it | What they gain |
|---|---|---|
| **Cloud migration consultants and solution architects** | Run assessments, review and refine agent output, present results | Weeks of analysis reduced to hours of review |
| **Pre-sales and bid teams** | Produce a credible first-cut assessment during the sales cycle | Faster, cheaper proposals with defensible numbers |
| **Migration programme and delivery managers** | Use the wave plan and effort estimates to build programme plans | A dependency-ordered plan from day one |
| **Enterprise IT leadership (CIO, CTO, Head of Infrastructure)** | Read the executive summary, TCO and readiness score | A clear, comparable view of the migration case |
| **Finance and FinOps teams** | Test TCO assumptions in the workbook | Live formulas; assumptions stated, not hidden |
| **Security and compliance teams** | Review end-of-support exposure and the gap register | Early visibility of blockers |
| **AWS partners and managed service providers** | Run MRAs at scale across many clients | Repeatable methodology, consistent quality |
| **In-house cloud centres of excellence (CCoE)** | Assess their own business units' estates | Self-service assessment without an external firm |

---

## 5. Business purpose and value

### 5.1 Purpose

To make the Migration Readiness Assessment **fast, consistent, affordable and
auditable**, so that organisations make better migration decisions earlier,
and service providers can deliver more assessments at higher margin.

### 5.2 Value by stakeholder

| Stakeholder | Value |
|---|---|
| Client enterprise | Faster decision, lower assessment cost, transparent and testable business case |
| Consulting firm | More MRAs per architect, consistent quality, shorter sales cycle, better margin |
| Programme team | Plan built on validated dependencies and effort estimates |
| Leadership | Comparable readiness scores and cost cases across business units |

### 5.3 Illustrative economics

The figures below are indicative, for a mid-sized estate of about 500
servers. They are planning assumptions, not measurements.

| | Traditional MRA | With the platform |
|---|---|---|
| Analysis and documentation effort | 6–8 weeks for a team of 6–8 | 1–2 weeks of review and refinement for 3–4 people |
| Time to first quantified recommendation | 3–4 weeks | Same day as receiving the inventory |
| Model usage cost | – | Typically under USD 1 per full run |
| Re-running after data changes | Days | Minutes |

---

## 6. How cloud migration is delivered today

Large migrations follow a four-phase lifecycle. AWS describes the first three
as Assess, Mobilize, and Migrate & Modernize; most organisations add a fourth,
Operate & Optimize, for steady-state.

```
  ASSESS            MOBILIZE              MIGRATE & MODERNIZE        OPERATE & OPTIMIZE
  (MRA)             (prepare)             (execute in waves)         (run and improve)
  ─────────         ──────────            ─────────────────          ──────────────────
  Discovery         Landing zone          Wave 1 … Wave N            Monitoring, FinOps
  Readiness (CAF)   Security baseline     Migrate, test, cut over    Patching, backup, DR
  Portfolio, 7R     Operating model       Hypercare                  Right-size continuously
  TCO, business     Pilot migrations      Modernise (refactor,       Modernise further
  case, roadmap     Migration factory     replatform)                Decommission on-prem
  2–12 weeks        2–4 months            6–36 months                Ongoing
```

### Phase 1: Assess (the MRA)

Understand the estate and the organisation, build the business case, and
produce the target architecture direction, TCO, roadmap and wave plan. This is
the phase the platform automates.

### Phase 2: Mobilize

Prepare to migrate at scale:

- build the **landing zone**: AWS Organizations, account structure,
  networking, identity, security and logging baselines
- set up the cloud operating model and the **Cloud Centre of Excellence**
- close the critical gaps from the MRA (skills, security, tooling)
- migrate a few **pilot** workloads to prove the patterns
- stand up the **migration factory**: repeatable runbooks, tooling and teams

### Phase 3: Migrate & Modernize

Execute the wave plan. For each wave: final discovery, replication (for
example with AWS Application Migration Service, MGN, or Database Migration
Service, DMS), testing, cutover, hypercare and on-premises decommissioning.
Modernisation (Replatform, Refactor) runs in parallel streams.

### Phase 4: Operate & Optimize

Run the new estate well: monitoring, incident management, backup and disaster
recovery, patching, cost management (FinOps), continuous right-sizing and
further modernisation.

---

## 7. The MRA team: roles, stakeholders and size

### 7.1 Delivery-side roles (consulting or migration partner)

| Role | Responsibilities |
|---|---|
| **Engagement / MRA lead** | Owns scope, plan, stakeholder management, final deliverables |
| **Lead cloud solution architect** | Target architecture, landing zone direction, 7R decisions, technical sign-off |
| **Infrastructure / server assessor** | Server inventory, sizing, OS end-of-support, hosting platform |
| **Database specialist** | Database inventory, engines, versions, licensing, RDS/Aurora suitability |
| **Network architect** | Connectivity, bandwidth, latency, IP addressing, hybrid DNS, Direct Connect/VPN |
| **Security and compliance architect** | Identity, encryption, regulatory requirements, security gaps |
| **Application analyst / portfolio analyst** | Application-to-server mapping, owners, criticality, dependencies |
| **FinOps / TCO analyst** | Current cost baseline, AWS cost model, licensing, business case |
| **Programme / migration planner** | Wave plan, effort estimates, roadmap, programme plan |
| **Data / discovery engineer** | Discovery tools, data collection and cleansing |

### 7.2 Client-side stakeholders

| Stakeholder | Why involved |
|---|---|
| Executive sponsor (CIO / CTO) | Vision, funding, final decisions |
| Head of infrastructure / data centre | Estate knowledge, data-centre exit dates |
| Application owners | Criticality, dependencies, change windows, modernisation appetite |
| Enterprise architect | Standards, target-state principles |
| CISO / security team | Security and compliance requirements |
| Finance / procurement | Current costs, contracts, licensing, budget |
| Operations / service management | Operating model, support, SLAs |
| HR / L&D | Skills and training (People perspective) |

### 7.3 Indicative team size and duration

| Estate size | Servers | Delivery team | Duration |
|---|---|---|---|
| Small | under 200 | 3–5 | 3–4 weeks |
| Medium | 200–1,000 | 5–8 | 6–8 weeks |
| Large | 1,000–5,000 | 8–15 | 8–12 weeks |
| Enterprise | 5,000+ | 15–25+, in workstreams | 3–6 months |

These are typical planning ranges; complexity (mainframes, regulated data,
many data centres, poor data quality) can push them up. With the platform,
the analyst and documentation roles shrink most, so a medium estate can
typically be assessed by 3–4 people.

---

## 8. MRA workshops

Workshops are where the MRA captures what no inventory contains: intent,
priorities, constraints and risk appetite. They remain a human activity; the
platform makes them shorter and better informed by bringing pre-computed
analysis into the room.

### 8.1 Typical workshop series

| # | Workshop | Participants | Purpose | Outputs |
|---|---|---|---|---|
| 1 | **Kick-off and vision** | Sponsor, IT leadership, MRA lead | Why migrate, business drivers, success definition | Migration vision, drivers, scope, governance |
| 2 | **Business drivers, KRAs and KPIs** | Sponsor, finance, business heads | Agree what success means and how it is measured | KRAs and KPIs with targets |
| 3 | **Current estate and discovery** | Infrastructure, operations | Validate inventory, fill data gaps | Confirmed inventory, data-quality issues |
| 4 | **Application portfolio and dependencies** | Application owners, architects | Criticality, owners, interfaces, change windows | Application map, dependency confirmations |
| 5 | **Non-functional requirements** | Architects, operations, security | Availability, performance, DR, scalability, compliance | NFR register per application tier |
| 6 | **Security and compliance** | CISO team, compliance | Regulations, data residency, identity, encryption | Security requirements, compliance constraints |
| 7 | **Operations and people readiness** | Operations, HR, CCoE | Operating model, skills, support | Skills gaps, training plan, operating model needs |
| 8 | **CAF readiness** | Cross-functional | Score the six CAF perspectives | Readiness scores, actions |
| 9 | **Financials and TCO** | Finance, procurement | Cost baseline, contracts, licensing | Validated TCO assumptions |
| 10 | **Findings, roadmap and wave plan playback** | All stakeholders | Present and agree recommendations | Agreed strategy, roadmap, next steps |

### 8.2 What workshops capture

**Migration vision and drivers**, for example: data-centre exit by a date,
cost reduction, end-of-support remediation, resilience, agility, M&A
integration, sustainability goals.

**Non-functional requirements (NFRs)** per application or tier:

| NFR | Example |
|---|---|
| Availability | 99.9% / 99.95% / 99.99% |
| Recovery time objective (RTO) | 15 min / 1 hr / 4 hr / 24 hr |
| Recovery point objective (RPO) | 0 / 15 min / 1 hr / 24 hr |
| Performance | Response time, throughput, peak IOPS |
| Scalability | Seasonal peaks, growth rate |
| Security | Encryption at rest and in transit, privileged access, logging |
| Compliance | Data residency (e.g. India), DPDP Act, PCI DSS, ISO 27001, SOC 2, RBI or SEBI guidelines |
| Maintainability | Patch windows, change freeze periods |

**Key Result Areas (KRAs) and Key Performance Indicators (KPIs):**

| KRA | Example KPIs |
|---|---|
| Cost | % TCO reduction over 3 years; % compute reduction from right-sizing |
| Speed | Servers migrated per month; waves completed on schedule |
| Resilience | Achieved availability vs target; RTO/RPO met in DR tests |
| Risk | % of estate on supported OS/DB after migration; security findings closed |
| Business continuity | Unplanned downtime during cutover; rollbacks per wave |
| Adoption | % of workloads on managed services; % of staff certified |

### 8.3 How the platform supports workshops

- **Before workshops:** run the assessment on the raw inventory so workshops
  start from quantified findings (end-of-support exposure, dependency hubs,
  draft 7R split, draft TCO), not blank sheets.
- **During workshops:** correct data in the inventory (criticality,
  dependencies, environment) and re-run in minutes to show the effect.
- **After workshops:** produce the final deliverables from the agreed data.

---

## 9. MRA activities in detail

### 9.1 Discovery

Building a complete, accurate inventory of servers, applications, databases
and their utilisation.

- **Sources:** agentless and agent-based discovery tools (AWS Application
  Discovery Service, AWS Migration Evaluator, RVTools for VMware, Lansweeper),
  CMDB exports, monitoring tools, interviews.
- **Data:** hostname, OS and version, vCPU, RAM, storage (provisioned and
  used), utilisation (average and P95 CPU and memory, IOPS), database engines,
  middleware, network connections, owner, environment, criticality.
- **Best practice:** collect at least 2–4 weeks of utilisation data, including
  month-end peaks; reconcile tools against the CMDB; agree a single source of
  truth.

**Platform today:** ingests Excel/CSV exports from any of these tools, matches
column names by alias, validates completeness, and stops the run if fewer than
60% of rows carry the required fields.

### 9.2 Dependency mapping

Understanding which servers and applications talk to each other, so that
things that must move together do, and nothing migrates before what it
depends on.

- **Sources:** network flow data, discovery-tool connection data, application
  owner interviews, architecture documents.
- **Outputs:** application dependency map, shared services (Active Directory,
  DNS, middleware, databases), "move groups", circular dependencies, orphans.

**Platform today:** builds the dependency graph from declared upstream
dependencies, assigns Tier-0 (foundation) to Tier-4 (edge) levels, detects
cycles and orphans, and uses the graph to sequence waves with zero sequencing
violations.

### 9.3 Workload assessment

Each workload is assessed across several dimensions.

| Dimension | What is assessed | Typical AWS target |
|---|---|---|
| **Server / compute** | Size, utilisation, OS and version, end-of-support, platform (VMware, physical) | Right-sized EC2, Graviton options, Auto Scaling |
| **Database** | Engine, version, size, licensing (e.g. Oracle, SQL Server), HA setup | Amazon RDS, Aurora, EC2-hosted where needed |
| **Storage** | Provisioned vs used, file shares, archives | EBS, EFS, FSx, S3 |
| **Network** | Bandwidth, latency, IP scheme, hybrid DNS, external connections | VPC design, Transit Gateway, Direct Connect, VPN |
| **Security** | Identity, encryption, vulnerabilities, logging | IAM Identity Center, KMS, Security Hub, GuardDuty |
| **Availability and DR** | RTO/RPO, clustering, DR site | Multi-AZ, AWS Backup, Elastic Disaster Recovery |
| **Performance** | Peak load, IOPS, response time | Instance family choice, provisioned IOPS, caching |
| **Licensing** | BYOL eligibility, licence mobility, support contracts | License Manager, licence-included options |
| **Compliance** | Regulations, data residency | Region choice, AWS Config, Audit Manager |
| **Operations** | Monitoring, patching, backup | CloudWatch, Systems Manager, AWS Backup |

**Platform today:** right-sizing (using P95 CPU and memory in live mode),
end-of-support exposure, database replatforming candidates, storage targets
(EBS, EFS, S3), and RTO/RPO capture. Network, licensing optimisation and
detailed security assessment are mostly roadmap items (see
[Section 16](#16-current-limitations)).

### 9.4 Portfolio analysis and 7R disposition

Assign each workload a strategy using business value, technical condition,
risk and cost. The platform's 7R agent applies a documented rubric (for
example, end-of-support databases → Replatform to RDS/Aurora; high complexity
and high criticality → Refactor; low-criticality non-production → Retire) and
records the rationale for every decision.

### 9.5 Financial analysis (TCO and business case)

Compare the current on-premises cost (hardware depreciation, data-centre
space and power, software licences, network, backup and DR, staff) with the
projected AWS cost (compute, storage, data transfer, managed services,
support, migration cost), usually over three years.

**Platform today:** a three-year TCO per workload and per strategy, using a
shared rate card, a non-production scheduling discount, zero AWS cost for
Retire, and internal-consistency checks. The workbook uses live formulas, so
finance teams can change assumptions and see the effect.

### 9.6 Organisational readiness: AWS CAF

The AWS Cloud Adoption Framework has six perspectives:

| Perspective | Questions it answers |
|---|---|
| **Business** | Is there a clear business case, sponsorship and value tracking? |
| **People** | Are skills, roles and change management in place? |
| **Governance** | Are portfolio, risk and cost governance defined? |
| **Platform** | Is there a target architecture and landing zone approach? |
| **Security** | Are identity, detection, protection and incident response ready? |
| **Operations** | Can the organisation monitor, operate and support the cloud? |

**Platform today:** scores each perspective from 0 to 5 with findings,
produces an overall readiness verdict (for example Ready, Conditionally
Ready, Not Ready), and lists blocking findings.

### 9.7 Architecture quality: the AWS Well-Architected pillars

Target designs are checked against the six Well-Architected pillars:

| Pillar | Focus |
|---|---|
| **Operational excellence** | Automation, observability, runbooks, continuous improvement |
| **Security** | Identity, data protection, detection, incident response |
| **Reliability** | Multi-AZ design, backup, DR, fault isolation |
| **Performance efficiency** | Right resource types and sizes, scaling |
| **Cost optimisation** | Right-sizing, pricing models (Savings Plans, Reserved Instances), scheduling |
| **Sustainability** | Utilisation, efficient instance types, minimising waste |

**Platform today:** the gap register covers infrastructure, availability,
security, database, scalability, monitoring, cost model, compliance, disaster
recovery and licensing. Explicit pillar-by-pillar scoring is a roadmap item.

### 9.8 Planning: roadmap and wave plan

Group workloads into **waves** that respect dependencies, balance risk and
effort, start with low-risk "learning" waves, and keep move groups together.
Estimate effort per wave and lay the waves on a timeline.

**Platform today:** dependency-ordered waves with a Migration Priority Score
(MPS), effort in person-days per wave and per strategy, top-priority
workloads, a duration estimate, and a validity check that no workload moves
before its dependencies.

---

## 10. The end products of an MRA

A complete MRA delivers:

| Deliverable | Contents | Platform coverage |
|---|---|---|
| **Executive summary** | Vision, findings, recommendation, investment case | Generated (HTML + workbook sheet) |
| **Current-state assessment** | Inventory, utilisation, end-of-support, dependencies | Generated |
| **Readiness assessment** | CAF scores, blocking findings | Generated |
| **Portfolio strategy** | 7R per workload with rationale | Generated |
| **Right-sizing and target mapping** | AWS instance, storage and service per workload | Generated |
| **TCO and business case** | Three-year comparison, assumptions, savings | Generated (TCO); business narrative is human |
| **Gap analysis** | Current vs target, severity, actions, target wave | Generated |
| **Wave plan** | Waves, sequencing, effort, duration | Generated |
| **Target architecture** | AWS Organizations, landing zone, account structure, network, security baseline, reference architectures per pattern | Human today; roadmap for generation |
| **Roadmap and programme plan** | Multi-year phases, milestones, resourcing, governance | Wave plan and effort generated; programme plan built by humans from it |
| **Risk register** | Risks, owners, mitigation | Partly (gaps and blocking findings) |

### 10.1 Target architecture: the landing zone

The target architecture normally includes:

- **AWS Organizations** with organisational units (for example Security,
  Infrastructure, Workloads by environment, Sandbox) and service control
  policies (SCPs).
- **A landing zone** (AWS Control Tower or a custom equivalent) with a log
  archive account, an audit/security account, shared network and shared
  services accounts, and workload accounts per business unit and environment.
- **Networking:** hub-and-spoke VPCs with Transit Gateway, Direct Connect or
  VPN to on-premises, centralised egress and inspection, hybrid DNS.
- **Identity:** IAM Identity Center federated with the corporate directory.
- **Security baseline:** CloudTrail, AWS Config, GuardDuty, Security Hub, KMS
  encryption, backup policies.
- **Reference patterns:** for example a three-tier web application, a database
  on RDS Multi-AZ, a containerised application on ECS or EKS.

### 10.2 Roadmap, programme and project planning

The MRA's wave plan feeds a multi-year programme, typically:

| Period | Focus |
|---|---|
| Months 0–3 | Mobilize: landing zone, CCoE, security baseline, pilot waves |
| Months 3–12 | Migration factory at scale: Rehost/Replatform waves, quick wins, end-of-support remediation |
| Year 2 | Remaining waves, complex applications, first Refactor streams, data-centre exit |
| Year 3 | Modernisation, optimisation, decommissioning, FinOps maturity |

Programme planning adds governance (steering committee, design authority,
change board), resourcing per wave, budget phasing, risk management and KPI
tracking.

---

## 11. How the platform automates the MRA

### 11.1 Activity-by-activity automation

Automation levels are working estimates based on the platform's current
capabilities, not measured benchmarks.

| MRA activity | Share of traditional MRA effort | Platform automation | What remains human |
|---|---|---|---|
| Inventory consolidation and validation | 15% | High (≈80%) | Running discovery tools, resolving data gaps with owners |
| Dependency mapping and tiering | 15% | High (≈75%) for declared dependencies | Validating undocumented dependencies; network-flow analysis |
| Server, storage and database assessment, right-sizing | 15% | High (≈85%) | Edge cases, licensing negotiation |
| 7R portfolio disposition | 10% | High (≈75%) | Business-driven exceptions, application owner sign-off |
| TCO and business case | 10% | High (≈80%) for the cost model | Cost baseline validation, business narrative |
| CAF readiness and gap analysis | 10% | Medium (≈60%) | Interview evidence, people and governance judgement |
| Wave planning and effort | 10% | High (≈80%) | Business calendars, change freezes, resourcing |
| Report and deliverable preparation | 10% | Very high (≈90%) | Tailoring, final review |
| Workshops and stakeholder alignment | 5%+ | Low (supporting data only) | Facilitation, decisions |

Weighted across the analytical and documentation activities, this gives the
**70–75% automation** target. The number a client sees depends on data quality
and on how much of the engagement is workshops and governance.

### 11.2 The operating model with the platform

```
 1. Collect inventory (discovery tools / CMDB)      human + tools
 2. Map it to the template, validate in mock mode   human, minutes
 3. Live assessment run                             platform, minutes
 4. Workshops using the draft findings              human
 5. Correct data, re-run                            human + platform, minutes
 6. Review agent output, HITL items, evaluation     human
 7. Produce deliverables (workbook, summary)        platform
 8. Add target architecture and programme plan      human (roadmap: platform)
```

---

## 12. Application tour: every menu explained

Sign in at the application URL (local demo login: Admin / Admin). The top bar
shows the inference mode (**Mock provider** or **Claude (live)**) and the
environment. The dashboard has ten tabs.

### 12.1 Run assessment

Starts an assessment.

- **Client name:** filled automatically from the file name; can be typed.
- **Sheet name:** optional; detected automatically (use `Inventory` for the
  template).
- **Inventory file:** .xlsx, .xlsm, .csv or .tsv. With no file, the bundled
  demo estate is used.
- **Run history:** every run with workloads, duration, human-review items,
  cost and evaluation gate, with a link to view it.

*Why it matters:* the single entry point. One upload replaces weeks of data
preparation and analysis.

### 12.2 Live execution

Shows the LangGraph workflow as it runs (validate → Wave 1 → promote → Wave 2
→ plan → report), with the active step highlighted and a streamed log of
every agent verdict, tool call and guardrail event.

*Why it matters:* transparency. Consultants and clients can see what the
system is doing and where time is spent.

### 12.3 Results

The analytical results: right-sizing totals and reduction, 7R distribution,
dependency tiers, three-year TCO by strategy, CAF scores and verdict, gap
register, and the wave plan.

*Why it matters:* the content of the MRA, ready for review and workshops.

### 12.4 Reports

Downloads the deliverables for each run: the eight-sheet Excel workbook and
the HTML executive summary.

*Why it matters:* client-ready output without manual document preparation.

### 12.5 Agent telemetry

Per agent: model tier and model used, confidence, latency, tokens, cost and
errors.

*Why it matters:* cost control and quality assurance; low-confidence agents
are visible at a glance.

### 12.6 Evaluation

Domain quality metrics with thresholds and a pass/fail gate, for example
strategy consistency, protection of critical workloads in right-sizing, TCO
internal consistency, wave-sequencing validity, coverage, schema validity, PII
leakage and faithfulness.

*Why it matters:* the platform checks its own work. A failed gate tells the
consultant exactly what to review before anything reaches a client.

### 12.7 Guardrails

PII masked before data leaves the platform (by type), prompt-injection
attempts found in inventory cells and neutralised, and agent outputs rejected
for schema violations.

*Why it matters:* client data protection (for example the DPDP Act 2023) and
robustness against malicious or malformed input.

### 12.8 Observability

Routing decisions, escalations, failures, retries and traces across runs.

*Why it matters:* operating the platform reliably and diagnosing problems.

### 12.9 MCP tools

The reference tools agents call during a run: EC2 instance catalog,
end-of-life lookup, TCO rate card, CAF rubric and migration-tool matrix, with
call counts.

*Why it matters:* agents ground their answers in curated reference data, not
just model knowledge. These tools are where company-specific guidelines and
price lists plug in.

### 12.10 Memory

Namespaced memory of earlier runs (per client and per agent) that agents
retrieve as precedents.

*Why it matters:* the platform learns from completed engagements, so
recommendations stay consistent over time.

---

## 13. The seven agents

| Wave | Agent | Input | Output |
|---|---|---|---|
| 1 | **Right-sizing** | Server specs, utilisation, criticality | AWS instance, vCPU/RAM/storage, action, rationale per workload |
| 1 | **Dependency mapping** | Declared upstream dependencies | Tier-0 to Tier-4 per workload, cycles, orphans |
| 1 | **7R bucketing** | OS/DB end-of-support, criticality, complexity, environment | Strategy, AWS primary service, rationale per workload |
| 2 | **TCO calculation** | Wave 1 sizing and strategies, rate card | Three-year on-premises vs AWS cost, by strategy, assumptions |
| 2 | **Assessment (CAF)** | Estate profile, end-of-support posture | Six perspective scores, verdict, blocking findings |
| 2 | **Gap analysis** | Assessment findings | Gap register: current vs target, severity, action, target wave |
| Planning | **Wave planning** | Tiers, strategies, priorities | Dependency-ordered waves, effort, duration, priority workloads |

Agents are routed to three model tiers (fast, balanced, deep) by task
difficulty; a failed answer is retried once on the next tier up. In live mode,
large estates are processed in groups of 25 workloads and merged, and every
reply is constrained to a strict schema.

---

## 14. Running the platform

Step-by-step technical instructions are in the project
[README](../README.md). In summary:

### 14.1 Execution modes

| Mode | Decides the answers | Cost | When to use |
|---|---|---|---|
| **Mock** | Built-in deterministic rules | Free | Validating a client file, demos, development, training |
| **Live** | Claude models via the Anthropic API | Pay per use with a spend cap (about USD 0.10–0.20 per 100–150 servers) | Real client assessments |
| **Demo-locked** | Mock, bundled dataset only, uploads refused | Free | Public demo URLs |

### 14.2 Where it runs

| Surface | Best for |
|---|---|
| **Command line** | Paid runs (per-run spend cap), automation, CI |
| **Local web app from VS Code** | Day-to-day use and development |
| **Docker Desktop** | A realistic local stack with persistent history (Postgres, Redis) |
| **AWS EKS** | Hosted demo or team deployment |

### 14.3 Running locally with Visual Studio Code

1. Open the project folder; install the recommended extensions.
2. Create the Python virtual environment and install requirements.
3. Copy `.env.example` to `.env`; keep `LLM_PROVIDER=mock` for free runs.
4. Run and Debug → **Run API server**, or run uvicorn on port 8001.
5. Open the browser, sign in, upload the client file, run.

### 14.4 Running with Docker Desktop

1. Start Docker Desktop.
2. In the project folder: `docker compose up -d --build`.
3. Open http://localhost:8000 and sign in.
4. Rebuild after every code change; recreate the container after changing
   `.env`.

### 14.5 Choosing a client's data

1. Start from `data/templates/MRA_Client_Inventory_Template.xlsx`.
2. Fill one row per server using the template's wording and units; follow the
   `Converting_Raw_Data` and `EOS_Reference` sheets for raw exports.
3. Save as `data/clients/<client>_inventory.xlsx`.
4. Validate in mock mode, then run live.

Sample files are provided: `Sigma_Infosystem_inventory.xlsx` (101 servers),
`Focus_Technologies_inventory.xlsx` (156 servers) and the bundled
`greentech_default_inventory.xlsx` (488 workloads).

---

## 15. Quality, governance and trust

| Control | What it does |
|---|---|
| **Schema validation** | Every agent output must match a typed contract or it is rejected |
| **Structured outputs** | Live model replies are constrained to the exact schema |
| **Human-in-the-loop (HITL)** | Low-confidence or inconsistent results are queued for review |
| **Evaluation gate** | Domain metrics with thresholds; a run that fails is flagged |
| **Deterministic post-processing** | Totals, distributions and wave sequencing are recomputed in code, not trusted from the model |
| **PII masking** | Personal and sensitive data masked before any external call |
| **Injection defence** | Malicious instructions in inventory cells are neutralised |
| **Spend cap** | Live runs cannot exceed a configured budget |
| **Auditability** | Every figure is traceable to input; the workbook states its assumptions |

**Data protection note:** in live mode, inventory data (after PII masking) is
sent to the model provider's API. Client agreements must allow this; the
platform can run fully offline in mock mode.

---

## 16. Current limitations

The current release is a working reference implementation, not yet a
commercial product.

| Area | Limitation |
|---|---|
| Data input | Column values must follow the template vocabulary; automatic translation of raw wording is written but not enabled |
| Derived fields | OS/DB end-of-support and complexity are not derived automatically when missing |
| Discovery | File upload only; no direct connectors to discovery tools or CMDBs |
| Right-sizing | Live runs can downsize low-utilisation critical production servers; the protection rule must be enforced (flagged by the evaluation gate) |
| 7R consistency | Live consistency across workload groups is below target; rubric rules need tightening |
| Mock mode | Rule-based; ignores utilisation; narrative is generic |
| Architecture | Landing zone and target architecture are not generated |
| Network, licensing | Not assessed in depth |
| Security and identity | Single demo login; no multi-tenancy, SSO or role-based access |
| Pricing | Static rate card, not live AWS pricing |

---

## 17. Roadmap: from tool to product to SaaS

### 17.1 Near term: harden the core

- Enable automatic translation of raw inventory wording and derivation of
  end-of-support status and complexity.
- Enforce the critical-workload protection rule in prompts and code; tighten
  the 7R rubric.
- Use utilisation in mock-mode sizing.
- Live AWS pricing (AWS Price List API), Savings Plans and Reserved Instance
  modelling.

### 17.2 Product: configurable to each company's guidelines

- **Policy packs:** each consulting firm or enterprise defines its own 7R
  rules, sizing policies, approved instance families, protection rules and
  cost assumptions as configuration, not code.
- **Compliance packs:** DPDP Act, RBI and SEBI guidelines, PCI DSS, ISO 27001,
  HIPAA, with controls mapped to gaps and target architecture.
- **Discovery connectors:** AWS Application Discovery Service, Migration
  Evaluator, RVTools, vCenter, ServiceNow CMDB.
- **Target architecture generator:** AWS Organizations and OU design, landing
  zone account structure, network topology and security baseline from the
  assessment and NFRs, exported as diagrams and infrastructure-as-code
  (Control Tower, Terraform, CDK).
- **Well-Architected scoring** per pillar.
- **Programme planning:** multi-year roadmap, Gantt export, resourcing and
  budget phasing.
- **Workshop module:** NFR, KRA/KPI and CAF questionnaires captured in the app
  and fed to the agents.
- **Multi-cloud:** Azure and Google Cloud target mappings.

### 17.3 SaaS

| Capability | Description |
|---|---|
| Multi-tenancy | Isolated data and memory per customer organisation |
| Identity | SSO (SAML/OIDC), MFA, role-based access (consultant, reviewer, client viewer) |
| Collaboration | Review and approval workflow, comments, versioned assessments |
| Data residency | Regional hosting (e.g. India) and bring-your-own-model-account options |
| Commercials | Per-assessment, per-workload or subscription pricing; partner white-labelling |
| Operations | SLA-backed hosting on AWS (EKS), monitoring, audit logs |
| Marketplace | Listing on AWS Marketplace for partners and enterprises |

---

## 18. Glossary

| Term | Meaning |
|---|---|
| **MRA** | Migration Readiness Assessment: the assess phase of a cloud migration |
| **MAP** | AWS Migration Acceleration Program |
| **CAF** | AWS Cloud Adoption Framework (six perspectives) |
| **Well-Architected** | AWS framework of six pillars for good cloud architecture |
| **7Rs** | Rehost, Relocate, Replatform, Refactor, Repurchase, Retire, Retain |
| **TCO** | Total Cost of Ownership |
| **Landing zone** | Pre-configured, secure multi-account AWS environment |
| **AWS Organizations** | Service for managing multiple AWS accounts with policies |
| **OU / SCP** | Organisational unit / service control policy in AWS Organizations |
| **Wave** | A group of workloads migrated together |
| **Move group** | Workloads that must migrate together because of tight dependencies |
| **NFR** | Non-functional requirement (availability, performance, security, …) |
| **RTO / RPO** | Recovery time objective / recovery point objective |
| **KRA / KPI** | Key result area / key performance indicator |
| **EOS / EOL** | End of support / end of life of a product version |
| **P95** | 95th-percentile utilisation over the measurement period |
| **HITL** | Human in the loop: items routed to a person for review |
| **CCoE** | Cloud Centre of Excellence |
| **MGN / DMS** | AWS Application Migration Service / Database Migration Service |
| **Mock mode** | Running the platform with built-in rules instead of an AI model |
| **Live mode** | Running the platform with Claude models via the Anthropic API |

---

*GSaralCloud. This guide describes a reference implementation; capabilities
marked as roadmap are planned, not available.*
