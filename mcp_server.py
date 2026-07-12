from __future__ import annotations

from typing import Any

from fastapi import FastAPI

import database
from core import crisis_context
from core.handoff_generator import build_handoff_plan
from core.partner_resource_tool import find_replacement_partner_tool


app = FastAPI(title="Continuity MCP Server")
database.init_db()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def build_tool_catalog() -> dict[str, list[str]]:
    return {
        "tools": [
            "partner_resource_matcher",
            "handoff_requirements_checker",
            "case_status_tracker",
            "crisis_context_fetcher",
        ]
    }


def collect_crisis_for_location(location: str, signals: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    source_signals = signals if signals is not None else database.get_signals_for_location(location)
    combined_text = "\n".join(str(signal.get("text", "")) for signal in source_signals)
    crisis = crisis_context.detect_crisis_signals(combined_text)
    crisis["urgency_label"] = crisis_context.get_urgency_label(int(crisis.get("urgency_level", 0)))
    crisis["keywords_found"] = crisis.get("crisis_keywords_found", [])
    return crisis


@app.get("/tools")
def list_tools() -> dict[str, list[str]]:
    return build_tool_catalog()


@app.post("/tools/partner_resource_matcher")
def partner_resource_matcher(payload: dict[str, Any]) -> dict[str, Any]:
    service_type = str(payload.get("service_type", "")).strip()
    location = str(payload.get("location", "")).strip()
    urgency_level = int(payload.get("urgency_level", 0) or 0)
    tool_result = find_replacement_partner_tool(
        {
            "needed_service_category": service_type,
            "location": location,
        }
    )

    selected_partner = tool_result.get("selected_partner") or {}
    confidence_score = 0
    if tool_result.get("status") == "success":
        confidence_score = min(60 + (len(tool_result.get("reasoning", [])) * 8) + (urgency_level * 5), 99)

    return {
        "partner_name": selected_partner.get("name"),
        "contact_channel": selected_partner.get("contact_channel") or selected_partner.get("notification_channel"),
        "slack_user_id": selected_partner.get("slack_user_id", ""),
        "capacity": selected_partner.get("capacity") or selected_partner.get("capacity_status"),
        "distance": selected_partner.get("distance_km"),
        "match_reasoning": tool_result.get("reasoning", []),
        "confidence_score": confidence_score,
        "services": selected_partner.get("services", []),
        "notes": selected_partner.get("notes", ""),
        "status": tool_result.get("status", "no_match"),
    }


@app.post("/tools/handoff_requirements_checker")
def handoff_requirements_checker(payload: dict[str, Any]) -> dict[str, Any]:
    case_id = str(payload.get("case_id", "")).strip()
    partner_name = str(payload.get("partner_name", "")).strip()
    case_data = database.get_case(case_id) or {}
    case_with_partner = dict(case_data)
    case_with_partner["replacement_partner"] = partner_name
    plan = build_handoff_plan(case_with_partner, {"name": partner_name} if partner_name else None)

    required_fields = {
        "service": plan.get("service"),
        "location": plan.get("location"),
        "affected_group": plan.get("affected_group"),
        "deadline": plan.get("deadline"),
        "current_team": plan.get("current_team"),
        "partner_name": partner_name,
    }
    missing_fields = [field for field, value in required_fields.items() if not str(value or "").strip() or str(value) == "Unknown"]
    warnings = []
    if not partner_name:
        warnings.append("Replacement partner has not been selected yet.")
    if not case_data:
        warnings.append("Case record was not found.")

    return {
        "ready": len(missing_fields) == 0,
        "missing_fields": missing_fields,
        "warnings": warnings,
    }


@app.post("/tools/case_status_tracker")
def case_status_tracker(payload: dict[str, Any]) -> dict[str, Any]:
    action = str(payload.get("action", "get")).strip().lower()
    case_id = str(payload.get("case_id", "")).strip()
    new_status = str(payload.get("new_status", "")).strip()

    if action == "update" and case_id and new_status:
        database.update_case_status(case_id, new_status)

    case_data = database.get_case(case_id) if case_id else None
    return {
        "case": case_data,
        "status": case_data.get("status") if case_data else None,
    }


@app.post("/tools/crisis_context_fetcher")
def crisis_context_fetcher(payload: dict[str, Any]) -> dict[str, Any]:
    location = str(payload.get("location", "")).strip()
    provided_signals = payload.get("signals")
    signals = provided_signals if isinstance(provided_signals, list) else None
    return collect_crisis_for_location(location, signals=signals)
