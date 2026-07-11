from typing import Any

from core.partner_resource_tool import find_replacement_partner_tool


def find_replacement_partner_result(risk_data: dict[str, Any]) -> dict[str, Any]:
    return find_replacement_partner_tool(risk_data)


def find_best_partner(service_category: str, location: str, risk_data: dict[str, Any] | None = None) -> dict[str, Any] | None:
    tool_input = dict(risk_data or {})
    tool_input["location"] = location
    tool_input["needed_service_category"] = tool_input.get("needed_service_category") or service_category
    tool_result = find_replacement_partner_result(tool_input)
    return tool_result.get("selected_partner")
