from __future__ import annotations

import database
from cards.common import (
    build_status_badge,
    display_deadline,
    display_location_name,
    display_service_name,
    format_count,
    format_case_footer,
    truncate_mrkdwn,
)
from core.partner_resource_tool import get_pending_review_partners
from modules import impact_reporter
from modules import permissions
from modules import state_machine


def normalize_status(status: str | None) -> str:
    return state_machine.get_status_label(status).strip().lower()


def is_high_risk(case_state: dict) -> bool:
    normalized_status = normalize_status(case_state.get("status"))
    confidence = int(case_state.get("confidence_score", case_state.get("confidence", 0)) or 0)
    return "at risk" in normalized_status or normalized_status == "escalated" or confidence >= 80


def is_pending_handoff(case_state: dict) -> bool:
    normalized_status = normalize_status(case_state.get("status"))
    return normalized_status in {
        "cover found",
        "handoff draft",
        "approved",
        "partner notified",
        "partner accepted",
        "partner needs info",
        "more info requested",
        "coverage confirmation pending",
    }


def is_waiting_approval(case_state: dict) -> bool:
    return normalize_status(case_state.get("status")) in {"handoff draft", "approved"}


def is_waiting_partner(case_state: dict) -> bool:
    return normalize_status(case_state.get("status")) in {"partner notified", "partner needs info", "more info requested"}


def is_waiting_confirmation(case_state: dict) -> bool:
    return normalize_status(case_state.get("status")) in {"partner accepted", "coverage confirmation pending"}


def is_covered(case_state: dict) -> bool:
    return "covered" in normalize_status(case_state.get("status"))


def is_closed(case_state: dict) -> bool:
    return normalize_status(case_state.get("status")) == "closed"


def is_open_case(case_state: dict) -> bool:
    return not is_covered(case_state) and not is_closed(case_state)


def next_step_for_case(case_state: dict) -> str:
    normalized_status = normalize_status(case_state.get("status"))
    if normalized_status in {"detected", "investigating"}:
        return "review the risk and find cover"
    if normalized_status in {"cover found"}:
        return "draft the handoff"
    if normalized_status in {"handoff draft"}:
        return "request approval"
    if normalized_status in {"approved"}:
        return "send to partner"
    if normalized_status in {"partner notified", "partner needs info", "more info requested"}:
        return "wait for partner response"
    if normalized_status in {"partner accepted", "coverage confirmation pending"}:
        return "confirm service resumed"
    if normalized_status in {"escalated"}:
        return "follow the escalation path"
    if "covered" in normalized_status:
        return "monitor service stability"
    if normalized_status == "closed":
        return "no action needed"
    return "review the latest case activity"


def _case_summary_line(case_state: dict) -> str:
    service = display_service_name(case_state.get("service"))
    location = display_location_name(case_state.get("location"))
    deadline = display_deadline(case_state.get("deadline"))
    return (
        f"- {build_status_badge(case_state.get('status'))} - *{service}*\n"
        f"  Location: {location}\n"
        f"  Deadline: {deadline}"
    )


def _active_case_block(case_state: dict) -> dict:
    service = display_service_name(case_state.get("service"))
    location = display_location_name(case_state.get("location"))
    deadline = display_deadline(case_state.get("deadline"))
    text = "\n".join(
        [
            f"*{build_status_badge(case_state.get('status'))} - {service}*",
            "",
            f"  Location: {location}",
            f"  Deadline: {deadline}",
        ]
    )
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def _build_case_section(title: str, cases: list[dict], empty_text: str = "_None right now._") -> list[dict]:
    if not cases:
        return [
            {"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}},
            {"type": "section", "text": {"type": "mrkdwn", "text": empty_text}},
        ]
    prioritized_cases = impact_reporter.sort_cases_by_priority(cases)
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{title}*"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": truncate_mrkdwn("\n\n".join(_case_summary_line(case) for case in prioritized_cases[:5]))}},
    ]


def _compact_case_line(case_state: dict) -> str:
    service = display_service_name(case_state.get("service"))
    location = display_location_name(case_state.get("location"))
    deadline = display_deadline(case_state.get("deadline"))
    status = build_status_badge(case_state.get("status"))
    return f"- *{service}*\n  {location} | {status} | {deadline}"


