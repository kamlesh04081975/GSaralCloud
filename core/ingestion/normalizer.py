"""
core/ingestion/normalizer.py
----------------------------
Turns an uploaded discovery export into canonical Workload records.

Real discovery exports never match a schema exactly. RVTools, AWS ADS,
Migration Evaluator, Lansweeper, and hand-maintained CMDB extracts all use
different column names for the same field, and the GreenTech POC workbook
puts a two-row header on the inventory sheet. The normaliser therefore does
fuzzy column resolution against an alias table rather than demanding exact
headers, and reports what it could not resolve instead of failing silently.
"""

from __future__ import annotations

import io
import logging
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from mra.schemas.base import ValidationResult

logger = logging.getLogger(__name__)


# Canonical field -> accepted source aliases (lowercased, non-alnum stripped).
ALIASES: Dict[str, List[str]] = {
    "workload_id": ["workloadid", "id", "serverid", "vmid", "assetid", "hostname", "servername"],
    "application_name": ["applicationname", "appname", "application", "servername", "vmname", "name"],
    "department": ["department", "businessunit", "bu", "owner", "costcenter"],
    "environment": ["environment", "env", "envtype", "stage"],
    "app_tier": ["apptier", "tier", "tierrole", "serverrole", "layer", "role", "function"],
    "onprem_vcpu": ["onpremvcpu", "vcpu", "cpu", "cpus", "cores", "corecount", "numcpu", "vcpus"],
    "onprem_ram_gb": ["onpremramgb", "ramgb", "memorygb", "memory", "ram", "memorymib", "memsizegb"],
    "onprem_storage_gb": ["onpremstoragegb", "provisionedstoragegb", "allocatedstoragegb",
                          "totalstoragegb", "storagegb", "diskgb", "disksizegb", "provisionedmib",
                          "storage", "disk", "capacitygb"],
    # Raw-inventory extras (discovery-tool or CMDB exports). All optional.
    "used_storage_gb": ["usedstoragegb", "useddiskgb", "storageusedgb", "consumedstoragegb",
                        "usedstorage", "inusegb"],
    "cpu_avg_pct": ["cpuavg", "cpuavgpct", "avgcpu", "avgcpupct", "cpuaverage", "cpuutilavg"],
    "cpu_p95_pct": ["cpup95", "cpup95pct", "p95cpu", "cpupeak", "peakcpu", "cpumax", "maxcpu"],
    "mem_p95_pct": ["memp95", "memp95pct", "memoryp95", "rampeak", "p95mem", "mempeak",
                    "peakmemory", "memmax", "maxmemory"],
    "peak_iops": ["peakiops", "iops", "maxiops"],
    "platform": ["platform", "hypervisor", "virtualisation", "virtualization", "hosttype"],
    "hostname": ["hostname", "servername", "vmname", "fqdn"],
    "os_family": ["osfamily", "ostype"],
    "middleware": ["middlewareruntime", "middleware", "runtime", "appserver"],
    "db_server": ["dbserver", "isdbserver", "databaseserver"],
    "rto": ["rto", "recoverytimeobjective"],
    "rpo": ["rpo", "recoverypointobjective"],
    "hw_age_years": ["hwageyrs", "hwage", "hardwareage", "serverage", "ageyears"],
    "move_group": ["movegroup", "applicationgroup", "appgroup", "migrationgroup"],
    "data_centre": ["datacentre", "datacenter", "dc", "site", "location"],
    "downstream_dependencies": ["dependentsdownstream", "dependents", "downstream",
                                "downstreamdependencies", "usedby"],
    "onprem_os": ["onpremos", "os", "operatingsystem", "osname", "guestos", "platform"],
    "os_eos_status": ["oseosstatus", "oseos", "oseol", "osstatus", "ossupportstatus"],
    "database": ["database", "db", "dbengine", "databaseengine", "dbtype"],
    "db_eos_status": ["dbeosstatus", "dbeos", "dbeol", "dbstatus"],
    "upstream_dependencies": ["upstreamdependencies", "dependsonupstream", "dependencies",
                              "dependson", "upstream", "connectedto"],
    "business_criticality": ["businesscriticality", "criticality", "importance", "priority",
                             "businessimpact"],
    "complexity": ["complexity", "migrationcomplexity", "difficulty"],
    "shared_data_gb": ["shareddatagbefs", "shareddatagb", "shareddata", "nasgb", "efsgb"],
    "static_data_gb": ["staticdatagbs3", "staticdatagb", "staticdata", "s3gb"],
    # Ground truth, used only by the evaluation harness.
    "gt_strategy": ["migrationstrategy7r", "migrationstrategy", "strategy", "7rstrategy", "rtype"],
    "gt_dependency_tier": ["dependencytier", "deptier", "tierlevel"],
    "gt_instance_type": ["awsinstancetype", "targetinstance", "recommendedinstance"],
    "gt_aws_monthly_cost": ["awsmonthlycost", "awsmonthlycostusd", "awsmonthly"],
    "gt_wave": ["wave", "waveno", "wavenumber", "wavenum"],
    "notes": ["notes", "comment", "comments", "remarks", "description"],
}

