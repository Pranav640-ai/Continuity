from __future__ import annotations
import os
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import database
from cards.common import build_header_block, build_footer_context
from core.partner_resource_tool import load_partners
from modules import external_risk_watch, remote_ai


READY = "Ready"
NEEDS_SETUP = "Needs setup"
NOT_READY = "Not ready"
FALLBACK_READY = "Fallback ready"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PARTNERS_PATH = PROJECT_ROOT / "data" / "partners.json"
TOOL_SERVER_URL = "http://localhost:8080/tools"


def _table_exists(table_name: str) -> bool:
    try:
        with database.get_connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
                (table_name,),
            ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


def _partners_health() -> tuple[str, str]:
    try:
        partners = load_partners()
    except Exception:
        return NOT_READY, "Partner list needs attention."

    partner_names = {
        str(partner.get("name", "")).strip()
        for partner in partners
        if isinstance(partner, dict)
    }
    if not partner_names:
        return NOT_READY, "Partner directory is empty."

    required_fields = [
        "approval_status",
        "services_supported",
        "coverage_locations",
        "notification_channel",
        "capacity_status",
    ]
    incomplete_partners = []
    for partner in partners:
        for field in required_fields:
            value = partner.get(field)
            if isinstance(value, list) and value:
                continue
            if str(value or "").strip():
                continue
            incomplete_partners.append(str(partner.get("name", "Unknown")))
            break

    if incomplete_partners:
        return NEEDS_SETUP, "Some partner records still need routing or coverage details."

    return READY, "Partner directory is ready."


def _local_detector_health() -> tuple[str, str]:
    try:
        from modules import nlp_detector

        detector_health = nlp_detector.health_check()
        if str(detector_health.get("pipeline", "")).strip() == "hosted_remote":
            return READY, "Hosted NLP screening is available."
        if bool(detector_health.get("model_loaded")):
            return READY, "Local screening is available."
        has_weights = bool(detector_health.get("model.safetensors exists"))
        has_tokenizer = bool(detector_health.get("tokenizer files exist"))
        if has_weights and has_tokenizer:
            return FALLBACK_READY, "Rule-based screening is available while model loading is checked."
        return FALLBACK_READY, "Rule-based screening is available."
    except Exception:
        return FALLBACK_READY, "Rule-based screening is available."


def _tool_server_health() -> tuple[str, str]:
    try:
        with urllib.request.urlopen(TOOL_SERVER_URL, timeout=1.0) as response:
            if 200 <= response.status < 300:
                return READY, "Tool server is reachable."
    except (OSError, urllib.error.URLError, TimeoutError):
        pass
    return FALLBACK_READY, "Direct matching is available."


def _digest_health() -> tuple[str, str]:
    try:
        from modules import digest_builder

        if digest_builder.get_digest_channel() and digest_builder.get_digest_time():
            return READY, "Briefing schedule is configured."
    except Exception:
        pass
    return NEEDS_SETUP, "Briefing schedule needs setup."


def _external_watch_health() -> tuple[str, str]:
    if not external_risk_watch.is_enabled():
        return FALLBACK_READY, "External risk watch is off."
    watch_areas = external_risk_watch.get_watch_areas()
    if watch_areas:
        return READY, f"External watch is tracking {len(watch_areas)} area(s)."
    return NEEDS_SETUP, "External watch is on, but no service areas are configured."


def _workspace_health() -> tuple[str, str]:
    has_bot_token = bool(str(os.getenv("SLACK_BOT_TOKEN", "")).strip())
    has_app_token = bool(str(os.getenv("SLACK_APP_TOKEN", "")).strip())
    if has_bot_token and has_app_token:
        return READY, "Workspace connection is configured."
    return NOT_READY, "Workspace connection needs attention."


def _case_storage_health() -> tuple[str, str]:
    try:
        database.init_db()
        if _table_exists("cases") and _table_exists("events"):
            return READY, "Case history is available."
    except Exception:
        pass
    return NOT_READY, "Case history needs attention."


def _risk_memory_health() -> tuple[str, str]:
    if _table_exists("signals"):
        return READY, "Risk memory is available."
    return NEEDS_SETUP, "Risk memory needs setup."


def _watched_channels_health() -> tuple[str, str]:
    if not _table_exists("monitored_channels"):
        return NEEDS_SETUP, "No watched channels configured."
    try:
        watched_channels = database.get_monitored_channels()
    except Exception:
        return NEEDS_SETUP, "No watched channels configured."
    if watched_channels:
        return READY, f"{len(watched_channels)} channel(s) watched."
    return NEEDS_SETUP, "No watched channels configured."


