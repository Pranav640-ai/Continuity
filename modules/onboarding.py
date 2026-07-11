from __future__ import annotations

import json
from typing import Any

from cards.common import format_case_footer


WELCOME_CALLBACK_ID = "onboarding_welcome"
CHANNELS_CALLBACK_ID = "onboarding_channels"
DIGEST_CALLBACK_ID = "onboarding_digest"
PARTNERS_CALLBACK_ID = "onboarding_partners"
START_BUTTON_ACTION_ID = "start_onboarding"


def _metadata_dict(
    source_channel_id: str = "",
    organization_name: str = "",
    monitored_channels: list[dict[str, str]] | None = None,
    digest_channel_id: str = "",
    digest_channel_name: str = "",
    digest_time: str = "08:00",
    approval_channel_id: str = "",
    approval_channel_name: str = "",
    escalation_channel_id: str = "",
    escalation_channel_name: str = "",
) -> dict[str, Any]:
    return {
        "source_channel_id": source_channel_id,
        "organization_name": organization_name,
        "monitored_channels": monitored_channels or [],
        "digest_channel_id": digest_channel_id,
        "digest_channel_name": digest_channel_name,
        "digest_time": digest_time or "08:00",
        "approval_channel_id": approval_channel_id,
        "approval_channel_name": approval_channel_name,
        "escalation_channel_id": escalation_channel_id,
        "escalation_channel_name": escalation_channel_name,
    }


def encode_metadata(metadata: dict[str, Any]) -> str:
    return json.dumps(metadata, ensure_ascii=True)


def decode_metadata(metadata: str | None) -> dict[str, Any]:
    if not metadata:
        return _metadata_dict()
    try:
        parsed = json.loads(metadata)
    except (TypeError, ValueError):
        return _metadata_dict()
    return _metadata_dict(
        source_channel_id=str(parsed.get("source_channel_id", "")),
        organization_name=str(parsed.get("organization_name", "")),
        monitored_channels=list(parsed.get("monitored_channels") or []),
        digest_channel_id=str(parsed.get("digest_channel_id", "")),
        digest_channel_name=str(parsed.get("digest_channel_name", "")),
        digest_time=str(parsed.get("digest_time", "08:00")),
        approval_channel_id=str(parsed.get("approval_channel_id", "")),
        approval_channel_name=str(parsed.get("approval_channel_name", "")),
        escalation_channel_id=str(parsed.get("escalation_channel_id", "")),
        escalation_channel_name=str(parsed.get("escalation_channel_name", "")),
    )


def build_welcome_modal(source_channel_id: str = "") -> dict[str, Any]:
    return {
        "type": "modal",
        "callback_id": WELCOME_CALLBACK_ID,
        "title": {"type": "plain_text", "text": "Continuity"},
        "submit": {"type": "plain_text", "text": "Next"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "private_metadata": encode_metadata(_metadata_dict(source_channel_id=source_channel_id)),
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Welcome to Continuity*\nSet up service continuity monitoring for your workspace in about 2 minutes.",
                },
            },
            {
                "type": "input",
                "block_id": "organization_name_input",
                "label": {"type": "plain_text", "text": "Organization name"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "value",
                    "placeholder": {"type": "plain_text", "text": "Regional Service Coordination"},
                },
            },
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": "We will help you choose channels to watch and set a daily briefing."}
                ],
            },
        ],
    }


def build_channels_modal(metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "modal",
        "callback_id": CHANNELS_CALLBACK_ID,
        "title": {"type": "plain_text", "text": "Continuity"},
        "submit": {"type": "plain_text", "text": "Next"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "private_metadata": encode_metadata(metadata),
        "blocks": [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "*Choose monitoring channels*\nPick the Slack channels Continuity should watch for service continuity risks."},
            },
            {
                "type": "input",
                "block_id": "monitoring_channels_input",
                "label": {"type": "plain_text", "text": "Channels to monitor"},
                "element": {
                    "type": "multi_channels_select",
                    "action_id": "value",
                    "placeholder": {"type": "plain_text", "text": "Select channels"},
                },
            },
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": "These channels will be used for live risk detection."}
                ],
            },
        ],
    }


