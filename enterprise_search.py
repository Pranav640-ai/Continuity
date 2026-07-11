from __future__ import annotations

from typing import Any

import database
from core.partner_resource_tool import load_partners


def _normalize_text(value: object) -> str:
    return str(value or "").strip().lower()


def _stringify(value: object) -> str:
    if isinstance(value, list):
        return ", ".join(str(item).strip() for item in value if str(item).strip())
    if isinstance(value, dict):
        return ", ".join(
            f"{key}: {item}"
            for key, item in value.items()
            if str(item).strip()
        )
    return str(value or "").strip()


def _collect_searchable_text(*values: object) -> str:
    return " ".join(
        text for text in (_stringify(value) for value in values) if text
    ).strip().lower()


def _matches_query(query: str, *values: object) -> bool:
    normalized_query = _normalize_text(query)
    return bool(normalized_query) and normalized_query in _collect_searchable_text(*values)


def _truncate(value: str, limit: int = 160) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 3].rstrip() + "..."


def _coalesce_date(*values: object) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text[:10]
    return ""


def _safe_call(func, *args, **kwargs):
    try:
        return func(*args, **kwargs)
    except Exception:
        return []


def _build_case_result(case: dict[str, Any]) -> dict[str, str]:
    case_id = str(case.get("id") or "unknown").strip()
    location = str(case.get("location") or "Unknown location").strip()
    service = str(case.get("service") or case.get("service_type") or "Unknown service").strip()
    status = str(case.get("status") or "Unknown").strip()
    partner = str(
        case.get("suggested_partner")
        or case.get("replacement_partner")
        or case.get("partner")
        or "Not assigned"
    ).strip()
    deadline = str(case.get("deadline") or "Not set").strip()
    confidence = str(case.get("confidence") or case.get("confidence_score") or "N/A").strip()
    problem = str(case.get("problem") or "").strip()

    return {
        "type": "case",
        "id": case_id,
        "title": f"Case: {location} - {service}",
        "description": f"Status: {status} | Partner: {partner} | Deadline: {deadline} | Confidence: {confidence}",
        "content": _truncate(problem or f"{location} {service}"),
        "date_updated": _coalesce_date(case.get("updated_at"), case.get("created_at")),
    }


def _build_partner_result(partner: dict[str, Any]) -> dict[str, str]:
    partner_id = str(partner.get("partner_id") or partner.get("name") or "partner").strip()
    name = str(partner.get("name") or "Unknown partner").strip()
    services = _stringify(partner.get("services_supported") or partner.get("services"))
    locations = _stringify(partner.get("coverage_locations") or partner.get("nearby_locations"))
    capacity = str(partner.get("capacity_status") or partner.get("capacity") or "UNKNOWN").strip()
    contact = str(
        partner.get("contact_channel")
        or partner.get("notification_channel")
        or partner.get("slack_user_id")
        or "Unknown"
    ).strip()

    return {
        "type": "partner",
        "id": partner_id,
        "title": f"Partner: {name}",
        "description": (
            f"{services or 'Unknown services'}"
            f"{' in ' + locations if locations else ''}"
            f" | Capacity: {capacity} | Contact: {contact}"
        ),
        "content": _truncate(str(partner.get("notes") or "")),
        "date_updated": _coalesce_date(partner.get("updated_at"), partner.get("approved_at"), partner.get("created_at")),
    }


def _build_partner_candidate_result(candidate: dict[str, Any]) -> dict[str, str]:
    candidate_id = str(candidate.get("id") or "candidate").strip()
    partner_name = str(candidate.get("partner_name") or "Unknown partner").strip()
    service_hint = str(candidate.get("service_hint") or "Unknown service").strip()
    location_hint = str(candidate.get("location_hint") or "Unknown location").strip()
    status = str(candidate.get("status") or "UNKNOWN").strip()
    confidence = str(candidate.get("confidence") or "0").strip()
    reason = str(candidate.get("reason") or candidate.get("source_text") or "").strip()

    return {
        "type": "partner",
        "id": f"candidate-{candidate_id}",
        "title": f"Partner Candidate: {partner_name}",
        "description": f"{service_hint} in {location_hint} | Status: {status} | Confidence: {confidence}",
        "content": _truncate(reason),
        "date_updated": _coalesce_date(candidate.get("reviewed_at"), candidate.get("detected_at")),
    }


def _build_handoff_result(event: dict[str, Any], title_prefix: str) -> dict[str, str]:
    result_id = str(event.get("id") or event.get("case_id") or "handoff").strip()
    case_id = str(event.get("case_id") or "unknown-case").strip()
    event_type = str(event.get("event_type") or event.get("approval_status") or title_prefix).strip()
    actor = str(event.get("actor") or event.get("requested_by") or event.get("approved_by") or "system").strip()
    notes = str(event.get("notes") or event.get("note") or event.get("reason") or "").strip()

    return {
        "type": "handoff",
        "id": result_id,
        "title": f"{title_prefix}: {event_type} ({case_id})",
        "description": f"Case: {case_id} | Actor: {actor}",
        "content": _truncate(notes or event_type),
        "date_updated": _coalesce_date(event.get("timestamp"), event.get("approved_at"), event.get("requested_at")),
    }