def _build_open_cases_overview(cases: list[dict], limit: int = 4) -> list[dict]:
    if not cases:
        return [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "No open cases right now.\n\nUse `/continuity new` or enable `/continuity watch`.",
                },
            }
        ]
    visible_cases = cases[:limit]
    overflow = len(cases) - len(visible_cases)
    lines = [_compact_case_line(case) for case in visible_cases]
    if overflow > 0:
        lines.append(f"_+{format_count(overflow)} more open case(s). Use `/continuity dashboard` for the full list._")
    return [{"type": "section", "text": {"type": "mrkdwn", "text": truncate_mrkdwn("\n".join(lines))}}]


def _build_inbox_case_section(title: str, cases: list[dict], limit: int = 3) -> list[dict]:
    if not cases:
        return []
    prioritized_cases = impact_reporter.sort_cases_by_priority(cases)
    visible_cases = prioritized_cases[:limit]
    overflow = len(prioritized_cases) - len(visible_cases)
    body_lines = [_compact_case_line(case) for case in visible_cases]
    if overflow > 0:
        body_lines.append(f"_+{format_count(overflow)} more item(s)._")
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{title} ({format_count(len(prioritized_cases))})*"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": truncate_mrkdwn("\n".join(body_lines))}},
    ]


def _merge_monitored_channels(monitored_channels: list[dict] | None) -> list[dict]:
    merged: list[dict] = []
    seen_keys: set[str] = set()
    for channel in list(monitored_channels or []) + database.get_monitored_channels():
        channel_id = str(channel.get("channel_id", "")).strip()
        channel_name = str(channel.get("channel_name", "")).strip()
        if not channel_id and not channel_name:
            continue
        dedupe_key = channel_id or channel_name.lower()
        if dedupe_key in seen_keys:
            continue
        seen_keys.add(dedupe_key)
        merged.append(
            {
                "channel_id": channel_id,
                "channel_name": channel_name,
            }
        )
    return sorted(
        merged,
        key=lambda channel: str(channel.get("channel_name") or channel.get("channel_id") or "").lower(),
    )


def _monitored_channels_text(monitored_channels: list[dict]) -> str:
    if not monitored_channels:
        return "No channels configured yet. Use `/continuity watch`."
    visible_channels = monitored_channels[:8]
    lines = [
        f":satellite_antenna: #{channel.get('channel_name') or channel.get('channel_id', 'unknown')}"
        for channel in visible_channels
    ]
    overflow = len(monitored_channels) - len(visible_channels)
    if overflow > 0:
        lines.append(f"_+{format_count(overflow)} more watched channel(s)._")
    return "\n".join(lines)


def _append_case_section_if_present(blocks: list[dict], title: str, cases: list[dict], empty_text: str = "_None right now._") -> None:
    if not cases:
        return
    blocks.extend([{"type": "divider"}] + _build_case_section(title, cases, empty_text=empty_text))


def _append_inbox_case_section_if_present(blocks: list[dict], title: str, cases: list[dict], limit: int = 3) -> None:
    if not cases:
        return
    blocks.extend([{"type": "divider"}] + _build_inbox_case_section(title, cases, limit=limit))


