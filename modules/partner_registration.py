from __future__ import annotations

import json
from typing import Any


REGISTRATION_CALLBACK_ID = "continuity_partner_registration_modal"


def encode_metadata(metadata: dict[str, Any]) -> str:
    return json.dumps(metadata or {}, ensure_ascii=True)


def decode_metadata(metadata: str | None) -> dict[str, Any]:
    if not metadata:
        return {}
    try:
        return json.loads(metadata)
    except (TypeError, ValueError):
        return {}


def build_partner_registration_modal(source_channel_id: str = "") -> dict[str, Any]:
    return {
        "type": "modal",
        "callback_id": REGISTRATION_CALLBACK_ID,
        "title": {"type": "plain_text", "text": "Register partner"},
        "submit": {"type": "plain_text", "text": "Submit"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "private_metadata": encode_metadata({"source_channel_id": source_channel_id}),
        "blocks": [
            {
                "type": "input",
                "block_id": "partner_name_input",
                "label": {"type": "plain_text", "text": "Partner name"},
                "element": {"type": "plain_text_input", "action_id": "value"},
            },
            {
                "type": "input",
                "block_id": "services_supported_input",
                "label": {"type": "plain_text", "text": "Services supported"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "value",
                    "placeholder": {"type": "plain_text", "text": "School Feeding Program, Food Security"},
                },
            },
            {
                "type": "input",
                "block_id": "locations_covered_input",
                "label": {"type": "plain_text", "text": "Locations covered"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "value",
                    "placeholder": {"type": "plain_text", "text": "Koramangala, North Clinic Area"},
                },
            },
            {
                "type": "input",
                "block_id": "capacity_status_input",
                "label": {"type": "plain_text", "text": "Capacity status"},
                "element": {
                    "type": "static_select",
                    "action_id": "value",
                    "initial_option": {
                        "text": {"type": "plain_text", "text": "UNKNOWN"},
                        "value": "UNKNOWN",
                    },
                    "options": [
                        {"text": {"type": "plain_text", "text": "UNKNOWN"}, "value": "UNKNOWN"},
                        {"text": {"type": "plain_text", "text": "AVAILABLE"}, "value": "AVAILABLE"},
                        {"text": {"type": "plain_text", "text": "LIMITED"}, "value": "LIMITED"},
                        {"text": {"type": "plain_text", "text": "FULL"}, "value": "FULL"},
                    ],
                },
            },
            {
                "type": "input",
                "block_id": "route_type_input",
                "label": {"type": "plain_text", "text": "Route type"},
                "element": {
                    "type": "static_select",
                    "action_id": "value",
                    "initial_option": {
                        "text": {"type": "plain_text", "text": "Channel"},
                        "value": "CHANNEL",
                    },
                    "options": [
                        {"text": {"type": "plain_text", "text": "Channel"}, "value": "CHANNEL"},
                        {"text": {"type": "plain_text", "text": "Slack user"}, "value": "USER"},
                    ],
                },
            },
            {
                "type": "input",
                "block_id": "route_value_input",
                "label": {"type": "plain_text", "text": "Route"},
                "hint": {"type": "plain_text", "text": "For Channel use #partner-channel or C12345678. For Slack user choose Slack user above, then use @user or U12345678."},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "value",
                    "placeholder": {"type": "plain_text", "text": "#partner-carebridge or C12345678"},
                },
            },
            {
                "type": "input",
                "optional": True,
                "block_id": "constraints_input",
                "label": {"type": "plain_text", "text": "Constraints"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "value",
                    "multiline": True,
                    "placeholder": {"type": "plain_text", "text": "Weekend only, limited cold-chain capacity"},
                },
            },
        ],
    }


def build_partner_review_blocks(partner: dict[str, Any], include_actions: bool = True) -> list[dict[str, Any]]:
    partner_name = str(partner.get("name", "Unknown")).strip() or "Unknown"
    approval_status = str(partner.get("approval_status", "PENDING_REVIEW")).strip().upper() or "PENDING_REVIEW"
    services = ", ".join(partner.get("services_supported", [])) or "Not provided"
    locations = ", ".join(partner.get("coverage_locations", [])) or "Not provided"
    constraints = ", ".join(partner.get("constraints", [])) or "None shared"
    notification_channel = str(partner.get("notification_channel", "")).strip() or "Not provided"
    slack_user_id = str(partner.get("slack_user_id", "")).strip() or "Not provided"
    route_ready = "Yes" if notification_channel != "Not provided" or slack_user_id != "Not provided" else "No"
    route_lines = [
        f"*Ready:* {route_ready}",
        f"*Channel:* {notification_channel}",
        f"*Slack user:* {slack_user_id}",
    ]
    header_text = {
        "APPROVED": "Partner approved",
        "INACTIVE": "Partner inactive",
    }.get(approval_status, "Partner review needed")
    blocks = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": header_text},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Partner*\n{partner_name}"},
                {"type": "mrkdwn", "text": f"*Status*\n{approval_status.replace('_', ' ').title()}"},
                {"type": "mrkdwn", "text": f"*Capacity*\n{partner.get('capacity_status', 'UNKNOWN')}"},
            ],
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Coverage*\n*Services:* {services}\n*Locations:* {locations}"},
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "*Route*\n" + "\n".join(route_lines)},
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Constraints*\n{constraints}"},
        },
    ]
    if include_actions and approval_status == "PENDING_REVIEW":
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Approve Partner"},
                        "action_id": "approve_partner_registration",
                        "value": partner_name,
                        "style": "primary",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Deactivate Partner"},
                        "action_id": "deactivate_partner_registration",
                        "value": partner_name,
                        "style": "danger",
                    },
                ],
            }
        )
    return blocks