NUMERIC_FIELDS = {
    "onprem_vcpu", "onprem_ram_gb", "onprem_storage_gb",
    "shared_data_gb", "static_data_gb", "gt_aws_monthly_cost", "gt_wave",
    "used_storage_gb", "cpu_avg_pct", "cpu_p95_pct", "mem_p95_pct", "peak_iops",
    "hw_age_years",
}

PCT_FIELDS = ("cpu_avg_pct", "cpu_p95_pct", "mem_p95_pct")

EOS_NORMALISE = {
    "end of support": "End of Support", "eos": "End of Support", "eol": "End of Support",
    "end of life": "End of Support", "expired": "End of Support",
    "unsupported": "End of Support", "out of support": "End of Support",
    "near eos": "Near EOS", "nearing eos": "Near EOS", "approaching eos": "Near EOS",
    "near eol": "Near EOS", "extended support": "Near EOS",
    "active": "Active", "supported": "Active", "current": "Active",
    "in support": "Active", "mainstream": "Active",
}


# ── Value vocabularies ────────────────────────────────────────────────
#
# Raw client inventories describe the same thing in many ways ("Prod",
# "PRD", "Live"; "Mission-critical", "Tier 1", "P1"). The agents, planner,
# TCO factors and evaluation work on one canonical vocabulary, so values are
# translated here. The client's original wording is kept in *_raw fields so
# reports and live prompts can still show it.

_ENV_CANON = [
    # (pattern on the lowercased value, canonical value) — first match wins.
    (r"\bdr\b|disaster|recovery|failover", "DR"),
    (r"non[\s_-]*prod|nonprd|lower", "Non-Production"),
    (r"pre[\s_-]*prod|staging|\bstg\b|stage", "Staging"),
    (r"\buat\b|\bqa\b|\bsit\b|test|\btst\b|quality|acceptance|perf", "QA"),
    (r"\bdev|sandbox|\blab\b|\bpoc\b|training|\bbuild\b|\bci\b", "Dev"),
    (r"\bprod|\bprd\b|\blive\b|\bproduction", "Production"),
]

_CRIT_CANON = [
    (r"mission|\bcritical\b|^crit|\btier[\s_-]*[01]\b|^p[01]\b|^1$|very high|highest", "Critical"),
    (r"business[\s_-]*critical|\bhigh\b|\btier[\s_-]*2\b|^p2\b|^2$|important|essential", "High"),
    (r"non[\s_-]*critical|\blow\b|\btier[\s_-]*4\b|^p4\b|^4$|minor|negligible", "Low"),
    (r"operational|\bmedium\b|\bmed\b|moderate|standard|\btier[\s_-]*3\b|^p3\b|^3$|normal", "Medium"),
]

_CX_CANON = [
    (r"\bhigh\b|complex|hard|difficult|\bh\b|very", "High"),
    (r"\blow\b|simple|easy|\bl\b", "Low"),
    (r"\bmedium\b|\bmed\b|moderate|\bm\b", "Medium"),
]


def _canon(value: Any, table: List[Tuple[str, str]]) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip().lower()
    if not s:
        return None
    for pattern, canon in table:
        if re.search(pattern, s):
            return canon
    return None


def canonical_environment(value: Any) -> Optional[str]:
    return _canon(value, _ENV_CANON)


