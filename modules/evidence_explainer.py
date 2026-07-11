from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from modules import privacy


def normalize_evidence_item(item: Any) -> dict[str, Any]:
    item = item if isinstance(item, dict) else {}
    return {
        "source_channel": str(item.get("source_channel") or item.get("channel") or "unknown").strip() or "unknown",
        "source_channel_id": str(item.get("source_channel_id") or item.get("channel_id") or "").strip(),
        "message_text": privacy.redact_pii(str(item.get("message_text") or item.get("text") or "").strip()),
        "timestamp": str(item.get("timestamp") or "").strip(),
        "permalink": str(item.get("permalink") or "").strip(),
        "reason": privacy.safe_public_summary(str(item.get("reason") or "Evidence").strip()),
        "risk_type": str(item.get("risk_type") or "").strip(),
        "confidence": float(item.get("confidence", item.get("risk_score", 0.0)) or 0.0),
    }


def dedupe_evidence_items(evidence: list[Any] | None) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    for item in evidence or []:
        normalized = normalize_evidence_item(item)
        dedupe_key = (
            normalized["source_channel"].strip().lower(),
            normalized["message_text"].strip().lower(),
        )
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        deduped.append(normalized)

    return deduped


def format_evidence_timestamp(timestamp_value: str | None) -> str:
    raw_value = str(timestamp_value or "").strip()
    if not raw_value:
        return ""

    parsed: datetime | None = None
    try:
        parsed = datetime.fromtimestamp(float(raw_value), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        parsed = None

    if parsed is None:
        try:
            parsed = datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
        except ValueError:
            return raw_value
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        else:
            parsed = parsed.astimezone(timezone.utc)

    return parsed.strftime("%Y-%m-%d %H:%M UTC")


def format_evidence_line(item: Any, slack_markdown: bool = False) -> str:
    normalized = normalize_evidence_item(item)
    channel = normalized["source_channel"] or "unknown"
    text = normalized["message_text"] or "No recent evidence text available."
    reason = normalized["reason"] or "Evidence"

    reference_bits = [f"#{channel}"]
    timestamp_label = format_evidence_timestamp(normalized["timestamp"])
    if timestamp_label:
        reference_bits.append(timestamp_label)

    permalink = normalized["permalink"]
    if permalink:
        if slack_markdown:
            reference_bits.append(f"<{permalink}|Open message>")
        else:
            reference_bits.append("Open message available")

    return f"{' | '.join(reference_bits)} - {text} ({reason})"


def format_evidence_bullets(
    evidence: list[Any] | None,
    max_items: int = 3,
    slack_markdown: bool = False,
) -> list[str]:
    bullets: list[str] = []
    for item in (evidence or [])[:max_items]:
        bullets.append(format_evidence_line(item, slack_markdown=slack_markdown))
    return bullets


def get_missing_information(case_data: dict[str, Any] | None) -> list[str]:
    case_data = case_data or {}
    missing: list[str] = []
    if not str(case_data.get("deadline", "")).strip():
        missing.append("Deadline not confirmed.")
    if not str(case_data.get("replacement_partner") or case_data.get("suggested_partner") or "").strip():
        missing.append("Replacement partner not selected.")
    if not str(case_data.get("affected_group", "")).strip():
        missing.append("Affected group not confirmed.")
    evidence = case_data.get("evidence", [])
    if not evidence:
        missing.append("No recent source evidence.")
    return missing


def build_explainability_summary(case_data: dict[str, Any] | None, evidence: list[Any] | None) -> dict[str, Any]:
    case_data = case_data or {}
    normalized_evidence = dedupe_evidence_items(evidence)
    evidence_bullets = format_evidence_bullets(normalized_evidence, max_items=2)
    evidence_display_bullets = format_evidence_bullets(
        normalized_evidence,
        max_items=2,
        slack_markdown=True,
    )
    service = str(case_data.get("service", "")).strip() or "Not confirmed"
    location = str(case_data.get("location", "")).strip() or "Not confirmed"
    deadline = str(case_data.get("deadline", "")).strip() or "Not confirmed"
    affected_group = str(case_data.get("affected_group", "")).strip() or "Not confirmed"
    problem = privacy.safe_public_summary(str(case_data.get("problem", "")).strip()) or "Not confirmed"
    normalized_problem = problem.strip().lower()
    if normalized_problem in {"high single risk score", "single risk score", "high risk score"}:
        problem = "High confidence risk signal."
    elif normalized_problem in {"none", "unknown", "not confirmed", "not captured", "not available"}:
        problem = "Not confirmed"
    elif problem != "Not confirmed" and problem[-1:] not in {".", "!", "?"}:
        problem = f"{problem}."
    confidence = float(case_data.get("confidence_score", case_data.get("confidence", 0.0)) or 0.0)
    if confidence > 1:
        confidence = min(confidence / 100.0, 1.0)

    why_bits = []
    if problem and problem != "Not confirmed":
        why_bits.append(problem)
    if evidence_bullets:
        why_bits.append("Recent evidence points to a likely coverage gap.")
    why_flagged = " ".join(why_bits) or "Recent signals suggest the service may stop."

    return {
        "why_flagged": why_flagged,
        "extracted_service": service,
        "extracted_location": location,
        "extracted_deadline": deadline,
        "risk_reason": problem,
        "signal_count": len(normalized_evidence),
        "confidence": confidence,
        "evidence_bullets": evidence_bullets,
        "evidence_display_bullets": evidence_display_bullets,
        "missing_information": get_missing_information({**case_data, "evidence": normalized_evidence}),
        "affected_group": affected_group,
    }