def build_home_view(cases_list: list[dict], monitored_channels: list[dict] | None = None, user_id: str | None = None) -> dict:
    prioritized_cases = impact_reporter.sort_cases_by_priority(cases_list)
    open_cases = [case for case in prioritized_cases if is_open_case(case)]
    pending_approvals = database.list_pending_handoff_approvals()
    pending_approval_case_ids = {
        str(item.get("case_id", "")).strip()
        for item in pending_approvals
        if str(item.get("case_id", "")).strip()
    }
    impact_stats = impact_reporter.calculate_impact_stats(cases_list)
    total_cases = len(cases_list)
    high_risk_cases = impact_stats.get("at_risk", 0) + impact_stats.get("escalated", 0)
    pending_handoffs = sum(1 for case in cases_list if is_pending_handoff(case))
    covered_cases = sum(1 for case in cases_list if is_covered(case))
    monitored_channels = _merge_monitored_channels(monitored_channels)
    waiting_approval = len(pending_approvals)
    waiting_partner = sum(1 for case in cases_list if is_waiting_partner(case))
    waiting_confirmation = sum(1 for case in cases_list if is_waiting_confirmation(case))
    partner_names = set(database.get_partner_names_for_user(user_id or ""))
    user_has_coordinator_role = permissions.has_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER})
    user_has_approver_role = permissions.has_any_role(user_id, {permissions.APPROVER})
    user_has_partner_role = permissions.has_any_role(user_id, {permissions.PARTNER}) or bool(partner_names)
    organization_name = str(database.get_setting("organization_name", "Continuity workspace") or "Continuity workspace").strip()
    digest_channel_id = str(database.get_setting("digest_channel_id", "") or "").strip()
    digest_channel_name = str(database.get_setting("digest_channel_name", "") or "").strip()
    digest_time = str(database.get_setting("digest_time", "08:00") or "08:00").strip()
    digest_display = f"#{digest_channel_name}" if digest_channel_name else (digest_channel_id or "Not configured")

    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": "Continuity"}},
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"Service continuity workspace for {organization_name}"}],
        },
        {"type": "section", "text": {"type": "mrkdwn", "text": "*🏢 Workspace overview*"}},
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*📁 Total cases*\n{total_cases}"},
                {"type": "mrkdwn", "text": f"*🚨 Active risks*\n{high_risk_cases}"},
                {"type": "mrkdwn", "text": f"*📝 Pending handoffs*\n{pending_handoffs}"},
                {"type": "mrkdwn", "text": f"*✅ Services covered*\n{covered_cases}"},
            ],
        },
        {"type": "divider"},
        {"type": "section", "text": {"type": "mrkdwn", "text": "*🗂️ Open cases*"}},
    ]

    blocks.extend(_build_open_cases_overview(open_cases))

    blocks.extend(
        [
            {"type": "divider"},
            {"type": "section", "text": {"type": "mrkdwn", "text": "*📌 Needs action today*"}},
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*🟡 Waiting approval*\n{waiting_approval}"},
                    {"type": "mrkdwn", "text": f"*🟠 Waiting partner response*\n{waiting_partner}"},
                    {"type": "mrkdwn", "text": f"*🟣 Waiting service confirmation*\n{waiting_confirmation}"},
                    {"type": "mrkdwn", "text": f"*🤝 Pending provider reviews*\n{len(get_pending_review_partners())}"},
                ],
            },
            {"type": "divider"},
            {"type": "section", "text": {"type": "mrkdwn", "text": "*📡 Monitored channels*"}},
            {"type": "section", "text": {"type": "mrkdwn", "text": _monitored_channels_text(monitored_channels)}},
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*🏢 Organization*\n{organization_name}"},
                    {"type": "mrkdwn", "text": f"*🌅 Daily briefing*\n{digest_display} at {digest_time or '08:00'}"},
                ],
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Primary workflow*\n1. Detect or review a risk.\n2. Find a provider.\n3. Request approval.\n4. Confirm service resumed.",
                },
            },
            *(
                [
                    {
                        "type": "actions",
                        "elements": [
                            {
                                "type": "button",
                                "text": {"type": "plain_text", "text": "Start setup"},
                                "action_id": "start_onboarding",
                                "value": "start_setup",
                            }
                        ],
                    }
                ]
                if not monitored_channels
                else []
            ),
            {"type": "divider"},
            {"type": "section", "text": {"type": "mrkdwn", "text": "*📈 Impact snapshot*"}},
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*✅ Services saved*\n{impact_stats.get('covered', 0)}"},
                    {"type": "mrkdwn", "text": f"*👥 People protected*\n{impact_stats.get('estimated_people_protected', 0)}"},
                    {"type": "mrkdwn", "text": f"*🚨 Active risks*\n{high_risk_cases}"},
                    {"type": "mrkdwn", "text": f"*🔴 Escalated cases*\n{impact_stats.get('escalated', 0)}"},
                ],
            },
        ]
    )

    inbox_blocks: list[dict] = []

    if user_has_coordinator_role:
        needs_review = [case for case in open_cases if normalize_status(case.get("status")) in {"detected", "investigating"}]
        needs_cover = [case for case in open_cases if normalize_status(case.get("status")) in {"cover found"}]
        waiting_approval_cases = [
            case
            for case in open_cases
            if str(case.get("id", "")).strip() in pending_approval_case_ids
        ]
        waiting_partner_cases = [case for case in open_cases if is_waiting_partner(case)]
        coordinator_has_items = any([needs_review, needs_cover, waiting_approval_cases, waiting_partner_cases])
        if coordinator_has_items:
            inbox_blocks.extend(
                [
                    {"type": "section", "text": {"type": "mrkdwn", "text": "*🧭 Coordinator inbox*"}},
                    {
                        "type": "section",
                        "fields": [
                            {"type": "mrkdwn", "text": f"*Needs review*\n{len(needs_review)}"},
                            {"type": "mrkdwn", "text": f"*Cover planning*\n{len(needs_cover)}"},
                            {"type": "mrkdwn", "text": f"*Waiting approval*\n{len(waiting_approval_cases)}"},
                            {"type": "mrkdwn", "text": f"*Waiting partner reply*\n{len(waiting_partner_cases)}"},
                        ],
                    },
                ]
            )
            _append_inbox_case_section_if_present(inbox_blocks, "Needs review", needs_review)
            _append_inbox_case_section_if_present(inbox_blocks, "Cover planning", needs_cover)
            _append_inbox_case_section_if_present(inbox_blocks, "Waiting approval", waiting_approval_cases)
            _append_inbox_case_section_if_present(inbox_blocks, "Waiting partner reply", waiting_partner_cases)

    if user_has_approver_role:
        approval_cases = [
            case
            for case in open_cases
            if str(case.get("id", "")).strip() in pending_approval_case_ids
        ]
        waiting_confirmation_cases = [case for case in open_cases if is_waiting_confirmation(case)]
        pending_partner_reviews = len(get_pending_review_partners())
        pending_candidate_reviews = len(database.list_partner_candidates(status="PENDING_REVIEW"))
        approver_has_items = any([
            pending_approvals,
            pending_partner_reviews,
            pending_candidate_reviews,
            waiting_confirmation_cases,
        ])
        if approver_has_items:
            inbox_blocks.extend(
                [
                    {"type": "section", "text": {"type": "mrkdwn", "text": "*✅ Approver inbox*"}},
                    {
                        "type": "section",
                        "fields": [
                            {"type": "mrkdwn", "text": f"*Pending handoff approvals*\n{len(pending_approvals)}"},
                            {"type": "mrkdwn", "text": f"*Pending partner registrations*\n{pending_partner_reviews}"},
                            {"type": "mrkdwn", "text": f"*Pending partner candidates*\n{pending_candidate_reviews}"},
                            {"type": "mrkdwn", "text": f"*Waiting service confirmation*\n{len(waiting_confirmation_cases)}"},
                        ],
                    },
                ]
            )
            _append_inbox_case_section_if_present(inbox_blocks, "Approvals", approval_cases)
            _append_inbox_case_section_if_present(inbox_blocks, "Waiting confirmation", waiting_confirmation_cases)

    if user_has_partner_role:
        partner_cases = [
            case
            for case in open_cases
            if str(case.get("replacement_partner") or "").strip() in partner_names
        ]
        partner_pending = [
            case
            for case in partner_cases
            if normalize_status(case.get("status")) in {"partner notified", "more info requested", "partner accepted", "coverage confirmation pending"}
        ]
        partner_recent = [
            case
            for case in partner_cases
            if normalize_status(case.get("status")) in {"partner accepted", "more info requested", "partner declined", "covered"}
        ]
        if partner_pending or partner_recent:
            inbox_blocks.extend(
                [
                    {"type": "section", "text": {"type": "mrkdwn", "text": "*🤝 Partner inbox*"}},
                    {
                        "type": "section",
                        "fields": [
                            {"type": "mrkdwn", "text": f"*Assigned cases*\n{len(partner_pending)}"},
                            {"type": "mrkdwn", "text": f"*Recent activity*\n{len(partner_recent)}"},
                        ],
                    },
                ]
            )
            _append_inbox_case_section_if_present(inbox_blocks, "Assigned cases", partner_pending)
            _append_inbox_case_section_if_present(inbox_blocks, "Recent activity", partner_recent)

    if user_id:
        blocks.append({"type": "divider"})
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "*👤 Your inbox*"}})
        if inbox_blocks:
            blocks.extend(inbox_blocks)
        elif user_has_coordinator_role or user_has_approver_role or user_has_partner_role:
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": "No role-specific items need your attention right now.",
                    },
                }
            )
        else:
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": "No role-specific items yet. Add coordinator, approver, or partner roles to unlock a personal inbox.",
                    },
                }
            )

    blocks.extend(
        [
            {"type": "divider"},
            {"type": "context", "elements": [{"type": "mrkdwn", "text": format_case_footer("home_dashboard")}]},
        ]
    )

    return {"type": "home", "blocks": blocks}