def canonical_criticality(value: Any) -> Optional[str]:
    # "Business-critical" must be tested before the bare "critical" rule.
    s = str(value or "").strip().lower()
    if re.search(r"non[\s_-]*critical|not[\s_-]*critical", s):
        return "Low"
    if re.search(r"business[\s_-]*critical", s):
        return "High"
    return _canon(value, _CRIT_CANON)


def canonical_complexity(value: Any) -> Optional[str]:
    return _canon(value, _CX_CANON)


# ── End-of-support lookup ─────────────────────────────────────────────
#
# Used only when the inventory carries no explicit EOS status column. Dates
# are the vendor's end of standard / extended support for the base release
# (paid extended-security programmes such as Windows ESU, RHEL ELS or Ubuntu
# Pro are not counted as "supported"). Indicative — an explicit EOS column
# in the client file always wins.
#   (regex on lowercased name, end-of-support date)

_OS_EOS = [
    (r"windows\s*server\s*2003", date(2015, 7, 14)),
    (r"windows\s*server\s*2008", date(2020, 1, 14)),
    (r"windows\s*server\s*2012", date(2023, 10, 10)),
    (r"windows\s*server\s*2016", date(2027, 1, 12)),
    (r"windows\s*server\s*2019", date(2029, 1, 9)),
    (r"windows\s*server\s*2022", date(2031, 10, 14)),
    (r"windows\s*server\s*2025", date(2034, 10, 10)),
    (r"(rhel|red\s*hat).*\b5(\.\d+)?\b", date(2017, 3, 31)),
    (r"(rhel|red\s*hat).*\b6(\.\d+)?\b", date(2020, 11, 30)),
    (r"(rhel|red\s*hat).*\b7(\.\d+)?\b", date(2024, 6, 30)),
    (r"(rhel|red\s*hat).*\b8(\.\d+)?\b", date(2029, 5, 31)),
    (r"(rhel|red\s*hat).*\b9(\.\d+)?\b", date(2032, 5, 31)),
    (r"centos.*\b6(\.\d+)?\b", date(2020, 11, 30)),
    (r"centos.*\b7(\.\d+)?\b", date(2024, 6, 30)),
    (r"centos.*\b8(\.\d+)?\b", date(2021, 12, 31)),
    (r"oracle\s*linux.*\b6(\.\d+)?\b", date(2021, 3, 31)),
    (r"oracle\s*linux.*\b7(\.\d+)?\b", date(2024, 12, 31)),
    (r"oracle\s*linux.*\b8(\.\d+)?\b", date(2029, 7, 31)),
    (r"oracle\s*linux.*\b9(\.\d+)?\b", date(2032, 6, 30)),
    (r"ubuntu.*\b14\.04", date(2019, 4, 30)),
    (r"ubuntu.*\b16\.04", date(2021, 4, 30)),
    (r"ubuntu.*\b18\.04", date(2023, 5, 31)),
    (r"ubuntu.*\b20\.04", date(2025, 5, 31)),
    (r"ubuntu.*\b22\.04", date(2027, 4, 30)),
    (r"ubuntu.*\b24\.04", date(2029, 4, 30)),
    (r"(sles|suse).*\b11\b", date(2019, 3, 31)),
    (r"(sles|suse).*\b12\b", date(2024, 10, 31)),
    (r"(sles|suse).*\b15\b", date(2031, 7, 31)),
    (r"debian.*\b(9|stretch)\b", date(2022, 6, 30)),
    (r"debian.*\b(10|buster)\b", date(2024, 6, 30)),
    (r"debian.*\b(11|bullseye)\b", date(2026, 8, 31)),
    (r"debian.*\b(12|bookworm)\b", date(2028, 6, 30)),
    (r"(aix).*\b7\.1\b", date(2023, 4, 30)),
    (r"(ibm\s*i|os/?400|as/?400).*\b7\.[123]\b", date(2023, 9, 30)),
    (r"solaris.*\b10\b", date(2021, 1, 31)),
]

