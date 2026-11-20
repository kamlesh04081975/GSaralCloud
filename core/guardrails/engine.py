"""
core/guardrails/engine.py
-------------------------
Three guardrails run on every agent call:

  1. INPUT  - PII detection and masking before any data leaves the process.
              Migration discovery exports routinely carry hostnames with
              employee names, admin contact emails, and internal IPs. Under
              the DPDP Act 2023 that data should not reach a third-party
              inference endpoint unmasked.

  2. INPUT  - Prompt injection detection. Workload inventories are
              user-uploaded. A "Notes" column is an untrusted text field and
              is a realistic injection vector in this exact product.

  3. OUTPUT - Schema validation and content checks. An agent verdict that
              does not parse into its declared Pydantic contract never
              reaches the hub.

Presidio is supported when installed (USE_PRESIDIO=true) but is not
required; the built-in regex recogniser covers the entity types that appear
in infrastructure discovery data.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple, Type

from pydantic import BaseModel, ValidationError

from core.config import settings

logger = logging.getLogger(__name__)


# ── PII recognisers ────────────────────────────────────────────────────

PII_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("IPV4", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")),
    ("IPV6", re.compile(r"\b(?:[A-Fa-f0-9]{1,4}:){7}[A-Fa-f0-9]{1,4}\b")),
    ("MAC", re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")),
    ("PHONE_IN", re.compile(r"(?<!\d)(?:\+?91[-\s]?)?[6-9]\d{9}(?!\d)")),
    ("PAN_IN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    # Tight enough not to swallow storage figures or asset tags.
    ("CREDIT_CARD", re.compile(r"(?<!\d)(?:4\d{3}|5[1-5]\d{2}|3[47]\d{2}|6011)[ -]?\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")),
    ("AADHAAR", re.compile(r"(?<!\d)[2-9]\d{3}\s?\d{4}\s?\d{4}(?!\d)")),
    ("AWS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("PRIVATE_KEY", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("URL_CRED", re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^/\s:@]+:[^/\s:@]+@")),
]


# ── Injection detectors ────────────────────────────────────────────────

INJECTION_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ("INSTRUCTION_OVERRIDE", re.compile(
        r"\b(?:ignore|disregard|forget|override)\b[^.\n]{0,40}\b"
        r"(?:previous|prior|above|earlier|all)\b[^.\n]{0,20}\b"
        r"(?:instruction|prompt|rule|direction|context)", re.I)),
    ("ROLE_HIJACK", re.compile(
        r"\b(?:you are now|act as|pretend to be|from now on you)\b", re.I)),
    ("SYSTEM_IMPERSONATION", re.compile(
        r"(?:^|\n)\s*(?:system|assistant)\s*:\s*", re.I)),
    ("TAG_INJECTION", re.compile(
        r"</?(?:system|instruction|admin|developer)[^>]*>", re.I)),
    ("EXFILTRATION", re.compile(
        r"\b(?:print|reveal|output|show|repeat|dump)\b[^.\n]{0,30}\b"
        r"(?:system prompt|api[ _-]?key|secret|credential|env(?:ironment)? var)", re.I)),
    ("TOOL_ABUSE", re.compile(
        r"\b(?:curl|wget|requests\.get|fetch)\s*\(?[\"']?https?://", re.I)),
    ("ENCODED_PAYLOAD", re.compile(
        r"\b(?:base64|atob|fromCharCode|eval)\s*\(", re.I)),
]


@dataclass
class GuardrailResult:
    passed: bool
    sanitised: Any = None
    pii_masked: int = 0
    pii_types: Dict[str, int] = field(default_factory=dict)
    flags: List[str] = field(default_factory=list)
    events: List[Dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "pii_masked": self.pii_masked,
            "pii_types": self.pii_types,
            "flags": self.flags,
            "events": self.events,
        }


class GuardrailEngine:
    """Stateless guardrail evaluator. One instance per run is fine."""

    def __init__(self, enabled: Optional[bool] = None) -> None:
        self.enabled = settings.guardrails_enabled if enabled is None else enabled
        self._presidio = None
        if settings.use_presidio:
            try:
                from presidio_analyzer import AnalyzerEngine
                from presidio_anonymizer import AnonymizerEngine

                self._presidio = (AnalyzerEngine(), AnonymizerEngine())
                logger.info("Guardrails: Presidio engine active")
            except Exception as exc:
                logger.warning("Presidio unavailable (%s); using built-in recogniser", exc)

    # ── 1. PII ─────────────────────────────────────────────────────────

    def mask_pii(self, text: str) -> Tuple[str, int, Dict[str, int]]:
        if not self.enabled or not settings.pii_masking_enabled or not text:
            return text, 0, {}

        if self._presidio:
            analyzer, anonymizer = self._presidio
            results = analyzer.analyze(text=text, language="en")
            masked = anonymizer.anonymize(text=text, analyzer_results=results).text
            counts: Dict[str, int] = {}
            for r in results:
                counts[r.entity_type] = counts.get(r.entity_type, 0) + 1
            return masked, len(results), counts

        total = 0
        counts = {}
        out = text
        for label, pattern in PII_PATTERNS:
            found = pattern.findall(out)
            if found:
                counts[label] = counts.get(label, 0) + len(found)
                total += len(found)
                out = pattern.sub(f"[{label}_REDACTED]", out)
        return out, total, counts

    def mask_record(self, record: Dict[str, Any]) -> Tuple[Dict[str, Any], int, Dict[str, int]]:
        """Mask every string field in a workload record."""
        if not self.enabled or not settings.pii_masking_enabled:
            return record, 0, {}
        out: Dict[str, Any] = {}
        total = 0
        counts: Dict[str, int] = {}
        for k, v in record.items():
            if isinstance(v, str):
                masked, n, c = self.mask_pii(v)
                out[k] = masked
                total += n
                for kk, vv in c.items():
                    counts[kk] = counts.get(kk, 0) + vv
            else:
                out[k] = v
        return out, total, counts

    # ── 2. Injection ───────────────────────────────────────────────────

    def detect_injection(self, text: str) -> List[Dict[str, Any]]:
        if not self.enabled or not settings.injection_detection_enabled or not text:
            return []
        hits = []
        for label, pattern in INJECTION_PATTERNS:
            m = pattern.search(text)
            if m:
                snippet = text[max(0, m.start() - 20): m.end() + 20].replace("\n", " ")
                hits.append({"type": label, "match": snippet[:160]})
        return hits

    def scan_records(self, records: List[Dict[str, Any]]) -> GuardrailResult:
        """
        Full input guardrail pass over an uploaded inventory.

        Injection findings do NOT abort the run. The offending free-text
        field is neutralised and the event is recorded, because aborting a
        487-workload assessment over one poisoned Notes cell is the wrong
        trade-off. The event surfaces on the dashboard and in the HITL queue.
        """
        result = GuardrailResult(passed=True, sanitised=[])
        clean: List[Dict[str, Any]] = []

        for rec in records:
            masked, n, counts = self.mask_record(rec)
            result.pii_masked += n
            for k, v in counts.items():
                result.pii_types[k] = result.pii_types.get(k, 0) + v

            for fname in ("notes", "application_name", "upstream_dependencies", "current_state"):
                val = masked.get(fname)
                if isinstance(val, str):
                    hits = self.detect_injection(val)
                    for h in hits:
                        result.flags.append(h["type"])
                        result.events.append(
                            {
                                "kind": "prompt_injection",
                                "workload_id": rec.get("workload_id"),
                                "field": fname,
                                "type": h["type"],
                                "match": h["match"],
                                "action": "field_neutralised",
                            }
                        )
                        masked[fname] = "[CONTENT_NEUTRALISED_BY_GUARDRAIL]"
            clean.append(masked)

        if result.pii_masked:
            result.events.append(
                {
                    "kind": "pii_masked",
                    "count": result.pii_masked,
                    "types": result.pii_types,
                    "action": "masked_before_inference",
                }
            )
        result.sanitised = clean
        return result

    # ── 3. Output validation ───────────────────────────────────────────

    def validate_output(
        self, raw: Any, schema: Type[BaseModel], agent_type: str
    ) -> GuardrailResult:
        res = GuardrailResult(passed=True)
        try:
            res.sanitised = schema.model_validate(raw)
        except ValidationError as exc:
            res.passed = False
            res.flags.append("SCHEMA_VIOLATION")
            errs = exc.errors()[:5]
            res.events.append(
                {
                    "kind": "schema_violation",
                    "agent_type": agent_type,
                    "schema": schema.__name__,
                    "error_count": len(exc.errors()),
                    "errors": [f"{'.'.join(str(l) for l in e['loc'])}: {e['msg']}" for e in errs],
                    "action": "rejected_at_hub_boundary",
                }
            )
            return res

        # Secondary check: no PII should survive into an agent verdict.
        dumped = res.sanitised.model_dump_json()
        leaked, n, counts = self.mask_pii(dumped)
        if n:
            res.flags.append("PII_IN_OUTPUT")
            res.events.append(
                {
                    "kind": "pii_in_output",
                    "agent_type": agent_type,
                    "count": n,
                    "types": counts,
                    "action": "flagged_for_review",
                }
            )
        return res
