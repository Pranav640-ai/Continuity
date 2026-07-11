from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import database

# Legacy bootstrap file. The live partner directory now uses SQLite.
PARTNERS_FILE = Path(__file__).resolve().parents[1] / "data" / "partners.json"
BOOTSTRAP_PARTNERS_ENV = "CONTINUITY_BOOTSTRAP_PARTNERS_JSON"
SERVICE_ALIASES = {
    "school feeding": "food distribution",
    "school feeding program": "food distribution",
    "food security": "food distribution",
    "food stock": "food distribution",
    "emergency food distribution": "food distribution",
    "tb medicine distribution": "tb medicine",
    "health": "tb medicine",
    "community health": "tb medicine",
    "maternal health mobile clinic": "maternal health",
    "health outreach": "maternal health",
    "maternal health": "maternal health",
    "nutrition support": "nutrition",
    "child nutrition": "nutrition",
    "nutrition": "nutrition",
}
APPROVED_STATUS = "APPROVED"
CAPACITY_STATUS_MAP = {
    "available": "AVAILABLE",
    "limited": "LIMITED",
    "full": "FULL",
    "unknown": "UNKNOWN",
}
DEFAULT_SCORE_WEIGHTS = {
    "service_match": 40,
    "location_match": 30,
    "capacity": 15,
    "past_response": 10,
    "urgency": 5,
}


def build_partner_id(name: str) -> str:
    normalized_name = normalize_text(name)
    safe_name = "".join(char if char.isalnum() else "-" for char in normalized_name)
    safe_name = "-".join(part for part in safe_name.split("-") if part)
    return safe_name or "partner"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_text(value: str) -> str:
    return str(value or "").strip().lower()


def normalize_service_category(service_category: str) -> str:
    normalized_category = normalize_text(service_category)
    return SERVICE_ALIASES.get(normalized_category, normalized_category)


def normalize_capacity_status(value: str) -> str:
    normalized_value = normalize_text(value)
    return CAPACITY_STATUS_MAP.get(normalized_value, str(value or "UNKNOWN").strip().upper() or "UNKNOWN")


def _safe_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _is_default_partners_file(partners_file: Path) -> bool:
    try:
        return Path(partners_file).resolve() == PARTNERS_FILE.resolve()
    except OSError:
        return str(partners_file) == str(PARTNERS_FILE)


def _load_json_partners(partners_file: Path) -> list[dict[str, Any]]:
    if not Path(partners_file).exists():
        return []
    with partners_file.open("r", encoding="utf-8") as file_handle:
        raw_partners = json.load(file_handle)
    return [partner for partner in raw_partners if isinstance(partner, dict)]


