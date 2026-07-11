from __future__ import annotations

import logging
import re
from typing import Any

import database
import mcp_client


logger = logging.getLogger(__name__)

_OPEN_CASES_PHRASES = (
    "show open continuity cases",
    "show open cases",
    "open cases",
)
_PARTNER_PHRASES = (
    "find replacement partner",
    "find a replacement partner",
    "find partner",
    "replacement partner",
)
_HANDOFF_PHRASES = (
    "check handoff",
    "handoff ready",
    "handoff requirements",
)
_CASE_STATUS_PHRASES = (
    "case status",
    "status of case",
    "track case",
)
_CRISIS_CONTEXT_PHRASES = (
    "crisis context",
    "urgency",
    "disaster",
    "security",
    "flood",
)
_CHANNEL_SUMMARY_PHRASES = (
    "summarize this channel for service continuity risks",
    "summarize this channel",
    "summarize channel",
)
_KNOWN_LOCATIONS = ("Village A", "Village B", "Village C", "Village D")
_SERVICE_PATTERNS = {
    "school feeding": "School Feeding",
    "maternal health": "Maternal Health",
    "tb medicine": "TB Medicine",
    "nutrition": "Nutrition",
}


def _normalize_text(text: str) -> str:
    return " ".join(str(text or "").strip().lower().split())


def _contains_any(text: str, phrases: tuple[str, ...]) -> bool:
    normalized_text = _normalize_text(text)
    return any(phrase in normalized_text for phrase in phrases)


def _extract_location(text: str) -> str | None:
    for location in _KNOWN_LOCATIONS:
        if location.lower() in str(text or "").lower():
            return location
    return None


def _extract_service_type(text: str) -> str | None:
    normalized_text = str(text or "").lower()
    for pattern, canonical in _SERVICE_PATTERNS.items():
        if pattern in normalized_text:
            return canonical
    return None


def _extract_case_id(text: str) -> str | None:
    match = re.search(r"\b(case_[a-z0-9_]+)\b", str(text or ""), re.IGNORECASE)
    if not match:
        return None
    return match.group(1)


def _get_open_cases() -> list[dict[str, Any]]:
    try:
        cases = database.get_all_cases()
    except Exception as error:
        try:
            raise RuntimeError("database open case lookup failed") from error
        except RuntimeError:
            logger.exception("Missing database while loading open cases")
        return []

    open_cases = []
    for case in cases:
        status = str(case.get("status", "")).strip().lower()
        if status not in {"covered", "closed"}:
            open_cases.append(case)
    return open_cases


def _get_most_recent_open_case() -> dict[str, Any] | None:
    open_cases = _get_open_cases()
    return open_cases[0] if open_cases else None


def _format_open_cases_text(open_cases: list[dict[str, Any]], limit: int = 10) -> str:
    if not open_cases:
        return "No open continuity cases right now."

    lines = ["*Open Continuity Cases:*"]
    for case in open_cases[:limit]:
        confidence = case.get("confidence", case.get("confidence_score", "N/A"))
        confidence_text = f"{confidence}%" if confidence != "N/A" else "N/A"
        lines.append(
            f"- *{case.get('location', 'Unknown location')}* - "
            f"{case.get('service') or case.get('service_type') or 'Unknown service'} | "
            f"Status: *{case.get('status', 'Unknown status')}* | "
            f"Partner: {case.get('suggested_partner') or case.get('replacement_partner') or case.get('partner') or 'Not assigned'} | "
            f"Confidence: {confidence_text} | "
            f"Deadline: {case.get('deadline', 'Not set')}"
        )
    if len(open_cases) > limit:
        lines.append(f"- And {len(open_cases) - limit} more open case(s).")
    return "\n".join(lines)


