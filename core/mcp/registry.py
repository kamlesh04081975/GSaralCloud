"""
core/mcp/registry.py
--------------------
Model Context Protocol tool layer.

Agents do not compute AWS pricing, EOL dates, or instance specifications
from model weights — those are facts, and a model reciting facts from
memory is exactly where migration assessments go wrong. They come from
tools, registered here with MCP-shaped JSON Schema declarations.

The registry is transport-agnostic. It serves tool definitions in MCP
format over the local API (see app/api/routes_mcp.py) so an external MCP
client can consume them, and it executes them in-process for the agents.
Every invocation is logged for the observability dashboard.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class MCPTool:
    name: str
    description: str
    input_schema: Dict[str, Any]
    handler: Callable[..., Any]
    read_only: bool = True

    def to_mcp(self) -> Dict[str, Any]:
        """MCP `tools/list` shape."""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": {"readOnlyHint": self.read_only},
        }


@dataclass
class ToolCallRecord:
    tool: str
    arguments: Dict[str, Any]
    duration_ms: int
    ok: bool
    error: Optional[str] = None
    agent_type: Optional[str] = None


class MCPRegistry:
    def __init__(self) -> None:
        self._tools: Dict[str, MCPTool] = {}
        self.calls: List[ToolCallRecord] = []

    def register(self, tool: MCPTool) -> None:
        self._tools[tool.name] = tool

    def list_tools(self) -> List[Dict[str, Any]]:
        return [t.to_mcp() for t in self._tools.values()]

    def get(self, name: str) -> Optional[MCPTool]:
        return self._tools.get(name)

    def call(self, name: str, arguments: Dict[str, Any], agent_type: str = None) -> Any:
        tool = self._tools.get(name)
        if tool is None:
            raise KeyError(f"MCP tool not registered: {name}")
        t0 = time.monotonic()
        try:
            result = tool.handler(**arguments)
            self.calls.append(
                ToolCallRecord(name, arguments, int((time.monotonic() - t0) * 1000),
                               True, None, agent_type)
            )
            return result
        except Exception as exc:
            self.calls.append(
                ToolCallRecord(name, arguments, int((time.monotonic() - t0) * 1000),
                               False, str(exc), agent_type)
            )
            raise

    def telemetry(self) -> Dict[str, Any]:
        by_tool: Dict[str, Dict[str, Any]] = {}
        for c in self.calls:
            e = by_tool.setdefault(c.tool, {"calls": 0, "errors": 0, "total_ms": 0})
            e["calls"] += 1
            e["total_ms"] += c.duration_ms
            if not c.ok:
                e["errors"] += 1
        for e in by_tool.values():
            e["avg_ms"] = round(e["total_ms"] / e["calls"], 2) if e["calls"] else 0
        return {
            "total_calls": len(self.calls),
            "total_errors": sum(1 for c in self.calls if not c.ok),
            "by_tool": by_tool,
            "registered": list(self._tools.keys()),
        }


# ── Reference data backing the tools ───────────────────────────────────

EC2_CATALOG: Dict[str, Dict[str, Any]] = {
    "t3.small":    {"vcpu": 2, "ram_gb": 2,   "family": "burstable",         "monthly_usd": 15.18},
    "t3.medium":   {"vcpu": 2, "ram_gb": 4,   "family": "burstable",         "monthly_usd": 30.37},
    "t3.large":    {"vcpu": 2, "ram_gb": 8,   "family": "burstable",         "monthly_usd": 60.74},
    "m6i.large":   {"vcpu": 2, "ram_gb": 8,   "family": "general purpose",   "monthly_usd": 70.08},
    "m6i.xlarge":  {"vcpu": 4, "ram_gb": 16,  "family": "general purpose",   "monthly_usd": 140.16},
    "m6i.2xlarge": {"vcpu": 8, "ram_gb": 32,  "family": "general purpose",   "monthly_usd": 280.32},
    "m6i.4xlarge": {"vcpu": 16, "ram_gb": 64, "family": "general purpose",   "monthly_usd": 560.64},
    # 8xlarge/16xlarge close a real gap: without them, any workload needing
    # more than 16 vCPU (roughly 55% of a typical enterprise estate's total
    # compute, by vCPU-weight) had no matching instance and was silently
    # force-collapsed to m6i.4xlarge regardless of how large or how
    # criticality-protected it was. AWS's m6i family prices linearly with
    # size, so these figures extend the existing 4xlarge rate rather than
    # inventing a new one.
    "m6i.8xlarge":  {"vcpu": 32, "ram_gb": 128, "family": "general purpose", "monthly_usd": 1121.28},
    "m6i.16xlarge": {"vcpu": 64, "ram_gb": 256, "family": "general purpose", "monthly_usd": 2242.56},
    "r6i.large":   {"vcpu": 2, "ram_gb": 16,  "family": "memory optimised",  "monthly_usd": 92.42},
    "r6i.2xlarge": {"vcpu": 8, "ram_gb": 64,  "family": "memory optimised",  "monthly_usd": 369.66},
    "r6i.4xlarge": {"vcpu": 16, "ram_gb": 128, "family": "memory optimised", "monthly_usd": 739.32},
    "c6i.2xlarge": {"vcpu": 8, "ram_gb": 16,  "family": "compute optimised", "monthly_usd": 248.20},
    "c6i.4xlarge": {"vcpu": 16, "ram_gb": 32, "family": "compute optimised", "monthly_usd": 496.40},
}

EOL_CATALOG: Dict[str, Dict[str, str]] = {
    "windows server 2012 r2": {"eol": "2023-10-10", "path": "EC2 Windows BYOL or upgrade to 2022"},
    "windows server 2016":    {"eol": "2027-01-12", "path": "EC2 Windows license-included"},
    "windows server 2019":    {"eol": "2029-01-09", "path": "EC2 Windows license-included"},
    "windows server 2022":    {"eol": "2031-10-14", "path": "EC2 Windows license-included"},
    "centos 7":               {"eol": "2024-06-30", "path": "Amazon Linux 2023 or RHEL 8"},
    "rhel 7":                 {"eol": "2024-06-30", "path": "Amazon Linux 2023 or RHEL 8 EC2"},
    "rhel 8":                 {"eol": "2029-05-31", "path": "EC2 RHEL 8 BYOS"},
    "rhel 9":                 {"eol": "2032-05-31", "path": "EC2 RHEL 9 BYOS"},
    "ubuntu 18.04 lts":       {"eol": "2023-04-02", "path": "Upgrade to Ubuntu 22.04 LTS"},
    "ubuntu 20.04 lts":       {"eol": "2025-04-02", "path": "EC2 Ubuntu 20.04 or upgrade to 22.04"},
    "ubuntu 22.04 lts":       {"eol": "2027-04-01", "path": "EC2 Ubuntu 22.04 LTS"},
    "amazon linux 2":         {"eol": "2026-06-30", "path": "Upgrade to Amazon Linux 2023"},
    "oracle 11g":             {"eol": "2023-12-31", "path": "RDS Oracle or Aurora PostgreSQL"},
    "oracle 12c":             {"eol": "2024-07-31", "path": "RDS Oracle or Aurora PostgreSQL"},
    "mysql 5.7":              {"eol": "2023-10-31", "path": "Aurora MySQL 3"},
    "mysql 8.0":              {"eol": "2026-04-30", "path": "Aurora MySQL"},
    "mongodb 4.4":            {"eol": "2024-02-29", "path": "DocumentDB or DynamoDB"},
    "sql server 2014":        {"eol": "2024-07-09", "path": "RDS SQL Server or Babelfish"},
    "sql server 2019":        {"eol": "2030-01-08", "path": "RDS SQL Server"},
    "postgresql 12":          {"eol": "2024-11-14", "path": "Aurora PostgreSQL 15"},
}

MIGRATION_TOOL_MATRIX: Dict[str, Dict[str, str]] = {
    "Rehost":     {"tool": "AWS MGN (Application Migration Service)", "note": "Block-level replication with cutover testing."},
    "Relocate":   {"tool": "VMware Cloud on AWS via HCX",             "note": "vMotion-class relocation with no guest change."},
    "Replatform": {"tool": "AWS DMS + SCT",                           "note": "Schema conversion then full-load plus CDC."},
    "Refactor":   {"tool": "AWS App2Container + ECS Fargate",         "note": "Containerise, then decompose behind API Gateway."},
    "Repurchase": {"tool": "AWS Marketplace / SaaS onboarding",       "note": "Data export, mapping, and vendor-assisted cutover."},
    "Retire":     {"tool": "CMDB decommission workflow",              "note": "Archive to S3 Glacier, then decommission."},
    "Retain":     {"tool": "AWS Direct Connect / Site-to-Site VPN",   "note": "Hybrid connectivity pending a later review."},
}


# ── Tool handlers ──────────────────────────────────────────────────────


def ec2_instance_lookup(instance_type: str) -> Dict[str, Any]:
    spec = EC2_CATALOG.get(instance_type.lower())
    if not spec:
        return {"found": False, "instance_type": instance_type,
                "available": sorted(EC2_CATALOG.keys())}
    return {"found": True, "instance_type": instance_type, **spec}


def ec2_recommend(vcpu: int, ram_gb: float, workload_profile: str = "general") -> Dict[str, Any]:
    """Smallest catalog instance meeting the requirement, biased by profile."""
    prefer = {
        "general": ["m6i", "t3", "r6i", "c6i"],
        "memory": ["r6i", "m6i", "t3"],
        "compute": ["c6i", "m6i", "t3"],
        "burstable": ["t3", "m6i"],
    }.get(workload_profile, ["m6i", "t3", "r6i", "c6i"])

    candidates = [
        (name, s) for name, s in EC2_CATALOG.items()
        if s["vcpu"] >= vcpu and s["ram_gb"] >= ram_gb
    ]
    if not candidates:
        return {"found": False, "reason": "requirement exceeds catalog", "vcpu": vcpu, "ram_gb": ram_gb}

    def rank(item):
        name, s = item
        fam = name.split(".")[0]
        return (prefer.index(fam) if fam in prefer else 99, s["monthly_usd"])

    candidates.sort(key=rank)
    name, spec = candidates[0]
    return {"found": True, "recommended_instance": name, **spec,
            "requested": {"vcpu": vcpu, "ram_gb": ram_gb, "profile": workload_profile}}


def eol_lookup(product: str) -> Dict[str, Any]:
    key = product.strip().lower()
    entry = EOL_CATALOG.get(key)
    if not entry:
        for k, v in EOL_CATALOG.items():
            if k in key or key in k:
                entry = v
                key = k
                break
    if not entry:
        return {"found": False, "product": product}

    eol = date.fromisoformat(entry["eol"])
    today = date.today()
    days = (eol - today).days
    status = "End of Support" if days < 0 else "Near EOS" if days < 400 else "Active"
    return {
        "found": True, "product": key, "eol_date": entry["eol"],
        "days_remaining": days, "status": status,
        "aws_migration_path": entry["path"],
    }


def migration_tool_lookup(strategy: str) -> Dict[str, Any]:
    entry = MIGRATION_TOOL_MATRIX.get(strategy)
    if not entry:
        return {"found": False, "strategy": strategy,
                "available": list(MIGRATION_TOOL_MATRIX.keys())}
    return {"found": True, "strategy": strategy, **entry}


def tco_rate_card(region: str = "ap-south-1") -> Dict[str, Any]:
    """
    The cost basis every TCO calculation must use.

    Centralising the rate card here is deliberate: it stops each agent
    inventing its own assumptions, and it makes the basis auditable when a
    finance committee challenges the model.
    """
    return {
        "region": region,
        "currency": "USD",
        "onprem": {
            "vcpu_month": 42.0,
            "ram_gb_month": 7.0,
            "storage_gb_month": 0.14,
            "basis": "amortised CAPEX over 3-year refresh + power, cooling, DC space, support staff",
        },
        "aws": {
            "vcpu_month": 39.5,
            "ram_gb_month": 6.5,
            "ebs_gp3_gb_month": 0.115,
            "efs_standard_gb_month": 0.30,
            "s3_standard_gb_month": 0.023,
            "basis": "On-Demand list; Savings Plans and MAP credits excluded",
        },
        "environment_utilisation_factor": {
            "Production": 1.0, "DR": 0.93, "Staging": 0.91,
            "QA": 0.77, "Dev": 0.74, "Non-Production": 0.77,
        },
        "note": (
            "Rates are set close to parity between on-premises and AWS on "
            "purpose: the defensible saving in a real migration comes from "
            "right-sizing non-production headroom and paying only for what "
            "lower environments actually use, not from a large built-in "
            "per-unit price gap. A wide gap here would just recreate the "
            "same 'too good to be true' number under a different label."
        ),
    }


def caf_rubric() -> Dict[str, Any]:
    return {
        "framework": "AWS Cloud Adoption Framework v3",
        "scale": "1-5 (1-2 significant gaps, 3 partial readiness, 4-5 strong)",
        "perspectives": [
            {"name": "Business", "assesses": "Sponsorship, business case, ROI clarity"},
            {"name": "People", "assesses": "Cloud skills, org design, change readiness"},
            {"name": "Governance", "assesses": "Portfolio management, risk, compliance"},
            {"name": "Platform", "assesses": "Architecture, provisioning, modernisation path"},
            {"name": "Security", "assesses": "IAM, detection, infrastructure protection"},
            {"name": "Operations", "assesses": "Observability, incident, event management"},
        ],
        "verdicts": {"Ready": ">= 3.5", "Conditionally Ready": "2.5-3.49", "Not Ready": "< 2.5"},
    }


# ── Registry construction ──────────────────────────────────────────────


def build_registry() -> MCPRegistry:
    r = MCPRegistry()

    r.register(MCPTool(
        name="ec2_instance_lookup",
        description="Return vCPU, memory, family, and On-Demand monthly cost for an EC2 instance type.",
        input_schema={
            "type": "object",
            "properties": {"instance_type": {"type": "string", "description": "e.g. m6i.xlarge"}},
            "required": ["instance_type"],
        },
        handler=ec2_instance_lookup,
    ))

    r.register(MCPTool(
        name="ec2_recommend",
        description="Recommend the smallest EC2 instance meeting a vCPU and memory requirement.",
        input_schema={
            "type": "object",
            "properties": {
                "vcpu": {"type": "integer"},
                "ram_gb": {"type": "number"},
                "workload_profile": {
                    "type": "string",
                    "enum": ["general", "memory", "compute", "burstable"],
                },
            },
            "required": ["vcpu", "ram_gb"],
        },
        handler=ec2_recommend,
    ))

    r.register(MCPTool(
        name="eol_lookup",
        description="Return end-of-life date, support status, and AWS migration path for an OS or database version.",
        input_schema={
            "type": "object",
            "properties": {"product": {"type": "string", "description": "e.g. 'RHEL 7', 'Oracle 12c'"}},
            "required": ["product"],
        },
        handler=eol_lookup,
    ))

    r.register(MCPTool(
        name="migration_tool_lookup",
        description="Return the AWS migration tooling and approach for a 7R strategy.",
        input_schema={
            "type": "object",
            "properties": {
                "strategy": {
                    "type": "string",
                    "enum": list(MIGRATION_TOOL_MATRIX.keys()),
                }
            },
            "required": ["strategy"],
        },
        handler=migration_tool_lookup,
    ))

    r.register(MCPTool(
        name="tco_rate_card",
        description="Return the authoritative on-premises and AWS cost basis used for all TCO calculations.",
        input_schema={
            "type": "object",
            "properties": {"region": {"type": "string", "default": "ap-south-1"}},
        },
        handler=tco_rate_card,
    ))

    r.register(MCPTool(
        name="caf_rubric",
        description="Return the AWS Cloud Adoption Framework scoring rubric used by the assessment agent.",
        input_schema={"type": "object", "properties": {}},
        handler=caf_rubric,
    ))

    return r


_REGISTRY: Optional[MCPRegistry] = None


def get_registry() -> MCPRegistry:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = build_registry()
    return _REGISTRY