_DB_EOS = [
    (r"sql\s*server\s*2005", date(2016, 4, 12)),
    (r"sql\s*server\s*2008", date(2019, 7, 9)),
    (r"sql\s*server\s*2012", date(2022, 7, 12)),
    (r"sql\s*server\s*2014", date(2024, 7, 9)),
    (r"sql\s*server\s*2016", date(2026, 7, 14)),
    (r"sql\s*server\s*2017", date(2027, 10, 12)),
    (r"sql\s*server\s*2019", date(2030, 1, 8)),
    (r"sql\s*server\s*2022", date(2033, 1, 11)),
    (r"oracle.*\b10g\b", date(2013, 7, 31)),
    (r"oracle.*\b11g\b|oracle.*\b11\.2", date(2020, 12, 31)),
    (r"oracle.*\b12c\b|oracle.*\b12\.[12]", date(2022, 7, 31)),
    (r"oracle.*\b18c\b", date(2021, 6, 30)),
    (r"oracle.*\b19c\b", date(2029, 12, 31)),
    (r"oracle.*\b21c\b", date(2027, 7, 31)),
    (r"mysql.*\b5\.[0-5]\b", date(2018, 12, 31)),
    (r"mysql.*\b5\.6\b", date(2021, 2, 28)),
    (r"mysql.*\b5\.7\b", date(2023, 10, 31)),
    (r"mysql.*\b8\.0\b", date(2026, 4, 30)),
    (r"(postgres|postgresql).*\b9\.\d\b", date(2021, 11, 11)),
    (r"(postgres|postgresql).*\b10\b", date(2022, 11, 10)),
    (r"(postgres|postgresql).*\b11\b", date(2023, 11, 9)),
    (r"(postgres|postgresql).*\b12\b", date(2024, 11, 21)),
    (r"(postgres|postgresql).*\b13\b", date(2025, 11, 13)),
    (r"(postgres|postgresql).*\b14\b", date(2026, 11, 12)),
    (r"(postgres|postgresql).*\b15\b", date(2027, 11, 11)),
    (r"(postgres|postgresql).*\b16\b", date(2028, 11, 9)),
    (r"(postgres|postgresql).*\b17\b", date(2029, 11, 8)),
    (r"mongodb.*\b[34]\.\d\b", date(2024, 2, 29)),
    (r"mongodb.*\b5\.0\b", date(2024, 10, 31)),
    (r"mongodb.*\b6\.0\b", date(2025, 7, 31)),
]

NEAR_EOS_MONTHS = 18


def derive_eos_status(name: Any, table: List[Tuple[str, date]],
                      today: Optional[date] = None) -> Optional[str]:
    """End of Support / Near EOS / Active from a product+version string, or None if unknown."""
    if not name:
        return None
    s = str(name).strip().lower()
    today = today or date.today()
    for pattern, eos in table:
        if re.search(pattern, s):
            if eos < today:
                return "End of Support"
            months_left = (eos.year - today.year) * 12 + (eos.month - today.month)
            return "Near EOS" if months_left <= NEAR_EOS_MONTHS else "Active"
    return None


_LEGACY_MARKERS = re.compile(
    r"monolith|mainframe|ibm\s*i\b|as/?400|\brpg\b|cobol|db2\s*for\s*i|siebel|"
    r"peoplesoft|\bebs\b|e-business|weblogic|tuxedo|citrix|legacy|\.net\s*framework|"
    r"jboss\s*eap\s*[56]|java\s*[67]\b|vb6|powerbuilder|lotus|sap\s*r/?3"
)


def derive_complexity(rec: Dict[str, Any]) -> str:
    """
    Migration complexity from raw signals, used when the inventory has no
    complexity column. Each signal adds one point:
    physical host, database on the server, heavy coupling (>= 3 upstream +
    downstream links), legacy/proprietary stack, large footprint
    (>= 16 vCPU, >= 128 GB RAM or >= 4 TB storage), Critical tier.
    0-1 -> Low, 2-3 -> Medium, 4+ -> High.
    """
    score = 0
    if "physical" in str(rec.get("platform") or "").lower() or "bare" in str(rec.get("platform") or "").lower():
        score += 1
    if rec.get("database") or str(rec.get("db_server") or "").strip().lower() in ("y", "yes", "true", "1"):
        score += 1
    links = len(rec.get("upstream_dependencies") or []) + len(rec.get("downstream_dependencies") or [])
    if links >= 3:
        score += 1
    stack = " ".join(str(rec.get(k) or "") for k in
                     ("middleware", "app_tier", "onprem_os", "database", "application_name")).lower()
    if _LEGACY_MARKERS.search(stack):
        score += 1
    if (float(rec.get("onprem_vcpu") or 0) >= 16 or float(rec.get("onprem_ram_gb") or 0) >= 128
            or float(rec.get("onprem_storage_gb") or 0) >= 4096):
        score += 1
    if rec.get("business_criticality") == "Critical":
        score += 1
    return "Low" if score <= 1 else "Medium" if score <= 3 else "High"