def _build_signal_result(signal: dict[str, Any]) -> dict[str, str]:
    signal_id = str(signal.get("id") or "signal").strip()
    location = str(signal.get("location") or signal.get("location_hint") or "Unknown location").strip()
    service = str(signal.get("service") or signal.get("service_hint") or "Unknown service").strip()
    risk_type = str(signal.get("risk_type") or signal.get("signal_type") or "risk").strip()
    channel = str(signal.get("channel") or "Unknown channel").strip()
    text = str(signal.get("text") or signal.get("risk_reason") or "").strip()

    return {
        "type": "risk_signal",
        "id": signal_id,
        "title": f"Risk Signal: {location} - {service}",
        "description": f"Type: {risk_type} | Channel: {channel}",
        "content": _truncate(text),
        "date_updated": _coalesce_date(signal.get("timestamp"), signal.get("created_at")),
    }


def _score_result(query: str, result: dict[str, str]) -> tuple[int, int, str, str]:
    normalized_query = _normalize_text(query)
    title = _normalize_text(result.get("title"))
    description = _normalize_text(result.get("description"))
    content = _normalize_text(result.get("content"))
    score = 0
    if normalized_query in title:
        score += 6
    if normalized_query in description:
        score += 3
    if normalized_query in content:
        score += 2
    has_date = 1 if result.get("date_updated") else 0
    return (-score, -has_date, str(result.get("date_updated") or ""), str(result.get("id") or ""))


def search_all(query: str, filters: dict[str, Any] | None = None, limit: int = 50) -> list[dict[str, str]]:
    normalized_query = str(query or "").strip()
    if not normalized_query:
        return []

    filters = filters or {}
    allowed_types = {str(item).strip().lower() for item in filters.get("types", []) if str(item).strip()}
    results: list[dict[str, str]] = []

    for case in _safe_call(database.get_all_cases):
        if _matches_query(
            normalized_query,
            case.get("id"),
            case.get("location"),
            case.get("service"),
            case.get("service_type"),
            case.get("affected_group"),
            case.get("deadline"),
            case.get("current_team"),
            case.get("suggested_partner"),
            case.get("replacement_partner"),
            case.get("confidence"),
            case.get("confidence_score"),
            case.get("status"),
            case.get("problem"),
            case.get("needed_service_category"),
        ):
            results.append(_build_case_result(case))

    for partner in _safe_call(load_partners):
        if _matches_query(
            normalized_query,
            partner.get("partner_id"),
            partner.get("name"),
            partner.get("services_supported"),
            partner.get("coverage_locations"),
            partner.get("capacity_status"),
            partner.get("contact_channel"),
            partner.get("notification_channel"),
            partner.get("notes"),
            partner.get("approval_status"),
        ):
            results.append(_build_partner_result(partner))

    for candidate in _safe_call(database.list_partner_candidates, limit=50):
        if _matches_query(
            normalized_query,
            candidate.get("partner_name"),
            candidate.get("service_hint"),
            candidate.get("location_hint"),
            candidate.get("reason"),
            candidate.get("status"),
            candidate.get("source_text"),
            candidate.get("linked_partner_id"),
        ):
            results.append(_build_partner_candidate_result(candidate))

    recent_events = _safe_call(getattr(database, "get_recent_events", lambda limit=500: []), limit=500)
    for event in recent_events:
        if _matches_query(
            normalized_query,
            event.get("id"),
            event.get("case_id"),
            event.get("event_type"),
            event.get("actor"),
            event.get("notes"),
            event.get("reason"),
            event.get("timestamp"),
        ):
            results.append(_build_handoff_result(event, "Handoff"))

    for approval in _safe_call(database.list_pending_handoff_approvals):
        if _matches_query(
            normalized_query,
            approval.get("id"),
            approval.get("case_id"),
            approval.get("requested_by"),
            approval.get("approval_status"),
            approval.get("approved_by"),
            approval.get("note"),
            approval.get("requested_at"),
        ):
            results.append(_build_handoff_result(approval, "Approval"))

    all_signals = _safe_call(getattr(database, "get_all_signals", lambda limit=500: []), limit=500)
    for signal in all_signals:
        if _matches_query(
            normalized_query,
            signal.get("id"),
            signal.get("location"),
            signal.get("location_hint"),
            signal.get("service"),
            signal.get("service_hint"),
            signal.get("channel"),
            signal.get("text"),
            signal.get("risk_reason"),
            signal.get("timestamp"),
            signal.get("risk_type"),
            signal.get("signal_type"),
        ):
            results.append(_build_signal_result(signal))

    deduped: dict[tuple[str, str], dict[str, str]] = {}
    for result in results:
        result_type = str(result.get("type") or "").strip().lower()
        if allowed_types and result_type not in allowed_types:
            continue
        deduped[(result_type, str(result.get("id") or ""))] = result

    final_results = list(deduped.values())
    final_results.sort(key=lambda result: _score_result(normalized_query, result))
    return final_results[: max(1, min(int(limit), 50))]


def format_results_for_slack(results: list[dict[str, str]], query: str | None = None, limit: int = 10) -> str:
    if not results:
        return "No Continuity records found for this search."

    display_results = results[: max(1, int(limit))]
    lines: list[str] = []
    if query:
        lines.append(f'*Continuity Search Results for "{query}"*')
        lines.append("")

    for index, result in enumerate(display_results, start=1):
        lines.append(f'{index}. *{result.get("title", "Result")}*')
        if result.get("description"):
            lines.append(f'   {result["description"]}')
        if result.get("content"):
            lines.append(f'   {result["content"]}')
        if result.get("date_updated"):
            lines.append(f'   Updated: {result["date_updated"]}')
        lines.append("")

    return "\n".join(lines).strip()
