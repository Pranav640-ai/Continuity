from __future__ import annotations

import re
from typing import Any


PHONE_PATTERN = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{7,}\d)(?!\w)")
EMAIL_PATTERN = re.compile(r"\b[\w.\-+%]+@[\w.\-]+\.[A-Za-z]{2,}\b")
PATIENT_ID_PATTERN = re.compile(r"\b(?:patient|medical|beneficiary|case|passport|national)\s*(?:id|no|number|#)?\s*[:#-]?\s*[A-Z0-9-]{5,}\b", re.IGNORECASE)
GENERIC_ID_PATTERN = re.compile(r"\b(?:[A-Z]{1,3}-?)?\d{7,}\b")
ADDRESS_PATTERN = re.compile(r"\b\d{1,5}\s+[A-Za-z0-9.\- ]+\s+(?:street|st|road|rd|avenue|ave|lane|ln|block|building|house)\b", re.IGNORECASE)
ROLE_NAME_PATTERN = re.compile(r"\b(?:patient|child|mother|beneficiary)\s+[A-Z][a-z]+\b")


def redact_pii(text: str) -> str:
    redacted = str(text or "")
    redacted = EMAIL_PATTERN.sub("[email redacted]", redacted)
    redacted = PHONE_PATTERN.sub("[phone redacted]", redacted)
    redacted = PATIENT_ID_PATTERN.sub("[ID redacted]", redacted)
    redacted = ADDRESS_PATTERN.sub("[address redacted]", redacted)
    redacted = ROLE_NAME_PATTERN.sub(lambda _: "[name redacted]", redacted)
    redacted = GENERIC_ID_PATTERN.sub("[ID redacted]", redacted)
    return re.sub(r"\s{2,}", " ", redacted).strip()


def redact_evidence_items(evidence_list: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    sanitized_items = []
    for item in evidence_list or []:
        if not isinstance(item, dict):
            continue
        sanitized_items.append(
            {
                **item,
                "text": redact_pii(str(item.get("text", ""))),
                "reason": safe_public_summary(str(item.get("reason", ""))),
                "channel": str(item.get("channel", "unknown")).strip() or "unknown",
            }
        )
    return sanitized_items


def safe_public_summary(text: str) -> str:
    sanitized = redact_pii(text)
    sanitized = sanitized.replace("database", "").replace("API", "").replace("MCP", "")
    sanitized = sanitized.replace("classifier", "").replace("model", "").replace("JSON", "")
    sanitized = sanitized.replace("backend", "").replace("provider", "")
    sanitized = sanitized.replace("stack trace", "").replace("raw error", "")
    sanitized = re.sub(r"\s{2,}", " ", sanitized).strip(" -:\n\t")
    return sanitized or "Operational context available."


def sanitize_case_for_role(case: dict[str, Any] | None, role: str) -> dict[str, Any]:
    case = dict(case or {})
    sanitized = dict(case)
    sanitized["problem"] = safe_public_summary(str(case.get("problem", "")))
    sanitized["ai_summary"] = safe_public_summary(str(case.get("ai_summary", "")))
    sanitized["continuity_guide"] = safe_public_summary(str(case.get("continuity_guide", "")))
    sanitized["evidence"] = redact_evidence_items(case.get("evidence", []))

    if role == "partner":
        sanitized.pop("confidence_score", None)
        sanitized.pop("crisis_keywords_found", None)
        sanitized["evidence"] = []
        sanitized["affected_group"] = ""
        sanitized["problem"] = ""
    elif role == "escalation":
        sanitized.pop("confidence_score", None)
        sanitized["affected_group"] = ""
        sanitized["continuity_guide"] = ""
        sanitized["ai_summary"] = ""
        sanitized["evidence"] = redact_evidence_items(case.get("evidence", []))[:3]
    else:
        sanitized["evidence"] = redact_evidence_items(case.get("evidence", []))[:3]

    return sanitized