def _load_raw_partners(partners_file: Path = PARTNERS_FILE) -> list[dict[str, Any]]:
    if not _is_default_partners_file(partners_file):
        return _load_json_partners(partners_file)

    database.init_db()
    db_partners = database.list_partners()
    if db_partners:
        return [partner for partner in db_partners if isinstance(partner, dict)]

    bootstrap_enabled = str(os.getenv(BOOTSTRAP_PARTNERS_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}
    if not bootstrap_enabled:
        return []

    raw_partners = _load_json_partners(partners_file)
    if raw_partners:
        database.replace_all_partners([
            normalize_partner(partner)
            for partner in raw_partners
            if isinstance(partner, dict)
        ])
    return raw_partners


def normalize_partner(partner: dict[str, Any]) -> dict[str, Any]:
    name = str(partner.get("name", "Unknown")).strip() or "Unknown"
    partner_id = str(partner.get("partner_id", name.lower().replace(" ", "-"))).strip() or name.lower().replace(" ", "-")
    services_supported = partner.get("services_supported") or partner.get("services") or []
    coverage_locations = partner.get("coverage_locations") or partner.get("nearby_locations") or []
    notification_channel = str(
        partner.get("notification_channel")
        or partner.get("contact_channel")
        or "Unknown"
    ).strip() or "Unknown"
    approval_status = str(partner.get("approval_status", APPROVED_STATUS)).strip().upper() or APPROVED_STATUS
    capacity_status = normalize_capacity_status(partner.get("capacity_status") or partner.get("capacity") or "UNKNOWN")
    current_load = max(_safe_int(partner.get("current_load", 0), 0), 0)
    max_load = max(_safe_int(partner.get("max_load", 3), 3), 1)
    distance_km = _safe_int(partner.get("distance_km", 0), 0)
    constraints = partner.get("constraints") if isinstance(partner.get("constraints"), list) else []
    score_weights = partner.get("score_weights") if isinstance(partner.get("score_weights"), dict) else {}

    normalized_weights = {}
    for key, default_value in DEFAULT_SCORE_WEIGHTS.items():
        normalized_weights[key] = _safe_int(score_weights.get(key, default_value), default_value)

    normalized_services = [str(service).strip() for service in services_supported if str(service).strip()]
    normalized_locations = [str(location).strip() for location in coverage_locations if str(location).strip()]

    return {
        "partner_id": partner_id,
        "name": name,
        "approval_status": approval_status,
        "services_supported": normalized_services,
        "coverage_locations": normalized_locations,
        "capacity_status": capacity_status,
        "current_load": current_load,
        "max_load": max_load,
        "notification_channel": notification_channel,
        "contact_channel": notification_channel,
        "slack_user_id": str(partner.get("slack_user_id", "")).strip(),
        "constraints": constraints,
        "last_response_status": str(partner.get("last_response_status", "NONE")).strip().upper() or "NONE",
        "last_response_at": str(partner.get("last_response_at", "")).strip(),
        "approved_by": str(partner.get("approved_by", "")).strip(),
        "approved_at": str(partner.get("approved_at", "")).strip(),
        "score_weights": normalized_weights,
        "distance_km": distance_km,
        "notes": str(partner.get("notes", "")).strip(),
        "services": list(normalized_services),
        "nearby_locations": list(normalized_locations),
        "capacity": capacity_status.lower(),
    }


def load_partners(partners_file: Path = PARTNERS_FILE) -> list[dict[str, Any]]:
    return [normalize_partner(partner) for partner in _load_raw_partners(partners_file)]


def save_partners(partners: list[dict[str, Any]], partners_file: Path = PARTNERS_FILE) -> None:
    if _is_default_partners_file(partners_file):
        database.replace_all_partners([
            normalize_partner(partner)
            for partner in partners
            if isinstance(partner, dict)
        ])
        return

    with partners_file.open("w", encoding="utf-8") as file_handle:
        json.dump(partners, file_handle, indent=2, ensure_ascii=True)
        file_handle.write("\n")


def build_partner_registration_record(
    name: str,
    services_supported: list[str],
    coverage_locations: list[str],
    capacity_status: str,
    notification_channel: str,
    slack_user_id: str = "",
    constraints: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "partner_id": build_partner_id(name),
        "name": str(name or "").strip(),
        "approval_status": "PENDING_REVIEW",
        "services_supported": [str(item).strip() for item in services_supported if str(item).strip()],
        "coverage_locations": [str(item).strip() for item in coverage_locations if str(item).strip()],
        "capacity_status": normalize_capacity_status(capacity_status or "UNKNOWN"),
        "current_load": 0,
        "max_load": 3,
        "notification_channel": str(notification_channel or "").strip(),
        "slack_user_id": str(slack_user_id or "").strip(),
        "constraints": [str(item).strip() for item in (constraints or []) if str(item).strip()],
        "last_response_status": "NONE",
        "last_response_at": "",
        "approved_by": "",
        "approved_at": "",
        "score_weights": dict(DEFAULT_SCORE_WEIGHTS),
    }


def register_partner(record: dict[str, Any], partners_file: Path = PARTNERS_FILE) -> dict[str, Any]:
    raw_partners = _load_raw_partners(partners_file)
    normalized_name = normalize_text(record.get("name", ""))
    for index, existing_partner in enumerate(raw_partners):
        if normalize_text(existing_partner.get("name", "")) == normalized_name:
            raw_partners[index] = {**existing_partner, **record}
            save_partners(raw_partners, partners_file)
            return normalize_partner(raw_partners[index])
    raw_partners.append(record)
    save_partners(raw_partners, partners_file)
    return normalize_partner(record)


def update_partner_approval_status(
    partner_name: str,
    approval_status: str,
    approved_by: str = "",
    partners_file: Path = PARTNERS_FILE,
) -> dict[str, Any] | None:
    normalized_target_name = normalize_text(partner_name)
    normalized_status = str(approval_status or "").strip().upper()
    raw_partners = _load_raw_partners(partners_file)
    for index, raw_partner in enumerate(raw_partners):
        if normalize_text(raw_partner.get("name", "")) != normalized_target_name:
            continue
        partner = normalize_partner(raw_partner)
        partner["approval_status"] = normalized_status
        if normalized_status == "APPROVED":
            partner["approved_by"] = approved_by
            partner["approved_at"] = utc_now()
        raw_partners[index] = {
            **raw_partner,
            **partner,
            "services_supported": partner.get("services_supported", []),
            "coverage_locations": partner.get("coverage_locations", []),
            "notification_channel": partner.get("notification_channel", ""),
            "slack_user_id": partner.get("slack_user_id", ""),
            "constraints": partner.get("constraints", []),
            "approval_status": partner.get("approval_status", "PENDING_REVIEW"),
            "approved_by": partner.get("approved_by", ""),
            "approved_at": partner.get("approved_at", ""),
            "score_weights": partner.get("score_weights", DEFAULT_SCORE_WEIGHTS),
        }
        save_partners(raw_partners, partners_file)
        return normalize_partner(raw_partners[index])
    return None


def update_partner_capacity_status(
    partner_name: str,
    capacity_status: str,
    partners_file: Path = PARTNERS_FILE,
) -> dict[str, Any] | None:
    normalized_target_name = normalize_text(partner_name)
    raw_partners = _load_raw_partners(partners_file)
    for index, raw_partner in enumerate(raw_partners):
        if normalize_text(raw_partner.get("name", "")) != normalized_target_name:
            continue
        partner = normalize_partner(raw_partner)
        partner["capacity_status"] = normalize_capacity_status(capacity_status)
        raw_partners[index] = {**raw_partner, **partner}
        save_partners(raw_partners, partners_file)
        return normalize_partner(raw_partners[index])
    return None


def update_partner_load(
    partner_name: str,
    current_load: int,
    max_load: int,
    partners_file: Path = PARTNERS_FILE,
) -> dict[str, Any] | None:
    normalized_target_name = normalize_text(partner_name)
    raw_partners = _load_raw_partners(partners_file)
    for index, raw_partner in enumerate(raw_partners):
        if normalize_text(raw_partner.get("name", "")) != normalized_target_name:
            continue
        partner = normalize_partner(raw_partner)
        safe_max_load = max(int(max_load or 1), 1)
        safe_current_load = max(min(int(current_load or 0), safe_max_load), 0)
        partner["current_load"] = safe_current_load
        partner["max_load"] = safe_max_load
        if safe_current_load >= safe_max_load:
            partner["capacity_status"] = "FULL"
        elif safe_current_load > 0:
            partner["capacity_status"] = "LIMITED"
        elif partner.get("capacity_status") == "FULL":
            partner["capacity_status"] = "AVAILABLE"
        raw_partners[index] = {**raw_partner, **partner}
        save_partners(raw_partners, partners_file)
        return normalize_partner(raw_partners[index])
    return None


def get_pending_review_partners(partners_file: Path = PARTNERS_FILE) -> list[dict[str, Any]]:
    pending = [
        partner
        for partner in load_partners(partners_file)
        if str(partner.get("approval_status", "")).strip().upper() == "PENDING_REVIEW"
    ]
    return sorted(
        pending,
        key=lambda partner: (
            str(partner.get("updated_at", "") or "").strip(),
            str(partner.get("created_at", "") or "").strip(),
            str(partner.get("name", "") or "").strip().lower(),
        ),
        reverse=True,
    )


def is_partner_routable(partner: dict[str, Any]) -> bool:
    normalized_partner = normalize_partner(partner)
    notification_channel = str(normalized_partner.get("notification_channel", "")).strip()
    slack_user_id = str(normalized_partner.get("slack_user_id", "")).strip()
    has_channel_route = bool(notification_channel and notification_channel.lower() != "unknown")
    has_user_route = bool(slack_user_id)
    return has_channel_route or has_user_route


def get_partner_notification_channel(partner: dict[str, Any]) -> str:
    normalized_partner = normalize_partner(partner)
    return str(normalized_partner.get("notification_channel", "Unknown")).strip() or "Unknown"


def is_partner_approved(partner: dict[str, Any]) -> bool:
    normalized_partner = normalize_partner(partner)
    return str(normalized_partner.get("approval_status", "")).strip().upper() == APPROVED_STATUS


def update_partner_notification_channel(
    partner_name: str,
    notification_channel: str,
    partners_file: Path = PARTNERS_FILE,
) -> dict[str, Any] | None:
    normalized_target_name = normalize_text(partner_name)
    raw_partners = _load_raw_partners(partners_file)
    for index, raw_partner in enumerate(raw_partners):
        if normalize_text(raw_partner.get("name", "")) != normalized_target_name:
            continue
        partner = normalize_partner(raw_partner)
        partner["notification_channel"] = str(notification_channel or "").strip()
        partner["contact_channel"] = partner["notification_channel"]
        raw_partners[index] = {**raw_partner, **partner}
        save_partners(raw_partners, partners_file)
        return normalize_partner(raw_partners[index])
    return None


def update_partner_slack_user(
    partner_name: str,
    slack_user_id: str,
    partners_file: Path = PARTNERS_FILE,
) -> dict[str, Any] | None:
    normalized_target_name = normalize_text(partner_name)
    normalized_slack_user_id = str(slack_user_id or "").strip()
    if not normalized_slack_user_id:
        return None
    raw_partners = _load_raw_partners(partners_file)
    for index, raw_partner in enumerate(raw_partners):
        if normalize_text(raw_partner.get("name", "")) != normalized_target_name:
            continue
        partner = normalize_partner(raw_partner)
        partner["slack_user_id"] = normalized_slack_user_id
        raw_partners[index] = {**raw_partner, **partner}
        save_partners(raw_partners, partners_file)
        return normalize_partner(raw_partners[index])
    return None


def partner_supports_service(partner: dict[str, Any], service_category: str) -> bool:
    partner = normalize_partner(partner)
    target_service = normalize_service_category(service_category)
    return any(
        normalize_service_category(str(service)) == target_service
        for service in partner.get("services_supported", [])
    )


def partner_covers_location(partner: dict[str, Any], location: str) -> bool:
    partner = normalize_partner(partner)
    target_location = normalize_text(location)
    return any(normalize_text(existing_location) == target_location for existing_location in partner.get("coverage_locations", []))


def partner_has_regional_coverage(partner: dict[str, Any]) -> bool:
    normalized_locations = [normalize_text(location) for location in normalize_partner(partner).get("coverage_locations", [])]
    return any(location in {"all", "regional", "region", "district"} for location in normalized_locations)


def get_needed_service_category(risk_data: dict[str, Any]) -> str:
    raw_category = str(risk_data.get("needed_service_category") or risk_data.get("service_category") or risk_data.get("service") or "").strip()
    return normalize_service_category(raw_category)


def build_selected_partner(partner: dict[str, Any]) -> dict[str, Any]:
    partner = normalize_partner(partner)
    return {
        "name": partner.get("name", "Unknown"),
        "partner_id": partner.get("partner_id", ""),
        "services": partner.get("services_supported", []),
        "distance_km": partner.get("distance_km", 0),
        "capacity": partner.get("capacity_status", "UNKNOWN").lower(),
        "capacity_status": partner.get("capacity_status", "UNKNOWN"),
        "approval_status": partner.get("approval_status", "UNKNOWN"),
        "current_load": partner.get("current_load", 0),
        "max_load": partner.get("max_load", 0),
        "contact_channel": partner.get("contact_channel", "Unknown"),
        "notification_channel": get_partner_notification_channel(partner),
        "notes": partner.get("notes", ""),
    }


def _service_match_score(partner: dict[str, Any], risk_data: dict[str, Any]) -> tuple[float, bool]:
    target_service_name = normalize_text(risk_data.get("service", ""))
    target_category = get_needed_service_category(risk_data)
    supported_services = [normalize_text(service) for service in normalize_partner(partner).get("services_supported", [])]

    if target_service_name and target_service_name in supported_services:
        return 1.0, True
    if any(normalize_service_category(service) == target_category for service in supported_services):
        return 0.7, False
    return 0.0, False


def _location_match_score(partner: dict[str, Any], location: str) -> tuple[float, bool]:
    if partner_covers_location(partner, location):
        return 1.0, True
    if partner_has_regional_coverage(partner):
        return 0.5, False
    return 0.0, False


def _capacity_score(partner: dict[str, Any]) -> float:
    normalized_partner = normalize_partner(partner)
    capacity_status = normalized_partner.get("capacity_status", "UNKNOWN")
    if capacity_status == "AVAILABLE":
        score = 1.0
    elif capacity_status == "LIMITED":
        score = 0.55
    elif capacity_status == "UNKNOWN":
        score = 0.2
    else:
        score = 0.0

    current_load = int(normalized_partner.get("current_load", 0) or 0)
    max_load = max(int(normalized_partner.get("max_load", 1) or 1), 1)
    load_ratio = min(current_load / max_load, 1.0)
    return max(score * (1 - (load_ratio * 0.5)), 0.0)


def _past_response_score(partner: dict[str, Any]) -> float:
    last_response_status = str(normalize_partner(partner).get("last_response_status", "NONE")).strip().upper()
    if last_response_status == "ACCEPTED":
        return 1.0
    if last_response_status == "MORE_INFO":
        return 0.45
    if last_response_status == "DECLINED":
        return 0.1
    return 0.6


def _urgency_score(exact_service_match: bool, exact_location_match: bool, urgency_level: int) -> float:
    if urgency_level >= 2 and exact_service_match and exact_location_match:
        return 1.0
    if urgency_level >= 2 and (exact_service_match or exact_location_match):
        return 0.6
    if exact_service_match and exact_location_match:
        return 0.5
    return 0.2


def build_reasoning(partner: dict[str, Any], location: str, risk_data: dict[str, Any], score: int) -> list[str]:
    normalized_partner = normalize_partner(partner)
    target_service_name = str(risk_data.get("service", "")).strip() or str(risk_data.get("needed_service_category", "")).strip()
    reasoning = []

    if partner_supports_service(normalized_partner, target_service_name):
        reasoning.append(f"Supports {risk_data.get('service', target_service_name)}")
    else:
        reasoning.append("Supports a related service category")

    if partner_covers_location(normalized_partner, location):
        reasoning.append(f"Covers {location}")
    elif partner_has_regional_coverage(normalized_partner):
        reasoning.append("Has broader regional coverage")

    capacity_status = normalized_partner.get("capacity_status", "UNKNOWN")
    reasoning.append(f"Capacity is {capacity_status}")
    reasoning.append("Approved partner")
    if score >= 90:
        reasoning.append("Strong overall fit")

    return reasoning[:4]


def _build_ranked_partner_entry(partner: dict[str, Any], score: int, reasoning: list[str]) -> dict[str, Any]:
    normalized_partner = normalize_partner(partner)
    return {
        "name": normalized_partner.get("name", "Unknown"),
        "partner_id": normalized_partner.get("partner_id", ""),
        "score": score,
        "capacity_status": normalized_partner.get("capacity_status", "UNKNOWN"),
        "current_load": normalized_partner.get("current_load", 0),
        "max_load": normalized_partner.get("max_load", 0),
        "reasoning": reasoning,
    }


def _score_partner(partner: dict[str, Any], risk_data: dict[str, Any]) -> tuple[int, list[str]]:
    normalized_partner = normalize_partner(partner)
    weights = normalized_partner.get("score_weights", DEFAULT_SCORE_WEIGHTS)
    urgency_level = int(risk_data.get("crisis_level", risk_data.get("urgency_level", 0)) or 0)
    location = str(risk_data.get("location", "")).strip()

    service_score, exact_service_match = _service_match_score(normalized_partner, risk_data)
    location_score, exact_location_match = _location_match_score(normalized_partner, location)
    capacity_score = _capacity_score(normalized_partner)
    past_response_score = _past_response_score(normalized_partner)
    urgency_score = _urgency_score(exact_service_match, exact_location_match, urgency_level)

    total_score = (
        (service_score * weights.get("service_match", DEFAULT_SCORE_WEIGHTS["service_match"]))
        + (location_score * weights.get("location_match", DEFAULT_SCORE_WEIGHTS["location_match"]))
        + (capacity_score * weights.get("capacity", DEFAULT_SCORE_WEIGHTS["capacity"]))
        + (past_response_score * weights.get("past_response", DEFAULT_SCORE_WEIGHTS["past_response"]))
        + (urgency_score * weights.get("urgency", DEFAULT_SCORE_WEIGHTS["urgency"]))
    )

    score = max(0, min(int(round(total_score)), 99))
    reasoning = build_reasoning(normalized_partner, location, risk_data, score)
    return score, reasoning


def update_partner_response(partner_name: str, response_status: str, partners_file: Path = PARTNERS_FILE) -> dict[str, Any] | None:
    normalized_target_name = normalize_text(partner_name)
    normalized_response = str(response_status or "").strip().upper()
    if normalized_response not in {"ACCEPTED", "MORE_INFO", "DECLINED"}:
        return None

    raw_partners = _load_raw_partners(partners_file)
    updated_partner = None

    for index, raw_partner in enumerate(raw_partners):
        if normalize_text(raw_partner.get("name", "")) != normalized_target_name:
            continue

        partner = normalize_partner(raw_partner)
        partner["last_response_status"] = normalized_response
        partner["last_response_at"] = utc_now()

        if normalized_response == "ACCEPTED":
            current_load = int(partner.get("current_load", 0) or 0)
            max_load = max(int(partner.get("max_load", 1) or 1), 1)
            if current_load < max_load:
                current_load += 1
            partner["current_load"] = current_load
            if current_load >= max_load:
                partner["capacity_status"] = "FULL"
            elif current_load > 0:
                partner["capacity_status"] = "LIMITED"
            else:
                partner["capacity_status"] = "AVAILABLE"

        raw_partners[index] = {
            **raw_partner,
            **partner,
            "services_supported": partner.get("services_supported", []),
            "coverage_locations": partner.get("coverage_locations", []),
            "notification_channel": partner.get("notification_channel", "Unknown"),
            "contact_channel": partner.get("contact_channel", "Unknown"),
            "capacity_status": partner.get("capacity_status", "UNKNOWN"),
            "current_load": partner.get("current_load", 0),
            "max_load": partner.get("max_load", 0),
            "last_response_status": partner.get("last_response_status", "NONE"),
            "last_response_at": partner.get("last_response_at", ""),
            "approval_status": partner.get("approval_status", APPROVED_STATUS),
            "score_weights": partner.get("score_weights", DEFAULT_SCORE_WEIGHTS),
        }
        updated_partner = normalize_partner(raw_partners[index])
        break

    if updated_partner is None:
        return None

    save_partners(raw_partners, partners_file)
    return updated_partner


def find_replacement_partner_tool(risk_data: dict[str, Any]) -> dict[str, Any]:
    location = str(risk_data.get("location", "")).strip()
    needed_service_category = get_needed_service_category(risk_data)

    print(f"Partner Resource Tool called for: {location} / {needed_service_category}")

    query = {
        "location": location,
        "needed_service_category": needed_service_category,
    }

    if not location or not needed_service_category:
        return {
            "tool_name": "partner_resource_matcher",
            "status": "no_match",
            "query": query,
            "selected_partner": None,
            "score": 0,
            "reasoning": ["No partner matched the required service and location"],
            "ranked_partners": [],
        }

    approved_partners = [
        partner
        for partner in load_partners()
        if is_partner_approved(partner) and is_partner_routable(partner)
    ]
    service_matches = [partner for partner in approved_partners if partner_supports_service(partner, needed_service_category)]
    candidate_partners = service_matches or approved_partners

    if not candidate_partners:
        return {
            "tool_name": "partner_resource_matcher",
            "status": "no_match",
            "query": query,
            "selected_partner": None,
            "score": 0,
            "reasoning": ["No partner matched the required service and location"],
            "ranked_partners": [],
        }

    non_full_partners = [partner for partner in candidate_partners if normalize_partner(partner).get("capacity_status") != "FULL"]
    eligible_partners = non_full_partners or candidate_partners

    scored_partners = []
    for partner in eligible_partners:
        score, reasoning = _score_partner(partner, risk_data)
        scored_partners.append((normalize_partner(partner), score, reasoning))

    scored_partners.sort(
        key=lambda item: (
            -item[1],
            item[0].get("distance_km", 0),
            item[0].get("name", ""),
        )
    )

    selected_partner, selected_score, selected_reasoning = scored_partners[0]
    ranked_partners = [
        _build_ranked_partner_entry(partner, score, reasoning)
        for partner, score, reasoning in scored_partners
    ]

    return {
        "tool_name": "partner_resource_matcher",
        "status": "success",
        "query": query,
        "selected_partner": build_selected_partner(selected_partner),
        "score": selected_score,
        "reasoning": selected_reasoning,
        "ranked_partners": ranked_partners,
    }
