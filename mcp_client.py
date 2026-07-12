from __future__ import annotations

import logging
import os
from typing import Any

import requests

import database
from core import crisis_context
from core.partner_matcher import find_replacement_partner_result


logger = logging.getLogger(__name__)
MCP_SERVER_URL = os.getenv("MCP_SERVER_URL", "http://127.0.0.1:8080").rstrip("/")
_TIMEOUT_SECONDS = float(os.getenv("MCP_TIMEOUT_SECONDS", "20") or 20)


def _structured_error(tool_name: str, error: str) -> dict[str, Any]:
    return {
        "ok": False,
        "tool": tool_name,
        "error": str(error or "unknown_error"),
        "fallback_used": True,
    }


def _structured_success(tool_name: str, result: dict[str, Any], fallback_used: bool = False, error: str = "") -> dict[str, Any]:
    response = {
        "ok": True,
        "tool": tool_name,
        "result": result,
        "fallback_used": bool(fallback_used),
    }
    if error:
        response["error"] = str(error)
    return response


def _request_json(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    base_url = os.getenv("MCP_SERVER_URL", MCP_SERVER_URL).rstrip("/")
    url = f"{base_url}{path}"
    try:
        if method.upper() == "POST":
            response = requests.post(url, json=payload, timeout=_TIMEOUT_SECONDS)
        else:
            response = requests.request(
                method=method.upper(),
                url=url,
                json=payload,
                timeout=_TIMEOUT_SECONDS,
            )
        response.raise_for_status()
    except requests.RequestException as error:
        logger.exception("MCP connection error for %s %s", method.upper(), url)
        return _structured_error(path.strip("/") or "mcp", str(error))

    try:
        response_json = response.json()
    except ValueError as error:
        logger.exception("Bad JSON response from MCP server for %s", url)
        return _structured_error(path.strip("/") or "mcp", f"bad_json_response: {error}")

    return {
        "ok": True,
        "result": response_json,
        "fallback_used": False,
    }


def list_tools() -> dict[str, Any]:
    response = _request_json("GET", "/tools")
    if not response.get("ok"):
        return _structured_error("list_tools", response.get("error", "mcp_unreachable"))
    return _structured_success("list_tools", response.get("result", {}))


def call_tool(tool_name: str, params: dict[str, Any]) -> dict[str, Any]:
    response = _request_json("POST", f"/tools/{tool_name}", params)
    if not response.get("ok"):
        return _structured_error(tool_name, response.get("error", "mcp_unreachable"))
    return _structured_success(tool_name, response.get("result", {}))


def _direct_match_partner(service_type: str, location: str, urgency_level: int = 0) -> dict[str, Any]:
    tool_result = find_replacement_partner_result(
        {
            "needed_service_category": service_type,
            "location": location,
        }
    )
    selected_partner = tool_result.get("selected_partner")
    if not selected_partner:
        return {
            "partner_name": None,
            "contact_channel": None,
            "slack_user_id": "",
            "capacity": None,
            "distance": None,
            "match_reasoning": tool_result.get("reasoning", ["No partner matched the required service and location"]),
            "confidence_score": 0,
            "services": [],
            "notes": "",
            "status": tool_result.get("status", "no_match"),
        }

    confidence_score = min(60 + (len(tool_result.get("reasoning", [])) * 8) + (max(0, urgency_level) * 5), 99)
    return {
        "partner_name": selected_partner.get("name"),
        "contact_channel": selected_partner.get("contact_channel") or selected_partner.get("notification_channel"),
        "slack_user_id": selected_partner.get("slack_user_id", ""),
        "capacity": selected_partner.get("capacity_status") or selected_partner.get("capacity"),
        "distance": selected_partner.get("distance_km"),
        "match_reasoning": tool_result.get("reasoning", []),
        "confidence_score": confidence_score,
        "services": selected_partner.get("services", []),
        "notes": selected_partner.get("notes", ""),
        "status": tool_result.get("status", "success"),
    }


def _normalize_partner_response(payload: dict[str, Any]) -> dict[str, Any]:
    selected_partner = None
    if payload.get("partner_name"):
        selected_partner = {
            "name": payload.get("partner_name"),
            "services": payload.get("services", []),
            "distance_km": payload.get("distance"),
            "capacity": payload.get("capacity"),
            "capacity_status": payload.get("capacity"),
            "contact_channel": payload.get("contact_channel"),
            "notification_channel": payload.get("contact_channel"),
            "slack_user_id": payload.get("slack_user_id", ""),
            "notes": payload.get("notes", ""),
        }
    return {
        "status": payload.get("status", "no_match"),
        "selected_partner": selected_partner,
        "reasoning": payload.get("match_reasoning", []),
        "confidence_score": int(payload.get("confidence_score", 0) or 0),
    }


def match_partner(service_type: str, location: str, urgency_level: int = 0) -> dict[str, Any]:
    tool_name = "partner_resource_matcher"
    response = call_tool(
        tool_name,
        {
            "service_type": service_type,
            "location": location,
            "urgency_level": urgency_level,
        },
    )

    if response.get("ok"):
        normalized = _normalize_partner_response(response.get("result", {}))
        return {
            **response,
            **normalized,
        }

    fallback_payload = _direct_match_partner(service_type, location, urgency_level)
    normalized = _normalize_partner_response(fallback_payload)
    return {
        **_structured_success(tool_name, fallback_payload, fallback_used=True, error=response.get("error", "")),
        **normalized,
    }


def check_handoff_ready(case_id: str, partner_name: str | None = None) -> dict[str, Any]:
    tool_name = "handoff_requirements_checker"
    response = call_tool(
        tool_name,
        {
            "case_id": str(case_id or "").strip(),
            "partner_name": str(partner_name or "").strip(),
        },
    )
    if response.get("ok"):
        payload = response.get("result", {})
        return {
            **response,
            "ready": bool(payload.get("ready")),
            "missing_fields": payload.get("missing_fields", []),
            "warnings": payload.get("warnings", []),
        }

    case_data = database.get_case(case_id) or {}
    required_fields = {
        "service": case_data.get("service"),
        "location": case_data.get("location"),
        "affected_group": case_data.get("affected_group"),
        "deadline": case_data.get("deadline"),
        "current_team": case_data.get("current_team"),
        "partner_name": partner_name,
    }
    missing_fields = [field for field, value in required_fields.items() if not str(value or "").strip() or str(value) == "Unknown"]
    warnings = []
    if not case_data:
        logger.exception("Missing case during handoff fallback: %s", case_id)
        warnings.append("Case record was not found.")
    if not partner_name:
        warnings.append("Replacement partner has not been selected yet.")
    payload = {"ready": len(missing_fields) == 0, "missing_fields": missing_fields, "warnings": warnings}
    return {
        **_structured_success(tool_name, payload, fallback_used=True, error=response.get("error", "")),
        "ready": payload["ready"],
        "missing_fields": payload["missing_fields"],
        "warnings": payload["warnings"],
    }


def get_case_status(case_id: str) -> dict[str, Any]:
    tool_name = "case_status_tracker"
    response = call_tool(tool_name, {"action": "get", "case_id": str(case_id or "").strip()})
    if response.get("ok"):
        payload = response.get("result", {})
        return {
            **response,
            "case": payload.get("case"),
            "status": payload.get("status"),
        }

    case_data = database.get_case(case_id)
    if case_data is None:
        logger.exception("Missing case during case status fallback: %s", case_id)
        return _structured_error(tool_name, f"case_not_found: {case_id}")

    payload = {"case": case_data, "status": case_data.get("status")}
    return {
        **_structured_success(tool_name, payload, fallback_used=True, error=response.get("error", "")),
        "case": case_data,
        "status": case_data.get("status"),
    }


def update_case_status(case_id: str, new_status: str) -> dict[str, Any]:
    tool_name = "case_status_tracker"
    response = call_tool(
        tool_name,
        {
            "action": "update",
            "case_id": str(case_id or "").strip(),
            "new_status": str(new_status or "").strip(),
        },
    )
    if response.get("ok"):
        payload = response.get("result", {})
        return {
            **response,
            "case": payload.get("case"),
            "status": payload.get("status"),
        }

    try:
        database.update_case_status(case_id, new_status)
    except Exception as error:
        logger.exception("Case status fallback update failed for %s", case_id)
        return _structured_error(tool_name, str(error))

    case_data = database.get_case(case_id)
    if case_data is None:
        logger.exception("Missing case after case status fallback update: %s", case_id)
        return _structured_error(tool_name, f"case_not_found: {case_id}")

    payload = {"case": case_data, "status": case_data.get("status")}
    return {
        **_structured_success(tool_name, payload, fallback_used=True, error=response.get("error", "")),
        "case": case_data,
        "status": case_data.get("status"),
    }


def fetch_crisis_context(location: str, signals: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    tool_name = "crisis_context_fetcher"
    payload = {
        "location": str(location or "").strip(),
        "signals": signals or [],
    }
    response = call_tool(tool_name, payload)
    if response.get("ok"):
        result = response.get("result", {})
        return {
            **response,
            "crisis_detected": bool(result.get("crisis_detected")),
            "crisis_type": result.get("crisis_type", "None"),
            "urgency_level": int(result.get("urgency_level", 0) or 0),
            "urgency_label": result.get("urgency_label", crisis_context.get_urgency_label(int(result.get("urgency_level", 0) or 0))),
            "keywords_found": result.get("keywords_found", result.get("crisis_keywords_found", [])),
            "crisis_keywords_found": result.get("crisis_keywords_found", result.get("keywords_found", [])),
        }

    source_signals = signals
    if source_signals is None:
        source_signals = database.get_signals_for_location(location)
    combined_text = "\n".join(str(signal.get("text", "")) for signal in source_signals)
    crisis = crisis_context.detect_crisis_signals(combined_text)
    crisis["urgency_label"] = crisis_context.get_urgency_label(int(crisis.get("urgency_level", 0) or 0))
    crisis["keywords_found"] = crisis.get("crisis_keywords_found", [])
    return {
        **_structured_success(tool_name, crisis, fallback_used=True, error=response.get("error", "")),
        "crisis_detected": bool(crisis.get("crisis_detected")),
        "crisis_type": crisis.get("crisis_type", "None"),
        "urgency_level": int(crisis.get("urgency_level", 0) or 0),
        "urgency_label": crisis.get("urgency_label", "Normal"),
        "keywords_found": crisis.get("keywords_found", []),
        "crisis_keywords_found": crisis.get("crisis_keywords_found", []),
    }