def _escalation_health() -> tuple[str, str]:
    configured_channel = str(
        os.getenv("ESCALATION_CHANNEL_ID")
        or database.get_setting("escalation_channel_id", "")
        or ""
    ).strip()
    if configured_channel:
        return READY, "Escalation destination is configured."
    return NEEDS_SETUP, "Escalation destination needs setup."


def _approval_health() -> tuple[str, str]:
    configured_channel = str(
        os.getenv("CONTINUITY_APPROVAL_CHANNEL_ID")
        or database.get_setting("approval_channel_id", "")
        or ""
    ).strip()
    if configured_channel:
        return READY, "Approval routing is configured."
    return NEEDS_SETUP, "Approval routing needs setup."


def _ai_writing_health() -> tuple[str, str]:
    if remote_ai.is_hosted_writing_configured():
        return READY, "Hosted writing support is available."
    return FALLBACK_READY, "Template writing is available."


def run_health_checks() -> dict[str, Any]:
    checks: list[dict[str, str]] = []
    for label, checker in (
        ("Workspace connection", _workspace_health),
        ("Case storage", _case_storage_health),
        ("Risk memory", _risk_memory_health),
        ("Watched channels", _watched_channels_health),
        ("Partner directory", _partners_health),
        ("Approval channel", _approval_health),
        ("Escalation channel", _escalation_health),
        ("Local risk detector", _local_detector_health),
        ("AI writing assistant", _ai_writing_health),
        ("Tool server", _tool_server_health),
        ("Daily digest", _digest_health),
        ("External risk watch", _external_watch_health),
    ):
        status, detail = checker()
        checks.append({"label": label, "status": status, "detail": detail})

    return {
        "checks": checks,
        "ready": all(check["status"] in {READY, FALLBACK_READY} for check in checks),
    }


def build_health_card(health: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    health = health or run_health_checks()
    checks = health.get("checks", [])
    status_totals = {
        READY: 0,
        FALLBACK_READY: 0,
        NEEDS_SETUP: 0,
        NOT_READY: 0,
    }
    for check in checks:
        status_totals[check.get("status", NEEDS_SETUP)] = status_totals.get(check.get("status", NEEDS_SETUP), 0) + 1

    status_icons = {
        READY: ":large_green_circle:",
        FALLBACK_READY: ":large_yellow_circle:",
        NEEDS_SETUP: ":large_orange_circle:",
        NOT_READY: ":red_circle:",
    }

    rows = []
    for check in checks:
        rows.append(
            f"*{status_icons.get(check.get('status', NEEDS_SETUP), ':large_orange_circle:')} {check.get('label', 'Readiness')}*\n"
            f"{check.get('status', NEEDS_SETUP)}\n"
            f"_{check.get('detail', 'No detail available.')}_"
        )

    setup_items = [
        f"- {check.get('label')}: {check.get('detail')}"
        for check in checks
        if check.get("status") in {NEEDS_SETUP, NOT_READY}
    ]

    blocks: list[dict[str, Any]] = [
        build_header_block(":stethoscope: Continuity health check"),
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*Workspace readiness summary*\n"
                    "This checks routing, storage, watched channels, partner data, local NLP, and helper services."
                ),
            },
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*:large_green_circle: Ready*\n{status_totals.get(READY, 0)}"},
                {"type": "mrkdwn", "text": f"*:large_yellow_circle: Fallback ready*\n{status_totals.get(FALLBACK_READY, 0)}"},
                {"type": "mrkdwn", "text": f"*:large_orange_circle: Needs setup*\n{status_totals.get(NEEDS_SETUP, 0)}"},
                {"type": "mrkdwn", "text": f"*:red_circle: Not ready*\n{status_totals.get(NOT_READY, 0)}"},
            ],
        },
        {"type": "divider"},
    ]
    for index in range(0, len(rows), 2):
        blocks.append(
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": row}
                    for row in rows[index:index + 2]
                ],
            }
        )
    if setup_items:
        blocks.append(
            {"type": "divider"},
        )
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Next actions*\n" + "\n".join(setup_items[:6]),
                },
            }
        )
    else:
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Next actions*\nEverything essential is in place. You can keep testing live workflows.",
                },
            }
        )
    blocks.append(build_footer_context("readiness"))
    return blocks


def print_startup_summary(health: dict[str, Any] | None = None) -> None:
    health = health or run_health_checks()
    console_statuses = {
        READY: ":large_green_circle:",
        NEEDS_SETUP: ":large_orange_circle:",
        NOT_READY: ":red_circle:",
        FALLBACK_READY: ":large_yellow_circle:",
    }
    print("Continuity startup readiness:")
    for check in health.get("checks", []):
        status = console_statuses.get(check.get("status"), str(check.get("status", "")))
        print(f"- {check.get('label')}: {status} ({check.get('detail')})")