def build_digest_modal(metadata: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "modal",
        "callback_id": DIGEST_CALLBACK_ID,
        "title": {"type": "plain_text", "text": "Continuity"},
        "submit": {"type": "plain_text", "text": "Next"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "private_metadata": encode_metadata(metadata),
        "blocks": [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "*Routing setup*\nChoose where briefings, approvals, and escalations should go."},
            },
            {
                "type": "input",
                "block_id": "digest_channel_input",
                "label": {"type": "plain_text", "text": "Digest channel"},
                "element": {
                    "type": "conversations_select",
                    "action_id": "value",
                    "filter": {"include": ["public", "private"]},
                    "placeholder": {"type": "plain_text", "text": "Select a channel"},
                },
            },
            {
                "type": "input",
                "block_id": "approval_channel_input",
                "label": {"type": "plain_text", "text": "Approval channel"},
                "element": {
                    "type": "conversations_select",
                    "action_id": "value",
                    "filter": {"include": ["public", "private"]},
                    "placeholder": {"type": "plain_text", "text": "Select a channel"},
                },
            },
            {
                "type": "input",
                "block_id": "escalation_channel_input",
                "label": {"type": "plain_text", "text": "Escalation channel"},
                "element": {
                    "type": "conversations_select",
                    "action_id": "value",
                    "filter": {"include": ["public", "private"]},
                    "placeholder": {"type": "plain_text", "text": "Select a channel"},
                },
            },
            {
                "type": "input",
                "optional": True,
                "block_id": "digest_time_input",
                "label": {"type": "plain_text", "text": "Digest time"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "value",
                    "initial_value": metadata.get("digest_time", "08:00") or "08:00",
                    "placeholder": {"type": "plain_text", "text": "08:00"},
                },
            },
        ],
    }


def build_partners_modal(metadata: dict[str, Any]) -> dict[str, Any]:
    monitored_names = [
        f"#{channel.get('channel_name') or channel.get('channel_id', 'unknown')}"
        for channel in metadata.get("monitored_channels", [])
    ]
    summary_text = ", ".join(monitored_names) if monitored_names else "No channels selected"
    digest_channel_name = metadata.get("digest_channel_name") or metadata.get("digest_channel_id") or "Not set"
    approval_channel_name = metadata.get("approval_channel_name") or metadata.get("approval_channel_id") or "Not set"
    escalation_channel_name = metadata.get("escalation_channel_name") or metadata.get("escalation_channel_id") or "Not set"
    if digest_channel_name and not str(digest_channel_name).startswith("#") and digest_channel_name != "Not set":
        digest_channel_name = f"#{digest_channel_name}"
    if approval_channel_name and not str(approval_channel_name).startswith("#") and approval_channel_name != "Not set":
        approval_channel_name = f"#{approval_channel_name}"
    if escalation_channel_name and not str(escalation_channel_name).startswith("#") and escalation_channel_name != "Not set":
        escalation_channel_name = f"#{escalation_channel_name}"

    return {
        "type": "modal",
        "callback_id": PARTNERS_CALLBACK_ID,
        "title": {"type": "plain_text", "text": "Continuity"},
        "submit": {"type": "plain_text", "text": "Finish"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "private_metadata": encode_metadata(metadata),
        "blocks": [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "*Partner setup preview*\nYou can register providers now or manage the partner directory later from Slack."},
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": "*Partners*\nRegister the real providers you want available for handoffs."},
                    {"type": "mrkdwn", "text": f"*Monitoring*\n{summary_text}\n\n*Daily briefing*\n{digest_channel_name} at {metadata.get('digest_time', '08:00')}"},
                    {"type": "mrkdwn", "text": f"*Approval routing*\n{approval_channel_name}"},
                    {"type": "mrkdwn", "text": f"*Escalation routing*\n{escalation_channel_name}"},
                ],
            },
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": "After setup, teams can post field updates in watched channels or open cases directly from Slack."}
                ],
            },
        ],
    }


