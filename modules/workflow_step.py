from __future__ import annotations

import time
from typing import Any

import database
import mcp_client
from modules import state_machine


STEP_CALLBACK_ID = "flag_service_continuity_risk"
STEP_NAME = "Flag Service Continuity Risk"
CREATE_CASE_MODAL_CALLBACK_ID = "continuity_create_case_modal"

SERVICE_AFFECTED_GROUPS = {
    "TB Medicine Distribution": "TB patients",
    "Maternal Health Mobile Clinic": "mothers and children",
    "School Feeding Program": "school children",
    "Nutrition Support": "malnourished children",
    "Emergency Supply Delivery": "affected households",
}

URGENCY_DEADLINES = {
    "Critical": "48 hours",
    "High": "7 days",
    "Medium": "21 days",
    "Low": "30 days",
}

SERVICE_CATEGORIES = {
    "TB Medicine Distribution": "tb medicine",
    "Maternal Health Mobile Clinic": "maternal health",
    "School Feeding Program": "food distribution",
    "Nutrition Support": "nutrition",
    "Emergency Supply Delivery": "logistics",
}

SERVICE_ALIASES = {
    "tb medicine": "TB Medicine Distribution",
    "tb medicine distribution": "TB Medicine Distribution",
    "tb meds": "TB Medicine Distribution",
    "maternal health": "Maternal Health Mobile Clinic",
    "maternal health mobile clinic": "Maternal Health Mobile Clinic",
    "mobile clinic": "Maternal Health Mobile Clinic",
    "school feeding": "School Feeding Program",
    "school feeding program": "School Feeding Program",
    "feeding": "School Feeding Program",
    "nutrition": "Nutrition Support",
    "nutrition support": "Nutrition Support",
    "emergency supply": "Emergency Supply Delivery",
    "emergency supply delivery": "Emergency Supply Delivery",
    "supply delivery": "Emergency Supply Delivery",
}


def build_case_id(location: str) -> str:
    return f"case_{str(location or 'Unknown').strip().replace(' ', '_')}_{int(time.time())}"


def normalize_service_type(service_type: str) -> str:
    cleaned = str(service_type or "").strip()
    if not cleaned:
        return "Emergency Supply Delivery"
    lowered = cleaned.lower()
    return SERVICE_ALIASES.get(lowered, cleaned.title())


def build_workflow_confirmation_blocks(case_data: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "Continuity created a case"},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Case ID*\n{case_data.get('id', 'Unknown')}"},
                {"type": "mrkdwn", "text": f"*Risk Level*\n{case_data.get('risk_level', 'Unknown')}"},
                {"type": "mrkdwn", "text": f"*Suggested Partner*\n{case_data.get('replacement_partner') or 'Not selected'}"},
                {"type": "mrkdwn", "text": f"*Location*\n{case_data.get('location', 'Unknown')}"},
            ],
        },
    ]


def build_workflow_input_blocks(initial_location: str = "") -> list[dict[str, Any]]:
    location_element: dict[str, Any] = {
        "type": "plain_text_input",
        "action_id": "value",
        "placeholder": {"type": "plain_text", "text": "Koramangala"},
    }
    if initial_location:
        location_element["initial_value"] = initial_location

    return [
        {
            "type": "input",
            "block_id": "location_input",
            "element": location_element,
            "label": {"type": "plain_text", "text": "Location"},
        },
        {
            "type": "input",
            "block_id": "service_type_input",
            "element": {
                "type": "plain_text_input",
                "action_id": "value",
                "placeholder": {"type": "plain_text", "text": "School Feeding Program"},
            },
            "label": {"type": "plain_text", "text": "Service Type"},
        },
        {
            "type": "input",
            "block_id": "urgency_level_input",
            "element": {
                "type": "static_select",
                "action_id": "value",
                "options": [
                    {"text": {"type": "plain_text", "text": "Low"}, "value": "Low"},
                    {"text": {"type": "plain_text", "text": "Medium"}, "value": "Medium"},
                    {"text": {"type": "plain_text", "text": "High"}, "value": "High"},
                    {"text": {"type": "plain_text", "text": "Critical"}, "value": "Critical"},
                ],
            },
            "label": {"type": "plain_text", "text": "Urgency Level"},
        },
    ]


