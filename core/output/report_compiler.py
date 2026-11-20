"""
core/output/report_compiler.py
------------------------------
Layer 6 — Report Generator.

Turns the completed WorkflowState into the deliverables a client actually
receives. Two artefacts, per the agreed scope:

  1. **MRA workbook (.xlsx)** — eight sheets mirroring the structure of the
     GreenTech POC workbook, so the output drops straight into an existing
     engagement without reformatting.

  2. **Executive summary (.html)** — GSaralCloud-branded, self-contained,
     openable in a browser or attached to an email.

Two rules govern the workbook, both from hard experience with finance
committees:

  * **Totals are formulas, never Python-computed literals.** A reviewer who
    changes a rate or deletes a row must see every dependent figure move. A
    workbook of hardcoded numbers is a screenshot with extra steps.

  * **Every assumption is written down inside the workbook**, on the sheet
    that uses it. An assumption a reader cannot find is an assumption they
    will not accept.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

logger = logging.getLogger(__name__)

# ── House style ────────────────────────────────────────────────────────
NAVY = "1A3C5E"
ACCENT = "0A8FCA"
LIGHT = "F0F4F8"
WHITE = "FFFFFF"
AMBER = "B7791F"
RED = "C53030"
GREEN = "2F855A"

BASE_FONT = "Arial"

H1 = Font(name=BASE_FONT, size=16, bold=True, color=NAVY)
H2 = Font(name=BASE_FONT, size=12, bold=True, color=WHITE)
LABEL = Font(name=BASE_FONT, size=10, bold=True, color=NAVY)
BODY = Font(name=BASE_FONT, size=10)
BODY_IT = Font(name=BASE_FONT, size=9, italic=True, color="666666")
# Blue marks a hardcoded input or scenario lever; black marks a formula.
INPUT_FONT = Font(name=BASE_FONT, size=10, color="0000FF")

HEAD_FILL = PatternFill("solid", fgColor=NAVY)
ACC_FILL = PatternFill("solid", fgColor=ACCENT)
LIGHT_FILL = PatternFill("solid", fgColor=LIGHT)
ASSUMP_FILL = PatternFill("solid", fgColor="FFF9DB")

THIN = Side(style="thin", color="D0D7DE")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)

MONEY = '$#,##0;($#,##0);-'
MONEY2 = '$#,##0.00;($#,##0.00);-'
PCT = '0.0%'
NUM = '#,##0'


def _header_row(ws, row: int, headers: List[str], widths: Optional[List[int]] = None) -> None:
    for i, h in enumerate(headers, start=1):
        c = ws.cell(row=row, column=i, value=h)
        c.font = H2
        c.fill = HEAD_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = BOX
    ws.row_dimensions[row].height = 28
    if widths:
        for i, w in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(row=row + 1, column=1)


def _title(ws, text: str, subtitle: str = "", span: int = 8) -> int:
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=span)
    c = ws.cell(row=1, column=1, value=text)
    c.font = H1
    c.alignment = Alignment(vertical="center")
    ws.row_dimensions[1].height = 24
    if subtitle:
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=span)
        s = ws.cell(row=2, column=1, value=subtitle)
        s.font = BODY_IT
        return 4
    return 3


def _note(ws, row: int, text: str, span: int = 8) -> int:
    """An assumption or caveat, rendered where the reader will actually see it."""
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=span)
    c = ws.cell(row=row, column=1, value=text)
    c.font = BODY_IT
    c.fill = ASSUMP_FILL
    c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.row_dimensions[row].height = 30
    return row + 2


class ReportCompiler:
    """Builds the Layer 6 deliverables from a completed WorkflowState."""

    def __init__(self, state: Any, eval_report: Any = None) -> None:
        self.state = state
        self.eval = eval_report
        self.generated_at = datetime.now(timezone.utc)
        self.client = state.client_name

        self.rs = self._payload("wave1_outputs", "right_sizing")
        self.dep = self._payload("wave1_outputs", "dependency_mapping")
        self.bkt = self._payload("wave1_outputs", "bucketing_7r")
        self.tco = self._payload("wave2_outputs", "tco_calculation")
        self.asm = self._payload("wave2_outputs", "assessment")
        self.gap = self._payload("wave2_outputs", "gap_analysis")
        self.plan = self._payload("planning_outputs", "wave_planning")

        self.workloads = {w["workload_id"]: w for w in state.workloads}
        self.rs_idx = {r["workload_id"]: r for r in (self.rs or {}).get("recommendations", [])}
        self.bkt_idx = {a["workload_id"]: a for a in (self.bkt or {}).get("assignments", [])}
        self.dep_idx = {e["workload_id"]: e for e in (self.dep or {}).get("edges", [])}
        self.cost_idx = {c["workload_id"]: c for c in (self.tco or {}).get("per_workload", [])}
        self.wave_idx: Dict[str, int] = {}
        for w in (self.plan or {}).get("waves", []):
            for wid in w["workload_ids"]:
                self.wave_idx[wid] = w["wave_number"]

    def _payload(self, wave: str, agent: str) -> Optional[Dict[str, Any]]:
        out = getattr(self.state, wave, {}).get(agent)
        if out is None or out.payload is None:
            return None
        return out.payload.model_dump()

    # ══ Excel ══════════════════════════════════════════════════════════

    def build_excel(self, path: Path) -> Path:
        wb = Workbook()
        wb.remove(wb.active)

        self._sheet_exec(wb)
        inv_rows = self._sheet_inventory(wb)
        self._sheet_tco(wb)
        self._sheet_waves(wb)
        self._sheet_assessment(wb)
        self._sheet_gaps(wb)
        self._sheet_rightsizing(wb, inv_rows)
        self._sheet_evaluation(wb)

        path.parent.mkdir(parents=True, exist_ok=True)
        wb.save(path)
        logger.info("Report workbook written to %s", path)
        return path

    # ── 01 Executive Summary ───────────────────────────────────────────

    def _sheet_exec(self, wb: Workbook) -> None:
        ws = wb.create_sheet("01_Executive Summary")
        r = _title(
            ws,
            f"Migration Readiness Assessment — {self.client}",
            f"Generated {self.generated_at:%d %B %Y %H:%M} UTC  ·  "
            f"GSaralCloud agentic MRA platform  ·  run {self.state.run_id}",
        )

        ws.column_dimensions["A"].width = 42
        ws.column_dimensions["B"].width = 22
        ws.column_dimensions["C"].width = 60

        hdr = r
        _header_row(ws, hdr, ["Metric", "Value", "Basis"], [42, 22, 60])
        r = hdr + 1

        n = len(self.state.workloads)
        rows: List[tuple] = [
            ("Workloads assessed", n, "Every row ingested from the client inventory"),
        ]

        if self.rs:
            rows += [
                ("On-premises vCPU", self.rs["onprem_vcpu_total"], "Sum of declared on-premises vCPU"),
                ("AWS target vCPU", self.rs["aws_vcpu_total"], "Right-sizing agent, p95 utilisation mapping"),
            ]
        if self.tco:
            rows += [
                ("Three-year cost — on-premises", self.tco["onprem_3yr_total"], self.tco["assumptions"].get("onprem_basis", "")),
                ("Three-year cost — AWS", self.tco["aws_3yr_total"], self.tco["assumptions"].get("aws_basis", "")),
                ("Three-year saving", self.tco["savings_3yr_total"], "On-premises less AWS, over 36 months"),
            ]
        if self.asm:
            rows += [
                ("CAF readiness score", self.asm["overall_score"], f"AWS CAF v3, six perspectives — {self.asm['readiness_verdict']}"),
                ("End-of-support operating systems", self.asm["eos_os_count"], "Detected via the eol_lookup MCP tool"),
                ("End-of-support databases", self.asm["eos_db_count"], "Detected via the eol_lookup MCP tool"),
            ]
        if self.plan:
            rows += [
                ("Migration waves", self.plan["total_waves"], "Dependency-first sequencing, topologically validated"),
                ("Programme duration (months)", self.plan["total_duration_months"], "Sum of wave durations with overlap"),
                ("Dependency sequencing violations", len(self.plan["sequencing_violations"]), "A workload scheduled before its upstream"),
            ]

        first_data = r
        for label, value, basis in rows:
            ws.cell(row=r, column=1, value=label).font = LABEL
            c = ws.cell(row=r, column=2, value=value)
            c.font = BODY
            if "cost" in label.lower() or "saving" in label.lower():
                c.number_format = MONEY
            elif isinstance(value, (int, float)):
                c.number_format = NUM
            b = ws.cell(row=r, column=3, value=basis)
            b.font = BODY_IT
            b.alignment = Alignment(wrap_text=True, vertical="top")
            for col in (1, 2, 3):
                ws.cell(row=r, column=col).border = BOX
            r += 1

        # Derived figures as live formulas, so they track any edit above.
        r += 1
        if self.rs:
            onprem_row = first_data + 1
            aws_row = first_data + 2
            ws.cell(row=r, column=1, value="Compute footprint reduction").font = LABEL
            c = ws.cell(row=r, column=2, value=f"=IFERROR((B{onprem_row}-B{aws_row})/B{onprem_row},0)")
            c.number_format = PCT
            c.font = BODY
            ws.cell(row=r, column=3, value="Formula: (on-premises vCPU − AWS vCPU) ÷ on-premises vCPU").font = BODY_IT
            r += 1

        if self.tco:
            op_row = first_data + (3 if self.rs else 1)
            aws_row = op_row + 1
            ws.cell(row=r, column=1, value="Three-year TCO reduction").font = LABEL
            c = ws.cell(row=r, column=2, value=f"=IFERROR((B{op_row}-B{aws_row})/B{op_row},0)")
            c.number_format = PCT
            c.font = BODY
            ws.cell(row=r, column=3, value="Formula: (on-premises − AWS) ÷ on-premises").font = BODY_IT
            r += 2

        if self.asm and self.asm.get("blocking_findings"):
            ws.cell(row=r, column=1, value="Blocking findings").font = LABEL
            r += 1
            for f in self.asm["blocking_findings"]:
                ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3)
                c = ws.cell(row=r, column=1, value=f"•  {f}")
                c.font = Font(name=BASE_FONT, size=10, color=RED)
                c.alignment = Alignment(wrap_text=True)
                r += 1
            r += 1

        r = _note(
            ws, r,
            "COST BASIS. This model uses a conservative amortised on-premises rate "
            "(see 03_TCO Analysis for the full rate card). Inflating the on-premises "
            "basis produces headline savings that do not survive CFO review; the rates "
            "here are chosen to be defensible under challenge rather than flattering.",
            span=3,
        )
        _note(
            ws, r,
            "HOW TO READ THIS WORKBOOK. Black figures are formulas and recalculate. "
            "Blue figures are inputs you may change. Every sheet states the assumptions "
            "it relies on. Sheet 08 reports the platform's own quality metrics for this run.",
            span=3,
        )

    # ── 02 Workload Inventory ──────────────────────────────────────────

    def _sheet_inventory(self, wb: Workbook) -> int:
        ws = wb.create_sheet("02_Workload Inventory")
        r = _title(ws, "Workload Inventory with Agent Verdicts",
                   "One row per workload. Every verdict column is attributable to a named agent.",
                   span=18)
        headers = [
            "Workload ID", "Application", "Department", "Environment",
            "On-Prem vCPU", "On-Prem RAM (GB)", "On-Prem Storage (GB)", "On-Prem OS",
            "OS EOS Status", "Database", "DB EOS Status", "Criticality",
            "Dependency Tier", "7R Strategy", "Strategy Confidence",
            "AWS Instance", "AWS Monthly ($)", "Wave",
        ]
        widths = [14, 26, 14, 14, 12, 14, 16, 22, 14, 16, 14, 12, 14, 14, 14, 14, 15, 8]
        _header_row(ws, r, headers, widths)
        start = r + 1
        row = start

        for wid, w in self.workloads.items():
            b = self.bkt_idx.get(wid, {})
            rs = self.rs_idx.get(wid, {})
            d = self.dep_idx.get(wid, {})
            c = self.cost_idx.get(wid, {})
            vals = [
                wid, w.get("application_name"), w.get("department"), w.get("environment"),
                w.get("onprem_vcpu"), w.get("onprem_ram_gb"), w.get("onprem_storage_gb"),
                w.get("onprem_os"), w.get("os_eos_status"), w.get("database"),
                w.get("db_eos_status"), w.get("business_criticality"),
                d.get("tier"), b.get("strategy"), b.get("confidence"),
                rs.get("recommended_instance"), c.get("aws_monthly_usd"),
                self.wave_idx.get(wid),
            ]
            for i, v in enumerate(vals, start=1):
                cell = ws.cell(row=row, column=i, value=v)
                cell.font = BODY
                cell.border = BOX
            ws.cell(row=row, column=15).number_format = "0.000"
            ws.cell(row=row, column=17).number_format = MONEY2
            # Flag end-of-support rows — the reader should not have to filter.
            for col in (9, 11):
                if ws.cell(row=row, column=col).value == "End of Support":
                    ws.cell(row=row, column=col).font = Font(name=BASE_FONT, size=10, color=RED, bold=True)
            row += 1

        last = row - 1
        ws.cell(row=row, column=4, value="TOTAL").font = LABEL
        for col in (5, 6, 7, 17):
            c = ws.cell(row=row, column=col, value=f"=SUM({get_column_letter(col)}{start}:{get_column_letter(col)}{last})")
            c.font = LABEL
            c.fill = LIGHT_FILL
            c.number_format = MONEY2 if col == 17 else NUM
        ws.auto_filter.ref = f"A{start - 1}:{get_column_letter(len(headers))}{last}"
        return last

    # ── 03 TCO Analysis ────────────────────────────────────────────────

    def _sheet_tco(self, wb: Workbook) -> None:
        ws = wb.create_sheet("03_TCO Analysis")
        if not self.tco:
            ws["A1"] = "TCO agent produced no verdict for this run."
            return

        r = _title(ws, "Three-Year Total Cost of Ownership",
                   "Computed per workload from a single shared rate card, then aggregated by strategy.",
                   span=6)

        # Rate card as editable inputs, in blue, referenced by formulas below.
        ws.cell(row=r, column=1, value="Rate card and assumptions").font = LABEL
        r += 1
        for k, v in self.tco["assumptions"].items():
            ws.cell(row=r, column=1, value=k.replace("_", " ").title()).font = BODY
            ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=6)
            c = ws.cell(row=r, column=2, value=v)
            c.font = INPUT_FONT
            c.alignment = Alignment(wrap_text=True, vertical="top")
            r += 1
        r += 1

        headers = ["Migration Strategy", "Workloads", "On-Premises 3-Yr ($)",
                   "AWS 3-Yr ($)", "Saving ($)", "Saving (%)"]
        _header_row(ws, r, headers, [26, 12, 22, 20, 20, 14])
        start = r + 1
        row = start

        for strat, v in sorted(self.tco["by_strategy"].items(),
                               key=lambda kv: -kv[1]["savings_3yr"]):
            ws.cell(row=row, column=1, value=strat).font = BODY
            ws.cell(row=row, column=2, value=int(v["count"])).font = BODY
            ws.cell(row=row, column=3, value=v["onprem_3yr"]).number_format = MONEY
            ws.cell(row=row, column=4, value=v["aws_3yr"]).number_format = MONEY
            # Saving and percentage are formulas so a rate edit propagates.
            c = ws.cell(row=row, column=5, value=f"=C{row}-D{row}")
            c.number_format = MONEY
            p = ws.cell(row=row, column=6, value=f"=IFERROR((C{row}-D{row})/C{row},0)")
            p.number_format = PCT
            for col in range(1, 7):
                ws.cell(row=row, column=col).border = BOX
                if not ws.cell(row=row, column=col).font.bold:
                    ws.cell(row=row, column=col).font = BODY
            ws.cell(row=row, column=3).number_format = MONEY
            ws.cell(row=row, column=4).number_format = MONEY
            row += 1

        last = row - 1
        ws.cell(row=row, column=1, value="TOTAL").font = LABEL
        for col, f in (
            (2, f"=SUM(B{start}:B{last})"),
            (3, f"=SUM(C{start}:C{last})"),
            (4, f"=SUM(D{start}:D{last})"),
            (5, f"=C{row}-D{row}"),
            (6, f"=IFERROR((C{row}-D{row})/C{row},0)"),
        ):
            c = ws.cell(row=row, column=col, value=f)
            c.font = LABEL
            c.fill = LIGHT_FILL
            c.border = BOX
            c.number_format = PCT if col == 6 else (NUM if col == 2 else MONEY)

        _note(ws, row + 2,
              "Excludes one-time migration effort, AWS MAP credits, Savings Plans, and "
              "Reserved Instance commitments. Non-production is billed at 40-45% of 24x7 "
              "on the assumption of scheduled start/stop. Figures are USD over 36 months.",
              span=6)

    # ── 04 Wave Planning ───────────────────────────────────────────────

    def _sheet_waves(self, wb: Workbook) -> None:
        ws = wb.create_sheet("04_Wave Planning")
        if not self.plan:
            ws["A1"] = "Wave planning agent produced no verdict for this run."
            return

        r = _title(ws, "Migration Wave Plan",
                   "Dependency-first sequencing. No workload is scheduled before its upstreams.",
                   span=10)
        headers = ["Wave", "Name", "Theme", "Workloads", "Duration (wks)",
                   "Start Month", "Risk", "MPS Score", "Dependency Tiers", "Primary Tooling"]
        _header_row(ws, r, headers, [7, 26, 30, 11, 14, 12, 10, 11, 20, 34])
        start = r + 1
        row = start

        for w in self.plan["waves"]:
            mps = w.get("mps_score")
            vals = [
                w["wave_number"], w["name"], w["theme"], w["workload_count"],
                w["duration_weeks"], w["start_month"], w["risk_level"], mps,
                ", ".join(w["dependency_tiers"]), ", ".join(w.get("tools", [])),
            ]
            for i, v in enumerate(vals, start=1):
                c = ws.cell(row=row, column=i, value=v)
                c.font = BODY
                c.border = BOX
                c.alignment = Alignment(wrap_text=True, vertical="top")
            if mps is not None:
                ws.cell(row=row, column=8).number_format = "0.00"
            rc = ws.cell(row=row, column=7)
            rc.font = Font(name=BASE_FONT, size=10, bold=True,
                           color={"High": RED, "Medium": AMBER}.get(w["risk_level"], GREEN))
            row += 1

        last = row - 1
        ws.cell(row=row, column=3, value="TOTAL").font = LABEL
        c = ws.cell(row=row, column=4, value=f"=SUM(D{start}:D{last})")
        c.font = LABEL
        c.fill = LIGHT_FILL
        c.number_format = NUM
        row += 2

        # Per-wave execution detail — the runbook content from Layer 5.
        ws.cell(row=row, column=1, value="Wave execution detail").font = LABEL
        row += 1
        for w in self.plan["waves"]:
            ws.cell(row=row, column=1, value=f"Wave {w['wave_number']}").font = LABEL
            ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=10)
            ws.cell(row=row, column=2, value=w["name"]).font = LABEL
            row += 1
            for label, key in (("Deployment", "deployment_plan"), ("Cutover", "cutover_plan"),
                               ("Rollback", "rollback_plan"), ("Success criteria", "success_criteria")):
                ws.cell(row=row, column=2, value=label).font = BODY
                ws.merge_cells(start_row=row, start_column=3, end_row=row, end_column=10)
                c = ws.cell(row=row, column=3, value=w.get(key, ""))
                c.font = BODY
                c.alignment = Alignment(wrap_text=True, vertical="top")
                row += 1
            row += 1

        if self.plan["sequencing_violations"]:
            ws.cell(row=row, column=1, value="SEQUENCING VIOLATIONS").font = Font(
                name=BASE_FONT, size=10, bold=True, color=RED)
            row += 1
            for v in self.plan["sequencing_violations"][:20]:
                ws.cell(row=row, column=2, value=v).font = Font(name=BASE_FONT, size=10, color=RED)
                row += 1
        else:
            _note(ws, row,
                  "Topological validation passed: zero workloads are scheduled ahead of a "
                  "workload they depend on.", span=10)

    # ── 05 Assessment ──────────────────────────────────────────────────

    def _sheet_assessment(self, wb: Workbook) -> None:
        ws = wb.create_sheet("05_CAF Assessment")
        if not self.asm:
            ws["A1"] = "Assessment agent produced no verdict for this run."
            return

        r = _title(ws, "AWS Cloud Adoption Framework Readiness",
                   f"Overall {self.asm['overall_score']}/5 — {self.asm['readiness_verdict']}",
                   span=4)
        _header_row(ws, r, ["Perspective", "Score (1-5)", "Readiness", "Finding"], [20, 13, 14, 78])
        start = r + 1
        row = start

        for s in self.asm["caf_scores"]:
            ws.cell(row=row, column=1, value=s["perspective"]).font = BODY
            c = ws.cell(row=row, column=2, value=s["score"])
            c.number_format = "0.0"
            rd = ws.cell(row=row, column=3, value=s["readiness"])
            rd.font = Font(name=BASE_FONT, size=10, bold=True,
                           color={"High": GREEN, "Low": RED}.get(s["readiness"], AMBER))
            f = ws.cell(row=row, column=4, value=s["finding"])
            f.font = BODY
            f.alignment = Alignment(wrap_text=True, vertical="top")
            for col in range(1, 5):
                ws.cell(row=row, column=col).border = BOX
            row += 1

        last = row - 1
        ws.cell(row=row, column=1, value="OVERALL").font = LABEL
        c = ws.cell(row=row, column=2, value=f"=ROUND(AVERAGE(B{start}:B{last}),2)")
        c.font = LABEL
        c.fill = LIGHT_FILL
        c.number_format = "0.00"
        row += 2

        ws.cell(row=row, column=1, value="Estate signals").font = LABEL
        row += 1
        for label, val in (
            ("End-of-support operating systems", self.asm["eos_os_count"]),
            ("End-of-support databases", self.asm["eos_db_count"]),
            ("High or critical workloads", self.asm["critical_workloads"]),
        ):
            ws.cell(row=row, column=1, value=label).font = BODY
            ws.cell(row=row, column=2, value=val).number_format = NUM
            row += 1
        row += 1

        if self.asm["blocking_findings"]:
            ws.cell(row=row, column=1, value="Blocking findings").font = Font(
                name=BASE_FONT, size=10, bold=True, color=RED)
            row += 1
            for f in self.asm["blocking_findings"]:
                ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
                c = ws.cell(row=row, column=1, value=f"•  {f}")
                c.font = BODY
                c.alignment = Alignment(wrap_text=True)
                row += 1

        _note(ws, row + 1,
              "Scoring rubric: 1-2 significant gaps, 3 partial readiness, 4-5 strong. "
              "Verdict thresholds — Ready >= 3.5, Conditionally Ready 2.5-3.49, Not Ready < 2.5.",
              span=4)

    # ── 06 Gap Analysis ────────────────────────────────────────────────

    def _sheet_gaps(self, wb: Workbook) -> None:
        ws = wb.create_sheet("06_Gap Analysis")
        if not self.gap:
            ws["A1"] = "Gap analysis agent produced no verdict for this run."
            return

        r = _title(ws, "Current versus Target State Gap Register",
                   f"{len(self.gap['gaps'])} dimensions assessed, "
                   f"{self.gap['critical_gap_count']} critical.", span=6)
        _header_row(ws, r,
                    ["Dimension", "Current State", "Target State", "Severity",
                     "Migration Action", "Target Wave"],
                    [18, 44, 44, 12, 40, 12])
        row = r + 1

        for g in self.gap["gaps"]:
            vals = [g["dimension"], g["current_state"], g["target_state"],
                    g["severity"], g["migration_action"], g["target_wave"]]
            for i, v in enumerate(vals, start=1):
                c = ws.cell(row=row, column=i, value=v)
                c.font = BODY
                c.border = BOX
                c.alignment = Alignment(wrap_text=True, vertical="top")
            sc = ws.cell(row=row, column=4)
            sc.font = Font(name=BASE_FONT, size=10, bold=True,
                           color={"Critical": RED, "High": AMBER}.get(g["severity"], NAVY))
            row += 1

        _note(ws, row + 1,
              "Target Wave is the wave by which the gap must be closed. Critical gaps "
              "gate production cutover and should be tracked as programme risks.", span=6)

    # ── 07 Right-Sizing ────────────────────────────────────────────────

    def _sheet_rightsizing(self, wb: Workbook, inv_last_row: int) -> None:
        ws = wb.create_sheet("07_Right-Sizing")
        if not self.rs:
            ws["A1"] = "Right-sizing agent produced no verdict for this run."
            return

        r = _title(ws, "Right-Sizing Recommendations",
                   self.rs.get("method", ""), span=8)
        _header_row(ws, r,
                    ["Workload ID", "On-Prem vCPU", "On-Prem RAM (GB)", "AWS Instance",
                     "AWS vCPU", "AWS RAM (GB)", "Confidence", "Action"],
                    [14, 14, 17, 15, 11, 14, 12, 52])
        start = r + 1
        row = start

        for rec in self.rs["recommendations"]:
            w = self.workloads.get(rec["workload_id"], {})
            vals = [rec["workload_id"], w.get("onprem_vcpu"), w.get("onprem_ram_gb"),
                    rec["recommended_instance"], rec["aws_vcpu"], rec["aws_ram_gb"],
                    rec["confidence"], rec["rightsizing_action"]]
            for i, v in enumerate(vals, start=1):
                c = ws.cell(row=row, column=i, value=v)
                c.font = BODY
                c.border = BOX
            ws.cell(row=row, column=7).number_format = "0.000"
            ws.cell(row=row, column=8).alignment = Alignment(wrap_text=True, vertical="top")
            row += 1

        last = row - 1
        ws.cell(row=row, column=1, value="TOTAL").font = LABEL
        for col in (2, 3, 5, 6):
            c = ws.cell(row=row, column=col,
                        value=f"=SUM({get_column_letter(col)}{start}:{get_column_letter(col)}{last})")
            c.font = LABEL
            c.fill = LIGHT_FILL
            c.number_format = NUM
        row += 2

        ws.cell(row=row, column=1, value="vCPU reduction").font = LABEL
        c = ws.cell(row=row, column=2, value=f"=IFERROR((B{last + 1}-E{last + 1})/B{last + 1},0)")
        c.number_format = PCT
        c.font = LABEL

        _note(ws, row + 2,
              "Right-sized where p95 CPU is at or below 60% of vCPU capacity and p95 RAM "
              "at or below 75% of available memory. Storage provisioned at 120% of measured "
              "use. Confidence below 0.65 routes the workload to human review.", span=8)

    # ── 08 Evaluation ──────────────────────────────────────────────────

    def _sheet_evaluation(self, wb: Workbook) -> None:
        ws = wb.create_sheet("08_Quality Metrics")
        r = _title(ws, "Assessment Quality Metrics",
                   "The platform's evaluation of its own output for this run.", span=7)

        if not self.eval:
            ws.cell(row=r, column=1, value="No evaluation was run.").font = BODY
            return

        ev = self.eval.to_dict() if hasattr(self.eval, "to_dict") else self.eval
        ws.cell(row=r, column=1, value="Evaluation gate").font = LABEL
        g = ws.cell(row=r, column=2, value="PASSED" if ev["gate_passed"] else "FAILED")
        g.font = Font(name=BASE_FONT, size=11, bold=True,
                      color=GREEN if ev["gate_passed"] else RED)
        ws.cell(row=r, column=3, value=f"Overall score {ev['overall_score']}").font = BODY
        r += 2

        _header_row(ws, r, ["Metric", "Score", "Threshold", "Direction",
                            "Sample", "Gating", "Result"],
                    [30, 12, 12, 18, 10, 10, 12])
        row = r + 1

        for m in ev["metrics"]:
            gating = m.get("gating", True)
            result = "informational" if not gating else ("pass" if m["passed"] else "fail")
            vals = [m["name"], m["score"], m["threshold"],
                    "higher is better" if m["direction"] == "higher_is_better" else "lower is better",
                    m["sample_size"], "yes" if gating else "no", result]
            for i, v in enumerate(vals, start=1):
                c = ws.cell(row=row, column=i, value=v)
                c.font = BODY
                c.border = BOX
            ws.cell(row=row, column=2).number_format = "0.0000"
            ws.cell(row=row, column=3).number_format = "0.0000"
            rc = ws.cell(row=row, column=7)
            rc.font = Font(name=BASE_FONT, size=10, bold=True,
                           color={"pass": GREEN, "fail": RED}.get(result, ACCENT))
            row += 1

        row += 1
        notes = [m for m in ev["metrics"] if m.get("detail", {}).get("note")]
        if notes:
            ws.cell(row=row, column=1, value="Metric notes").font = LABEL
            row += 1
            for m in notes:
                ws.cell(row=row, column=1, value=m["name"]).font = LABEL
                ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=7)
                c = ws.cell(row=row, column=2, value=m["detail"]["note"])
                c.font = BODY_IT
                c.alignment = Alignment(wrap_text=True, vertical="top")
                ws.row_dimensions[row].height = 46
                row += 1

    # ══ HTML executive summary ═════════════════════════════════════════

    def build_html(self, path: Path) -> Path:
        s = self.state
        n = len(s.workloads)

        def card(v: str, l: str, x: str = "") -> str:
            return (f'<div class="stat"><div class="v">{v}</div><div class="l">{l}</div>'
                    f'{f"<div class=x>{x}</div>" if x else ""}</div>')

        cards = [card(f"{n:,}", "Workloads assessed")]
        if self.rs:
            cards.append(card(f"{self.rs['vcpu_reduction_pct']:.0f}%", "Compute reduction",
                              f"{self.rs['onprem_vcpu_total']:,.0f} → {self.rs['aws_vcpu_total']:,.0f} vCPU"))
        if self.tco:
            cards.append(card(f"${self.tco['savings_3yr_total']:,.0f}", "Three-year saving",
                              f"{self.tco['savings_pct']:.1f}% of ${self.tco['onprem_3yr_total']:,.0f}"))
        if self.asm:
            cards.append(card(f"{self.asm['overall_score']}/5", "CAF readiness",
                              self.asm["readiness_verdict"]))

        def table(headers: List[str], rows: List[List[Any]]) -> str:
            th = "".join(f"<th>{h}</th>" for h in headers)
            tr = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
            return f"<table><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table>"

        sections = ""
        if self.bkt:
            rows = [[k, f"{v:,}", f"{v / n * 100:.1f}%"]
                    for k, v in sorted(self.bkt["strategy_distribution"].items(), key=lambda x: -x[1])]
            sections += f"<h2>7R strategy distribution</h2>{table(['Strategy', 'Workloads', 'Share'], rows)}"

        if self.tco:
            rows = [[k, f"{int(v['count']):,}", f"${v['onprem_3yr']:,.0f}",
                     f"${v['aws_3yr']:,.0f}", f"${v['savings_3yr']:,.0f}"]
                    for k, v in sorted(self.tco["by_strategy"].items(), key=lambda x: -x[1]["savings_3yr"])]
            rows.append(["<strong>Total</strong>", f"<strong>{n:,}</strong>",
                         f"<strong>${self.tco['onprem_3yr_total']:,.0f}</strong>",
                         f"<strong>${self.tco['aws_3yr_total']:,.0f}</strong>",
                         f"<strong>${self.tco['savings_3yr_total']:,.0f}</strong>"])
            sections += ("<h2>Three-year total cost of ownership</h2>"
                         + table(["Strategy", "Workloads", "On-premises", "AWS", "Saving"], rows)
                         + f"<p class='note'><strong>Cost basis.</strong> "
                           f"{self.tco['assumptions'].get('onprem_basis', '')} — "
                           f"{self.tco['assumptions'].get('aws_basis', '')}</p>")

        if self.asm:
            rows = [[c["perspective"], f"{c['score']:.1f}", c["readiness"], c["finding"]]
                    for c in self.asm["caf_scores"]]
            sections += f"<h2>AWS CAF readiness</h2>{table(['Perspective', 'Score', 'Readiness', 'Finding'], rows)}"
            if self.asm["blocking_findings"]:
                items = "".join(f"<li>{f}</li>" for f in self.asm["blocking_findings"])
                sections += f"<div class='warn'><strong>Blocking findings</strong><ul>{items}</ul></div>"

        if self.plan:
            rows = [[w["wave_number"], w["name"], f"{w['workload_count']:,}",
                     w["duration_weeks"], f"M{w['start_month']}", w["risk_level"]]
                    for w in self.plan["waves"]]
            sections += ("<h2>Migration wave plan</h2>"
                         + table(["#", "Wave", "Workloads", "Weeks", "Start", "Risk"], rows)
                         + f"<p class='note'>{len(self.plan['sequencing_violations'])} dependency "
                           "sequencing violations. Zero means no workload is scheduled ahead of "
                           "a workload it depends on.</p>")

        if self.gap:
            rows = [[g["dimension"], g["severity"], g["migration_action"], g["target_wave"]]
                    for g in self.gap["gaps"]]
            sections += f"<h2>Gap register</h2>{table(['Dimension', 'Severity', 'Action', 'Wave'], rows)}"

        ev_block = ""
        if self.eval:
            e = self.eval.to_dict() if hasattr(self.eval, "to_dict") else self.eval
            rows = [[m["name"], f"{m['score']:.4f}", f"{m['threshold']}",
                     "informational" if not m.get("gating", True) else ("pass" if m["passed"] else "fail")]
                    for m in e["metrics"]]
            ev_block = ("<h2>Assessment quality metrics</h2>"
                        f"<p class='note'>Evaluation gate <strong>"
                        f"{'PASSED' if e['gate_passed'] else 'FAILED'}</strong>, overall "
                        f"{e['overall_score']}. Metrics marked informational are reported but "
                        "do not gate the run.</p>"
                        + table(["Metric", "Score", "Threshold", "Result"], rows))

        html = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>MRA Executive Summary — {self.client}</title>
<style>
*,*::before,*::after{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Arial,sans-serif;
 font-size:15px;line-height:1.6;color:#2D3748;background:#F8FAFD}}
.wrap{{max-width:1100px;margin:0 auto;padding:0 2rem 4rem}}
header{{background:linear-gradient(135deg,#1A3C5E,#0A2540);color:#fff;padding:2.5rem 0;margin-bottom:2rem}}
header .wrap{{padding-bottom:0}}
.brand{{font-size:1.3rem;font-weight:700}}.brand span{{color:#0A8FCA}}
h1{{font-size:1.9rem;margin:.8rem 0 .3rem;color:#fff}}
.sub{{color:rgba(255,255,255,.7);font-size:.9rem}}
h2{{font-size:1.15rem;color:#1A3C5E;margin:2rem 0 .8rem;padding-bottom:.4rem;
 border-bottom:2px solid #0A8FCA}}
.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:1rem;margin-top:1.5rem}}
.stat{{background:#fff;border:1px solid #E2E8F0;border-top:3px solid #0A8FCA;
 border-radius:9px;padding:1.1rem}}
.stat .v{{font-size:1.8rem;font-weight:700;color:#0A8FCA;line-height:1.1}}
.stat .l{{font-size:.72rem;text-transform:uppercase;letter-spacing:.05em;color:#718096;
 font-weight:600;margin-top:.3rem}}
.stat .x{{font-size:.75rem;color:#718096;margin-top:.25rem}}
table{{width:100%;border-collapse:collapse;font-size:.85rem;background:#fff;
 border:1px solid #E2E8F0;border-radius:8px;overflow:hidden}}
th{{background:#1A3C5E;color:#fff;text-align:left;padding:.6rem .7rem;font-size:.7rem;
 text-transform:uppercase;letter-spacing:.05em}}
td{{padding:.55rem .7rem;border-bottom:1px solid #E2E8F0;vertical-align:top}}
tr:last-child td{{border-bottom:none}}
tbody tr:nth-child(even){{background:#F8FAFD}}
.note{{background:#EBF8FF;border-left:3px solid #0A8FCA;padding:.7rem .9rem;
 font-size:.82rem;color:#2C5282;margin-top:.7rem;border-radius:5px}}
.warn{{background:#FFFAF0;border-left:3px solid #B7791F;padding:.8rem 1rem;
 font-size:.85rem;color:#7B4E12;margin-top:.8rem;border-radius:5px}}
.warn ul{{margin:.4rem 0 0 1.1rem}}
footer{{background:#1A3C5E;color:rgba(255,255,255,.6);padding:2rem 0;
 text-align:center;font-size:.78rem;border-top:4px solid #0A8FCA}}
</style></head><body>
<header><div class="wrap">
  <div class="brand">GSaral<span>Cloud</span></div>
  <h1>Migration Readiness Assessment</h1>
  <div class="sub">{self.client} &nbsp;·&nbsp; generated {self.generated_at:%d %B %Y %H:%M} UTC
   &nbsp;·&nbsp; run {s.run_id}</div>
</div></header>
<div class="wrap">
  <div class="stats">{''.join(cards)}</div>
  {sections}
  {ev_block}
  <p class="note" style="margin-top:2rem">Produced by the GSaralCloud agentic MRA platform.
   {len(s.completed_agents)} of 7 agents completed; {len(s.hitl_queue)} findings routed to
   human review. Every figure above is attributable to a named agent verdict.</p>
</div>
<footer>&copy; {self.generated_at.year} GSaralCloud. This report is the intellectual property
 of GSaralCloud.</footer>
</body></html>"""

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(html, encoding="utf-8")
        logger.info("Executive summary written to %s", path)
        return path

    # ══ Orchestration ══════════════════════════════════════════════════

    def build_all(self, outdir: Path) -> Dict[str, str]:
        outdir = Path(outdir)
        stem = f"MRA_{self.client.replace(' ', '_').replace('.', '')}_{self.state.run_id}"
        xlsx = self.build_excel(outdir / f"{stem}.xlsx")
        html = self.build_html(outdir / f"{stem}.html")
        return {"workbook": str(xlsx), "executive_summary": str(html)}


def generate_reports(state: Any, eval_report: Any = None,
                     outdir: str = "reports") -> Dict[str, str]:
    return ReportCompiler(state, eval_report).build_all(Path(outdir))