def build_setup_complete_card(
    organization_name: str,
    monitored_channels: list[dict[str, str]],
    digest_channel_name: str,
    digest_time: str,
    approval_channel_name: str,
    escalation_channel_name: str,
) -> list[dict[str, Any]]:
    sorted_channels = sorted(
        monitored_channels,
        key=lambda channel: str(channel.get("channel_name") or channel.get("channel_id") or "").lower(),
    )
    channel_lines = "\n".join(
        f"📡 #{channel.get('channel_name') or channel.get('channel_id', 'unknown')}"
        for channel in sorted_channels
    ) or "📡 None selected"
    organization = organization_name or "Not provided"
    digest_display = f"#{digest_channel_name}" if digest_channel_name and not str(digest_channel_name).startswith("#") else digest_channel_name
    digest_display = digest_display or "Not configured"
    approval_display = f"#{approval_channel_name}" if approval_channel_name and not str(approval_channel_name).startswith("#") else approval_channel_name
    approval_display = approval_display or "Not configured"
    escalation_display = f"#{escalation_channel_name}" if escalation_channel_name and not str(escalation_channel_name).startswith("#") else escalation_channel_name
    escalation_display = escalation_display or "Not configured"

    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "Workspace setup complete"},
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "Continuity is ready to watch for coverage gaps, route approvals, and post daily briefings."},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Organization*\n{organization}"},
                {"type": "mrkdwn", "text": f"*Digest schedule*\n{digest_display} at {digest_time}"},
                {"type": "mrkdwn", "text": f"*Approval channel*\n{approval_display}"},
                {"type": "mrkdwn", "text": f"*Escalation channel*\n{escalation_display}"},
                {"type": "mrkdwn", "text": "*Partner directory*\nReady for registrations and approvals"},
                {"type": "mrkdwn", "text": "*How to start*\nPost field updates in watched channels or open a case with `/continuity new`"},
            ],
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Monitored channels*\n{channel_lines}"},
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": format_case_footer("onboarding")}],
        },
    ]


def build_setup_prompt_blocks() -> list[dict[str, Any]]:
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "*Welcome to Continuity*\nSet up watched channels, daily briefings, and approval routing so your team can catch coverage gaps early and move cases through handoff safely.",
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Start setup"},
                    "action_id": START_BUTTON_ACTION_ID,
                    "value": "start_setup",
                    "style": "primary",
                }
            ],
        },
    ]


def build_help_blocks() -> list[dict[str, Any]]:
    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "Continuity Guide"},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "*What it does*\nContinuity watches real service-operation channels, turns possible service breaks into cases, helps coordinators find cover, routes approval, notifies providers, and tracks whether the service resumed.",
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "*1. Start the workspace*\n   `/continuity setup` - set organization, watched channels, approval channel, escalation channel, and digest channel\n   `/continuity health` - check that storage, routing, Slack access, and NLP are ready",
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "*2. Detect and handle a risk*\n   Post normal updates in watched channels. If a service may stop, Continuity posts a risk card to the approval/risk channel.\n   Card flow: *Investigate* -> *Find cover* -> *Generate handoff* -> *Request approval* -> *Partner response* -> *Confirm resumed*.",
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "*3. Providers and partner detection*\n   `/continuity partner-register` - register a provider with services, locations, capacity, and Slack route\n   `/continuity partner-review` - approve pending providers and detected candidates\n   `/continuity partners` - view the provider directory\n   When a channel mentions a possible provider, the review card includes the exact source message so humans can approve or reject it.",
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "*4. Daily operations*\n   `/continuity dashboard` - see active cases and role inboxes\n   `/continuity case Koramangala` - open one case\n   `/continuity search FoodLine` - search cases, providers, approvals, events, and signals\n   `/continuity digest` - post the latest briefing\n   `/continuity impact` - see services covered and people protected",
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "*5. External area watch*\n   `/continuity config set external-watch on` - enable outside-risk context\n   `/continuity external-watch` - view, manage, and check watched areas for external disruption context\n   External watch gives suggestions; it does not create confirmed cases by itself.",
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "*Clean testing and reset*\n   `/continuity reset confirm` - clear cases and activity, keep setup and providers\n   `/continuity reset keep-partners confirm` - clear cases and setup, keep providers\n   `/continuity reset all confirm` - clear everything, including providers and roles",
            },
        },
        {
            "type": "context",
            "elements": [
                {"type": "mrkdwn", "text": "Tip: use `/continuity dashboard` during demos. It is the fastest way to show the current state after every action."}
            ],
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Start setup"},
                    "action_id": START_BUTTON_ACTION_ID,
                    "value": "start_setup",
                    "style": "primary",
                }
            ],
        },
    ]

