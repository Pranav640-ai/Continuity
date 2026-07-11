from typing import Any


def build_handoff_plan(risk_data: dict[str, Any], selected_partner: dict[str, Any] | None) -> dict[str, Any]:
    if not selected_partner:
        return {
            "service": risk_data.get("service", "Unknown"),
            "location": risk_data.get("location", "Unknown"),
            "affected_group": risk_data.get("affected_group", "Unknown"),
            "deadline": risk_data.get("deadline", "Unknown"),
            "current_team": risk_data.get("current_team", "Unknown"),
            "replacement_partner": None,
            "partner_contact_channel": None,
            "next_actions": [
                "Escalate to coordination team.",
            ],
        }

    partner_name = selected_partner.get("name", "Unknown")
    partner_contact_channel = selected_partner.get("contact_channel")

    return {
        "service": risk_data.get("service", "Unknown"),
        "location": risk_data.get("location", "Unknown"),
        "affected_group": risk_data.get("affected_group", "Unknown"),
        "deadline": risk_data.get("deadline", "Unknown"),
        "current_team": risk_data.get("current_team", "Unknown"),
        "replacement_partner": partner_name,
        "partner_contact_channel": partner_contact_channel,
        "next_actions": [
            f"Confirm {partner_name} capacity.",
            "Share service summary securely.",
            "Arrange field visit date.",
            "Notify field coordinator and partner contact.",
        ],
    }