def _split_list(value: Any) -> List[str]:
    if not isinstance(value, str):
        return []
    return [d.strip() for d in re.split(r"[,;|\n]", value)
            if d.strip() and d.strip().lower() not in ("none", "n/a", "na", "-", "nil")]


def _norm(col: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(col).lower())


def _resolve_columns(columns: List[Any]) -> Tuple[Dict[str, str], List[str]]:
    """Map canonical field -> actual column name. Returns (mapping, unresolved)."""
    normalised = {_norm(c): c for c in columns}
    mapping: Dict[str, str] = {}
    # Pass 1: exact alias matches.
    for field, aliases in ALIASES.items():
        for alias in aliases:
            if alias in normalised:
                mapping[field] = normalised[alias]
                break
    # Pass 2: substring fallback for headers like "On-Prem vCPU (count)". A
    # column another field already matched exactly is skipped, so e.g.
    # "Used Storage (GB)" cannot be taken as provisioned storage, nor
    # "Dependents (downstream)" as the upstream dependency list.
    claimed = set(mapping.values())
    for field, aliases in ALIASES.items():
        if field in mapping:
            continue
        for nk, orig in normalised.items():
            if orig in claimed:
                continue
            if any(a in nk for a in aliases if len(a) > 4):
                mapping[field] = orig
                claimed.add(orig)
                break
    unresolved = [f for f in ALIASES if f not in mapping]
    return mapping, unresolved


def _find_header_row(raw: pd.DataFrame, max_scan: int = 6) -> int:
    """
    Locate the real header row.

    The GreenTech workbook uses a merged banner row ("IDENTIFICATION",
    "ON-PREMISES INVENTORY") above the actual column names, so a naive read
    picks up "Unnamed: 1" for most columns. Score each candidate row by how
    many canonical fields it resolves and take the best.
    """
    best_row, best_score = 0, -1
    for i in range(min(max_scan, len(raw))):
        candidate = [str(v) for v in raw.iloc[i].tolist()]
        mapping, _ = _resolve_columns(candidate)
        score = len(mapping)
        if score > best_score:
            best_row, best_score = i, score
    return best_row


