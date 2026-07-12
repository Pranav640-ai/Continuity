from __future__ import annotations

import os
from typing import Any

import database
from cards.common import build_header_block, build_status_badge, build_text_section, format_case_footer
from modules import external_risk_watch, impact_reporter, state_machine


def normalize_status(status: str | None) -> str:
    return state_machine.get_status_label(status).strip().lower()


def get_digest_channel() -> str | None:
    channel_id = str(database.get_setting("digest_channel_id", os.getenv("DIGEST_CHANNEL_ID", "")) or "").strip()
    return channel_id or None


def get_digest_time() -> str:
    digest_time = str(database.get_setting("digest_time", os.getenv("DIGEST_TIME", "08:00")) or "08:00").strip()
    return digest_time or "08:00"


def _case_line(case: dict[str, Any]) -> str:
    return (
        f"- {build_status_badge(case.get('status'))} *{case.get('service', 'Unknown')}*\n"
        f"  Location: {case.get('location', 'Unknown')}\n"
        f"  People: {case.get('affected_group', 'Unknown')}\n"
        f"  Deadline: {case.get('deadline', 'Unknown')}"
    )


def _section_text(title: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    if not cases:
        return build_text_section(title, "_None right now._")
    return build_text_section(title, "\n\n".join(_case_line(case) for case in cases[:3]))


def build_daily_digest(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized_cases = impact_reporter.sort_cases_by_priority(cases)
    waiting_approval = [
        case for case in normalized_cases
        if normalize_status(case.get("status")) in {"handoff draft", "approved"}
    ]
    near_deadline_cases = [
        case for case in normalized_cases
        if impact_reporter.is_near_deadline(case)
    ]
    waiting_partner_response = [
        case for case in normalized_cases
        if normalize_status(case.get("status")) in {"partner notified", "partner needs info", "more info requested"}
    ]
    waiting_service_confirmation = [
        case for case in normalized_cases
        if normalize_status(case.get("status")) in {"partner accepted", "coverage confirmation pending"}
    ]
    waiting_coordinator_review = [
        case for case in normalized_cases
        if normalize_status(case.get("status")) == "waiting coordinator review"
    ]
    escalated_cases = [
        case for case in normalized_cases
        if normalize_status(case.get("status")) == "escalated"
    ]
    covered_recently = [
        case for case in normalized_cases
        if normalize_status(case.get("status")) == "covered"
    ]
    confirmations_completed = sum(1 for case in covered_recently if str(case.get("resumption_confirmed_at", "")).strip())
    pending_partner_reviews = database.count_pending_partner_reviews()
    pending_approvals = len(database.list_pending_handoff_approvals())

    impact_snapshot = (
        f"- Near deadline: {len(near_deadline_cases)}\n"
        f"- Waiting approval: {len(waiting_approval)}\n"
        f"- Waiting partner response: {len(waiting_partner_response)}\n"
        f"- Waiting service confirmation: {len(waiting_service_confirmation)}\n"
        f"- Waiting coordinator review: {len(waiting_coordinator_review)}\n"
        f"- Escalated: {len(escalated_cases)}\n"
        f"- Service confirmations completed: {confirmations_completed}\n"
        f"- Pending provider reviews: {pending_partner_reviews}\n"
        f"- Approval requests in queue: {pending_approvals}"
    )

    blocks = [
        build_header_block("🌅 Daily briefing"),
        _section_text("⏰ Near deadline cases", near_deadline_cases),
        _section_text("🟡 Waiting approval", waiting_approval),
        _section_text("🟠 Waiting partner response", waiting_partner_response),
        _section_text("🟣 Waiting service confirmation", waiting_service_confirmation),
        _section_text("🟤 Waiting coordinator review", waiting_coordinator_review),
        _section_text("🔴 Escalated", escalated_cases),
        _section_text("✅ Covered recently", covered_recently),
    ]

    external_watch_result = external_risk_watch.run_external_risk_watch()
    if external_watch_result.get("enabled"):
        blocks.append(
            build_text_section(
                "🌦️ External watch",
                external_risk_watch.build_external_watch_text(external_watch_result),
            )
        )

    blocks.extend(
        [
            build_text_section("📈 Snapshot", impact_snapshot),
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": format_case_footer("daily_digest")}],
            },
        ]
    )
    return blocks


def post_daily_digest(client, channel_id: str) -> None:
    cases = database.get_all_cases()
    client.chat_postMessage(
        channel=channel_id,
        text="Daily continuity briefing",
        blocks=build_daily_digest(cases),
    )