def _format_channel_summary(context: dict[str, Any]) -> dict[str, Any]:
    channel_name = str(context.get("channel_name", "")).strip()
    channel_id = str(context.get("channel_id", "")).strip()
    if not channel_name and not channel_id:
        return {
            "intent": "channel_summary",
            "ok": False,
            "error": "channel_context_missing",
            "fallback_used": True,
        }

    signals = database.get_recent_signals_for_channel(channel_name=channel_name, channel_id=channel_id, limit=8)
    channel_label = f"#{channel_name}" if channel_name else channel_id
    if not signals:
        return {
            "intent": "channel_summary",
            "ok": True,
            "text": f"*Channel Risk Summary for {channel_label}*\nNo stored service continuity signals were found for this channel yet.",
            "fallback_used": False,
        }

    risk_count = sum(int(signal.get("risk_label", 0) or 0) for signal in signals)
    crisis_count = sum(int(signal.get("crisis_label", 0) or 0) for signal in signals)
    autopilot_count = sum(int(signal.get("autopilot_trigger", 0) or 0) for signal in signals)

    def _count_top(items: list[str]) -> str:
        counts: dict[str, int] = {}
        for item in items:
            normalized = str(item or "").strip()
            if not normalized:
                continue
            counts[normalized] = counts.get(normalized, 0) + 1
        if not counts:
            return "None"
        top_items = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:3]
        return ", ".join(f"{name} ({count})" for name, count in top_items)

    lines = [
        f"*Channel Risk Summary for {channel_label}*",
        f"Signals reviewed: {len(signals)}",
        f"Risk-labeled messages: {risk_count}",
        f"Crisis-labeled messages: {crisis_count}",
        f"Autopilot triggers: {autopilot_count}",
        f"Top locations: {_count_top([signal.get('location', '') for signal in signals])}",
        f"Top services: {_count_top([signal.get('service', '') for signal in signals])}",
        f"Top risk types: {_count_top([signal.get('risk_type', '') for signal in signals])}",
        "Recent signals:",
    ]
    for signal in signals[:5]:
        lines.append(
            f"- {signal.get('location', 'Unknown')} - {signal.get('service', 'Unknown')} - "
            f"{signal.get('risk_type', 'UNKNOWN')} - {signal.get('risk_reason', 'Recent evidence')}"
        )
    return {
        "intent": "channel_summary",
        "ok": True,
        "text": "\n".join(lines),
        "fallback_used": False,
    }


def route_assistant_request(text: str, context: dict | None = None) -> dict[str, Any]:
    raw_text = str(text or "").strip()
    normalized_text = _normalize_text(raw_text)
    context = context or {}

    if _contains_any(normalized_text, _CHANNEL_SUMMARY_PHRASES):
        return _format_channel_summary(context)

    if _contains_any(normalized_text, _OPEN_CASES_PHRASES):
        open_cases = _get_open_cases()
        return {
            "intent": "open_cases",
            "ok": True,
            "text": _format_open_cases_text(open_cases),
            "open_cases": open_cases,
            "fallback_used": False,
        }

    if _contains_any(normalized_text, _PARTNER_PHRASES):
        location = _extract_location(raw_text) or "Village C"
        service_type = _extract_service_type(raw_text) or "School Feeding"
        route_result = mcp_client.match_partner(service_type, location, urgency_level=1)
        return {
            "intent": "partner_match",
            "location": location,
            "service_type": service_type,
            **route_result,
        }

    if _contains_any(normalized_text, _HANDOFF_PHRASES):
        case_id = _extract_case_id(raw_text)
        case_data = database.get_case(case_id) if case_id else _get_most_recent_open_case()
        if not case_data:
            try:
                raise LookupError("No open case found for handoff readiness check.")
            except LookupError:
                logger.exception("Missing case for handoff readiness")
            return {
                "intent": "handoff_ready",
                "ok": False,
                "error": "no_open_case_found",
                "fallback_used": True,
            }
        partner_name = case_data.get("replacement_partner") or case_data.get("suggested_partner") or ""
        route_result = mcp_client.check_handoff_ready(case_data.get("id", ""), partner_name)
        return {
            "intent": "handoff_ready",
            "case_id": case_data.get("id", ""),
            "partner_name": partner_name,
            **route_result,
        }

    if _contains_any(normalized_text, _CASE_STATUS_PHRASES):
        case_id = _extract_case_id(raw_text)
        if not case_id:
            open_cases = _get_open_cases()
            return {
                "intent": "case_status_list",
                "ok": True,
                "text": _format_open_cases_text(open_cases, limit=5),
                "open_cases": open_cases[:5],
                "fallback_used": False,
            }
        route_result = mcp_client.get_case_status(case_id)
        return {
            "intent": "case_status",
            "case_id": case_id,
            **route_result,
        }

    if _contains_any(normalized_text, _CRISIS_CONTEXT_PHRASES):
        location = _extract_location(raw_text) or "Village C"
        signals = database.get_signals_for_location(location) if hasattr(database, "get_signals_for_location") else []
        route_result = mcp_client.fetch_crisis_context(location, signals)
        return {
            "intent": "crisis_context",
            "location": location,
            **route_result,
        }

    return {
        "intent": "unknown",
        "ok": True,
        "fallback_used": False,
    }