class DataNormalizer:
    def __init__(self) -> None:
        self.column_mapping: Dict[str, str] = {}
        self.unresolved: List[str] = []
        self.header_row: int = 0
        self.sheet_used: Optional[str] = None

    # ── Loading ────────────────────────────────────────────────────────

    def load(
        self,
        source: Any,
        sheet_name: Optional[str] = None,
        filename: str = "",
    ) -> pd.DataFrame:
        """Accepts a path, bytes, or a file-like object. Excel or CSV."""
        if isinstance(source, (bytes, bytearray)):
            buf: Any = io.BytesIO(source)
        else:
            buf = source

        is_csv = str(filename).lower().endswith((".csv", ".tsv")) or (
            isinstance(source, str) and source.lower().endswith((".csv", ".tsv"))
        )

        if is_csv:
            raw = pd.read_csv(buf, header=None, dtype=str)
            self.header_row = _find_header_row(raw)
            if hasattr(buf, "seek"):
                buf.seek(0)
            df = pd.read_csv(buf, header=self.header_row)
            self.sheet_used = "csv"
            return df

        xl = pd.ExcelFile(buf)
        # Prefer the requested sheet, then anything that looks like inventory.
        target = None
        if sheet_name and sheet_name in xl.sheet_names:
            target = sheet_name
        else:
            for s in xl.sheet_names:
                sl = s.lower()
                if "inventory" in sl or "workload" in sl or "on-prem" in sl or "onprem" in sl:
                    target = s
                    break
            target = target or xl.sheet_names[0]

        self.sheet_used = target
        raw = pd.read_excel(xl, target, header=None, nrows=8)
        self.header_row = _find_header_row(raw)
        return pd.read_excel(xl, target, header=self.header_row)

    # ── Normalising ────────────────────────────────────────────────────

    def normalise(self, df: pd.DataFrame) -> List[Dict[str, Any]]:
        self.column_mapping, self.unresolved = _resolve_columns(list(df.columns))

        if "workload_id" not in self.column_mapping:
            raise ValueError(
                "Could not identify a workload identifier column. Expected one of: "
                "Workload ID, Server Name, Hostname, VM Name, Asset ID. "
                f"Columns seen: {list(df.columns)[:15]}"
            )

        df = df.dropna(subset=[self.column_mapping["workload_id"]])
        records: List[Dict[str, Any]] = []

        for _, row in df.iterrows():
            rec: Dict[str, Any] = {}
            for field, col in self.column_mapping.items():
                val = row.get(col)
                if pd.isna(val):
                    val = None
                if field in NUMERIC_FIELDS and val is not None:
                    try:
                        val = float(str(val).replace(",", "").replace("$", "").strip())
                    except (ValueError, TypeError):
                        val = None
                elif val is not None:
                    val = str(val).strip()
                rec[field] = val

            # Post-processing
            rec["workload_id"] = str(rec.get("workload_id") or "").strip()
            if not rec["workload_id"]:
                continue

            for f in ("os_eos_status", "db_eos_status"):
                v = rec.get(f)
                if isinstance(v, str):
                    rec[f] = EOS_NORMALISE.get(v.strip().lower(), v.strip())

            deps = rec.get("upstream_dependencies")
            if isinstance(deps, str):
                rec["upstream_dependencies"] = [
                    d.strip() for d in re.split(r"[,;|]", deps) if d.strip() and d.strip().lower() != "none"
                ]
            elif deps is None:
                rec["upstream_dependencies"] = []

            # Also carry the declared tier through if present; the dependency
            # agent uses it as a prior but still recomputes and can override.
            if rec.get("gt_dependency_tier"):
                rec["dependency_tier"] = rec["gt_dependency_tier"]

            for f in ("onprem_vcpu", "onprem_ram_gb", "onprem_storage_gb",
                      "shared_data_gb", "static_data_gb"):
                if rec.get(f) is None:
                    rec[f] = 0.0

            rec.setdefault("business_criticality", "Medium")
            rec.setdefault("complexity", "Medium")
            rec.setdefault("environment", "Production")
            records.append(rec)

        return records

    # ── Validation gate ────────────────────────────────────────────────

    def validate(self, records: List[Dict[str, Any]]) -> ValidationResult:
        """
        Completeness gate. Runs before any agent executes.

        A run with badly incomplete data should stop at the hub rather than
        producing a confident-looking assessment built on nothing.
        """
        required = ["workload_id", "onprem_vcpu", "onprem_ram_gb", "onprem_os"]
        missing: Dict[str, int] = {}
        complete = 0

        for r in records:
            gaps = [
                f for f in required
                if r.get(f) in (None, "", 0) and not (f == "onprem_vcpu" and r.get(f) == 0)
            ]
            gaps = [f for f in required if not r.get(f)]
            if gaps:
                for f in gaps:
                    missing[f] = missing.get(f, 0) + 1
            else:
                complete += 1

        total = len(records)
        pct = round(complete / total * 100, 1) if total else 0.0

        critical: List[str] = []
        warnings: List[str] = []

        if total == 0:
            critical.append("No workload records found in the uploaded file.")
        if pct < 60 and total:
            critical.append(
                f"Only {pct}% of records carry all required fields. "
                "The assessment would be unreliable; correct the source data."
            )
        elif pct < 90 and total:
            warnings.append(
                f"{pct}% record completeness. Agents will flag affected workloads for review."
            )
        if self.unresolved:
            warnings.append(
                "Unmapped optional columns: " + ", ".join(sorted(self.unresolved)[:10])
            )
        if total > 2000:
            warnings.append(f"{total} workloads is a large run; expect longer execution.")

        return ValidationResult(
            valid=not critical,
            total_records=total,
            complete_records=complete,
            completeness_pct=pct,
            missing_fields=missing,
            critical_failures=critical,
            warnings=warnings,
        )

    # ── One-shot convenience ───────────────────────────────────────────

    def ingest(
        self, source: Any, sheet_name: Optional[str] = None, filename: str = ""
    ) -> Tuple[List[Dict[str, Any]], ValidationResult]:
        df = self.load(source, sheet_name=sheet_name, filename=filename)
        records = self.normalise(df)
        return records, self.validate(records)