def build_create_case_modal(channel_id: str | None = None, initial_location: str = "") -> dict[str, Any]:
    return {
        "type": "modal",
        "callback_id": CREATE_CASE_MODAL_CALLBACK_ID,
        "title": {"type": "plain_text", "text": "Continuity"},
        "submit": {"type": "plain_text", "text": "Create Case"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "private_metadata": str(channel_id or ""),
        "blocks": build_workflow_input_blocks(initial_location),
    }


def create_case_from_workflow_inputs(location: str, service_type: str, urgency_level: str) -> dict[str, Any]:
    location = str(location or "").strip() or "Unknown"
    service_type = normalize_service_type(service_type)
    urgency_level = str(urgency_level or "").strip().title() or "High"

    affected_group = SERVICE_AFFECTED_GROUPS.get(service_type, "people in need")
    deadline = URGENCY_DEADLINES.get(urgency_level, "7 days")
    needed_service_category = SERVICE_CATEGORIES.get(service_type, "nonprofit_ops")

    partner_result = mcp_client.match_partner(
        needed_service_category,
        location,
        {"Low": 0, "Medium": 1, "High": 2, "Critical": 3}.get(urgency_level, 2),
    )
    selected_partner = partner_result.get("selected_partner")

    case_data = {
        "id": build_case_id(location),
        "service": service_type,
        "location": location,
        "affected_group": affected_group,
        "deadline": deadline,
        "current_team": "Workflow Builder Intake",
        "replacement_partner": selected_partner.get("name") if selected_partner else "",
        "partner_contact_channel": selected_partner.get("contact_channel") if selected_partner else "",
        "status": state_machine.DETECTED,
        "risk_level": urgency_level,
        "confidence_score": 85 if urgency_level in {"High", "Critical"} else 70,
        "needed_service_category": needed_service_category,
        "service_category": needed_service_category,
        "problem": f"Workflow Builder flagged {service_type} in {location} as {urgency_level.lower()} urgency.",
        "evidence": [
            {
                "channel": "workflow_builder",
                "text": f"{service_type} flagged for {location} with {urgency_level} urgency.",
                "reason": "Workflow Builder intake",
            }
        ],
    }

    saved_case = database.save_case(case_data)
    database.log_event(saved_case["id"], "workflow_case_created", "workflow_builder", f"{service_type} / {urgency_level}")
    return saved_case


def build_workflow_step():
    from slack_bolt.workflows.step import WorkflowStep

    workflow_step = WorkflowStep.builder(STEP_CALLBACK_ID)

    @workflow_step.edit
    def edit(ack, configure):
        ack()
        configure(blocks=build_workflow_input_blocks())

    @workflow_step.save
    def save(ack, view, update):
        ack()
        values = view["state"]["values"]
        location = values["location_input"]["value"]["value"]
        service_type = values["service_type_input"]["value"]["value"]
        urgency_level = values["urgency_level_input"]["value"]["selected_option"]["value"]
        update(
            inputs={
                "location": {"value": location},
                "service_type": {"value": service_type},
                "urgency_level": {"value": urgency_level},
            },
            outputs=[
                {"type": "text", "name": "case_id", "label": "Case ID"},
                {"type": "text", "name": "risk_level", "label": "Risk Level"},
                {"type": "text", "name": "suggested_partner", "label": "Suggested Partner"},
            ],
        )

    @workflow_step.execute
    def execute(step, complete, fail, client=None, body=None):
        try:
            inputs = step.get("inputs", {})
            location = inputs.get("location", {}).get("value", "")
            service_type = inputs.get("service_type", {}).get("value", "")
            urgency_level = inputs.get("urgency_level", {}).get("value", "")
            case_data = create_case_from_workflow_inputs(location, service_type, urgency_level)
            complete(
                outputs={
                    "case_id": case_data.get("id", ""),
                    "risk_level": case_data.get("risk_level", ""),
                    "suggested_partner": case_data.get("replacement_partner") or "",
                }
            )
            channel_id = None
            if isinstance(body, dict):
                channel_id = body.get("channel", {}).get("id") or body.get("event", {}).get("channel")
            if client and channel_id:
                client.chat_postMessage(
                    channel=channel_id,
                    text="Continuity created a case.",
                    blocks=build_workflow_confirmation_blocks(case_data),
                )
        except Exception as error:
            fail(error={"message": f"Unable to create workflow case: {error}"})

    return workflow_step