def format_tool_result_for_slack(route_result: dict) -> str:
    route_result = route_result or {}
    intent = str(route_result.get("intent", "unknown")).strip()
    fallback_used = bool(route_result.get("fallback_used"))
    error_text = str(route_result.get("error", "")).strip()
    prefix = ""
    if fallback_used and error_text:
        prefix = "Warning: MCP tools are not reachable right now. Continuity is using local fallback where possible.\n\n"

    if intent == "open_cases":
        return prefix + str(route_result.get("text", "No open continuity cases right now."))

    if intent == "channel_summary":
        if route_result.get("ok"):
            return prefix + str(route_result.get("text", "No stored service continuity signals were found for this channel yet."))
        return prefix + "Open the assistant from a channel, then ask me to summarize that channel for service continuity risks."

    if intent == "partner_match":
        selected_partner = route_result.get("selected_partner") or {}
        if not selected_partner:
            return prefix + (
                "*Replacement Partner Search*\n"
                f"Location: {route_result.get('location', 'Village C')}\n"
                f"Service category: {route_result.get('service_type', 'School Feeding')}\n"
                "No approved partner match was found yet."
            )
        reasoning = route_result.get("reasoning", []) or []
        reasoning_text = "; ".join(str(item).strip() for item in reasoning[:4] if str(item).strip()) or "Best available operational fit."
        return prefix + (
            "*Replacement Partner Search*\n"
            f"Location: {route_result.get('location', 'Village C')}\n"
            f"Service category: {route_result.get('service_type', 'School Feeding')}\n"
            f"Recommended partner: {selected_partner.get('name', 'Unknown')}\n"
            f"Capacity: {selected_partner.get('capacity_status', selected_partner.get('capacity', 'unknown'))}\n"
            f"Contact: {selected_partner.get('contact_channel', selected_partner.get('notification_channel', 'Unknown'))}\n"
            f"Confidence: {int(route_result.get('confidence_score', 0) or 0)}%\n"
            f"Why this match: {reasoning_text}"
        )

    if intent == "handoff_ready":
        if not route_result.get("ok") and route_result.get("error") == "no_open_case_found":
            return prefix + "I could not find an open case to check for handoff readiness."
        missing_fields = route_result.get("missing_fields", []) or []
        warnings = route_result.get("warnings", []) or []
        status_text = "Yes" if route_result.get("ready") else "No"
        lines = [
            "*Handoff Readiness*",
            f"Case: {route_result.get('case_id', 'Unknown')}",
            f"Ready: {status_text}",
            f"Missing fields: {', '.join(missing_fields) if missing_fields else 'None'}",
            f"Warnings: {'; '.join(str(item) for item in warnings) if warnings else 'None'}",
        ]
        return prefix + "\n".join(lines)

    if intent == "case_status":
        case_data = route_result.get("case") or {}
        if not route_result.get("ok") or not case_data:
            return prefix + f"I could not find case `{route_result.get('case_id', 'unknown')}`."
        return prefix + (
            "*Case Status*\n"
            f"Case: {route_result.get('case_id', 'unknown')}\n"
            f"Location: {case_data.get('location', 'Unknown')}\n"
            f"Service: {case_data.get('service', 'Unknown')}\n"
            f"Status: {route_result.get('status') or case_data.get('status', 'Unknown')}\n"
            f"Partner: {case_data.get('suggested_partner') or case_data.get('replacement_partner') or 'Not assigned'}"
        )

    if intent == "case_status_list":
        return prefix + str(route_result.get("text", "No open continuity cases right now."))

    if intent == "crisis_context":
        if not route_result.get("ok"):
            return prefix + f"I could not load crisis context for {route_result.get('location', 'that location')}."
        keywords = route_result.get("keywords_found", []) or route_result.get("crisis_keywords_found", []) or []
        keyword_text = ", ".join(str(item) for item in keywords) if keywords else "None"
        return prefix + (
            "*Crisis Context*\n"
            f"Location: {route_result.get('location', 'Unknown')}\n"
            f"Crisis detected: {'Yes' if route_result.get('crisis_detected') else 'No'}\n"
            f"Crisis type: {route_result.get('crisis_type', 'None')}\n"
            f"Urgency level: {route_result.get('urgency_level', 0)}\n"
            f"Keywords: {keyword_text}"
        )

    return (
        "I can help with:\n"
        "- Show open continuity cases\n"
        "- Find replacement partner for Village C school feeding\n"
        "- Check handoff readiness\n"
        "- Get crisis context for Village C"
    )
