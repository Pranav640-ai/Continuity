import json
import os
import re
import time
import threading

from dotenv import load_dotenv
from slack_bolt import App
try:
    from slack_bolt import Assistant
except Exception:
    Assistant = None
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk.errors import SlackApiError

import app_home
import assistant_tool_router
import continuity_summarizer
import database
import enterprise_search
import enterprise_search_router
import mcp_client
import slack_context_reader
from cards.common import (
    build_fields_section,
    build_footer_context,
    build_header_block,
    build_status_badge,
    build_text_section,
    display_deadline,
    display_location_name,
    display_service_name,
    format_count,
    format_evidence_lines,
    truncate_mrkdwn,
)
from modules import ai_summarizer, digest_builder, escalation_router, evidence_explainer, external_risk_watch, health_check, impact_reporter, nlp_detector, onboarding, partner_candidate_detector, partner_registration, permissions, privacy, remote_ai, slack_refs, state_machine
try:
    from modules import workflow_step as workflow_step_module
except Exception:
    workflow_step_module = None
from core import autopilot_engine
from core import crisis_context
from core.handoff_generator import build_handoff_plan
from core.partner_resource_tool import (
    build_partner_registration_record,
    get_pending_review_partners,
    is_partner_routable,
    load_partners,
    register_partner,
    update_partner_notification_channel,
    update_partner_capacity_status,
    update_partner_approval_status,
    update_partner_load,
    update_partner_response,
    update_partner_slack_user,
)
from core.risk_extractor import dedupe_messages, extract_case_entities, extract_risk_from_messages, summarize_crisis_context
import rts_search

try:
    from apscheduler.schedulers.background import BackgroundScheduler
except ImportError:
    BackgroundScheduler = None


RISK_DATA = {
    "service": "Service not confirmed",
    "location": "Location not confirmed",
    "affected_group": "Affected group not confirmed",
    "deadline": "Deadline not confirmed",
    "service_category": "service continuity",
    "needed_service_category": "service continuity",
    "current_team": "Current provider not confirmed",
    "problem": "Risk details not confirmed yet.",
    "risk_level": "Unknown",
    "confidence_score": 0,
}

RISK_SERVICE_NAME = RISK_DATA["service"]
RISK_LOCATION = RISK_DATA["location"]
RISK_SERVICE_CATEGORY = RISK_DATA["service_category"]
ACTIVE_CASE_LOCATION = None
CASES = {}
DIGEST_SCHEDULER = None
HOSTED_AI_WARMUP_SCHEDULER = None
HOSTED_AI_WARMUP_LOCK = threading.Lock()


def build_loading_blocks(title: str, body: str) -> list[dict]:
    detail = str(body or "").strip()
    if "please wait" not in detail.lower():
        detail = f"{detail} Please wait...".strip()
    return [
        build_header_block(title),
        build_text_section("Status", f":hourglass_flowing_sand: Working on it.\n{detail}"),
    ]


def format_case_subject(service: str | None, location: str | None) -> str:
    clean_service = display_service_name(service)
    clean_location = display_location_name(location)
    if clean_service == "Service not confirmed":
        return clean_location
    if clean_location == "Location not confirmed":
        return clean_service
    return f"{clean_service} in {clean_location}"


def display_current_team_name(value: str | None) -> str:
    clean_value = str(value or "").strip()
    if not clean_value or clean_value.lower() in {"unknown", "not confirmed", "not captured"}:
        return "Current provider not confirmed"
    return clean_value


def display_partner_name(value: str | None) -> str:
    clean_value = str(value or "").strip()
    if not clean_value or clean_value.lower() in {"unknown", "not confirmed", "not selected"}:
        return "Replacement provider not selected"
    return clean_value


def format_partner_capacity(value: dict | None) -> str:
    partner = value or {}
    status = str(
        partner.get("capacity_status")
        or partner.get("capacity")
        or "Unknown"
    ).strip()
    if not status:
        status = "Unknown"
    status = status.upper() if status.upper() in {"AVAILABLE", "LIMITED", "FULL", "UNKNOWN"} else status

    try:
        current_load = int(partner.get("current_load", 0) or 0)
    except (TypeError, ValueError):
        current_load = 0

    try:
        max_load = int(partner.get("max_load", 0) or 0)
    except (TypeError, ValueError):
        max_load = 0

    if max_load > 0:
        return f"{status} | {current_load}/{max_load}"
    return status


PLACEHOLDER_ROUTE_VALUES = {
    "unknown",
    "not captured",
    "not provided",
    "not confirmed",
    "none",
    "null",
    "n/a",
}


def format_route_display(route: str | None, slack_user_id: str | None = None) -> str:
    formatted_parts: list[str] = []
    route_text = str(route or "").strip()
    normalized_user_id = str(slack_user_id or "").strip()
    if route_text.lower() in PLACEHOLDER_ROUTE_VALUES:
        route_text = ""

    if route_text:
        if re.fullmatch(r"[CG][A-Z0-9]+", route_text):
            resolved_route = str(autopilot_engine.resolve_live_channel_name(route_text) or "").strip()
            if resolved_route and resolved_route != route_text:
                formatted_parts.append(f"#{resolved_route}" if not resolved_route.startswith("#") else resolved_route)
            elif not normalized_user_id:
                formatted_parts.append("Route not shown")
        elif re.fullmatch(r"D[A-Z0-9]+", route_text):
            if normalized_user_id:
                formatted_parts.append(f"<@{normalized_user_id}>")
            else:
                formatted_parts.append("Direct message")
        else:
            formatted_parts.append(route_text)

    if normalized_user_id and f"<@{normalized_user_id}>" not in formatted_parts:
        formatted_parts.append(f"<@{normalized_user_id}>")

    return " / ".join(formatted_parts) if formatted_parts else "Not captured"


def can_manage_partner_route(user_id: str | None, partner_name: str | None) -> bool:
    if permissions.has_any_role(user_id, {permissions.APPROVER}):
        return True
    target_partner = str(partner_name or "").strip().lower()
    if not target_partner:
        return False
    return any(
        str(name or "").strip().lower() == target_partner
        for name in database.get_partner_names_for_user(str(user_id or "").strip())
    )


def classify_partner_route_reference(route_reference: str | None) -> str:
    reference = str(route_reference or "").strip()
    if not reference:
        return "UNKNOWN"
    if re.fullmatch(r"<#[A-Z0-9]+(?:\|[^>]+)?>", reference) or reference.startswith("#") or re.fullmatch(r"[CG][A-Z0-9]+", reference):
        return "CHANNEL"
    if re.fullmatch(r"<@[A-Z0-9]+>", reference) or reference.startswith("@") or re.fullmatch(r"[UW][A-Z0-9]+", reference, re.IGNORECASE):
        return "USER"
    return "UNKNOWN"


def show_action_loading(client, body: dict, title: str, detail: str) -> None:
    update_interactive_message(
        client,
        body,
        text=title,
        blocks=build_loading_blocks(title, detail),
    )


def update_interactive_message(client, body: dict, text: str, blocks: list[dict] | None = None) -> bool:
    channel_id = get_channel_id_from_body(body)
    message_ts = str(
        body.get("container", {}).get("message_ts")
        or body.get("message", {}).get("ts")
        or ""
    ).strip()
    if not client or not channel_id or not message_ts:
        return False
    result = safe_slack_call(
        client.chat_update,
        channel=channel_id,
        ts=message_ts,
        text=text,
        blocks=blocks,
    )
    return bool(result.get("ok"))


def get_needed_service_category(risk_data: dict | None) -> str:
    risk_data = risk_data or {}
    return risk_data.get("needed_service_category") or risk_data.get("service_category") or "Unknown"


def safe_slack_call(client_method, **kwargs) -> dict:
    for attempt in range(2):
        try:
            response = client_method(**kwargs)
            return {"ok": True, "response": response}
        except SlackApiError as error:
            error_code = error.response.get("error") if error.response else "unknown_error"
            status_code = getattr(error.response, "status_code", None)
            if error_code != "cant_update_message":
                print(f"Slack call failed: {error_code}")
            if attempt == 0 and (error_code == "ratelimited" or status_code == 429):
                retry_after = 1
                try:
                    retry_after = int(error.response.headers.get("Retry-After", "1"))
                except Exception:
                    retry_after = 1
                time.sleep(max(retry_after, 1))
                continue
            return {"ok": False, "error": error_code}
        except (TimeoutError, OSError) as error:
            print(f"Slack call temporary failure: {error}")
            if attempt == 0:
                time.sleep(1)
                continue
            return {"ok": False, "error": str(error)}
        except Exception as error:
            print(f"Slack call failed unexpectedly: {error}")
            return {"ok": False, "error": str(error)}
    return {"ok": False, "error": "unknown_error"}


def publish_app_home(client, user_id: str | None) -> None:
    if not user_id:
        return

    try:
        cases = database.get_all_cases()
        monitored_channels = database.get_monitored_channels()
        safe_slack_call(
            client.views_publish,
            user_id=user_id,
            view=app_home.build_home_view(cases, monitored_channels, user_id=user_id),
        )
    except Exception:
        return


def get_workspace_setting(setting_key: str, env_key: str = "", default: str = "") -> str:
    db_value = str(database.get_setting(setting_key, "") or "").strip()
    if db_value:
        return db_value
    if env_key:
        env_value = str(os.getenv(env_key, "") or "").strip()
        if env_value:
            return env_value
    return default


def set_workspace_setting(setting_key: str, value: str) -> None:
    database.save_setting(setting_key, str(value or "").strip())


def clear_workspace_setting(setting_key: str) -> None:
    database.clear_setting(setting_key)


def get_organization_name() -> str:
    return get_workspace_setting("organization_name", default="Continuity workspace")


def get_setup_missing_items() -> list[str]:
    missing: list[str] = []
    if not str(database.get_setting("organization_name", "") or "").strip():
        missing.append("organization name")
    if not database.get_monitored_channels():
        missing.append("monitored channel")
    if not get_approval_channel_id():
        missing.append("approval channel")
    if not get_escalation_channel_id():
        missing.append("escalation channel")
    if not digest_builder.get_digest_channel():
        missing.append("digest channel")
    return missing


def is_workspace_setup_complete() -> bool:
    return not get_setup_missing_items()


SETUP_EXEMPT_COMMANDS = {
    "",
    "help",
    "health",
    "setup",
    "whoami",
    "whois",
    "whois all",
    "roles",
    "reset all",
    "reset all confirm",
}


SETUP_EXEMPT_PREFIXES = (
    "whois ",
    "role-add",
    "role add",
    "role-remove",
    "role remove",
)


def is_command_allowed_before_setup(normalized_text: str) -> bool:
    command_text = str(normalized_text or "").strip().lower()
    if command_text in SETUP_EXEMPT_COMMANDS:
        return True
    return any(command_text.startswith(prefix) for prefix in SETUP_EXEMPT_PREFIXES)


def build_setup_required_message() -> str:
    missing_items = get_setup_missing_items()
    missing_text = ", ".join(missing_items) if missing_items else "setup"
    return (
        "Continuity is not fully set up yet.\n\n"
        f"Missing: {missing_text}.\n\n"
        "Run `/continuity setup` first. Normal workflow commands unlock after setup is complete."
    )


def get_approval_channel_id() -> str | None:
    channel_id = get_workspace_setting("approval_channel_id", "CONTINUITY_APPROVAL_CHANNEL_ID")
    return channel_id or None


def get_escalation_channel_id() -> str | None:
    channel_id = get_workspace_setting("escalation_channel_id", "ESCALATION_CHANNEL_ID")
    return channel_id or None


def configure_daily_digest_scheduler(client) -> None:
    global DIGEST_SCHEDULER

    digest_channel = digest_builder.get_digest_channel()
    digest_time = digest_builder.get_digest_time()

    if BackgroundScheduler is None:
        print("Daily digest scheduler not configured (apscheduler missing).")
        return
    if not digest_channel:
        if DIGEST_SCHEDULER:
            try:
                DIGEST_SCHEDULER.shutdown(wait=False)
            except Exception:
                pass
            DIGEST_SCHEDULER = None
        print("Daily digest scheduler not configured")
        return

    try:
        hour_text, minute_text = digest_time.split(":", 1)
        hour = int(hour_text)
        minute = int(minute_text)
    except (TypeError, ValueError):
        print(f"Daily digest scheduler not configured (invalid DIGEST_TIME: {digest_time}).")
        return

    if DIGEST_SCHEDULER:
        try:
            DIGEST_SCHEDULER.shutdown(wait=False)
        except Exception:
            pass

    scheduler = BackgroundScheduler()
    scheduler.add_job(
        digest_builder.post_daily_digest,
        "cron",
        hour=hour,
        minute=minute,
        args=[client, digest_channel],
        id="continuity_daily_digest",
        replace_existing=True,
    )
    scheduler.start()
    DIGEST_SCHEDULER = scheduler
    print(f"Daily digest scheduled at {digest_time}.")


def get_case_template(risk_data: dict | None = None, location: str | None = None) -> dict:
    risk_data = risk_data or {}
    resolved_location = location or risk_data.get("location") or "Unknown"
    needed_service_category = get_needed_service_category(risk_data)
    case_id = risk_data.get("id") or build_case_id(resolved_location)
    continuity_strategy = risk_data.get("continuity_strategy") or derive_continuity_strategy(risk_data)
    signal_stage = risk_data.get("signal_stage") or derive_signal_stage(risk_data)
    return {
        "id": case_id,
        "service": risk_data.get("service", "Unknown"),
        "location": resolved_location,
        "affected_group": risk_data.get("affected_group", "Unknown"),
        "deadline": risk_data.get("deadline", "Unknown"),
        "risk_level": risk_data.get("risk_level", "At Risk"),
        "confidence_score": risk_data.get("confidence_score", 0),
        "replacement_partner": risk_data.get("replacement_partner"),
        "partner_contact_channel": risk_data.get("partner_contact_channel"),
        "coordinator_channel_id": risk_data.get("coordinator_channel_id"),
        "partner_notification_destination": risk_data.get("partner_notification_destination"),
        "status": risk_data.get("status", "At Risk"),
        "service_category": needed_service_category,
        "needed_service_category": needed_service_category,
        "current_team": risk_data.get("current_team", "Unknown"),
        "problem": privacy.safe_public_summary(risk_data.get("problem", "No continuity risk details captured yet.")),
        "evidence": privacy.redact_evidence_items(risk_data.get("evidence", [])),
        "crisis_detected": risk_data.get("crisis_detected", False),
        "crisis_type": risk_data.get("crisis_type", "None"),
        "crisis_level": risk_data.get("crisis_level", 0),
        "urgency_label": risk_data.get("urgency_label", "Normal"),
        "crisis_keywords_found": risk_data.get("crisis_keywords_found", []),
        "ai_summary": privacy.safe_public_summary(risk_data.get("ai_summary", "")),
        "handoff_brief": privacy.safe_public_summary(risk_data.get("handoff_brief", "")),
        "continuity_guide": privacy.safe_public_summary(risk_data.get("continuity_guide", "")),
        "continuity_strategy": continuity_strategy,
        "signal_stage": signal_stage,
        "resumption_confirmation_type": risk_data.get("resumption_confirmation_type", ""),
        "resumption_confirmation_note": privacy.safe_public_summary(risk_data.get("resumption_confirmation_note", "")),
        "resumption_confirmed_at": risk_data.get("resumption_confirmed_at", ""),
        "created_at": risk_data.get("created_at"),
        "updated_at": risk_data.get("updated_at"),
    }


def build_case_id(location: str) -> str:
    sanitized_location = (location or "Unknown").strip().replace(" ", "_")
    return f"case_{sanitized_location}_{int(time.time())}"


def select_partner_for_case(case_state: dict | None) -> tuple[dict | None, dict]:
    case_state = case_state or {}
    tool_result = mcp_client.match_partner(
        get_needed_service_category(case_state),
        case_state.get("location", RISK_LOCATION),
        int(case_state.get("crisis_level", 0) or 0),
    )
    return tool_result.get("selected_partner"), tool_result


def load_cases_from_db() -> dict:
    cases_by_location = {}
    for case in database.get_all_cases():
        if not case:
            continue
        cases_by_location[case["location"]] = case
    return cases_by_location


def sync_cases_cache() -> None:
    CASES.clear()
    CASES.update(load_cases_from_db())
    if not ACTIVE_CASE_LOCATION and CASES:
        latest_case = database.get_all_cases()[0]
        if latest_case:
            set_active_case_location(latest_case.get("location"))


def get_open_cases_text() -> str:
    try:
        cases = database.get_all_cases()
    except Exception:
        return "Warning: Could not read Continuity cases from the database."

    open_cases = []
    for case in cases:
        status = str(case.get("status", "")).strip().lower()
        if status not in {"covered", "closed"}:
            open_cases.append(case)

    if not open_cases:
        return "No open continuity cases right now."

    lines = ["*Open Continuity Cases:*"]

    for case in open_cases[:10]:
        location = case.get("location", "Unknown location")
        service = case.get("service") or case.get("service_type") or "Unknown service"
        status = case.get("status", "Unknown status")
        partner = case.get("suggested_partner") or case.get("replacement_partner") or case.get("partner") or "Not assigned"
        confidence = case.get("confidence", case.get("confidence_score", "N/A"))
        deadline = case.get("deadline", "Not set")
        confidence_text = f"{confidence}%" if confidence != "N/A" else "N/A"

        lines.append(
            f"- *{location}* - {service} | Status: *{status}* | "
            f"Partner: {partner} | Confidence: {confidence_text} | Deadline: {deadline}"
        )

    return "\n".join(lines)


def build_search_results_text(query: str, result_limit: int = 6) -> str:
    normalized_query = str(query or "").strip()
    if not normalized_query:
        return "Use `/continuity search <query>`."
    results = enterprise_search.search_all(
        normalized_query,
        limit=max(result_limit * 2, 10),
    )
    return enterprise_search.format_results_for_slack(
        results,
        query=normalized_query,
        limit=result_limit,
    )


def strip_assistant_prompt_prefix(text: str, prefixes: list[str]) -> str:
    raw_text = str(text or "").strip()
    lowered = raw_text.lower()
    for prefix in prefixes:
        normalized_prefix = str(prefix or "").strip().lower()
        if lowered.startswith(normalized_prefix):
            remainder = raw_text[len(normalized_prefix):].strip()
            return remainder.lstrip(":,- \n\t")
    return raw_text


def _assistant_find_first_string(payload: object, key_names: set[str]) -> str:
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in key_names and isinstance(value, str) and value.strip():
                return value.strip()
        for value in payload.values():
            found = _assistant_find_first_string(value, key_names)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _assistant_find_first_string(item, key_names)
            if found:
                return found
    return ""


def extract_assistant_context(payload: dict | None) -> dict[str, str]:
    payload = payload or {}
    thread_key = _assistant_find_first_string(payload, {"thread_ts", "thread_id", "assistant_thread_id", "message_ts"})
    return {
        "thread_key": thread_key,
        "thread_ts": _assistant_find_first_string(payload, {"thread_ts"}) or thread_key,
        "channel_id": _assistant_find_first_string(payload, {"channel_id"}),
        "channel_name": _assistant_find_first_string(payload, {"channel_name"}),
        "user_id": _assistant_find_first_string(payload, {"user_id"}),
    }


def extract_assistant_signal_details(text: str) -> dict:
    extracted_entities = extract_case_entities(
        text,
        known_locations=get_runtime_known_locations(),
        known_services=get_runtime_known_services(),
        allow_ai=False,
    )
    location = str(extracted_entities.get("location", "")).strip()
    if location == "Not confirmed":
        location = extract_location_from_text(text) or ""
    service = str(extracted_entities.get("service", "")).strip()
    if service == "Not confirmed":
        service = extract_service_from_text(text) or ""
    deadline = str(extracted_entities.get("deadline", "Not confirmed")).strip()
    if deadline == "Not confirmed":
        deadline = ""
    risk_type = str(extracted_entities.get("risk_type", "UNKNOWN")).strip() or "UNKNOWN"
    risk_reason = str(extracted_entities.get("risk_reason", "Not confirmed")).strip()
    category = "normal_coordination"
    signal_type = "routine_update"

    try:
        result = nlp_detector.classify_message(text)
    except Exception:
        result = None

        if result:
            service_hint = str(result.get("service_hint", "Not confirmed")).strip()
            location_hint = str(result.get("location_hint", "Not confirmed")).strip()
            deadline_hint = str(result.get("deadline_hint", "Not confirmed")).strip()
            result_locations = [str(item).strip() for item in (result.get("locations") or []) if str(item).strip()]
            category = str(result.get("category", "normal_coordination")).strip() or "normal_coordination"
            signal_type = str(result.get("signal_type", "routine_update")).strip() or "routine_update"

            if (not location or location == "Not confirmed") and location_hint != "Not confirmed":
                location = location_hint
            if (not location or location == "Not confirmed") and result_locations:
                location = result_locations[0]
            if (not service or service == "Not confirmed") and service_hint != "Not confirmed":
                service = service_hint
            if not deadline and deadline_hint != "Not confirmed":
                deadline = deadline_hint

        if service_hint == "Not confirmed" and service and service != "Not confirmed":
            service_hint = service
        if location_hint == "Not confirmed" and location and location != "Not confirmed":
            location_hint = location
        if deadline_hint == "Not confirmed" and deadline:
            deadline_hint = deadline

        if (not risk_type or risk_type == "UNKNOWN") and str(result.get("risk_type", "")).strip():
            risk_type = str(result.get("risk_type", "UNKNOWN")).strip()
        if (
            (not risk_reason or risk_reason == "Not confirmed")
            and risk_type
            and risk_type != "UNKNOWN"
        ):
            risk_reason = risk_type.replace("_", " ").title()
    else:
        service_hint = service or "Not confirmed"
        location_hint = location or "Not confirmed"
        deadline_hint = deadline or "Not confirmed"

    if not service and location:
        existing_case = database.get_case_by_location(location)
        existing_service = str((existing_case or {}).get("service", "")).strip()
        if existing_service:
            service = existing_service
            if service_hint == "Not confirmed":
                service_hint = existing_service

    return {
        "classifier_result": result,
        "location": location if location != "Not confirmed" else "",
        "service": service if service != "Not confirmed" else "",
        "deadline": deadline,
        "risk_type": risk_type,
        "risk_reason": risk_reason if risk_reason != "Not confirmed" else "",
        "category": category,
        "signal_type": signal_type,
        "service_hint": service_hint,
        "location_hint": location_hint,
        "deadline_hint": deadline_hint,
    }


def build_assistant_investigation_text(
    text: str,
    channel_name: str = "assistant-panel",
    channel_id: str = "",
    client=None,
    user_id: str = "",
) -> str:
    detail_text = strip_assistant_prompt_prefix(
        text,
        [
            "investigate a continuity risk",
            "investigate continuity risk",
            "investigate risk",
        ],
    )
    recent_messages = slack_context_reader.read_channel_recent(client, channel_id, hours=24, limit=40) if channel_id else []
    if recent_messages:
        summary = continuity_summarizer.summarize_for_continuity(recent_messages, mode="investigate")
        top_risk = summary.get("top_risk") or {}
        if top_risk and not detail_text:
            evidence_lines = [
                f"- {item.get('evidence', '')}"
                for item in (summary.get("risk_items") or [])[:2]
                if str(item.get("evidence") or "").strip()
            ]
            evidence_text = "\n".join(evidence_lines) if evidence_lines else "- Recent channel evidence was weak."
            weak_evidence_note = "Evidence strength: weak.\n" if summary.get("weak_evidence") else ""
            return (
                "*Risk Investigation*\n"
                f"Service: {top_risk.get('service', 'Not confirmed')}\n"
                f"Location: {top_risk.get('location', 'Not confirmed')}\n"
                f"Risk reason: {top_risk.get('risk_reason', 'Potential service continuity risk mentioned')}\n"
                f"Confidence: {int(top_risk.get('confidence', 0) or 0)}%\n"
                f"{weak_evidence_note}"
                "Evidence:\n"
                f"{evidence_text}\n"
                f"Suggested action: {top_risk.get('suggested_action', 'Verify the service continuity risk with the field team.')}"
            )
        if not detail_text:
            return (
                "*Risk Investigation*\n"
                "No strong continuity risk found in recent channel messages.\n"
                "Suggested action: keep monitoring the channel or paste a more specific field update."
            )

    if not detail_text:
        active_case = enrich_case_with_recent_evidence(get_active_case_state() or {})
        if active_case:
            return (
                "*Risk Investigation*\n"
                f"Location: {display_location_name(active_case.get('location'))}\n"
                f"Service: {display_service_name(active_case.get('service'))}\n"
                f"Current provider/team: {display_current_team_name(active_case.get('current_team'))}\n"
                f"Status: {active_case.get('status', 'Unknown')}\n"
                f"Urgency: {active_case.get('urgency_label', 'Normal')}\n"
                f"Summary: {active_case.get('ai_summary') or active_case.get('problem') or 'No case summary available.'}"
            )
        return (
            "Paste the field update or risk message you want me to investigate.\n"
            "Example: Investigate a continuity risk: water trucking will stop tomorrow because fuel is finished."
        )

    details = extract_assistant_signal_details(detail_text)
    result = details.get("classifier_result") or {}
    location = str(details.get("location", "")).strip()
    service = str(details.get("service", "")).strip()
    deadline = str(details.get("deadline", "")).strip() or "Not confirmed"
    risk_type = str(details.get("risk_type", "UNKNOWN")).strip() or "UNKNOWN"
    should_store = bool(result.get("should_store"))
    risk_detected = bool(result.get("risk_label")) or bool(result.get("autopilot_single_message_trigger")) or should_store

    built_case = None
    if should_store and location:
        database.save_signal(
            location=location,
            service=service or "Not confirmed",
            deadline=deadline if deadline != "Not confirmed" else "",
            risk_type=risk_type,
            risk_reason=str(details.get("risk_reason", "")).strip(),
            channel=channel_name or "assistant-panel",
            text=detail_text,
            timestamp=database.utc_now(),
            user=user_id,
            split="assistant",
            category=str(details.get("category", "normal_coordination")).strip(),
            signal_type=str(details.get("signal_type", "routine_update")).strip(),
            service_hint=str(details.get("service_hint", "Not confirmed")).strip(),
            location_hint=str(details.get("location_hint", "Not confirmed")).strip(),
            deadline_hint=str(details.get("deadline_hint", "Not confirmed")).strip(),
            risk_score=float(result.get("risk_score", 0.0) or 0.0),
            crisis_score=float(result.get("crisis_score", 0.0) or 0.0),
            should_store=should_store,
            autopilot_trigger=bool(result.get("autopilot_single_message_trigger")),
            risk_label=int(result.get("risk_label", 0) or 0),
            crisis_label=int(result.get("crisis_label", 0) or 0),
        )
        if service and location != "Not confirmed" and service != "Not confirmed":
            evaluation = autopilot_engine.evaluate_location_service_from_db(location, service)
            built_case = build_case_for_location(location, evaluation.get("evidence", []))

    if built_case:
        built_case = enrich_case_with_recent_evidence(built_case)
        return (
            "*Risk Investigation*\n"
            f"Location: {display_location_name(built_case.get('location'))}\n"
            f"Service: {display_service_name(built_case.get('service'))}\n"
            f"Current provider/team: {display_current_team_name(built_case.get('current_team'))}\n"
            f"Status: {built_case.get('status', 'Unknown')}\n"
            f"Risk type: {built_case.get('risk_type', risk_type)}\n"
            f"Urgency: {built_case.get('urgency_label', 'Normal')}\n"
            f"Confidence: {int(built_case.get('confidence_score', 0) or 0)}%\n"
            f"Summary: {built_case.get('ai_summary') or built_case.get('problem') or 'Risk confirmed.'}"
        )

    if risk_detected:
        return (
            "*Risk Investigation*\n"
            f"Location: {location or str(details.get('location_hint', 'Not confirmed')).strip()}\n"
            f"Service: {service or str(details.get('service_hint', 'Not confirmed')).strip()}\n"
            f"Risk reason: {str(details.get('risk_reason', '')).strip() or 'Potential continuity interruption'}\n"
            f"Risk type: {risk_type}\n"
            f"Urgency: {int(result.get('urgency_level', 0) or 0)}\n"
            f"Confidence: {int(round(float(result.get('risk_score', 0.0) or 0.0) * 100))}%\n"
            "Suggested action: confirm the location and service, then start partner replacement review."
        )

    return (
        "*Risk Investigation*\n"
        "No strong continuity risk found.\n"
        f"Location hint: {str(details.get('location_hint', 'Not confirmed')).strip()}\n"
        f"Service hint: {str(details.get('service_hint', 'Not confirmed')).strip()}\n"
        "Suggested action: paste a more specific field update with the service, location, and what may fail."
    )


def build_assistant_partner_text(text: str) -> str:
    detail_text = strip_assistant_prompt_prefix(
        text,
        [
            "find a replacement partner for a service at risk",
            "find a replacement partner",
            "find replacement partner",
            "replacement partner",
        ],
    )

    case_data = get_active_case_state()
    if detail_text:
        details = extract_assistant_signal_details(detail_text)
        location = str(details.get("location", "")).strip()
        service = str(details.get("service", "")).strip()
        risk_type = str(details.get("risk_type", "UNKNOWN")).strip()
        existing_case = database.get_case_by_location(location) if location else None
        if existing_case:
            case_data = existing_case
        needed_service_category = (
            str((existing_case or {}).get("needed_service_category", "")).strip()
            or str((existing_case or {}).get("service_category", "")).strip()
            or service
            or str(details.get("service_hint", "")).strip()
        )

        if not case_data:
            case_data = {
                "location": location,
                "service": service or "Unknown",
                "needed_service_category": needed_service_category or "Unknown",
                "risk_type": risk_type,
                "crisis_level": int((details.get("classifier_result") or {}).get("urgency_level", 0) or 0),
            }

    if not case_data:
        all_cases = database.get_all_cases()
        for existing_case in all_cases:
            status = str(existing_case.get("status", "")).strip().lower()
            if status not in {"covered", "closed"}:
                case_data = existing_case
                break

        if not case_data:
            return (
                "I need a current case or a short risk description first.\n"
            "Example: Find a replacement partner for a service at risk: school feeding in Koramangala will stop next week."
        )

    location = str(case_data.get("location", "")).strip()
    needed_service_category = get_needed_service_category(case_data)
    if not location or not needed_service_category or needed_service_category == "Unknown":
        return "I need both a location and a service to find a replacement partner."

    selected_partner, tool_result = select_partner_for_case(case_data)
    selected_partner = selected_partner or {}
    if not selected_partner:
        return (
            "*Replacement Partner Search*\n"
            f"Location: {location}\n"
            f"Service category: {needed_service_category}\n"
            "No approved partner match was found yet."
        )

    if get_active_case_state() and get_active_case_state().get("location") == location:
        set_case_from_partner(selected_partner, "Replacement Found")

    reasoning = tool_result.get("reasoning", []) or []
    reasoning_text = "; ".join(str(item).strip() for item in reasoning[:4] if str(item).strip()) or "Best available operational fit."
    return (
        "*Replacement Partner Search*\n"
        f"Location: {location}\n"
        f"Service: {case_data.get('service', needed_service_category)}\n"
        f"Service category: {needed_service_category}\n"
        f"Selected partner: {selected_partner.get('name', 'Unknown')}\n"
        f"Capacity: {format_partner_capacity(selected_partner)}\n"
        f"Contact: {format_route_display(selected_partner.get('contact_channel', selected_partner.get('notification_channel', 'Unknown')))}\n"
        f"Confidence: {int(tool_result.get('confidence_score', tool_result.get('score', 0)) or 0)}%\n"
        f"Why this match: {reasoning_text}"
    )


def build_assistant_channel_summary_text(
    channel_name: str = "",
    channel_id: str = "",
    client=None,
    limit: int = 8,
) -> str:
    normalized_channel_name = str(channel_name or "").strip()
    normalized_channel_id = str(channel_id or "").strip()
    if not normalized_channel_name and not normalized_channel_id:
        return "Open the assistant from a channel, then ask me to summarize that channel for service continuity risks."

    channel_messages = slack_context_reader.read_channel_recent(client, normalized_channel_id, hours=24, limit=max(limit * 6, 30))
    channel_label = f"#{normalized_channel_name}" if normalized_channel_name else normalized_channel_id
    if not channel_messages:
        signals = database.get_recent_signals_for_channel(
            channel_name=normalized_channel_name,
            channel_id=normalized_channel_id,
            limit=limit,
        )
        if not signals:
            return (
                "*Continuity Channel Risk Summary*\n"
                f"Channel: {channel_label}\n"
                "No recent channel messages were available to summarize."
            )

        risk_count = sum(int(signal.get("risk_label", 0) or 0) for signal in signals)
        crisis_count = sum(int(signal.get("crisis_label", 0) or 0) for signal in signals)
        autopilot_count = sum(int(signal.get("autopilot_trigger", 0) or 0) for signal in signals)

        location_counts: dict[str, int] = {}
        service_counts: dict[str, int] = {}
        risk_type_counts: dict[str, int] = {}
        for signal in signals:
            location = str(signal.get("location", "") or signal.get("location_hint", "")).strip()
            service = str(signal.get("service", "") or signal.get("service_hint", "")).strip()
            risk_type = str(signal.get("risk_type", "")).strip()
            if location:
                location_counts[location] = location_counts.get(location, 0) + 1
            if service:
                service_counts[service] = service_counts.get(service, 0) + 1
            if risk_type:
                risk_type_counts[risk_type] = risk_type_counts.get(risk_type, 0) + 1

        def _top_count_text(counts: dict[str, int]) -> str:
            if not counts:
                return "None"
            top_items = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:3]
            return ", ".join(f"{name} ({count})" for name, count in top_items)

        lines = [
            f"*Channel Risk Summary for {channel_label}*",
            f"Signals reviewed: {len(signals)}",
            f"Risk-labeled messages: {risk_count}",
            f"Crisis-labeled messages: {crisis_count}",
            f"Autopilot triggers: {autopilot_count}",
            f"Top locations: {_top_count_text(location_counts)}",
            f"Top services: {_top_count_text(service_counts)}",
            f"Top risk types: {_top_count_text(risk_type_counts)}",
            "Recent signals:",
        ]

        for signal in signals[:5]:
            lines.append(
                f"- {signal.get('location', 'Unknown')} - {signal.get('service', 'Unknown')} - "
                f"{signal.get('risk_type', 'UNKNOWN')} - {signal.get('risk_reason', 'Recent evidence')}"
            )

        return "\n".join(lines)

    summary = continuity_summarizer.summarize_for_continuity(channel_messages, mode="channel")
    risk_items = summary.get("risk_items") or []
    if not risk_items:
        return (
            "*Continuity Channel Risk Summary*\n"
            f"Channel: {channel_label}\n"
            "*Key Risks*\n- No strong service continuity risks found.\n"
            "*Services Mentioned*\n- None confirmed\n"
            "*Evidence*\n- Evidence was weak or casual.\n"
            "*Suggested Action*\n- Keep monitoring the channel for specific service interruption updates."
        )

    key_risks = []
    evidence_lines = []
    for item in risk_items[:3]:
        key_risks.append(
            f"- {item.get('service', 'Not confirmed')} in {item.get('location', 'Not confirmed')}: {item.get('risk_reason', 'Potential continuity risk')}"
        )
        evidence_lines.append(f"- {item.get('evidence', '')}")

    services_text = ", ".join(summary.get("services") or []) or "None confirmed"
    suggested_action = (summary.get("top_risk") or {}).get(
        "suggested_action",
        "Verify the reported continuity risks and start partner backup planning.",
    )
    weak_note = "- Evidence is weak and needs confirmation.\n" if summary.get("weak_evidence") else ""
    return (
        "*Continuity Channel Risk Summary*\n"
        f"Channel: {channel_label}\n"
        "*Key Risks*\n"
        + "\n".join(key_risks)
        + "\n*Services Mentioned*\n"
        + f"- {services_text}\n"
        + "*Evidence*\n"
        + weak_note
        + "\n".join(evidence_lines)
        + "\n*Suggested Action*\n"
        + f"- {suggested_action}"
    )


def build_assistant_thread_summary_text(
    client,
    channel_id: str = "",
    thread_ts: str = "",
) -> str:
    if not channel_id or not thread_ts:
        return "Open the assistant inside a thread, then ask for a thread summary."

    thread_messages = slack_context_reader.read_thread(client, channel_id, thread_ts, limit=100)
    if not thread_messages:
        return "I could not read that thread. Try again inside the thread or paste the thread messages."

    summary = continuity_summarizer.summarize_for_continuity(thread_messages, mode="thread")
    risk_items = summary.get("risk_items") or []
    if not risk_items:
        return (
            "*Continuity Thread Summary*\n"
            "No strong service continuity risk found in this thread.\n"
            "Evidence strength: weak."
        )

    top_risk = summary.get("top_risk") or {}
    evidence_lines = [
        f"- {item.get('evidence', '')}"
        for item in risk_items[:2]
        if str(item.get("evidence") or "").strip()
    ]
    return (
        "*Continuity Thread Summary*\n"
        f"Service: {top_risk.get('service', 'Not confirmed')}\n"
        f"Location: {top_risk.get('location', 'Not confirmed')}\n"
        f"Risk: {top_risk.get('risk_reason', 'Potential service continuity risk mentioned')}\n"
        f"Confidence: {int(top_risk.get('confidence', 0) or 0)}%\n"
        "Evidence:\n"
        + ("\n".join(evidence_lines) if evidence_lines else "- Evidence was limited.")
    )


def build_assistant_meeting_recap_text(text: str) -> str:
    notes_text = strip_assistant_prompt_prefix(
        text,
        [
            "meeting recap",
            "huddle recap",
        ],
    )
    if not notes_text:
        return "Paste the meeting or huddle notes and I will summarize them for service continuity risks."

    summary = continuity_summarizer.summarize_for_continuity(notes_text, mode="meeting")
    risk_items = summary.get("risk_items") or []
    if not risk_items:
        return (
            "*Continuity Meeting Recap*\n"
            "No strong service continuity risk found in the notes.\n"
            "Evidence strength: weak."
        )

    top_risk = summary.get("top_risk") or {}
    return (
        "*Continuity Meeting Recap*\n"
        f"Service: {top_risk.get('service', 'Not confirmed')}\n"
        f"Location: {top_risk.get('location', 'Not confirmed')}\n"
        f"Key risk: {top_risk.get('risk_reason', 'Potential service continuity risk mentioned')}\n"
        f"Confidence: {int(top_risk.get('confidence', 0) or 0)}%\n"
        f"Suggested action: {top_risk.get('suggested_action', 'Verify the continuity risk and assign follow-up.')}"
    )


def build_assistant_response(text: str, context: dict | None = None, client=None) -> str:
    raw_text = str(text or "").strip()
    normalized_text = raw_text.lower()
    context = context or {}

    if "show open cases" in normalized_text or "show open continuity cases" in normalized_text:
        return get_open_cases_text()

    if "thread summary" in normalized_text or "summarize this thread" in normalized_text:
        return build_assistant_thread_summary_text(
            client,
            channel_id=str(context.get("channel_id", "")).strip(),
            thread_ts=str(context.get("thread_ts", "") or context.get("thread_key", "")).strip(),
        )

    if normalized_text.startswith("meeting recap") or normalized_text.startswith("huddle recap"):
        return build_assistant_meeting_recap_text(raw_text)

    if "summarize channel" in normalized_text or "summarize this channel" in normalized_text:
        return build_assistant_channel_summary_text(
            channel_name=str(context.get("channel_name", "")).strip(),
            channel_id=str(context.get("channel_id", "")).strip(),
            client=client,
        )

    if "find replacement partner" in normalized_text or "find a replacement partner" in normalized_text:
        return build_assistant_partner_text(raw_text)

    if "investigate" in normalized_text and "risk" in normalized_text:
        return build_assistant_investigation_text(
            raw_text,
            channel_name=str(context.get("channel_name", "")).strip() or str(context.get("channel_id", "")).strip() or "assistant-panel",
            channel_id=str(context.get("channel_id", "")).strip(),
            client=client,
            user_id=str(context.get("user_id", "")).strip(),
        )

    route_result = assistant_tool_router.route_assistant_request(raw_text, context=context)
    return assistant_tool_router.format_tool_result_for_slack(route_result)


def save_case_state(case_state: dict) -> dict:
    saved_case = database.save_case(case_state)
    CASES[saved_case["location"]] = saved_case
    return saved_case


def get_active_case_location() -> str | None:
    return ACTIVE_CASE_LOCATION


def get_active_case_state() -> dict | None:
    location = get_active_case_location()
    if not location:
        return None
    if location in CASES:
        return CASES[location]
    case_state = database.get_case_by_location(location)
    if case_state:
        CASES[location] = case_state
        return case_state
    return None


def set_active_case_location(location: str | None):
    global ACTIVE_CASE_LOCATION
    ACTIVE_CASE_LOCATION = location


def has_real_case_identity(case_state: dict | None) -> bool:
    if not case_state:
        return False
    location = display_location_name(case_state.get("location"))
    service = display_service_name(case_state.get("service"))
    if location == "Location not confirmed" and service == "Service not confirmed":
        return False
    return location != "Location not confirmed" or service != "Service not confirmed"


def require_active_case_for_action(respond, action_name: str = "continue") -> dict | None:
    active_case = get_active_case_state()
    if has_real_case_identity(active_case):
        return active_case
    respond(
        response_type="ephemeral",
        text=(
            f"No active case is selected, so Continuity cannot {action_name} yet. "
            "Open a case with `/continuity case <location>` or create one from a detected risk."
        ),
    )
    return None


def get_admin_ids() -> set[str]:
    raw_value = str(os.getenv("CONTINUITY_ADMINS", "")).strip()
    if not raw_value:
        return set()
    return {item.strip() for item in raw_value.split(",") if item.strip()}


def bootstrap_admin_roles() -> None:
    configured_admins = get_admin_ids()
    for admin_user_id in configured_admins:
        database.add_user_role(admin_user_id, permissions.ADMIN, assigned_by="env:CONTINUITY_ADMINS")

    active_admins = [
        role_record
        for role_record in database.list_user_roles()
        if str(role_record.get("role", "")).upper() == permissions.ADMIN
    ]
    if not active_admins:
        print("No Continuity ADMIN configured. Set CONTINUITY_ADMINS in .env.")


def is_admin_user(user_id: str | None) -> bool:
    return permissions.is_admin(user_id)


def ensure_admin(user_id: str | None, respond) -> bool:
    return permissions.require_admin(user_id, respond)


def extract_slack_user_id(value: str) -> str | None:
    match = re.search(r"<@([A-Z0-9]+)>", str(value or "").strip(), re.IGNORECASE)
    if match:
        return match.group(1)
    plain_value = str(value or "").strip()
    if re.fullmatch(r"[UW][A-Z0-9]+", plain_value, re.IGNORECASE):
        return plain_value
    return None


def resolve_slack_user_id(
    client,
    value: str,
    fallback_user_id: str | None = None,
    fallback_username: str | None = None,
) -> str | None:
    direct_user_id = extract_slack_user_id(value)
    if direct_user_id:
        return direct_user_id

    target = str(value or "").strip().lstrip("@").lower()
    normalized_fallback_username = str(fallback_username or "").strip().lstrip("@").lower()
    if target in {"me", "self"} and fallback_user_id:
        return str(fallback_user_id).strip()
    if normalized_fallback_username and target == normalized_fallback_username and fallback_user_id:
        return str(fallback_user_id).strip()
    if not target or client is None:
        return None

    cursor = None
    try:
        while True:
            response = client.users_list(limit=200, cursor=cursor)
            for member in response.get("members", []):
                profile = member.get("profile", {}) or {}
                email = str(profile.get("email", "")).strip().lower()
                email_local_part = email.split("@", 1)[0] if "@" in email else ""
                candidates = {
                    str(member.get("name", "")).strip().lower(),
                    str(profile.get("display_name", "")).strip().lower(),
                    str(profile.get("real_name", "")).strip().lower(),
                    str(profile.get("display_name_normalized", "")).strip().lower(),
                    str(profile.get("real_name_normalized", "")).strip().lower(),
                    email_local_part,
                }
                if target in candidates:
                    user_id = str(member.get("id", "")).strip()
                    if user_id:
                        return user_id
            cursor = response.get("response_metadata", {}).get("next_cursor")
            if not cursor:
                break
    except Exception:
        return None
    return None


def format_role_list(role_names: list[str]) -> str:
    if not role_names:
        return "No assigned roles"
    return ", ".join(sorted(role_names))


def get_slack_display_name(client, user_id: str | None) -> str:
    normalized_user_id = str(user_id or "").strip()
    if not normalized_user_id or client is None:
        return normalized_user_id or "unknown"
    try:
        response = client.users_info(user=normalized_user_id)
        user = response.get("user", {}) or {}
        profile = user.get("profile", {}) or {}
        return (
            str(profile.get("display_name") or "").strip()
            or str(profile.get("real_name") or "").strip()
            or str(user.get("name") or "").strip()
            or normalized_user_id
        )
    except Exception:
        return normalized_user_id


def split_csv_values(raw_value: str) -> list[str]:
    return [item.strip() for item in str(raw_value or "").replace("\n", ",").split(",") if item.strip()]


def build_partner_candidate_review_blocks(candidate: dict, source_channel_name: str) -> list[dict]:
    candidate_id = str(candidate.get("id", "")).strip()
    source_text = str(candidate.get("source_text") or candidate.get("text") or "").strip()
    route_ready = bool(
        str(candidate.get("notification_channel", "")).strip()
        or str(candidate.get("slack_user_id", "")).strip()
    )
    blocks = [
        build_header_block("Possible replacement provider found"),
        build_fields_section(
            [
                ("Provider", candidate.get("partner_name", "Unknown")),
                ("Service hint", candidate.get("service_hint", "Unknown") or "Unknown"),
                ("Location hint", candidate.get("location_hint", "Unknown") or "Unknown"),
                ("Confidence", f"{int(round(float(candidate.get('confidence', 0.0) or 0.0) * 100))}%"),
                ("Route ready", "Yes" if route_ready else "No"),
            ]
        ),
        {"type": "divider"},
        build_text_section("Source channel", source_channel_name or "unknown"),
    ]
    if source_text:
        blocks.append(build_text_section("Source message", f"> {truncate_mrkdwn(source_text, 600)}"))
    blocks.extend(
        [
            build_text_section("Reason", candidate.get("reason", "Possible partner-suggestion language detected.")),
            build_text_section(
                "Next",
                "Add as pending provider, then set a Slack route before live use.",
            ),
        ]
    )
    blocks.append(
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Add as pending partner"},
                    "action_id": "approve_partner_candidate",
                    "value": candidate_id,
                    "style": "primary",
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Reject candidate"},
                    "action_id": "reject_partner_candidate",
                    "value": candidate_id,
                    "style": "danger",
                },
            ],
        }
    )
    return blocks


def build_partner_directory_blocks(partners: list[dict]) -> list[dict]:
    if not partners:
        return [
            build_header_block("Partner directory"),
            build_text_section("Partners", "No partners are registered yet."),
        ]

    status_groups = {
        "APPROVED": [],
        "PENDING_REVIEW": [],
        "INACTIVE": [],
    }
    for partner in partners:
        status = str(partner.get("approval_status", "APPROVED")).strip().upper() or "APPROVED"
        status_groups.setdefault(status, []).append(partner)

    blocks: list[dict] = [build_header_block("Partner directory")]
    for status in ("APPROVED", "PENDING_REVIEW", "INACTIVE"):
        group = sorted(
            status_groups.get(status, []),
            key=lambda partner: (
                str(partner.get("updated_at", "") or "").strip(),
                str(partner.get("created_at", "") or "").strip(),
                str(partner.get("name", "") or "").strip().lower(),
            ),
            reverse=True,
        )
        if not group:
            continue
        lines = []
        visible_group = group[:8]
        for partner in visible_group:
            services = ", ".join((partner.get("services_supported") or [])[:2]) or "No services listed"
            locations = ", ".join((partner.get("coverage_locations") or [])[:2]) or "No locations listed"
            route = format_route_display(partner.get("notification_channel") or partner.get("contact_channel"), partner.get("slack_user_id"))
            lines.append(
                "\n".join(
                    [
                        f"• *{partner.get('name', 'Unknown')}*",
                        f"  Services: {services}",
                        f"  Locations: {locations}",
                        f"  Route: {route}",
                    ]
                )
            )
        overflow = len(group) - len(visible_group)
        if overflow > 0:
            lines.append(f"_+{format_count(overflow)} more provider(s) in this status._")
        blocks.append(build_text_section(f"{status.replace('_', ' ').title()} ({format_count(len(group))})", "\n\n".join(lines)))
    return blocks


def build_village_directory_blocks(cases: list[dict]) -> list[dict]:
    if not cases:
        return [
            build_header_block("Village directory"),
            build_text_section("Locations", "No saved villages or locations yet."),
        ]

    unique_cases: dict[str, dict] = {}
    for case in cases:
        location = str(case.get("location", "")).strip()
        if not location:
            continue
        location_key = location.lower()
        current_best = unique_cases.get(location_key)
        candidate_sort_key = (
            str(case.get("updated_at", "") or "").strip(),
            str(case.get("created_at", "") or "").strip(),
        )
        existing_sort_key = (
            str((current_best or {}).get("updated_at", "") or "").strip(),
            str((current_best or {}).get("created_at", "") or "").strip(),
        )
        if current_best is None or candidate_sort_key >= existing_sort_key:
            unique_cases[location_key] = case

    if not unique_cases:
        return [
            build_header_block("Village directory"),
            build_text_section("Locations", "No saved villages or locations yet."),
        ]

    lines = []
    sorted_cases = sorted(
        unique_cases.values(),
        key=lambda item: (
            str(item.get("updated_at", "") or "").strip(),
            str(item.get("created_at", "") or "").strip(),
            str(item.get("location", "") or "").strip().lower(),
        ),
        reverse=True,
    )
    visible_cases = sorted_cases[:12]
    for case in visible_cases:
        location = display_location_name(case.get("location"))
        service = display_service_name(case.get("service"))
        status = build_status_badge(case.get("status"))
        lines.append(
            "\n".join(
                [
                    f"• *{location}*",
                    f"  Service: {service}",
                    f"  Status: {status}",
                ]
            )
        )
    overflow = len(sorted_cases) - len(visible_cases)
    if overflow > 0:
        lines.append(f"_+{format_count(overflow)} more saved location(s)._")

    return [
        build_header_block("Village directory"),
        build_text_section(f"Saved locations ({format_count(len(sorted_cases))})", "\n\n".join(lines)),
    ]


def build_alert_control_response_blocks(action_name: str, location: str, service: str | None, risk_type: str | None) -> list[dict]:
    return [
        build_header_block("✅ Autopilot alert updated"),
        build_text_section(
            "Case",
            f"*{service or 'Service'}* in *{location}*",
        ),
        build_text_section(
            "What changed",
            action_name,
        ),
        {"type": "divider"},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Reactivate alert"},
                    "action_id": "reactivate_alert",
                    "value": f"reactivate_alert|{location}||{service or ''}||{risk_type or 'service_continuity_risk'}",
                    "style": "primary",
                }
            ],
        }
    ]


def safe_case_update_error(respond) -> None:
    respond(
        response_type="ephemeral",
        text="Something went wrong while updating this case. Please try again or run /continuity health.",
    )


def not_ready_message(respond) -> None:
    respond(
        response_type="ephemeral",
        text="This case is not ready for that action yet. Please open the latest case card or run /continuity dashboard.",
    )


def get_signal_stage_label(signal_stage: str | None) -> str:
    stage = str(signal_stage or "").strip().lower()
    labels = {
        "weak_signal": "Weak signal",
        "under_review": "Under review",
        "confirmed_risk": "Confirmed continuity risk",
        "imminent_interruption": "Coverage gap imminent",
    }
    return labels.get(stage, "Confirmed continuity risk")


def derive_signal_stage(case_data: dict | None) -> str:
    case_data = case_data or {}
    confidence = int(case_data.get("confidence_score", case_data.get("confidence", 0)) or 0)
    crisis_level = int(case_data.get("crisis_level", 0) or 0)
    evidence_count = len(case_data.get("evidence", []) or [])
    deadline_text = str(case_data.get("deadline", "")).lower()

    if confidence >= 90 or crisis_level >= 2 or any(token in deadline_text for token in ["today", "tomorrow", "48 hours", "3 days"]):
        return "imminent_interruption"
    if confidence >= 75 or evidence_count >= 2:
        return "confirmed_risk"
    if confidence >= 55 or evidence_count >= 1:
        return "under_review"
    return "weak_signal"


def get_continuity_strategy_label(strategy: str | None) -> str:
    strategy_key = str(strategy or "").strip().lower()
    labels = {
        "replace_provider": "Replace provider",
        "extend_current_provider": "Extend current provider",
        "split_coverage": "Split coverage",
        "escalate_funding_bridge": "Escalate for funding bridge",
        "monitor_temporarily": "Monitor temporarily",
    }
    return labels.get(strategy_key, "Replace provider")


def derive_continuity_strategy(case_data: dict | None, selected_partner: dict | None = None) -> str:
    case_data = case_data or {}
    risk_type = str(case_data.get("risk_type", "")).strip().upper()
    deadline_text = str(case_data.get("deadline", "")).lower()
    current_team = str(case_data.get("current_team", "")).strip()
    partner = selected_partner or get_partner_directory_entry(case_data.get("replacement_partner"))

    if partner:
        capacity_status = str(partner.get("capacity_status") or partner.get("capacity") or "").strip().upper()
        if capacity_status == "LIMITED":
            return "split_coverage"
        return "replace_provider"
    if risk_type == "FUNDING":
        return "escalate_funding_bridge"
    if risk_type in {"ACCESS", "SECURITY", "LOGISTICS"}:
        return "monitor_temporarily"
    if current_team and any(token in deadline_text for token in ["today", "tomorrow", "48 hours", "3 days"]):
        return "extend_current_provider"
    return "replace_provider"


def is_case_ready_for_partner_send(case_state: dict | None) -> bool:
    if not case_state:
        return False
    return state_machine.normalize_status(case_state.get("status")) == state_machine.APPROVED


def is_case_ready_to_confirm_covered(case_state: dict | None) -> bool:
    if not case_state:
        return False
    normalized_status = state_machine.normalize_status(case_state.get("status"))
    return normalized_status in {
        state_machine.PARTNER_ACCEPTED,
        state_machine.COVERAGE_CONFIRMATION_PENDING,
    }


def can_user_act_for_partner(user_id: str | None, case_state: dict | None) -> bool:
    if not user_id or not case_state:
        return False
    partner_name = str(case_state.get("replacement_partner") or "").strip()
    if not partner_name:
        return False
    partner_entry = get_partner_directory_entry(partner_name)
    mapped_in_partner_directory = (
        str((partner_entry or {}).get("slack_user_id", "")).strip() == str(user_id).strip()
    )
    mapped_in_partner_users = database.is_partner_user_for_case(str(user_id).strip(), case_state)
    return mapped_in_partner_users or mapped_in_partner_directory


def apply_case_transition(
    status: str,
    selected_partner: dict | None = None,
    actor: str = "system",
    reason: str = "",
    force: bool = False,
) -> dict | None:
    location = get_active_case_location()
    if not location:
        return None

    case_state = get_or_create_case(location)
    normalized_status = state_machine.normalize_status(status)
    case_state.update(
        {
            "status": normalized_status,
            "replacement_partner": selected_partner.get("name", case_state.get("replacement_partner", "")) if selected_partner else case_state.get("replacement_partner", ""),
            "partner_contact_channel": selected_partner.get("contact_channel", case_state.get("partner_contact_channel", "")) if selected_partner else case_state.get("partner_contact_channel", ""),
            "continuity_strategy": derive_continuity_strategy(case_state, selected_partner),
            "signal_stage": derive_signal_stage(case_state),
        }
    )
    saved_case = save_case_state(case_state)
    updated_case = database.update_case_status(saved_case["id"], normalized_status, actor=actor, reason=reason, force=force)
    if updated_case:
        CASES[location] = updated_case
    mcp_client.update_case_status(saved_case["id"], normalized_status)
    return updated_case or saved_case


def get_channel_id_from_body(body: dict) -> str | None:
    channel_id = body.get("channel", {}).get("id")
    if channel_id:
        return channel_id
    container = body.get("container", {})
    return container.get("channel_id")


def get_display_channel_name(channel_name: str | None, channel_id: str | None) -> str:
    normalized_name = str(channel_name or "").strip()
    if normalized_name and normalized_name != "privategroup":
        return normalized_name
    return str(channel_id or "unknown").strip() or "unknown"


def open_onboarding_modal(client, trigger_id: str | None, source_channel_id: str | None = None) -> bool:
    if not trigger_id:
        return False
    try:
        client.views_open(
            trigger_id=trigger_id,
            view=onboarding.build_welcome_modal(source_channel_id or ""),
        )
        return True
    except Exception:
        return False


def get_partner_directory_entry(partner_name: str | None) -> dict | None:
    target_name = str(partner_name or "").strip().lower()
    if not target_name:
        return None
    for partner in load_partners():
        if str(partner.get("name", "")).strip().lower() == target_name:
            return partner
    return None


CONFIG_KEY_MAP = {
    "organization": "organization_name",
    "digest-channel": "digest_channel_id",
    "digest_channel": "digest_channel_id",
    "digest-time": "digest_time",
    "digest_time": "digest_time",
    "escalation-channel": "escalation_channel_id",
    "escalation_channel": "escalation_channel_id",
    "approval-channel": "approval_channel_id",
    "approval_channel": "approval_channel_id",
    "external-watch": "external_risk_watch_enabled",
    "external_watch": "external_risk_watch_enabled",
    "external-watch-areas": "external_risk_watch_areas_json",
    "external_watch_areas": "external_risk_watch_areas_json",
}


def build_config_blocks(client) -> list[dict]:
    organization_name = get_workspace_setting("organization_name", default="Not configured")
    digest_channel_id = get_workspace_setting("digest_channel_id", "DIGEST_CHANNEL_ID")
    digest_time = get_workspace_setting("digest_time", "DIGEST_TIME", "08:00")
    escalation_channel_id = get_escalation_channel_id()
    approval_channel_id = get_approval_channel_id()
    external_watch_enabled = "On" if external_risk_watch.is_enabled() else "Off"
    external_watch_areas = external_risk_watch.summarize_watch_areas()
    return [
        build_header_block("Workspace settings"),
        build_fields_section(
            [
                ("Organization", organization_name),
                ("Digest channel", slack_refs.format_channel_reference(client, digest_channel_id)),
                ("🌅 Digest time", digest_time or "08:00"),
                ("Escalation channel", slack_refs.format_channel_reference(client, escalation_channel_id)),
                ("✅ Approval channel", slack_refs.format_channel_reference(client, approval_channel_id)),
                ("External watch", external_watch_enabled),
                ("Watch areas", external_watch_areas),
            ]
        ),
        build_text_section(
            "What external watch does",
            "Tracks severe weather near saved service areas so coordinators can prepare backup coverage before disruption.",
        ),
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Set watch areas"},
                    "action_id": "open_external_watch_setup",
                    "value": "open_external_watch_setup",
                }
            ],
        },
        build_footer_context("workspace_config"),
    ]


def build_command_hub_blocks() -> list[dict]:
    return [
        build_header_block("Continuity command hub"),
        build_text_section(
            "Start here",
            "Use these core commands for the live workflow. Advanced cleanup commands stay out of the main guide.",
        ),
        build_fields_section(
            [
                ("Setup", "`/continuity setup`\n`/continuity health`"),
                ("Operate", "`/continuity dashboard`\n`/continuity case <location>`"),
                ("Providers", "`/continuity partner-register`\n`/continuity partner-review`\n`/continuity partners`"),
                ("Evidence", "`/continuity search <query>`\n`/continuity impact`"),
            ]
        ),
        build_text_section(
            "External watch",
            "`/continuity config set external-watch on`\n`/continuity external-watch` - manage areas and check outside disruption context.",
        ),
        build_text_section("Workflow", "Detect risk -> investigate -> find cover -> approve -> partner responds -> confirm resumed."),
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Start setup"},
                    "action_id": "start_onboarding",
                    "value": "start_onboarding",
                    "style": "primary",
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Set watch areas"},
                    "action_id": "open_external_watch_setup",
                    "value": "open_external_watch_setup",
                },
            ],
        },
    ]


def build_case_timeline(case_id: str) -> list[str]:
    timeline_lines: list[str] = []
    for event in database.get_events_for_case(case_id):
        timestamp = str(event.get("timestamp", "")).replace("T", " ").replace("+00:00", " UTC")
        new_status = str(event.get("new_status") or "").strip()
        event_type = str(event.get("event_type", "event")).replace("_", " ").strip()
        actor = str(event.get("actor") or event.get("created_by") or "").strip()
        reason = str(event.get("reason") or event.get("notes") or "").strip()
        if new_status:
            line = f"{timestamp} - Status: {state_machine.get_status_label(new_status)}"
        else:
            line = f"{timestamp} - {event_type}"
        if actor:
            line += f" by {actor}"
        if reason:
            line += f" - {reason}"
        timeline_lines.append(line)
    return timeline_lines or ["No timeline activity recorded yet."]


def build_case_summary_blocks(case_state: dict) -> list[dict]:
    timeline_lines = build_case_timeline(case_state.get("id", ""))
    partner_name = case_state.get("replacement_partner") or "Not selected"
    resumption_summary = "Not confirmed"
    if case_state.get("resumption_confirmation_type") or case_state.get("resumption_confirmation_note"):
        proof_bits = [str(case_state.get("resumption_confirmation_type", "")).strip(), str(case_state.get("resumption_confirmation_note", "")).strip()]
        if case_state.get("resumption_confirmed_at"):
            proof_bits.append(str(case_state.get("resumption_confirmed_at")))
        resumption_summary = " | ".join(bit for bit in proof_bits if bit)
    explainability = evidence_explainer.build_explainability_summary(case_state, case_state.get("evidence", []))
    normalized_status = state_machine.normalize_status(case_state.get("status"))
    missing_items: list[str] = []
    if str(case_state.get("affected_group", "")).strip() in {"", "Unknown", "Not confirmed"}:
        missing_items.append("affected group")
    if str(case_state.get("deadline", "")).strip() in {"", "Unknown", "Not confirmed"}:
        missing_items.append("deadline")
    if normalized_status not in {state_machine.DETECTED, state_machine.INVESTIGATING} and partner_name == "Not selected":
        missing_items.append("replacement partner")
    if normalized_status in {state_machine.PARTNER_ACCEPTED, state_machine.COVERAGE_CONFIRMATION_PENDING} and resumption_summary == "Not confirmed":
        missing_items.append("resumption proof")
    action_summary = next_case_action_text(case_state)
    if missing_items:
        action_summary += "\n\nMissing: " + ", ".join(missing_items) + "."
    return [
        build_header_block(f"Case summary: {case_state.get('location', 'Unknown')}"),
        build_fields_section(
            [
                ("Status", build_status_badge(case_state.get("status", state_machine.DETECTED))),
                ("Replacement provider", partner_name),
            ]
        ),
        build_fields_section(
            [
                ("Service", case_state.get("service", "Unknown")),
                ("Affected group", case_state.get("affected_group", "Unknown")),
                ("⏰ Deadline", case_state.get("deadline", "Unknown")),
                ("Resumption proof", resumption_summary),
            ]
        ),
        {"type": "divider"},
        build_text_section("Current focus", action_summary),
        build_text_section("What happened", explainability.get("why_flagged", case_state.get("problem", "No case summary available."))),
        build_text_section("Evidence", "\n".join(f"• {line}" for line in explainability.get("evidence_display_bullets", [])) or "No supporting evidence captured yet."),
        build_text_section("Timeline", "\n".join(f"• {line}" for line in timeline_lines[:6])),
        build_footer_context(case_state.get("id")),
    ]


def next_case_action_text(case_state: dict) -> str:
    normalized_status = state_machine.normalize_status(case_state.get("status"))
    if normalized_status in {state_machine.DETECTED, state_machine.INVESTIGATING}:
        return "Next: click View Current Risk or run `/continuity case <location>`, then click Find cover."
    if normalized_status == state_machine.COVER_FOUND:
        return "Next: click Generate handoff from the case card."
    if normalized_status == state_machine.HANDOFF_DRAFT:
        return "Next: click Request approval from the handoff card."
    if normalized_status == state_machine.APPROVED:
        return "Next: click Send to partner after approval."
    if normalized_status in {state_machine.PARTNER_NOTIFIED, state_machine.MORE_INFO_REQUESTED}:
        return "Next: wait for the partner buttons, or reopen the case card and clarify what is missing."
    if normalized_status in {state_machine.PARTNER_ACCEPTED, state_machine.COVERAGE_CONFIRMATION_PENDING}:
        return "Next: click Confirm service resumed after the first delivery, visit, or activity is completed."
    if normalized_status == state_machine.ESCALATION_REVIEW_PENDING:
        return "Next: wait for approval in the approval channel or run `/continuity escalations` to review pending escalation requests."
    if normalized_status == state_machine.ESCALATED:
        return "Next: open the escalation channel and coordinate follow-up there with the latest case summary."
    if normalized_status == state_machine.COVERED:
        return "Next: keep monitoring the watched channels or run `/continuity dashboard` to confirm the case stays stable."
    return "Next: run `/continuity dashboard` or `/continuity case <location>` to review the latest case activity."


def concise_next_action_text(case_state: dict) -> str:
    return next_case_action_text(case_state).replace("Next: ", "").strip()


SERVICE_RESUMED_MODAL_CALLBACK = "confirm_service_resumed_modal"


def build_service_resumed_modal(
    location: str,
    source_channel_id: str | None = None,
    source_message_ts: str | None = None,
) -> dict:
    metadata = json.dumps(
        {
            "location": location,
            "source_channel_id": source_channel_id or "",
            "source_message_ts": source_message_ts or "",
        },
        ensure_ascii=True,
    )
    return {
        "type": "modal",
        "callback_id": SERVICE_RESUMED_MODAL_CALLBACK,
        "private_metadata": metadata,
        "title": {"type": "plain_text", "text": "Confirm Service"},
        "submit": {"type": "plain_text", "text": "Confirm"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Confirm service resumed*\nRecord the first concrete proof that service is running again.",
                },
            },
            {
                "type": "input",
                "block_id": "proof_type_input",
                "label": {"type": "plain_text", "text": "Proof type"},
                "element": {
                    "type": "static_select",
                    "action_id": "value",
                    "options": [
                        {"text": {"type": "plain_text", "text": "First delivery completed"}, "value": "First delivery completed"},
                        {"text": {"type": "plain_text", "text": "Clinic session completed"}, "value": "Clinic session completed"},
                        {"text": {"type": "plain_text", "text": "Stock arrived"}, "value": "Stock arrived"},
                        {"text": {"type": "plain_text", "text": "Field visit confirmed"}, "value": "Field visit confirmed"},
                        {"text": {"type": "plain_text", "text": "Other"}, "value": "Other"},
                    ],
                },
            },
            {
                "type": "input",
                "block_id": "proof_note_input",
                "label": {"type": "plain_text", "text": "Short confirmation note"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "value",
                    "multiline": True,
                    "placeholder": {"type": "plain_text", "text": "Example: first food delivery reached the school and field lead confirmed distribution resumed."},
                },
            },
            {
                "type": "input",
                "optional": True,
                "block_id": "proof_time_input",
                "label": {"type": "plain_text", "text": "Confirmation date/time"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "value",
                    "placeholder": {"type": "plain_text", "text": "Leave blank to use now"},
                },
            },
        ],
    }


def build_service_covered_receipt_blocks(updated_case: dict) -> list[dict]:
    return [
        build_header_block("✅ Service covered"),
        build_fields_section(
            [
                ("Service", updated_case.get("service", "Unknown")),
                ("Location", updated_case.get("location", "Unknown")),
                ("Status", build_status_badge(updated_case.get("status", state_machine.COVERED))),
                ("Proof", updated_case.get("resumption_confirmation_type", "Confirmed")),
            ]
        ),
        build_text_section("Confirmation", updated_case.get("resumption_confirmation_note", "Service resumption confirmed.")),
        build_text_section("Next", "Monitor the service to make sure coverage remains stable."),
        build_footer_context(updated_case.get("id")),
    ]


HANDOFF_SHARED_RULES = [
    "Confirm service scope, timing, and location before the first handoff step.",
    "Do not share beneficiary personal data in Slack.",
    "Raise stock, staffing, access, or security blockers immediately.",
    "Record the first completed delivery, visit, or activity as proof of continuity.",
    "Use the coordinator route for unresolved questions or service changes.",
]


def _build_handoff_signal_items(location: str, service: str | None = None) -> list[dict]:
    normalized_location = str(location or "").strip()
    normalized_service = str(service or "").strip().lower()
    if not normalized_location:
        return []

    raw_signals = database.get_all_signals_for_location(normalized_location)
    service_specific = [
        signal for signal in raw_signals
        if str(signal.get("service", "")).strip().lower() == normalized_service
    ]
    selected_signals = service_specific or raw_signals

    signal_items: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for signal in selected_signals:
        item = {
            "source_channel": str(signal.get("channel", "unknown")).strip() or "unknown",
            "message_text": str(signal.get("text", "")).strip(),
            "timestamp": str(signal.get("timestamp", "")).strip(),
            "reason": str(signal.get("risk_reason", "")).strip() or "Detected risk signal",
            "risk_type": str(signal.get("risk_type", "")).strip(),
        }
        dedupe_key = (
            item["source_channel"].lower(),
            item["message_text"].lower(),
            item["timestamp"],
        )
        if not item["message_text"] or dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        signal_items.append(item)
    return signal_items


def _format_handoff_signal_sections(location: str, service: str | None = None) -> tuple[str, str]:
    signal_items = _build_handoff_signal_items(location, service)
    if not signal_items:
        empty_text = "No stored risk signals yet."
        return empty_text, empty_text

    older_items = signal_items[:5]
    older_keys = {
        (
            str(item.get("source_channel", "")).lower(),
            str(item.get("message_text", "")).lower(),
            str(item.get("timestamp", "")),
        )
        for item in older_items
    }
    recent_candidates = list(reversed(signal_items[-5:]))
    recent_items = [
        item
        for item in recent_candidates
        if (
            str(item.get("source_channel", "")).lower(),
            str(item.get("message_text", "")).lower(),
            str(item.get("timestamp", "")),
        ) not in older_keys
    ] or recent_candidates[:5]

    older_text = "\n".join(
        f"• {evidence_explainer.format_evidence_line(item, slack_markdown=True)}"
        for item in older_items
    ) or "No older stored risk signals yet."
    recent_text = "\n".join(
        f"• {evidence_explainer.format_evidence_line(item, slack_markdown=True)}"
        for item in recent_items
    ) or "No recent stored risk signals yet."
    return older_text, recent_text


def _resolve_contact_value(label: str, route: str | None, slack_user_id: str | None = None) -> str:
    return f"• {label}: {format_route_display(route, slack_user_id)}"


def build_structured_handoff_guide_text(risk_data: dict, selected_partner: dict | None = None) -> str:
    location = str(risk_data.get("location", "")).strip()
    service = str(risk_data.get("service", "")).strip()
    older_risks_text, recent_risks_text = _format_handoff_signal_sections(location, service)

    current_team_name = str(risk_data.get("current_team", "")).strip() or "Not captured"
    current_team_entry = get_partner_directory_entry(current_team_name)
    selected_partner_name = str(
        (selected_partner or {}).get("name")
        or risk_data.get("replacement_partner")
        or "Not selected"
    ).strip()
    selected_partner_entry = selected_partner or get_partner_directory_entry(selected_partner_name) or {}
    coordinator_route = str(risk_data.get("coordinator_channel_id", "")).strip()
    replacement_route = str(
        (selected_partner_entry or {}).get("contact_channel")
        or (selected_partner_entry or {}).get("notification_channel")
        or risk_data.get("partner_contact_channel")
        or ""
    ).strip()

    contact_lines = [
        f"• Current provider/team: {current_team_name}",
        _resolve_contact_value(
            "Current provider route",
            (current_team_entry or {}).get("contact_channel") or (current_team_entry or {}).get("notification_channel"),
            (current_team_entry or {}).get("slack_user_id"),
        ),
        _resolve_contact_value("Coordinator route", coordinator_route),
        f"• Replacement provider: {selected_partner_name}",
        _resolve_contact_value(
            "Replacement provider route",
            replacement_route,
            (selected_partner_entry or {}).get("slack_user_id"),
        ),
    ]

    rules_text = "\n".join(f"• {rule}" for rule in HANDOFF_SHARED_RULES)
    return (
        "*Recent detected risks*\n"
        f"{recent_risks_text}\n\n"
        "*Older detected risks*\n"
        f"{older_risks_text}\n\n"
        "*Shared handoff rules*\n"
        f"{rules_text}\n\n"
        "*Contacts*\n"
        + "\n".join(contact_lines)
    )


def build_simple_handoff_brief(risk_data: dict, selected_partner: dict | None = None) -> str:
    return ai_summarizer.generate_handoff_brief(risk_data, selected_partner)


def build_handoff_contacts_text(plan: dict) -> str:
    current_team_name = display_current_team_name(plan.get("current_team"))
    current_team_entry = get_partner_directory_entry(current_team_name)
    replacement_name = display_partner_name(plan.get("replacement_partner"))
    replacement_entry = get_partner_directory_entry(replacement_name) or {}
    lines = [
        f"• Current provider/team: {current_team_name}",
        _resolve_contact_value(
            "Current provider route",
            (current_team_entry or {}).get("contact_channel") or (current_team_entry or {}).get("notification_channel"),
            (current_team_entry or {}).get("slack_user_id"),
        ),
        _resolve_contact_value("Coordinator route", plan.get("coordinator_channel_id")),
        f"• Replacement provider: {replacement_name}",
        _resolve_contact_value(
            "Replacement route",
            (replacement_entry or {}).get("contact_channel")
            or (replacement_entry or {}).get("notification_channel")
            or plan.get("partner_contact_channel"),
            (replacement_entry or {}).get("slack_user_id"),
        ),
    ]
    return "\n".join(lines)


def post_partner_update_to_coordinator(client, case_state: dict, message: str) -> None:
    coordinator_channel_id = str(case_state.get("coordinator_channel_id") or "").strip()
    if not coordinator_channel_id:
        return
    safe_slack_call(client.chat_postMessage, channel=coordinator_channel_id, text=message)


def get_or_create_case(location: str, risk_data: dict | None = None) -> dict:
    if location not in CASES:
        existing_case = database.get_case_by_location(location)
        CASES[location] = existing_case or get_case_template(risk_data, location)

    if risk_data:
        merged_risk_data = dict(CASES[location])
        merged_risk_data.update({key: value for key, value in dict(risk_data).items() if value is not None})
        if "id" not in merged_risk_data and CASES[location].get("id"):
            merged_risk_data["id"] = CASES[location]["id"]
            merged_risk_data["created_at"] = CASES[location].get("created_at")
        merged_risk_data["location"] = location
        CASES[location] = get_case_template(merged_risk_data, location)

    return save_case_state(CASES[location])


def route_escalation_alert(
    client,
    current_channel_id: str | None,
    case_data: dict,
    reason: str,
) -> None:
    escalation_case = dict(case_data or {})
    escalation_case["status"] = escalation_case.get("status") or state_machine.ESCALATION_REVIEW_PENDING
    escalation_case["escalation_reason"] = reason
    approval_channel_id = get_approval_channel_id() or current_channel_id
    if not approval_channel_id:
        return

    result = safe_slack_call(
        client.chat_postMessage,
        channel=approval_channel_id,
        text="Escalation approval needed",
        blocks=escalation_router.build_escalation_card(escalation_case),
    )
    if (
        not result.get("ok")
        and result.get("error") == "not_in_channel"
        and current_channel_id
        and current_channel_id != approval_channel_id
    ):
        safe_slack_call(
            client.chat_postMessage,
            channel=current_channel_id,
            text="Escalation approval needed",
            blocks=escalation_router.build_escalation_card(escalation_case),
        )


def post_autopilot_alert(
    client,
    current_channel_id: str | None,
    location: str,
    service: str,
    evaluation: dict,
) -> None:
    target_channel_id = get_approval_channel_id() or current_channel_id
    if not target_channel_id:
        return

    alert_blocks = autopilot_engine.build_autopilot_alert_card(
        location,
        evaluation.get("evidence", []),
        service=service,
        evaluation=evaluation,
    )
    result = safe_slack_call(
        client.chat_postMessage,
        channel=target_channel_id,
        text=f"Possible Service Continuity Risk Detected for {location}",
        blocks=alert_blocks,
    )
    if (
        not result.get("ok")
        and result.get("error") == "not_in_channel"
        and current_channel_id
        and current_channel_id != target_channel_id
    ):
        safe_slack_call(
            client.chat_postMessage,
            channel=current_channel_id,
            text=f"Possible Service Continuity Risk Detected for {location}",
            blocks=alert_blocks,
        )


def update_case_state(risk_data: dict, status: str, selected_partner: dict | None = None):
    location = risk_data.get("location", RISK_LOCATION)
    case_state = get_or_create_case(location, risk_data)
    case_state.update(
        {
            "replacement_partner": selected_partner.get("name", "") if selected_partner else case_state.get("replacement_partner", ""),
            "partner_contact_channel": selected_partner.get("contact_channel", "") if selected_partner else case_state.get("partner_contact_channel", ""),
            "status": state_machine.normalize_status(status),
        }
    )
    set_active_case_location(location)
    save_case_state(case_state)
    database.update_case_status(case_state["id"], case_state["status"], actor="system", reason="Case state updated.")
    mcp_client.update_case_status(case_state["id"], case_state["status"])


def update_case_status(status: str, selected_partner: dict | None = None):
    return apply_case_transition(status, selected_partner=selected_partner)


def is_high_risk_case(case_state: dict) -> bool:
    normalized_status = normalize_status_for_counts(case_state.get("status"))
    confidence = int(case_state.get("confidence_score", case_state.get("confidence", 0)) or 0)
    return "at risk" in normalized_status or normalized_status in {"waiting coordinator review", "escalated"} or confidence >= 80


def is_pending_handoff_case(case_state: dict) -> bool:
    normalized_status = normalize_status_for_counts(case_state.get("status"))
    pending_statuses = {
        "cover found",
        "handoff draft",
        "approved",
        "partner notified",
        "partner accepted",
        "partner needs info",
        "more info requested",
        "coverage confirmation pending",
    }
    return normalized_status in pending_statuses


def is_covered_case(case_state: dict) -> bool:
    normalized_status = normalize_status_for_counts(case_state.get("status"))
    return "covered" in normalized_status


def get_active_risk_data() -> dict:
    active_case = get_active_case_state()
    if has_real_case_identity(active_case):
        return active_case

    db_cases = [case for case in database.get_all_cases() if has_real_case_identity(case)]
    if db_cases:
        open_cases = [
            case for case in db_cases
            if normalize_status_for_counts(case.get("status")) not in {"covered", "closed"}
        ]
        latest_case = open_cases[0] if open_cases else db_cases[0]
        CASES[latest_case["location"]] = latest_case
        set_active_case_location(latest_case.get("location"))
        return latest_case

    set_active_case_location(None)
    return {}

def set_case_from_risk(risk_data: dict):
    location = risk_data.get("location", RISK_LOCATION)
    existing_case = database.get_case_by_location(location)
    if existing_case:
        risk_data["id"] = existing_case["id"]
        risk_data["created_at"] = existing_case.get("created_at")
    CASES[location] = get_case_template(risk_data, location)
    CASES[location]["status"] = state_machine.DETECTED
    CASES[location]["signal_stage"] = derive_signal_stage(CASES[location])
    CASES[location]["continuity_strategy"] = derive_continuity_strategy(CASES[location])
    CASES[location]["replacement_partner"] = None
    CASES[location]["partner_contact_channel"] = None
    set_active_case_location(location)
    save_case_state(CASES[location])
    database.log_event(CASES[location]["id"], "case_saved", "system", f"Case saved for {location}")


def set_case_from_partner(partner: dict | None, status: str):
    location = get_active_case_location()
    if not location:
        return

    case_state = get_or_create_case(location)
    case_state["status"] = state_machine.normalize_status(status)
    if partner:
        case_state["replacement_partner"] = partner.get("name", "")
        case_state["partner_contact_channel"] = partner.get("contact_channel", "")
    case_state["continuity_strategy"] = derive_continuity_strategy(case_state, partner)
    case_state["signal_stage"] = derive_signal_stage(case_state)
    save_case_state(case_state)
    mcp_client.update_case_status(case_state["id"], state_machine.normalize_status(status))


def merge_evidence(base_evidence: list | None, extra_evidence: list | None) -> list:
    merged = []
    merged_by_key = {}

    for item in (base_evidence or []) + (extra_evidence or []):
        if not isinstance(item, dict):
            continue
        normalized_item = {
            **item,
            "channel": str(item.get("channel") or item.get("source_channel") or "unknown").strip() or "unknown",
            "text": str(item.get("text") or item.get("message_text") or "").strip(),
            "reason": str(item.get("reason") or "Evidence").strip() or "Evidence",
            "timestamp": str(item.get("timestamp") or "").strip(),
            "permalink": str(item.get("permalink") or "").strip(),
            "channel_id": str(item.get("channel_id") or item.get("source_channel_id") or "").strip(),
        }
        dedupe_key = (
            normalized_item["channel"],
            normalized_item["text"],
            normalized_item["reason"],
        )
        existing = merged_by_key.get(dedupe_key)
        if existing:
            for field_name in ("timestamp", "permalink", "channel_id", "source", "risk_type", "confidence"):
                if not existing.get(field_name) and normalized_item.get(field_name):
                    existing[field_name] = normalized_item[field_name]
            continue
        merged_by_key[dedupe_key] = normalized_item
        merged.append(normalized_item)

    return merged


def enrich_case_with_recent_evidence(case_data: dict | None, limit: int = 5) -> dict:
    case_data = dict(case_data or {})
    location = str(case_data.get("location", "")).strip()
    service = str(case_data.get("service", "")).strip()
    if not location:
        return case_data

    recent_evidence = database.get_case_evidence(
        location=location,
        service=service,
        limit=limit,
    )
    normalized_recent_evidence = [
        {
            "channel": autopilot_engine.resolve_live_channel_name(item.get("source_channel", "unknown")),
            "text": item.get("message_text", ""),
            "reason": item.get("reason", "Recent evidence"),
            "timestamp": item.get("timestamp", ""),
            "risk_type": item.get("risk_type", ""),
            "confidence": item.get("confidence", 0.0),
        }
        for item in recent_evidence
    ]
    case_data["evidence"] = merge_evidence(case_data.get("evidence", []), normalized_recent_evidence)
    return case_data


def canonicalize_message_text(text: str) -> str:
    normalized_text = str(text or "").strip().lower()
    normalized_text = re.sub(r"<[^>]+>", " ", normalized_text)
    normalized_text = re.sub(r"[^a-z0-9\s]", " ", normalized_text)
    return " ".join(normalized_text.split())


ACTIVE_RISK_LANGUAGE_PATTERNS = [
    r"\b(?:may|will|could)\s+(?:stop|shut down|pause|end|close)\b",
    r"\b(?:has|have)\s+(?:stopped|ended|closed|shut down)\b",
    r"\b(?:cannot|can't|can not|unable to)\s+continue\b",
    r"\bstock\s+(?:is\s+)?(?:almost\s+)?(?:finished|depleted|empty|gone)\b",
    r"\b(?:funding|grant|budget)\s+(?:ends|ended|runs out|ran out|is cut)\b",
    r"\b(?:access|road|route)\s+(?:is\s+)?(?:blocked|closed|cut off)\b",
    r"\bno\s+(?:replacement|backup|alternate)\s+(?:partner|provider|supplier)\b",
    r"\bwithout\s+(?:replacement|backup|alternate)\s+(?:partner|provider|supplier)\b",
]

HYPOTHETICAL_PARTNER_RISK_PATTERNS = [
    r"\bif\b.{0,80}\b(?:provider|partner|supplier|team)\b.{0,80}\b(?:drops?\s+out|cannot\s+continue|can't\s+continue|pulls?\s+out)\b",
    r"\bif\b.{0,80}\b(?:current|existing)\b.{0,80}\b(?:drops?\s+out|cannot\s+continue|can't\s+continue|pulls?\s+out)\b",
]


def has_active_risk_language(text: str) -> bool:
    normalized_text = str(text or "").strip().lower()
    return any(re.search(pattern, normalized_text) for pattern in ACTIVE_RISK_LANGUAGE_PATTERNS)


def is_partner_candidate_only_message(text: str) -> bool:
    raw_text = str(text or "").strip()
    normalized_text = raw_text.lower()
    if not partner_candidate_detector.has_partner_suggestion_trigger(raw_text):
        return False
    if any(re.search(pattern, normalized_text) for pattern in HYPOTHETICAL_PARTNER_RISK_PATTERNS):
        return True
    return not has_active_risk_language(raw_text)


def _append_unique_text(target: list[str], value: object) -> None:
    text = str(value or "").strip()
    if text and text not in target:
        target.append(text)


def get_runtime_known_locations() -> list[str]:
    known_locations: list[str] = []
    for case_state in database.get_all_cases():
        _append_unique_text(known_locations, case_state.get("location"))
    for partner in load_partners():
        for location in partner.get("coverage_locations", []):
            _append_unique_text(known_locations, location)
    return known_locations


def get_runtime_known_services() -> list[str]:
    known_services: list[str] = []
    for case_state in database.get_all_cases():
        _append_unique_text(known_services, case_state.get("service"))
        _append_unique_text(known_services, case_state.get("service_category"))
        _append_unique_text(known_services, case_state.get("needed_service_category"))
    for partner in load_partners():
        for service in partner.get("services_supported", []):
            _append_unique_text(known_services, service)
    return known_services


def build_case_for_location(location: str, autopilot_signals: list | None = None) -> dict | None:
    known_locations = get_runtime_known_locations()
    known_services = get_runtime_known_services()
    query_entities = extract_case_entities(
        location,
        known_locations=known_locations,
        known_services=known_services,
        allow_ai=False,
    )
    resolved_location = str(query_entities.get("location", "")).strip()
    if not resolved_location or resolved_location == "Not confirmed":
        resolved_location = location
    existing_case = database.get_case_by_location(resolved_location)
    service_type = (
        str((existing_case or {}).get("needed_service_category", "")).strip()
        or str((existing_case or {}).get("service_category", "")).strip()
        or str(query_entities.get("needed_service_category", "")).strip()
        or str(query_entities.get("service", "")).strip()
    )

    resolved_signals = autopilot_signals
    if resolved_signals is None:
        resolved_signals = autopilot_engine.get_all_signals(location)

    autopilot_messages = [
        {
            "channel": str(signal.get("channel", "unknown")).strip() or "unknown",
            "location": resolved_location or location,
            "text": str(signal.get("text", "")).strip(),
            "timestamp": signal.get("timestamp", ""),
            "source": "Autopilot live channel signal",
        }
        for signal in (resolved_signals or [])
        if str(signal.get("text", "")).strip()
    ]

    rts_results = rts_search.search_workspace_for_signals(resolved_location or location, service_type=service_type)
    rts_messages = [
        {
            "channel": result.get("channel_name", "unknown"),
            "location": resolved_location or location,
            "text": result.get("text", ""),
            "timestamp": result.get("timestamp", ""),
            "permalink": result.get("permalink", ""),
            "source": "Real Slack Search",
        }
        for result in rts_results
    ]

    rts_channel_lookup: dict[str, str] = {}
    rts_channel_id_lookup: dict[str, str] = {}
    for result in rts_results:
        normalized_result_text = canonicalize_message_text(result.get("text", ""))
        if not normalized_result_text:
            continue
        rts_channel_lookup[normalized_result_text] = str(result.get("channel_name", "unknown")).strip()
        channel_id = str(result.get("channel_id", "")).strip()
        if channel_id:
            rts_channel_id_lookup[channel_id] = str(result.get("channel_name", "unknown")).strip()

    base_messages = autopilot_messages + rts_messages
    messages = dedupe_messages(base_messages)
    if not messages:
        return None

    risk_data = extract_risk_from_messages(
        messages,
        resolved_location or location,
        allow_ai=False,
        use_case_definitions=False,
    )
    if not risk_data:
        return None

    if not str(risk_data.get("location", "")).strip() or str(risk_data.get("location", "")).strip() == "Not confirmed":
        risk_data["location"] = resolved_location or location
    if not str(risk_data.get("service", "")).strip() or str(risk_data.get("service", "")).strip() == "Not confirmed":
        fallback_service = (
            str(query_entities.get("service", "")).strip()
            or str((existing_case or {}).get("service", "")).strip()
        )
        if str(fallback_service or "").strip():
            risk_data["service"] = str(fallback_service).strip()

    normalized_signals = []
    for signal in (resolved_signals or []):
        signal_text = str(signal.get("text", "")).strip()
        signal_channel = str(signal.get("channel", "unknown")).strip()
        normalized_signal_text = canonicalize_message_text(signal_text)
        if re.fullmatch(r"[CGD][A-Z0-9]+", signal_channel):
            replacement_channel = (
                rts_channel_id_lookup.get(signal_channel)
                or rts_channel_lookup.get(normalized_signal_text)
            )
            if not replacement_channel:
                for result_text, result_channel in rts_channel_lookup.items():
                    if normalized_signal_text and (
                        normalized_signal_text in result_text or result_text in normalized_signal_text
                    ):
                        replacement_channel = result_channel
                        break
            if replacement_channel:
                signal_channel = replacement_channel
        normalized_signals.append(
            {
                "channel": signal_channel,
                "text": signal_text,
                "timestamp": signal.get("timestamp", ""),
            }
        )

    signal_evidence = [
        {
            "channel": signal.get("channel", "unknown"),
            "text": signal.get("text", ""),
            "reason": "Autopilot live channel signal",
        }
        for signal in normalized_signals
    ]
    merged_evidence = merge_evidence(signal_evidence, risk_data.get("evidence", []))
    risk_data["evidence"] = merged_evidence

    crisis_summary = summarize_crisis_context(merged_evidence)
    current_crisis_level = int(risk_data.get("crisis_level", 0) or 0)
    additional_crisis_levels = max(crisis_summary["crisis_level"] - current_crisis_level, 0)
    risk_data["crisis_detected"] = crisis_summary["crisis_detected"]
    risk_data["crisis_type"] = crisis_summary["crisis_type"]
    risk_data["crisis_level"] = crisis_summary["crisis_level"]
    risk_data["urgency_label"] = crisis_summary["urgency_label"]
    risk_data["crisis_keywords_found"] = crisis_summary["crisis_keywords_found"]
    risk_data["confidence_score"] = min(
        int(risk_data.get("confidence_score", 0)) + (additional_crisis_levels * 5),
        99,
    )
    risk_data["signal_stage"] = derive_signal_stage(risk_data)
    risk_data["continuity_strategy"] = derive_continuity_strategy(risk_data)
    if not str(risk_data.get("current_team", "")).strip() or str(risk_data.get("current_team", "")).strip() == "Not confirmed":
        risk_data["current_team"] = display_current_team_name(risk_data.get("current_team"))
    risk_data["ai_summary"] = ai_summarizer.generate_risk_summary(risk_data, use_ai=True)

    set_case_from_risk(risk_data)
    print("ACTIVE CASE:", ACTIVE_CASE_LOCATION)
    print("ALL CASES:", list(CASES.keys()))
    return risk_data


def extract_location_from_action_value(value: str) -> str:
    if "||" in value:
        primary_value = value.split("||", 1)[0]
    else:
        primary_value = value
    value = primary_value
    if "|" in value:
        parts = value.split("|", 1)
        return parts[1].strip()
    if "_" not in value:
        return value.strip()
    return value.split("_", 1)[1].strip()


def extract_service_from_action_value(value: str) -> str | None:
    if "||" not in value:
        return None
    parts = value.split("||")
    if len(parts) < 2:
        return None
    return parts[1].strip() or None


def extract_risk_type_from_action_value(value: str) -> str | None:
    if "||" not in value:
        return None
    parts = value.split("||")
    if len(parts) < 3:
        return None
    return parts[2].strip() or None


def build_action_value(action_name: str, location: str | None) -> str:
    if not location:
        return action_name
    return f"{action_name}|{location}"


def get_location_from_action_body(body: dict) -> str | None:
    actions = body.get("actions") or []
    if not actions:
        return None
    value = str(actions[0].get("value", "")).strip()
    if not value:
        return None
    location = extract_location_from_action_value(value)
    if location == value and "|" not in value and "_" not in value:
        return None
    return location


def get_service_from_action_body(body: dict) -> str | None:
    actions = body.get("actions") or []
    if not actions:
        return None
    value = str(actions[0].get("value", "")).strip()
    if not value:
        return None
    return extract_service_from_action_value(value)


def get_risk_type_from_action_body(body: dict) -> str | None:
    actions = body.get("actions") or []
    if not actions:
        return None
    value = str(actions[0].get("value", "")).strip()
    if not value:
        return None
    return extract_risk_type_from_action_value(value)


def extract_location_from_text(text: str) -> str | None:
    entities = extract_case_entities(
        str(text or ""),
        known_locations=get_runtime_known_locations(),
        allow_ai=False,
    )
    location = str(entities.get("location", "")).strip()
    return None if not location or location == "Not confirmed" else location


def extract_service_from_text(text: str) -> str | None:
    entities = extract_case_entities(
        str(text or ""),
        known_locations=get_runtime_known_locations(),
        known_services=get_runtime_known_services(),
        allow_ai=False,
    )
    service = str(entities.get("service", "")).strip()
    if service and service != "Not confirmed":
        return service
    return None



def post_replacement_message(respond):
    active_risk_data = get_active_risk_data()
    if not has_real_case_identity(active_risk_data):
        require_active_case_for_action(respond, "find cover")
        return
    best_partner, tool_result = select_partner_for_case(active_risk_data)

    if not best_partner:
        respond(
            response_type="in_channel",
            text=(
                "No direct replacement was found for the current risk. "
                "Please escalate to the coordination channel."
            ),
        )
        return

    set_case_from_partner(best_partner, "Replacement Found")

    respond(
        response_type="in_channel",
        text=f"Replacement partner found: {best_partner.get('name', 'Unknown')}",
        blocks=build_match_card_blocks(best_partner, tool_result, active_risk_data.get("location", RISK_LOCATION)),
    )


def post_handoff_message(respond):
    active_risk_data = enrich_case_with_recent_evidence(get_active_risk_data())
    if not has_real_case_identity(active_risk_data):
        require_active_case_for_action(respond, "generate a handoff")
        return
    best_partner, tool_result = select_partner_for_case(active_risk_data)
    if not best_partner:
        respond(
            response_type="in_channel",
            text="No approved partner found yet. Request approval to escalate or register a partner.",
        )
        return
    set_case_from_partner(best_partner, "Handoff Drafted")
    plan = build_handoff_plan(active_risk_data, best_partner)
    plan["problem"] = active_risk_data.get("problem", "")
    plan["evidence"] = active_risk_data.get("evidence", [])
    plan["crisis_type"] = active_risk_data.get("crisis_type", "None")
    plan["confidence_score"] = active_risk_data.get("confidence_score", 0)
    plan["continuity_strategy"] = active_risk_data.get("continuity_strategy", derive_continuity_strategy(active_risk_data, best_partner))
    known_risks = [str(active_risk_data.get("problem", "")).strip().rstrip(".")]
    if str(active_risk_data.get("crisis_type", "")).strip() and str(active_risk_data.get("crisis_type", "")).strip().lower() != "none":
        known_risks.append(str(active_risk_data.get("crisis_type")).strip())
    plan["known_risks"] = ", ".join(value for value in known_risks if value)
    plan["handoff_brief"] = build_simple_handoff_brief(active_risk_data, best_partner)
    plan["continuity_guide"] = build_structured_handoff_guide_text(active_risk_data, best_partner)
    case_state = get_or_create_case(
        active_risk_data.get("location", RISK_LOCATION),
        {
            "evidence": active_risk_data.get("evidence", []),
            "continuity_guide": plan["continuity_guide"],
            "handoff_brief": plan["handoff_brief"],
        },
    )
    save_case_state(case_state)

    respond(
        response_type="in_channel",
        text="Handoff Plan Draft",
        blocks=build_handoff_card_blocks(plan, active_risk_data.get("location", RISK_LOCATION)),
    )


def post_request_handoff_approval_message(respond, client=None, current_channel_id: str | None = None, requested_by: str = ""):
    active_case = get_active_case_state() or get_active_risk_data()
    if not has_real_case_identity(active_case):
        require_active_case_for_action(respond, "request approval")
        return
    if not active_case.get("replacement_partner"):
        not_ready_message(respond)
        return
    apply_case_transition(
        state_machine.HANDOFF_DRAFT,
        actor=requested_by or "coordinator",
        reason="Handoff approval requested.",
        force=True,
    )
    updated_case = get_active_case_state() or active_case
    database.create_handoff_approval(updated_case.get("id", ""), requested_by or "coordinator")
    approval_channel_id = get_approval_channel_id() or current_channel_id
    approval_channel_configured = bool(get_approval_channel_id())
    if client and approval_channel_id:
        safe_slack_call(
            client.chat_postMessage,
            channel=approval_channel_id,
            text="Approval needed for this handoff",
            blocks=build_approval_request_card_blocks(updated_case, approval_channel_configured),
        )
    confirmation_text = "Handoff approval requested."
    if not approval_channel_configured:
        confirmation_text += " Approval channel is not configured."
    respond(
        response_type="in_channel",
        text=confirmation_text,
    )

def post_view_current_risk_message(respond):
    active_case = get_active_case_state() or get_active_risk_data()
    if not has_real_case_identity(active_case):
        respond(
            response_type="in_channel",
            blocks=build_empty_dashboard_blocks(),
            text="No active continuity cases",
        )
        return
    normalized_status = state_machine.normalize_status(active_case.get("status"))
    if normalized_status in {state_machine.COVERED, state_machine.CLOSED}:
        respond(
            response_type="in_channel",
            blocks=build_case_summary_blocks(active_case),
            text="Continuity case summary",
        )
        return
    respond(
        response_type="in_channel",
        blocks=build_risk_card_blocks(active_case),
        text="Service Continuity Risk",
    )




def get_active_partner_name() -> str:
    active_case = get_active_case_state() or {}
    return str(active_case.get("replacement_partner") or "The selected partner")


def build_partner_approval_status_hint(case_state: dict) -> str:
    if case_state.get("status") == "Partner Accepted":
        return "Suggested next step: Mark Covered after final confirmation."

    return "Dashboard is tracking the current service handoff workflow."


def get_dashboard_cases() -> list[dict]:
    db_cases = [case for case in database.get_all_cases() if case]
    if db_cases:
        CASES.clear()
        CASES.update({case["location"]: case for case in db_cases})
        return db_cases
    return []


def build_cases_summary_lines() -> str:
    dashboard_cases = get_dashboard_cases()
    if not dashboard_cases:
        return "No cases tracked yet."

    lines = []
    for case_state in sorted(dashboard_cases, key=lambda item: item.get("location", "")):
        location = case_state.get("location", "Unknown")
        lines.append(
            f"- {location} - {case_state.get('service', 'Unknown')} - Status: {status_indicator(case_state.get('status', 'At Risk'))}"
        )

    return "\n".join(lines)


def build_dashboard_case_list() -> str:
    dashboard_cases = get_dashboard_cases()
    if not dashboard_cases:
        return "No cases tracked yet."

    lines = []
    for case_state in dashboard_cases:
        location = case_state.get("location", "Unknown")
        lines.append(f"- {location} - {case_state.get('service', 'Unknown')} - Status: {status_indicator(case_state.get('status', 'At Risk'))}")

    return "\n".join(lines)


def build_dashboard_next_focus_text(
    focus_case: dict,
    waiting_approval_count: int,
    waiting_partner_count: int,
    waiting_confirmation_count: int,
    near_deadline_count: int,
) -> str:
    subject = format_case_subject(focus_case.get("service"), focus_case.get("location"))

    priorities = []
    if waiting_approval_count:
        priorities.append(f"{waiting_approval_count} approval item(s)")
    if waiting_partner_count:
        priorities.append(f"{waiting_partner_count} partner response(s)")
    if waiting_confirmation_count:
        priorities.append(f"{waiting_confirmation_count} service confirmation(s)")
    if near_deadline_count:
        priorities.append(f"{near_deadline_count} near-deadline case(s)")

    if not priorities:
        return f'Keep monitoring "{subject}" and confirm the latest field updates stay stable.'

    return f'Prioritize "{subject}", then clear ' + ", ".join(priorities) + "."


def build_handoff_guide_blocks(risk_data: dict, continuity_guide: str) -> list[dict]:
    risk_data = enrich_case_with_recent_evidence(risk_data)
    selected_partner = get_partner_directory_entry(risk_data.get("replacement_partner"))
    older_risks_text, recent_risks_text = _format_handoff_signal_sections(
        str(risk_data.get("location", "")).strip(),
        str(risk_data.get("service", "")).strip(),
    )
    current_team_name = str(risk_data.get("current_team", "")).strip() or "Not captured"
    current_team_entry = get_partner_directory_entry(current_team_name)
    selected_partner_name = str(risk_data.get("replacement_partner") or "Not selected").strip()
    replacement_entry = selected_partner or {}
    contacts_text = "\n".join(
        [
            f"• Current provider/team: {current_team_name}",
            _resolve_contact_value(
                "Current provider route",
                (current_team_entry or {}).get("contact_channel") or (current_team_entry or {}).get("notification_channel"),
                (current_team_entry or {}).get("slack_user_id"),
            ),
            _resolve_contact_value("Coordinator route", risk_data.get("coordinator_channel_id")),
            f"• Replacement provider: {selected_partner_name}",
            _resolve_contact_value(
                "Replacement provider route",
                (replacement_entry or {}).get("contact_channel")
                or (replacement_entry or {}).get("notification_channel")
                or risk_data.get("partner_contact_channel"),
                (replacement_entry or {}).get("slack_user_id"),
            ),
        ]
    )
    rules_text = "\n".join(f"• {rule}" for rule in HANDOFF_SHARED_RULES)
    blocks = [
        build_header_block("Handoff guide"),
        build_fields_section(
            [
                ("Service", risk_data.get("service", "Unknown")),
                ("Location", risk_data.get("location", "Unknown")),
                ("Replacement provider", risk_data.get("replacement_partner") or "Not selected"),
                ("⏰ Deadline", risk_data.get("deadline", "Unknown")),
            ]
        ),
        {"type": "divider"},
        build_text_section("Recent detected risks", recent_risks_text),
        build_text_section("Older detected risks", older_risks_text),
        {"type": "divider"},
        build_text_section("Shared handoff rules", rules_text),
        build_text_section("Contacts", contacts_text),
        {"type": "divider"},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "View Responsibilities"},
                    "action_id": "view_partner_responsibilities",
                    "value": build_action_value("view_partner_responsibilities", risk_data.get("location", RISK_LOCATION)),
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Back to Request"},
                    "action_id": "back_to_partner_request",
                    "value": build_action_value("back_to_partner_request", risk_data.get("location", RISK_LOCATION)),
                },
            ],
        },
    ]
    if "accepted" not in str(risk_data.get("status", "")).lower() and "covered" not in str(risk_data.get("status", "")).lower():
        blocks.append(build_partner_decision_actions(risk_data))
    blocks.append(build_footer_context(risk_data.get("id")))
    return blocks


def build_partner_responsibilities_blocks(risk_data: dict) -> list[dict]:
    responsibilities = (
        "1. Confirm your team can cover the service scope.\n"
        "2. Review access, schedule, and field contact details.\n"
        "3. Coordinate with the current team before the first delivery day.\n"
        "4. Escalate stock, staffing, or security blockers quickly.\n"
        "5. Share a status update after the first 48 hours."
    )
    blocks = [
        build_header_block("📋 Before you accept"),
        build_fields_section(
            [
                ("Service", risk_data.get("service", "Unknown")),
                ("Location", risk_data.get("location", "Unknown")),
                ("Provider", risk_data.get("replacement_partner") or "Not selected"),
                ("Status", build_status_badge(risk_data.get("status", "Partner Notified"))),
            ]
        ),
        {"type": "divider"},
        build_text_section("Checklist", responsibilities),
        {"type": "divider"},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "View Handoff Guide"},
                    "action_id": "view_handoff_guide",
                    "value": build_action_value("view_handoff_guide", risk_data.get("location", RISK_LOCATION)),
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Back to Request"},
                    "action_id": "back_to_partner_request",
                    "value": build_action_value("back_to_partner_request", risk_data.get("location", RISK_LOCATION)),
                },
            ],
        },
    ]
    if "accepted" not in str(risk_data.get("status", "")).lower() and "covered" not in str(risk_data.get("status", "")).lower():
        blocks.append(build_partner_decision_actions(risk_data))
    blocks.append(build_footer_context(risk_data.get("id")))
    return blocks


def post_send_to_partner_message(respond, client=None, current_channel_id: str | None = None):
    active_risk_data = enrich_case_with_recent_evidence(get_active_risk_data())
    if not has_real_case_identity(active_risk_data):
        require_active_case_for_action(respond, "send a handoff")
        return
    if not is_case_ready_for_partner_send(active_risk_data):
        not_ready_message(respond)
        return
    best_partner, tool_result = select_partner_for_case(active_risk_data)
    if not best_partner:
        respond(
            response_type="ephemeral",
            text="No approved partner found yet. Request approval to escalate or register a partner.",
        )
        return

    partner_name = best_partner.get("name", "Unknown")
    partner_directory_entry = get_partner_directory_entry(partner_name)
    partner_contact_channel = (
        (partner_directory_entry or {}).get("notification_channel")
        or best_partner.get("contact_channel")
        or ""
    )
    partner_slack_user_id = str((partner_directory_entry or {}).get("slack_user_id", "")).strip() or str(best_partner.get("slack_user_id", "")).strip()
    continuity_guide = str(active_risk_data.get("continuity_guide", "")).strip()
    handoff_brief = str(active_risk_data.get("handoff_brief", "")).strip()
    if not continuity_guide:
        continuity_guide = build_structured_handoff_guide_text(active_risk_data, best_partner)
        active_risk_data["continuity_guide"] = continuity_guide
    if not handoff_brief:
        handoff_brief = build_simple_handoff_brief(active_risk_data, best_partner)
        active_risk_data["handoff_brief"] = handoff_brief
    case_state = get_or_create_case(
        active_risk_data.get("location", RISK_LOCATION),
        {
            "evidence": active_risk_data.get("evidence", []),
            "continuity_guide": continuity_guide,
            "handoff_brief": handoff_brief,
        },
    )
    save_case_state(case_state)

    partner_blocks = build_partner_handoff_request_blocks(
        active_risk_data,
        partner_name,
        partner_contact_channel,
        continuity_guide,
        partner_slack_user_id,
    )
    destination_label = ""
    destination_channel_id = None

    if not partner_slack_user_id:
        respond(
            response_type="ephemeral",
            text=f"{partner_name} needs a partner Slack user before sending the handoff. Use `/continuity partner-route-set {partner_name} @username`.",
        )
        return

    if client:
        slack_user_id = partner_slack_user_id
        try:
            if slack_user_id:
                dm_response = client.conversations_open(users=slack_user_id)
                destination_channel_id = dm_response.get("channel", {}).get("id")
                destination_label = f"DM with <@{slack_user_id}>"
        except SlackApiError as error:
            error_code = error.response.get("error") if error.response else "unknown_error"
            if error_code in {"missing_scope", "not_allowed_token_type", "method_not_supported_for_channel_type"}:
                respond(
                    response_type="ephemeral",
                    text=(
                        f"Slack could not open a DM to {partner_name}. "
                        "Reinstall the Slack app with `im:write`, then set a partner Slack user with "
                        f"`/continuity partner-route-set {partner_name} @username`."
                    ),
                )
                return
            respond(
                response_type="ephemeral",
                text=(
                    f"Slack could not open the partner route for {partner_name}. "
                    f"Slack error: `{error_code}`. "
                    "Use `/continuity partner-route-set PartnerName @user`."
                ),
            )
            return

    if not destination_channel_id:
        respond(
            response_type="ephemeral",
            text=f"Could not open a DM to {partner_name}. Check `im:write`, then run `/continuity partner-route-set {partner_name} @username`.",
        )
        return

    if client and destination_channel_id:
        result = safe_slack_call(
            client.chat_postMessage,
            channel=destination_channel_id,
            text="Partner Handoff Request",
            blocks=partner_blocks,
        )
        if not result.get("ok"):
            respond(
                response_type="ephemeral",
                text=f"Slack could not deliver the handoff to {partner_name}. Check the partner route and try again.",
            )
            return

    case_state = get_or_create_case(
        active_risk_data.get("location", RISK_LOCATION),
        {
            "coordinator_channel_id": current_channel_id,
            "partner_notification_destination": destination_label,
            "partner_contact_channel": partner_contact_channel,
            "replacement_partner": partner_name,
        },
    )
    save_case_state(case_state)
    update_case_status("Partner Notified", best_partner)

    respond(
        response_type="in_channel",
        text=f"Handoff request sent to {partner_name} in {destination_label}.",
    )


def build_risk_card_blocks(risk_data: dict | None = None):
    risk_data = risk_data or {}
    if not has_real_case_identity(risk_data) and not has_real_case_identity(get_active_case_state()):
        return build_empty_dashboard_blocks()
    active_case = get_active_case_state() or {}
    merged_case = dict(active_case)
    for key, value in (risk_data or {}).items():
        if isinstance(value, str):
            if not value.strip() or value.strip() == "Not confirmed":
                continue
        elif value is None:
            continue
        elif isinstance(value, (list, dict, tuple, set)) and not value:
            continue
        merged_case[key] = value

    raw_location = merged_case.get("location", RISK_LOCATION)
    if (not str(raw_location or "").strip() or str(raw_location).strip() == "Not confirmed") and str(active_case.get("location", "")).strip():
        raw_location = active_case.get("location")
    raw_service = merged_case.get("service", RISK_SERVICE_NAME)
    if (not str(raw_service or "").strip() or str(raw_service).strip() == "Not confirmed") and str(active_case.get("service", "")).strip():
        raw_service = active_case.get("service")
    action_location = display_location_name(raw_location)
    service_name = display_service_name(raw_service)
    ai_summary = str(merged_case.get("ai_summary", "")).strip() or str(active_case.get("ai_summary", "")).strip()
    explainability = evidence_explainer.build_explainability_summary(merged_case, merged_case.get("evidence", []))
    risk_type = "crisis_linked_risk" if int(merged_case.get("crisis_level", 0) or 0) > 0 else "service_continuity_risk"
    crisis_banner = crisis_context.format_crisis_banner(
        {
            "crisis_detected": merged_case.get("crisis_detected", False),
            "crisis_type": merged_case.get("crisis_type", "None"),
            "urgency_level": merged_case.get("crisis_level", 0),
            "urgency_label": merged_case.get("urgency_label", "Normal"),
        }
    )

    clean_deadline = display_deadline(explainability.get("extracted_deadline", merged_case.get("deadline", RISK_DATA["deadline"])))
    affected_group = str(explainability.get("affected_group", "")).strip()
    risk_reason = str(explainability.get("risk_reason", "")).strip()
    evidence_lines = explainability.get("evidence_display_bullets", [])[:2]
    visible_missing = [
        item
        for item in explainability.get("missing_information", [])[:3]
        if item not in {"Affected group not confirmed.", "No recent source evidence."}
    ]

    summary_bits = [f"{service_name} may stop in {action_location}"]
    if clean_deadline != "Deadline not confirmed":
        summary_bits.append(f"by {clean_deadline}")
    summary_text = " ".join(summary_bits) + "."

    if risk_reason and risk_reason != "Not confirmed":
        summary_text += f" {risk_reason}"

    normalized_ai_summary = ai_summarizer.normalize_risk_summary_candidate(ai_summary, merged_case)
    display_summary = ""
    if normalized_ai_summary:
        display_summary = normalized_ai_summary
    else:
        display_summary = summary_text

    blocks = [build_header_block(f"{service_name} at risk")]
    if crisis_banner:
        blocks.append(crisis_banner)

    blocks.extend(
        [
            build_fields_section(
                [
                    ("Service", service_name),
                    ("Location", action_location),
                    ("⏰ Deadline", clean_deadline),
                    ("Status", build_status_badge(merged_case.get("status", state_machine.DETECTED))),
                ]
            ),
            {"type": "divider"},
            build_text_section("What happened", display_summary),
            *(
                [build_text_section("Who is affected", affected_group)]
                if affected_group and affected_group != "Not confirmed"
                else []
            ),
            build_text_section("Evidence", "\n".join(f"• {line}" for line in evidence_lines) or "No supporting evidence captured yet."),
            *(
                [
                    build_text_section(
                        "Missing",
                        "\n".join(f"• {line}" for line in visible_missing),
                    )
                ]
                if visible_missing
                else []
            ),
            build_text_section("Next", "Click *Find cover* now. If no provider fits, click *Escalate* or run `/continuity escalations` after posting the request for approval."),
            {"type": "divider"},
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Find cover"},
                        "action_id": "find_replacement",
                        "value": build_action_value("find_replacement", action_location),
                        "style": "primary",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Mark not risk"},
                        "action_id": "mark_alert_not_risk",
                        "value": f"mark_alert_not_risk|{action_location}||{service_name}||{risk_type}",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Escalate"},
                        "action_id": "escalate",
                        "value": f"escalate|{action_location}||{service_name}||{risk_type}",
                        "style": "danger",
                    },
                ],
            },
            build_footer_context(merged_case.get("id")),
        ]
    )
    return blocks


def build_match_card_blocks(partner: dict, tool_result: dict, location: str | None = None):
    services_text = ", ".join(partner.get("services", [])) or "Not available"
    reasoning_lines = "\n".join(f"• {reason}" for reason in tool_result.get("reasoning", [])[:3]) or "• Best available match found."
    active_case = get_active_risk_data()
    provider_route = format_route_display(
        partner.get("contact_channel") or partner.get("notification_channel"),
        partner.get("slack_user_id"),
    )
    return [
        build_header_block(f"{partner.get('name', 'A partner')} can cover this service"),
        build_fields_section(
            [
                ("Replacement provider", partner.get("name", "Unknown")),
                ("Capacity", format_partner_capacity(partner)),
            ]
        ),
        {"type": "divider"},
        build_text_section(
            "Coverage",
            "\n".join(
                [
                    f"*Location:* {display_location_name(location)}",
                    f"*Services:* {services_text}",
                    f"*Current provider/team:* {display_current_team_name(active_case.get('current_team'))}",
                ]
            ),
        ),
        build_text_section("Why selected", reasoning_lines),
        build_text_section("Route", f"*Replacement provider route:* {provider_route}"),
        build_text_section("Next", "If this provider looks right, click *Generate handoff* now."),
        {"type": "divider"},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Generate handoff"},
                    "action_id": "generate_handoff",
                    "value": build_action_value("generate_handoff", location),
                    "style": "primary",
                },
            ],
        },
        build_footer_context(get_active_risk_data().get("id")),
    ]


def build_handoff_card_blocks(plan: dict, location: str | None = None):
    plan = enrich_case_with_recent_evidence(plan)
    handoff_brief_text = str(plan.get("handoff_brief", "")).strip() or "Not confirmed."
    return [
        build_header_block("Handoff ready for approval"),
        build_fields_section(
            [
                ("Service", display_service_name(plan.get("service"))),
                ("Location", display_location_name(plan.get("location"))),
                ("Current provider/team", display_current_team_name(plan.get("current_team"))),
                ("Replacement provider", display_partner_name(plan.get("replacement_partner"))),
                ("⏰ Deadline", display_deadline(plan.get("deadline"))),
            ]
        ),
        {"type": "divider"},
        build_text_section("Brief", handoff_brief_text),
        build_text_section("Contacts", build_handoff_contacts_text(plan)),
        build_text_section("Next", "If the brief looks correct, click *Request approval* now."),
        {"type": "divider"},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Request approval"},
                    "action_id": "request_handoff_approval",
                    "value": build_action_value("request_handoff_approval", location),
                    "style": "primary",
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Escalate"},
                    "action_id": "escalate",
                    "value": build_action_value("escalate", location),
                    "style": "danger",
                },
            ],
        },
        build_footer_context(get_active_risk_data().get("id")),
    ]


def build_approval_request_card_blocks(case_state: dict, approval_channel_configured: bool) -> list[dict]:
    summary = str(case_state.get("ai_summary") or case_state.get("problem") or "Handoff summary pending.").strip()
    next_text = "Review the brief here, then click *Approve Handoff*. If the case should be escalated instead, click *Escalate*."
    if not approval_channel_configured:
        next_text = "Approval channel is not configured. Review here."
    return [
        build_header_block("Approval needed"),
        build_fields_section(
            [
                ("Service", case_state.get("service", "Unknown")),
                ("Location", case_state.get("location", "Unknown")),
                ("⏰ Deadline", case_state.get("deadline", "Unknown")),
                ("Provider", case_state.get("replacement_partner") or "Not selected"),
            ]
        ),
        {"type": "divider"},
        build_text_section("Brief", summary),
        build_text_section("Next", next_text),
        {"type": "divider"},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Approve Handoff"},
                    "action_id": "approve_handoff",
                    "value": build_action_value("approve_handoff", case_state.get("location", RISK_LOCATION)),
                    "style": "primary",
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Escalate"},
                    "action_id": "escalate",
                    "value": build_action_value("escalate", case_state.get("location", RISK_LOCATION)),
                    "style": "danger",
                },
            ],
        },
        build_footer_context(case_state.get("id")),
    ]


def build_partner_decision_actions(risk_data: dict) -> dict:
    return {
        "type": "actions",
        "elements": [
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Accept"},
                "action_id": "partner_accept_handoff",
                "value": build_action_value("partner_accept_handoff", risk_data.get("location", RISK_LOCATION)),
                "style": "primary",
            },
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Need More Info"},
                "action_id": "partner_need_more_info",
                "value": build_action_value("partner_need_more_info", risk_data.get("location", RISK_LOCATION)),
            },
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "Decline"},
                "action_id": "partner_decline_handoff",
                "value": build_action_value("partner_decline_handoff", risk_data.get("location", RISK_LOCATION)),
                "style": "danger",
            },
        ],
    }


def build_dashboard_card_blocks(case_state: dict):
    dashboard_cases = get_dashboard_cases()
    if not dashboard_cases:
        return build_empty_dashboard_blocks()

    status = case_state.get("status", "At Risk")
    prioritized_cases = impact_reporter.sort_cases_by_priority(dashboard_cases)
    focus_case = prioritized_cases[0]
    total_cases = len(prioritized_cases)
    high_risk_cases = sum(1 for case in prioritized_cases if is_high_risk_case(case))
    pending_handoffs = sum(1 for case in prioritized_cases if is_pending_handoff_case(case))
    covered_services = sum(1 for case in prioritized_cases if is_covered_case(case))
    waiting_approval_cases = [
        case for case in prioritized_cases
        if normalize_status_for_counts(case.get("status")) in {"handoff draft", "approved"}
    ]
    waiting_partner_cases = [
        case for case in prioritized_cases
        if normalize_status_for_counts(case.get("status")) in {"partner notified", "more info requested"}
    ]
    waiting_confirmation_cases = [
        case for case in prioritized_cases
        if normalize_status_for_counts(case.get("status")) in {"partner accepted", "coverage confirmation pending"}
    ]
    escalation_review_cases = [
        case for case in prioritized_cases
        if normalize_status_for_counts(case.get("status")) == "waiting coordinator review"
    ]
    escalated_cases = [
        case for case in prioritized_cases
        if normalize_status_for_counts(case.get("status")) == "escalated"
    ]
    near_deadline_cases = [
        case for case in prioritized_cases
        if impact_reporter.is_near_deadline(case)
    ]
    active_case_lines = []
    visible_active_cases = prioritized_cases[:4]
    for case in visible_active_cases:
        service = display_service_name(case.get("service"))
        location = display_location_name(case.get("location"))
        deadline = str(case.get("deadline", "")).strip()
        line_parts = [
            f"• {build_status_badge(case.get('status'))} - *{service}*",
            "",
            f"    Location: {location}",
        ]
        if deadline and display_deadline(deadline) != "Deadline not confirmed":
            line_parts.append(f"    Deadline: {display_deadline(deadline)}")
        line_parts.append(f"    Next step: {concise_next_action_text(case)}")
        active_case_lines.append("\n".join(line_parts))
    active_overflow = len(prioritized_cases) - len(visible_active_cases)
    if active_overflow > 0:
        active_case_lines.append(f"_+{format_count(active_overflow)} more case(s). Open App Home or `/continuity locations` for the full list._")

    queue_summary_lines = []
    if waiting_approval_cases:
        queue_summary_lines.append(f"• Waiting approval: {len(waiting_approval_cases)}")
    if waiting_partner_cases:
        queue_summary_lines.append(f"• Waiting partner response: {len(waiting_partner_cases)}")
    if waiting_confirmation_cases:
        queue_summary_lines.append(f"• Waiting confirmation: {len(waiting_confirmation_cases)}")
    if escalated_cases:
        queue_summary_lines.append(f"• Escalated: {len(escalated_cases)}")
    if near_deadline_cases:
        queue_summary_lines.append(f"• Near deadline: {len(near_deadline_cases)}")

    extra_sections = []
    if waiting_approval_cases:
        extra_sections.append(
            build_text_section(
                "Waiting approval",
                "\n".join(
                    f"• *{display_service_name(case.get('service'))}* - {display_location_name(case.get('location'))}\n    Next step: request approval and prepare the handoff"
                    for case in waiting_approval_cases[:4]
                ),
            )
        )
    if waiting_partner_cases:
        extra_sections.append(
            build_text_section(
                "Waiting partner response",
                "\n".join(
                    f"• *{display_service_name(case.get('service'))}* - {display_location_name(case.get('location'))}\n    Next step: follow up with the selected partner"
                    for case in waiting_partner_cases[:4]
                ),
            )
        )
    if waiting_confirmation_cases:
        extra_sections.append(
            build_text_section(
                "Waiting service confirmation",
                "\n".join(
                    f"• *{display_service_name(case.get('service'))}* - {display_location_name(case.get('location'))}\n    Next step: confirm the first delivery, visit, or resumed activity"
                    for case in waiting_confirmation_cases[:4]
                ),
            )
        )
    if escalated_cases or near_deadline_cases:
        risk_focus_lines = []
        for case in escalated_cases[:3]:
            risk_focus_lines.append(
                f"• *{display_service_name(case.get('service'))}* - {display_location_name(case.get('location'))}\n    Next step: follow up in the escalation channel"
            )
        for case in near_deadline_cases[:3]:
            risk_focus_lines.append(
                f"• *{display_service_name(case.get('service'))}* - {display_location_name(case.get('location'))}\n    ⏰ {display_deadline(case.get('deadline'))}"
            )
        extra_sections.append(
            build_text_section(
                "Escalated or near deadline",
                "\n".join(risk_focus_lines),
            )
        )

    return [
        build_header_block("Continuity overview"),
        build_fields_section(
            [
                ("Total cases", str(total_cases)),
                ("Active risks", str(high_risk_cases)),
                ("Pending handoffs", str(pending_handoffs)),
                ("✅ Services covered", str(covered_services)),
            ]
        ),
        {"type": "divider"},
        build_text_section(
            "Current priority",
            f"*{display_service_name(focus_case.get('service'))}* in *{display_location_name(focus_case.get('location'))}*\nStatus: {build_status_badge(focus_case.get('status', status))}"
            + (
                f"\nDeadline: {display_deadline(focus_case.get('deadline'))}"
                if str(focus_case.get("deadline", "")).strip() and display_deadline(focus_case.get("deadline")) != "Deadline not confirmed"
                else ""
            ),
        ),
        build_text_section(
            "Needs action today",
            "\n".join(queue_summary_lines) or "No blocked workflow steps right now.",
        ),
        {"type": "divider"},
        build_text_section("Active cases", "\n\n".join(active_case_lines)),
        *extra_sections,
        {"type": "divider"},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "View Current Risk"},
                    "action_id": "view_current_risk",
                    "value": "view_current_risk",
                    "style": "primary",
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Find cover"},
                    "action_id": "find_replacement",
                    "value": "find_replacement",
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Generate handoff"},
                    "action_id": "generate_handoff",
                    "value": "generate_handoff",
                },
            ],
        },
        build_footer_context(case_state.get("id")),
    ]


def build_empty_dashboard_blocks() -> list[dict]:
    monitored_channels = database.get_monitored_channels()
    channel_count = len(monitored_channels)
    partner_count = len(load_partners())
    if channel_count:
        next_title = "Monitoring active"
        next_text = (
            "No risk cases are open right now. Continuity will post an alert when a watched channel contains "
            "a service-continuity risk, or you can open a case manually with `/continuity new`."
        )
    else:
        next_title = "Start"
        next_text = "Use `/continuity setup` to choose channels to watch, then post field updates in those channels."
    return [
        build_header_block("Continuity overview"),
        build_text_section(
            "No active cases",
            "Continuity is ready, but there are no open service-risk cases right now.",
        ),
        build_fields_section(
            [
                ("Monitored channels", format_count(channel_count)),
                ("Providers", format_count(partner_count)),
            ]
        ),
        build_text_section(
            next_title,
            next_text,
        ),
        build_footer_context("dashboard"),
    ]




def post_approve_handoff_message(respond, approved_by: str = ""):
    active_case = get_active_case_state() or get_active_risk_data()
    if not has_real_case_identity(active_case):
        require_active_case_for_action(respond, "approve a handoff")
        return
    if state_machine.normalize_status(active_case.get("status")) not in {
        state_machine.HANDOFF_DRAFT,
        state_machine.MORE_INFO_REQUESTED,
    }:
        not_ready_message(respond)
        return
    database.update_handoff_approval(active_case.get("id", ""), "APPROVED", approved_by=approved_by, note="Handoff approved.")
    update_case_status(state_machine.APPROVED)
    active_case = get_active_risk_data()
    respond(
        response_type="in_channel",
        text="Handoff approved",
        blocks=[
            build_header_block("Handoff approved"),
            build_fields_section(
                [
                    ("Service", active_case.get("service", "Unknown")),
                    ("Location", active_case.get("location", "Unknown")),
                    ("Replacement Partner", active_case.get("replacement_partner") or "Not selected"),
                    ("Deadline", active_case.get("deadline", "Unknown")),
                ]
            ),
            build_text_section("Next", "Click *Send to partner* now to deliver the handoff request."),
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Send to partner"},
                        "action_id": "send_to_partner",
                        "value": build_action_value("send_to_partner", get_active_case_location()),
                        "style": "primary",
                    }
                ],
            },
            build_footer_context(active_case.get("id")),
        ],
    )


def post_partner_accept_message(respond, client=None):
    active_risk_data = get_active_risk_data()
    if not has_real_case_identity(active_risk_data):
        require_active_case_for_action(respond, "record a partner response")
        return
    update_partner_response(get_active_partner_name(), "ACCEPTED")
    apply_case_transition(
        state_machine.PARTNER_ACCEPTED,
        actor="partner",
        reason="Replacement partner accepted the handoff request.",
    )
    updated_case = get_active_risk_data()
    coordinator_message = (
        f"{get_active_partner_name()} has accepted the handoff for "
        f"{updated_case.get('service', 'service')} in {updated_case.get('location', 'Unknown')}."
    )
    if client:
        post_partner_update_to_coordinator(client, get_active_case_state() or updated_case, coordinator_message)
    respond(
        response_type="in_channel",
        text=coordinator_message,
        blocks=[
            build_header_block("Service accepted"),
            build_fields_section(
                [
                    ("Service", updated_case.get("service", "Unknown")),
                    ("Location", updated_case.get("location", "Unknown")),
                    ("Replacement Partner", get_active_partner_name()),
                    ("Status", build_status_badge(state_machine.PARTNER_ACCEPTED)),
                ]
            ),
            build_text_section("Next", "After the first delivery, visit, stock arrival, or resumed activity is confirmed, click *Confirm service resumed*."),
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Confirm service resumed"},
                        "action_id": "mark_covered",
                        "value": build_action_value("mark_covered", updated_case.get("location", RISK_LOCATION)),
                        "style": "primary",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Escalate"},
                        "action_id": "escalate",
                        "value": build_action_value("escalate", updated_case.get("location", RISK_LOCATION)),
                        "style": "danger",
                    },
                ],
            },
            build_footer_context(updated_case.get("id")),
        ],
    )


def status_indicator(status: str) -> str:
    return build_status_badge(status)


def normalize_status_for_counts(status: str | None) -> str:
    return state_machine.get_status_label(status).strip().lower()


def post_mark_covered_message(
    respond=None,
    proof_type: str = "",
    proof_note: str = "",
    proof_time: str = "",
    actor: str = "coordinator",
):
    active_risk_data = get_active_risk_data()
    if not has_real_case_identity(active_risk_data):
        if respond:
            require_active_case_for_action(respond, "confirm service resumed")
        return None
    if not is_case_ready_to_confirm_covered(active_risk_data):
        if respond:
            not_ready_message(respond)
        return None
    current_status = state_machine.normalize_status(active_risk_data.get("status"))
    if current_status == state_machine.PARTNER_ACCEPTED:
        apply_case_transition(
            state_machine.COVERAGE_CONFIRMATION_PENDING,
            actor=actor,
            reason="Waiting for service resumption confirmation.",
        )
        active_risk_data = get_active_risk_data()

    apply_case_transition(
        state_machine.COVERED,
        actor=actor,
        reason=f"Service resumption confirmed via {proof_type or 'Coordinator confirmation'}.",
    )
    updated_case = get_active_risk_data()
    updated_case["resumption_confirmation_type"] = proof_type or "Coordinator confirmation"
    updated_case["resumption_confirmation_note"] = proof_note or "Coordinator confirmed that the first delivery, visit, or activity resumed."
    updated_case["resumption_confirmed_at"] = proof_time or database.utc_now()
    updated_case["signal_stage"] = "confirmed_risk"
    save_case_state(updated_case)
    database.log_event(
        updated_case.get("id", ""),
        "service_resumption_confirmed",
        actor,
        f"{updated_case['resumption_confirmation_type']}: {updated_case['resumption_confirmation_note']}",
    )
    if respond:
        respond(
            response_type="in_channel",
            text=f"{updated_case.get('service', 'Service')} in {updated_case.get('location', 'Unknown')} is now marked as covered.",
        )
    return updated_case


def post_escalate_message(respond, client=None, current_channel_id: str | None = None):
    active_case = get_active_case_state() or get_active_risk_data()
    if not has_real_case_identity(active_case):
        require_active_case_for_action(respond, "escalate a case")
        return
    apply_case_transition(
        state_machine.ESCALATION_REVIEW_PENDING,
        actor="coordinator",
        reason="Manual escalation requested by user.",
        force=True,
    )
    active_case = get_active_case_state() or active_case
    if client:
        route_escalation_alert(
            client,
            current_channel_id,
            active_case,
            "Manual escalation requested by user.",
        )
    respond(
        response_type="in_channel",
        text="Waiting for escalation approval.",
        blocks=[
            build_header_block("Waiting for escalation approval"),
            build_text_section("Status", f"{display_service_name(active_case.get('service'))} in {display_location_name(active_case.get('location'))}"),
            build_text_section("Next", "Open the approval channel or run `/continuity escalations`, then approve or deny this escalation request there."),
            build_footer_context(active_case.get("id")),
        ],
    )


def post_mark_not_critical_message(respond):
    active_case = get_active_case_state() or get_active_risk_data()
    if not has_real_case_identity(active_case):
        require_active_case_for_action(respond, "close a case")
        return
    apply_case_transition(
        state_machine.CLOSED,
        actor="coordinator",
        reason="Case closed after review.",
        force=True,
    )
    respond(
        response_type="in_channel",
        text="This case was closed after review.",
    )



def post_partner_need_more_info_message(respond, client=None):
    active_risk_data = get_active_risk_data()
    if not has_real_case_identity(active_risk_data):
        require_active_case_for_action(respond, "record a partner response")
        return
    update_partner_response(get_active_partner_name(), "MORE_INFO")
    apply_case_transition(
        state_machine.MORE_INFO_REQUESTED,
        actor="partner",
        reason="Partner requested more information.",
        force=True,
    )
    coordinator_message = (
        f"{get_active_partner_name()} requested more information for "
        f"{active_risk_data.get('service', 'service')} in {active_risk_data.get('location', 'Unknown')}."
    )
    if client:
        post_partner_update_to_coordinator(client, get_active_case_state() or active_risk_data, coordinator_message)
    respond(response_type="in_channel", text=coordinator_message)


def post_partner_decline_message(respond, client=None, current_channel_id: str | None = None):
    active_case = get_active_risk_data()
    if not has_real_case_identity(active_case):
        require_active_case_for_action(respond, "record a partner response")
        return
    update_partner_response(get_active_partner_name(), "DECLINED")
    apply_case_transition(
        state_machine.ESCALATION_REVIEW_PENDING,
        actor="partner",
        reason="Replacement partner declined the handoff request. Coordinator review needed.",
        force=True,
    )
    active_case = get_active_case_state() or active_case
    decline_message = (
        f"{get_active_partner_name()} declined the handoff for "
        f"{active_case.get('service', 'service')} in {active_case.get('location', 'Unknown')}."
    )
    if client:
        post_partner_update_to_coordinator(client, active_case, decline_message)
        route_escalation_alert(
            client,
            current_channel_id or active_case.get("coordinator_channel_id"),
            active_case,
            "Replacement partner declined the handoff request. Coordinator review needed.",
        )
    respond(
        response_type="in_channel",
        text=f"{decline_message} The case is now waiting for escalation approval in the approval channel.",
    )


def build_partner_handoff_request_blocks(
    active_risk_data: dict,
    partner_name: str,
    partner_contact_channel: str,
    continuity_guide: str,
    partner_slack_user_id: str | None = None,
) -> list[dict]:
    active_risk_data = enrich_case_with_recent_evidence(active_risk_data)
    active_risk_data = privacy.sanitize_case_for_role(active_risk_data, "partner")

    service = display_service_name(active_risk_data.get("service", RISK_SERVICE_NAME))
    location = display_location_name(active_risk_data.get("location", RISK_LOCATION))
    deadline = display_deadline(active_risk_data.get("deadline", RISK_DATA["deadline"]))
    affected_group = str(active_risk_data.get("affected_group") or "").strip()
    current_provider = display_current_team_name(active_risk_data.get("current_team"))
    handoff_brief_text = truncate_mrkdwn(str(active_risk_data.get("handoff_brief") or "").strip(), 320)
    evidence_text = format_evidence_lines(active_risk_data.get("evidence", []), limit=2)

    fields = [
        ("Service", service),
        ("Location", location),
    ]
    if deadline != "Deadline not confirmed":
        fields.append(("Deadline", deadline))
    if affected_group and affected_group.lower() not in {"unknown", "not confirmed", "affected group not confirmed"}:
        fields.append(("People served", affected_group))
    if current_provider != "Current provider not confirmed":
        fields.append(("Current provider", current_provider))

    request_lines = [
        f"Can *{partner_name}* help keep *{service}* running in *{location}*?",
        "Choose one response below so the coordinator can update the case.",
    ]
    if deadline != "Deadline not confirmed":
        request_lines.insert(1, f"Target timing: *{deadline}*.")

    action_lines = [
        f"- Confirm whether you can cover *{service}* in *{location}*.",
        "- Use *Accept*, *Need More Info*, or *Decline* below.",
    ]
    if deadline != "Deadline not confirmed":
        action_lines.append(f"- If accepting, plan the first delivery or service step by *{deadline}*.")

    blocks = [
        build_header_block(f"{partner_name} coverage request"),
        build_fields_section(fields),
        build_text_section("Request", "\n".join(request_lines)),
    ]
    if handoff_brief_text:
        blocks.append(build_text_section("Handoff brief", handoff_brief_text))
    blocks.append(build_text_section("Your next steps", "\n".join(action_lines)))
    if evidence_text != "No supporting evidence captured yet.":
        blocks.append(build_text_section("Evidence", evidence_text))
    blocks.extend([
        build_text_section("Response options", "Accept if you can cover it, ask for more info if details are missing, or decline if you cannot support this request."),
        {"type": "divider"},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Accept"},
                    "action_id": "partner_accept_handoff",
                    "value": build_action_value("partner_accept_handoff", active_risk_data.get("location", RISK_LOCATION)),
                    "style": "primary",
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Need More Info"},
                    "action_id": "partner_need_more_info",
                    "value": build_action_value("partner_need_more_info", active_risk_data.get("location", RISK_LOCATION)),
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Decline"},
                    "action_id": "partner_decline_handoff",
                    "value": build_action_value("partner_decline_handoff", active_risk_data.get("location", RISK_LOCATION)),
                    "style": "danger",
                },
            ],
        },
        build_footer_context(active_risk_data.get("id")),
    ])
    return blocks

def print_ai_startup_configuration() -> None:
    remote_ai_enabled = remote_ai.is_remote_ai_configured()
    configured_model = remote_ai.get_remote_model_name()
    entity_fallback_enabled = str(os.getenv("CONTINUITY_ENABLE_ENTITY_AI_FALLBACK", "0")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    hosted_writing_enabled = remote_ai.is_hosted_writing_configured()

    print("AI startup configuration:")
    print(f"- Writing AI: {'ON' if hosted_writing_enabled else 'OFF'}")
    print(f"- Writing endpoint: {remote_ai.get_llm_base_url() if hosted_writing_enabled else 'Hosted AI not active'}")
    print(f"- Writing model: {configured_model if hosted_writing_enabled else 'Not active'}")
    print(f"- Entity AI fallback: {'ON' if entity_fallback_enabled and hosted_writing_enabled else 'OFF'}")
    hosted_nlp_enabled = str(os.getenv("CONTINUITY_USE_HOSTED_NLP", "0")).strip().lower() in {"1", "true", "yes", "on"}
    if hosted_nlp_enabled and remote_ai.is_hosted_nlp_configured():
        print("- Real-time detection: hosted NLP pipeline")
        print(f"- Hosted main detector endpoint: {remote_ai.get_risk_main_base_url()}")
        print(f"- Hosted risk type endpoint: {remote_ai.get_risk_type_base_url()}")
        print(f"- Hosted NER endpoint: {remote_ai.get_ner_base_url()}")
    else:
        print("- Real-time detection: local 3-model pipeline")


def warm_up_hosted_ai_if_configured() -> None:
    hosted_writing_enabled = remote_ai.is_hosted_writing_configured()
    hosted_nlp_enabled = (
        str(os.getenv("CONTINUITY_USE_HOSTED_NLP", "0")).strip().lower() in {"1", "true", "yes", "on"}
        and remote_ai.is_hosted_nlp_configured()
    )
    if not hosted_writing_enabled and not hosted_nlp_enabled:
        return

    def _run_warmup() -> None:
        if not HOSTED_AI_WARMUP_LOCK.acquire(blocking=False):
            print("Hosted AI warm-up skipped: another warm-up is still running.")
            return
        try:
            remote_ai.warm_up_hosted_services()
        except Exception as error:
            print(f"Hosted AI warm-up skipped: {error}")
        finally:
            HOSTED_AI_WARMUP_LOCK.release()

    print("Hosted AI warm-up queued")
    threading.Thread(target=_run_warmup, name="continuity-hosted-ai-warmup", daemon=True).start()


def configure_hosted_ai_warmup_scheduler() -> None:
    global HOSTED_AI_WARMUP_SCHEDULER

    enabled = str(os.getenv("CONTINUITY_ENABLE_HOSTED_AI_WARMUP", "1")).strip().lower() in {"1", "true", "yes", "on"}
    if not enabled:
        print("Hosted AI warm-up scheduler disabled.")
        return

    if not remote_ai.is_remote_ai_configured():
        print("Hosted AI warm-up scheduler not configured (no hosted AI endpoints).")
        return

    if BackgroundScheduler is None:
        print("Hosted AI warm-up scheduler not configured (apscheduler missing).")
        return

    try:
        interval_hours = max(float(os.getenv("CONTINUITY_AI_WARMUP_INTERVAL_HOURS", "12") or "12"), 1.0)
    except (TypeError, ValueError):
        interval_hours = 12.0

    if HOSTED_AI_WARMUP_SCHEDULER:
        try:
            HOSTED_AI_WARMUP_SCHEDULER.shutdown(wait=False)
        except Exception:
            pass

    scheduler = BackgroundScheduler()
    scheduler.add_job(
        warm_up_hosted_ai_if_configured,
        "interval",
        hours=interval_hours,
        id="continuity_hosted_ai_warmup",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    HOSTED_AI_WARMUP_SCHEDULER = scheduler
    print(f"Hosted AI warm-up scheduled every {interval_hours:g} hour(s).")


def build_app() -> App:
    load_dotenv(override=True)
    database.init_db()
    bootstrap_admin_roles()
    print_ai_startup_configuration()
    warm_up_hosted_ai_if_configured()
    configure_hosted_ai_warmup_scheduler()
    if hasattr(database, "normalize_existing_case_statuses"):
        try:
            normalized_count = database.normalize_existing_case_statuses()
            if normalized_count:
                print(f"Normalized {normalized_count} existing case status value(s).")
        except Exception as error:
            print(f"Case status normalization skipped: {error}")
    startup_health = health_check.run_health_checks()
    health_check.print_startup_summary(startup_health)
    sync_cases_cache()

    bot_token = os.getenv("SLACK_BOT_TOKEN")
    app_token = os.getenv("SLACK_APP_TOKEN")

    if not bot_token:
        raise ValueError("SLACK_BOT_TOKEN is missing from the environment.")
    if not app_token:
        raise ValueError("SLACK_APP_TOKEN is missing from the environment.")

    app = App(token=bot_token)
    if hasattr(app, "function"):
        try:
            app.function("continuitybridge_internal_search")(enterprise_search_router.handle_search_function)
        except Exception:
            pass
    assistant = Assistant() if Assistant is not None else None
    assistant_thread_context: dict[str, dict[str, str]] = {}
    configure_daily_digest_scheduler(app.client)
    if workflow_step_module is not None:
        try:
            app.step(workflow_step_module.build_workflow_step())
        except Exception:
            print("Workflow Builder step not available in this Slack Bolt version")
    else:
        print("Workflow Builder step not available in this Slack Bolt version")

    if assistant is not None:
        @assistant.thread_started
        def handle_assistant_thread_started(
            say,
            set_suggested_prompts=None,
            logger=None,
            **kwargs,
        ):
            try:
                say(
                    "Hi, I'm Continuity. I can help investigate service continuity risks, "
                    "find replacement partners, and show open continuity cases."
                )

                if set_suggested_prompts:
                    set_suggested_prompts(
                        prompts=[
                            {
                                "title": "Show Open Cases",
                                "message": "Show open continuity cases",
                            },
                            {
                                "title": "Investigate Risk",
                                "message": "Investigate a continuity risk",
                            },
                            {
                                "title": "Find Replacement Partner",
                                "message": "Find a replacement partner for a service at risk",
                            },
                            {
                                "title": "Summarize Channel Risks",
                                "message": "Summarize this channel for service continuity risks",
                            },
                        ]
                    )
            except Exception as error:
                if logger:
                    logger.exception(f"Assistant thread start failed: {error}")
                say("Warning: Continuity assistant could not start correctly.")

        @assistant.thread_context_changed
        def handle_assistant_thread_context_changed(
            payload,
            logger=None,
            **kwargs,
        ):
            try:
                context = extract_assistant_context(payload)
                if context.get("channel_id") and not context.get("channel_name"):
                    context["channel_name"] = slack_refs.lookup_channel_name(app.client, context.get("channel_id"))
                thread_key = context.get("thread_key")
                if thread_key:
                    assistant_thread_context[thread_key] = {
                        **assistant_thread_context.get(thread_key, {}),
                        **{key: value for key, value in context.items() if value},
                    }
                if logger:
                    logger.info(f"Assistant context changed: {payload}")
            except Exception as error:
                if logger:
                    logger.exception(f"Assistant context change failed: {error}")

        @assistant.user_message
        def handle_assistant_user_message(
            payload,
            say,
            set_status=None,
            logger=None,
            **kwargs,
        ):
            try:
                raw_text = str(payload.get("text", "")).strip()
                text = raw_text.lower()
                context = extract_assistant_context(payload)
                if context.get("channel_id") and not context.get("channel_name"):
                    context["channel_name"] = slack_refs.lookup_channel_name(app.client, context.get("channel_id"))
                thread_key = context.get("thread_key")
                if thread_key:
                    assistant_thread_context[thread_key] = {
                        **assistant_thread_context.get(thread_key, {}),
                        **{key: value for key, value in context.items() if value},
                    }
                    context = {
                        **assistant_thread_context.get(thread_key, {}),
                        **context,
                    }

                if set_status:
                    set_status("Checking Continuity tools...")

                say(build_assistant_response(raw_text, context=context, client=app.client))
            except Exception as error:
                if logger:
                    logger.exception(f"Assistant user message failed: {error}")
                say("Warning: Sorry, Continuity could not process that assistant request.")

        app.use(assistant)
    else:
        print("Slack Assistant support not available in this Slack Bolt version")

    @app.event("app_home_opened")
    def handle_app_home_opened(body, event, client, logger):
        logger.info(body)
        if event.get("tab") and event.get("tab") != "home":
            return
        publish_app_home(client, event.get("user"))

    @app.event("app_mention")
    def handle_app_mention_events(body, event, client, say):
        text = str(event.get("text", "")).lower()
        if "hello" not in text and "setup" not in text:
            return
        if open_onboarding_modal(client, body.get("trigger_id"), event.get("channel")):
            return
        say(
            text="Let's get Continuity set up.",
            blocks=onboarding.build_setup_prompt_blocks(),
        )

    @app.action("start_onboarding")
    def handle_start_onboarding(ack, body, client, respond):
        ack()
        if open_onboarding_modal(client, body.get("trigger_id"), get_channel_id_from_body(body)):
            return
        respond(
            response_type="ephemeral",
            text="Setup could not open right now. Please try again.",
        )

    @app.action("open_external_watch_setup")
    def handle_open_external_watch_setup(ack, body, client, respond):
        ack()
        trigger_id = body.get("trigger_id")
        if not trigger_id:
            respond(response_type="ephemeral", text="Setup could not open right now. Please try again.")
            return
        try:
            client.views_open(
                trigger_id=trigger_id,
                view=external_risk_watch.build_watch_setup_modal(),
            )
        except Exception:
            respond(response_type="ephemeral", text="Setup could not open right now. Please try again.")

    @app.options(external_risk_watch.CITY_SELECT_ACTION_ID)
    def handle_external_watch_city_options(ack, payload, logger=None):
        query = str(payload.get("value", "")).strip()
        if len(query) < 2:
            ack(options=[])
            return
        try:
            options = external_risk_watch.search_city_options(query)
        except Exception as error:
            if logger:
                logger.exception(f"External watch city search failed: {error}")
            ack(options=[])
            return
        ack(options=options[:20])

    @app.view(external_risk_watch.MODAL_CALLBACK_ID)
    def handle_external_watch_setup_submission(ack, body, client):
        values = body["view"]["state"]["values"]
        selected_option = (
            values.get("city_search_input", {})
            .get(external_risk_watch.CITY_SELECT_ACTION_ID, {})
            .get("selected_option", {})
        )
        selected_value = selected_option.get("value", "")
        service = str(values.get("service_input", {}).get("value", {}).get("value") or "").strip()
        area = external_risk_watch.decode_city_option(selected_value)
        if area is None:
            ack(
                response_action="errors",
                errors={"city_search_input": "Search and choose a city before saving."},
            )
            return
        if service:
            area.service = service
        area.source = "configured"
        external_risk_watch.add_configured_watch_area(area)
        if not external_risk_watch.is_enabled():
            database.save_setting("external_risk_watch_enabled", "on")
        ack(response_action="clear")
        user_id = body.get("user", {}).get("id")
        if user_id:
            safe_slack_call(
                client.chat_postMessage,
                channel=user_id,
                text="External watch area saved.",
                blocks=external_risk_watch.build_external_watch_blocks(
                    {
                        "enabled": True,
                        "watch_areas": [watch_area.__dict__.copy() for watch_area in external_risk_watch.get_configured_watch_areas()],
                        "alerts": [],
                        "error": "",
                    },
                    header="External watch updated",
                ),
            )
            publish_app_home(client, user_id)

    @app.command("/continuity")
    def continuity_command(ack, command, respond, client):
        raw_text = (command.get("text") or "").strip()
        normalized_text = raw_text.lower()
        ack()
        user_id = command.get("user_id")

        if not normalized_text:
            respond(
                response_type="ephemeral",
                text="Continuity command hub",
                blocks=build_command_hub_blocks(),
            )
            return

        if not is_workspace_setup_complete() and not is_command_allowed_before_setup(normalized_text):
            respond(
                response_type="ephemeral",
                text=build_setup_required_message(),
            )
            return

        if normalized_text == "whoami":
            assigned_roles = permissions.get_roles(user_id)
            display_name = get_slack_display_name(client, user_id)
            respond(
                response_type="ephemeral",
                text=(
                    f"User: {display_name} ({user_id or 'unknown'})\n"
                    f"Roles: {format_role_list(assigned_roles)}"
                ),
            )
            return

        if normalized_text.startswith("whois"):
            whois_args = raw_text[len("whois"):].strip()
            if not whois_args:
                respond(
                    response_type="ephemeral",
                    text="Use /continuity whois @user or /continuity whois all",
                )
                return
            if whois_args.lower() == "all":
                role_rows = database.list_user_roles()
                if not role_rows:
                    respond(
                        response_type="ephemeral",
                        text="No active role assignments found.",
                    )
                    return
                roles_by_user: dict[str, set[str]] = {}
                for row in role_rows:
                    target_user_id = str(row.get("slack_user_id", "")).strip()
                    if not target_user_id:
                        continue
                    roles_by_user.setdefault(target_user_id, set()).add(str(row.get("role", "UNKNOWN")).strip())
                lines = []
                for target_user_id in sorted(roles_by_user):
                    display_name = get_slack_display_name(client, target_user_id)
                    lines.append(
                        f"{display_name} (<@{target_user_id}>) - {format_role_list(list(roles_by_user[target_user_id]))}"
                    )
                respond(
                    response_type="ephemeral",
                    text="Continuity roles:\n" + "\n".join(lines),
                )
                return

            target_user_id = resolve_slack_user_id(client, whois_args)
            if not target_user_id:
                respond(
                    response_type="ephemeral",
                    text="User not found. Use /continuity whois @user or /continuity whois all",
                )
                return
            assigned_roles = permissions.get_roles(target_user_id)
            display_name = get_slack_display_name(client, target_user_id)
            respond(
                response_type="ephemeral",
                text=(
                    f"User: {display_name} (<@{target_user_id}>)\n"
                    f"Roles: {format_role_list(assigned_roles)}"
                ),
            )
            return

        if normalized_text == "roles":
            if not ensure_admin(user_id, respond):
                return
            role_rows = database.list_user_roles()
            if not role_rows:
                respond(
                    response_type="ephemeral",
                    text="No active role assignments found.",
                )
                return
            lines = [
                f"<@{row.get('slack_user_id', 'unknown')}> - {row.get('role', 'UNKNOWN')}"
                for row in role_rows
            ]
            respond(
                response_type="ephemeral",
                text="Active role assignments:\n" + "\n".join(lines),
            )
            return

        if normalized_text.startswith("role-add") or normalized_text.startswith("role add"):
            if not ensure_admin(user_id, respond):
                return
            role_add_args = raw_text
            if normalized_text.startswith("role-add"):
                role_add_args = raw_text[len("role-add"):].strip()
            else:
                role_add_args = raw_text[len("role add"):].strip()
            parts = role_add_args.split(maxsplit=1)
            if len(parts) < 2:
                respond(
                    response_type="ephemeral",
                    text="Use /continuity role-add @user ROLE",
                )
                return
            target_user_id = resolve_slack_user_id(
                client,
                parts[0],
                fallback_user_id=user_id,
                fallback_username=command.get("user_name"),
            )
            target_role = permissions.normalize_role(parts[1])
            if not target_user_id or target_role not in permissions.VALID_ROLES:
                respond(
                    response_type="ephemeral",
                    text="User not found. Use /continuity role-add @user ROLE or a valid Slack user ID.",
                )
                return
            database.add_user_role(target_user_id, target_role, assigned_by=user_id or "")
            respond(
                response_type="ephemeral",
                text=f"Assigned {target_role} to <@{target_user_id}>.",
            )
            return

        if normalized_text.startswith("role-remove") or normalized_text.startswith("role remove"):
            if not ensure_admin(user_id, respond):
                return
            role_remove_args = raw_text
            if normalized_text.startswith("role-remove"):
                role_remove_args = raw_text[len("role-remove"):].strip()
            else:
                role_remove_args = raw_text[len("role remove"):].strip()
            parts = role_remove_args.split(maxsplit=1)
            if len(parts) < 2:
                respond(
                    response_type="ephemeral",
                    text="Use /continuity role-remove @user ROLE",
                )
                return
            target_user_id = resolve_slack_user_id(
                client,
                parts[0],
                fallback_user_id=user_id,
                fallback_username=command.get("user_name"),
            )
            target_role = permissions.normalize_role(parts[1])
            if not target_user_id or target_role not in permissions.VALID_ROLES:
                respond(
                    response_type="ephemeral",
                    text="User not found. Use /continuity role-remove @user ROLE or a valid Slack user ID.",
                )
                return
            removed_count = database.remove_user_role(target_user_id, target_role)
            if removed_count == 0:
                respond(
                    response_type="ephemeral",
                    text=f"<@{target_user_id}> does not currently have the {target_role} role.",
                )
                return
            respond(
                response_type="ephemeral",
                text=f"Removed {target_role} from <@{target_user_id}>.",
            )
            return

        if normalized_text == "health":
            current_health = health_check.run_health_checks()
            result = safe_slack_call(
                client.chat_postMessage,
                channel=command.get("channel_id", ""),
                text="Continuity readiness check",
                blocks=health_check.build_health_card(current_health),
            )
            if not result.get("ok"):
                respond(
                    response_type="ephemeral",
                    text="Something went wrong while checking readiness. Please try again.",
                )
            return

        if normalized_text.startswith("scan"):
            if not permissions.require_any_role(user_id, {permissions.FIELD_REPORTER, permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            location = raw_text[4:].strip()
            if not location:
                respond(
                    response_type="ephemeral",
                    text="Add a location or service to scan. Example: `/continuity scan Koramangala`.",
                )
                return
            print("SCAN LOCATION:", location)
            risk_data = build_case_for_location(location)

            if risk_data:
                respond(
                    response_type="in_channel",
                    blocks=build_risk_card_blocks(risk_data),
                    text="Service Continuity Risk",
                )
                publish_app_home(client, user_id)
                return

            respond(
                response_type="in_channel",
                text=f"No risk signals found for {location}.",
            )
            return

        if normalized_text == "watch":
            if not permissions.require_any_role(user_id, {permissions.APPROVER}, respond):
                return
            channel_id = command.get("channel_id", "")
            channel_name = (
                slack_refs.lookup_channel_name(client, channel_id)
                or get_display_channel_name(command.get("channel_name"), channel_id)
            )
            database.add_monitored_channel(channel_id, channel_name, command.get("user_id", "unknown"))
            respond(
                response_type="in_channel",
                text="Continuity is now watching this channel for service continuity risks.",
            )
            publish_app_home(client, user_id)
            return

        if normalized_text == "unwatch":
            if not permissions.require_any_role(user_id, {permissions.APPROVER}, respond):
                return
            channel_id = command.get("channel_id", "")
            database.remove_monitored_channel(channel_id)
            respond(
                response_type="in_channel",
                text="Continuity stopped watching this channel.",
            )
            publish_app_home(client, user_id)
            return

        if normalized_text == "channels":
            if not permissions.require_any_role(user_id, {permissions.APPROVER}, respond):
                return
            monitored_channels = database.get_monitored_channels()
            if not monitored_channels:
                respond(
                    response_type="in_channel",
                    text="No monitored channels yet. Use /continuity watch in a channel to enable monitoring.",
                )
            else:
                channel_lines = "\n".join(
                    f"#{channel.get('channel_name') or channel.get('channel_id', 'unknown')}"
                    for channel in sorted(
                        monitored_channels,
                        key=lambda channel: str(channel.get("channel_name") or channel.get("channel_id") or "").lower(),
                    )
                )
                respond(
                    response_type="in_channel",
                    text=f"Monitored channels:\n{channel_lines}",
                )
            publish_app_home(client, user_id)
            return

        if normalized_text in {"digest", "digest-now"}:
            if not permissions.require_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            digest_builder.post_daily_digest(client, command.get("channel_id", ""))
            respond(
                response_type="in_channel",
                text="Daily digest posted.",
            )
            return

        if normalized_text in {"external-watch", "risk-watch", "weather-watch"}:
            if not permissions.require_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            watch_result = external_risk_watch.run_external_risk_watch()
            respond(
                response_type="in_channel",
                text="External continuity risk watch",
                blocks=external_risk_watch.build_external_watch_blocks(watch_result),
            )
            return

        if normalized_text in {"external-watch-setup", "risk-watch-setup", "weather-watch-setup"}:
            if not permissions.require_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            trigger_id = command.get("trigger_id")
            if not trigger_id:
                respond(response_type="ephemeral", text="Setup could not open right now. Please try again.")
                return
            try:
                client.views_open(
                    trigger_id=trigger_id,
                    view=external_risk_watch.build_watch_setup_modal(),
                )
            except Exception:
                respond(response_type="ephemeral", text="Setup could not open right now. Please try again.")
            return

        if normalized_text == "help":
            respond(
                response_type="in_channel",
                text="Continuity Quick Guide",
                blocks=onboarding.build_help_blocks(),
            )
            return

        if normalized_text.startswith("search"):
            search_query = raw_text[len("search"):].strip()
            respond(
                response_type="ephemeral",
                text="Continuity search results",
                blocks=[build_text_section("Search", build_search_results_text(search_query))],
            )
            return

        if normalized_text == "config":
            if not permissions.require_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            respond(
                response_type="ephemeral",
                text="Workspace settings",
                blocks=build_config_blocks(client),
            )
            return

        if normalized_text.startswith("config set "):
            if not permissions.require_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            config_args = raw_text[len("config set "):].strip()
            if " " not in config_args:
                respond(response_type="ephemeral", text="Use /continuity config set <key> <value>")
                return
            config_key_input, config_value = config_args.split(" ", 1)
            config_key = CONFIG_KEY_MAP.get(config_key_input.strip().lower())
            config_value = config_value.strip().strip("\"")
            if not config_key or not config_value:
                respond(response_type="ephemeral", text="Use /continuity config set <key> <value>")
                return

            if config_key in {"digest_channel_id", "escalation_channel_id", "approval_channel_id"}:
                resolved_channel_id, resolved_channel_name = slack_refs.resolve_channel_reference(client, config_value)
                if not resolved_channel_id:
                    respond(
                        response_type="ephemeral",
                        text="Channel not found. Use a channel mention, `#channel-name`, or a Slack channel ID.",
                    )
                    return
                config_value = resolved_channel_id
            elif config_key == "digest_time":
                if not re.fullmatch(r"\d{2}:\d{2}", config_value):
                    respond(response_type="ephemeral", text="Use digest time in HH:MM format, for example 08:00.")
                    return
            elif config_key == "external_risk_watch_enabled":
                normalized_value = config_value.strip().lower()
                if normalized_value not in {"on", "off", "true", "false", "yes", "no", "1", "0"}:
                    respond(response_type="ephemeral", text="Use `on` or `off` for external-watch.")
                    return
                config_value = "on" if normalized_value in {"on", "true", "yes", "1"} else "off"
            elif config_key == "external_risk_watch_areas_json":
                parsed_areas = external_risk_watch.parse_watch_areas_text(config_value)
                if not parsed_areas:
                    respond(
                        response_type="ephemeral",
                        text="Use `Area|Service;Area 2|Service 2` or JSON for external-watch-areas.",
                    )
                    return

            set_workspace_setting(config_key, config_value)
            if config_key == "digest_channel_id":
                set_workspace_setting("digest_channel_name", resolved_channel_name or "")
            if config_key in {"digest_channel_id", "digest_time"}:
                configure_daily_digest_scheduler(client)
            respond(
                response_type="ephemeral",
                text=f"Updated {config_key_input.strip().lower()}.",
                blocks=build_config_blocks(client),
            )
            publish_app_home(client, user_id)
            return

        if normalized_text.startswith("config clear "):
            if not ensure_admin(user_id, respond):
                return
            config_key_input = raw_text[len("config clear "):].strip().lower()
            config_key = CONFIG_KEY_MAP.get(config_key_input)
            if not config_key:
                respond(response_type="ephemeral", text="Use /continuity config clear <key>.")
                return
            clear_workspace_setting(config_key)
            if config_key == "digest_channel_id":
                clear_workspace_setting("digest_channel_name")
            if config_key in {"digest_channel_id", "digest_time"}:
                configure_daily_digest_scheduler(client)
            respond(
                response_type="ephemeral",
                text=f"Cleared {config_key_input}.",
                blocks=build_config_blocks(client),
            )
            publish_app_home(client, user_id)
            return

        if normalized_text in {"impact", "report"}:
            cases = database.get_all_cases()
            stats = impact_reporter.calculate_impact_stats(cases, None)
            respond(
                response_type="in_channel",
                text="Continuity Impact Report",
                blocks=impact_reporter.build_impact_card(stats),
            )
            publish_app_home(client, user_id)
            return

        if normalized_text.startswith("set-digest"):
            if not permissions.require_any_role(user_id, {permissions.APPROVER}, respond):
                return
            set_digest_args = raw_text[len("set-digest"):].strip().split(maxsplit=1)
            if len(set_digest_args) != 2:
                respond(response_type="ephemeral", text="Use /continuity set-digest HH:MM <channel_id>")
                return
            digest_time_value, digest_channel_value = set_digest_args
            if not re.fullmatch(r"\d{2}:\d{2}", digest_time_value):
                respond(response_type="ephemeral", text="Use digest time in HH:MM format, for example 08:00.")
                return
            resolved_channel_id, resolved_channel_name = slack_refs.resolve_channel_reference(client, digest_channel_value)
            if not resolved_channel_id:
                respond(
                    response_type="ephemeral",
                    text="Channel not found. Use a channel mention, `#channel-name`, or a Slack channel ID.",
                )
                return
            set_workspace_setting("digest_time", digest_time_value)
            set_workspace_setting("digest_channel_id", resolved_channel_id)
            set_workspace_setting("digest_channel_name", resolved_channel_name or "")
            configure_daily_digest_scheduler(client)
            respond(
                response_type="in_channel",
                text="Daily briefing settings updated.",
                blocks=build_config_blocks(client),
            )
            return

        if normalized_text == "escalations":
            if not permissions.require_any_role(user_id, {permissions.APPROVER}, respond):
                return
            escalation_cases = [
                case for case in get_dashboard_cases()
                if state_machine.normalize_status(case.get("status")) == state_machine.ESCALATION_REVIEW_PENDING
            ]
            if not escalation_cases:
                respond(response_type="in_channel", text="No cases are waiting for escalation approval.")
                return
            blocks = [build_header_block("Escalation approval queue")]
            for index, case in enumerate(escalation_cases[:5]):
                if index:
                    blocks.append({"type": "divider"})
                case_payload = dict(case)
                case_payload["escalation_reason"] = str(case.get("escalation_reason") or case.get("problem") or "Escalation approval requested.")
                blocks.extend(escalation_router.build_escalation_card(case_payload))
            respond(response_type="in_channel", text="Escalation approval queue", blocks=blocks)
            return

        if normalized_text.startswith("escalate"):
            if not permissions.require_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            location = raw_text[8:].strip() or get_active_case_location()
            if not location:
                respond(
                    response_type="ephemeral",
                    text="Use `/continuity escalate <location>` or open a case first with `/continuity case <location>`.",
                )
                return
            case_state = database.get_case_by_location(location)
            if not case_state:
                respond(
                    response_type="in_channel",
                    text=f"No saved case found for {location}. Scan the location first.",
                )
                return

            set_active_case_location(location)
            apply_case_transition(state_machine.ESCALATION_REVIEW_PENDING, actor=user_id or "user", reason="Manual escalation requested.", force=True)
            active_case = get_active_case_state() or case_state
            route_escalation_alert(
                client,
                command.get("channel_id"),
                active_case,
                "Manual escalation requested by user.",
            )
            respond(
                response_type="in_channel",
                text="Waiting for escalation approval.",
                blocks=[
                    build_header_block("Waiting for escalation approval"),
                    build_text_section("Status", f"{display_service_name(active_case.get('service'))} in {display_location_name(active_case.get('location'))}"),
                    build_text_section("Next", "Open the approval channel or run `/continuity escalations`, then approve or deny this escalation request there."),
                    build_footer_context(active_case.get("id")),
                ],
            )
            publish_app_home(client, user_id)
            return

        if normalized_text == "new" or normalized_text.startswith("new "):
            if not permissions.require_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            initial_location = ""
            if normalized_text.startswith("new "):
                initial_location = raw_text[len("new"):].strip()
            if workflow_step_module is None:
                respond(response_type="in_channel", text="Create Case is not available right now.")
                return
            client.views_open(
                trigger_id=command["trigger_id"],
                view=workflow_step_module.build_create_case_modal(
                    command.get("channel_id"),
                    initial_location,
                ),
            )
            return

        if normalized_text.startswith("create-case"):
            if not permissions.require_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            if workflow_step_module is None:
                respond(
                    response_type="in_channel",
                    text="Create Case is not available right now.",
                )
                return
            initial_location = raw_text[len("create-case"):].strip()
            client.views_open(
                trigger_id=command["trigger_id"],
                view=workflow_step_module.build_create_case_modal(
                    command.get("channel_id"),
                    initial_location,
                ),
            )
            return

        if normalized_text == "setup":
            if open_onboarding_modal(client, command.get("trigger_id"), command.get("channel_id")):
                return
            respond(
                response_type="ephemeral",
                text="Setup could not open right now. Try again in a moment.",
            )
            return

        if normalized_text.startswith("approve-partner"):
            if not permissions.require_any_role(user_id, {permissions.APPROVER}, respond):
                return
            partner_name = raw_text[len("approve-partner"):].strip()
            if not partner_name:
                respond(response_type="ephemeral", text="Use /continuity approve-partner PartnerName")
                return
            existing_partner = get_partner_directory_entry(partner_name)
            if not existing_partner:
                respond(response_type="ephemeral", text="Partner not found.")
                return
            if not is_partner_routable(existing_partner):
                respond(
                    response_type="ephemeral",
                    text=(
                        "This partner needs a Slack user route before approval.\\n\\n"
                        f"Add one with:\\n`/continuity partner-route-set {partner_name} @username`"
                    ),
                )
                return
            updated_partner = update_partner_approval_status(partner_name, "APPROVED", approved_by=user_id or "")
            if not updated_partner:
                respond(response_type="ephemeral", text="Partner not found.")
                return
            respond(response_type="in_channel", text="Partner approved and available for future handoffs.")
            return

        if normalized_text.startswith("deactivate-partner"):
            if not permissions.require_any_role(user_id, {permissions.APPROVER}, respond):
                return
            partner_name = raw_text[len("deactivate-partner"):].strip()
            if not partner_name:
                respond(response_type="ephemeral", text="Use /continuity deactivate-partner PartnerName")
                return
            updated_partner = update_partner_approval_status(partner_name, "INACTIVE", approved_by=user_id or "")
            if not updated_partner:
                respond(response_type="ephemeral", text="Partner not found.")
                return
            respond(response_type="in_channel", text="Partner deactivated. It will not receive new handoff requests.")
            return

        if normalized_text.startswith("delete-partner confirm "):
            if not ensure_admin(user_id, respond):
                return
            partner_name = raw_text[len("delete-partner confirm "):].strip()
            if not partner_name:
                respond(response_type="ephemeral", text="Use /continuity delete-partner confirm PartnerName")
                return
            existing_partner = get_partner_directory_entry(partner_name)
            if not existing_partner:
                respond(response_type="ephemeral", text="Partner not found.")
                return
            deleted = database.delete_partner_by_name(partner_name)
            for case_location, case_state in list(CASES.items()):
                if str(case_state.get("replacement_partner", "")).strip().lower() == partner_name.lower():
                    case_state["replacement_partner"] = ""
                    case_state["partner_contact_channel"] = ""
                    CASES[case_location] = case_state
            respond(
                response_type="in_channel",
                text=(
                    f"Deleted partner {existing_partner.get('name', partner_name)}. "
                    f"Removed {deleted.get('partners', 0)} partner record, "
                    f"{deleted.get('partner_users', 0)} partner user links, "
                    f"{deleted.get('partner_roles_removed', 0)} partner role assignments, "
                    f"{deleted.get('partner_candidates', 0)} candidate entries, and "
                    f"cleared {deleted.get('cases_updated', 0)} case references."
                ),
            )
            publish_app_home(client, user_id)
            return

        if normalized_text.startswith("delete-partner "):
            if not ensure_admin(user_id, respond):
                return
            partner_name = raw_text[len("delete-partner "):].strip()
            if not partner_name:
                respond(response_type="ephemeral", text="Use /continuity delete-partner PartnerName")
                return
            respond(
                response_type="ephemeral",
                text=f"This will permanently remove partner data for {partner_name}. Run `/continuity delete-partner confirm {partner_name}` to continue.",
            )
            return

        if normalized_text.startswith("partner-route-set"):
            command_args = raw_text[len("partner-route-set"):].strip()
            if not command_args or " " not in command_args:
                respond(response_type="ephemeral", text="Use /continuity partner-route-set PartnerName @user")
                return
            partner_name, route_reference = command_args.rsplit(" ", 1)
            partner_name = partner_name.strip()
            route_reference = route_reference.strip()
            if not partner_name or not route_reference:
                respond(response_type="ephemeral", text="Use /continuity partner-route-set PartnerName @user")
                return
            if not get_partner_directory_entry(partner_name):
                respond(response_type="ephemeral", text="Partner not found.")
                return
            if not can_manage_partner_route(user_id, partner_name):
                respond(
                    response_type="ephemeral",
                    text="Only approvers or linked partner contacts can update this partner route.",
                )
                return

            route_kind = classify_partner_route_reference(route_reference)
            if route_kind == "CHANNEL":
                respond(
                    response_type="ephemeral",
                    text="Partner routes now use Slack users only. Use `/continuity partner-route-set PartnerName @user`.",
                )
                return

            if route_kind == "USER":
                target_user_id = resolve_slack_user_id(client, route_reference)
                if not target_user_id:
                    respond(
                        response_type="ephemeral",
                        text="User not found. Use a Slack mention, @username, or Slack user ID.",
                    )
                    return
                updated_partner = update_partner_slack_user(partner_name, target_user_id)
                if not updated_partner:
                    respond(response_type="ephemeral", text="Partner not found.")
                    return
                database.add_partner_user(partner_name, target_user_id, added_by=user_id or "")
                if not database.has_role(target_user_id, permissions.PARTNER):
                    database.add_user_role(target_user_id, permissions.PARTNER, assigned_by=user_id or "")
                respond(
                    response_type="in_channel",
                    text=f"Partner route updated: <@{target_user_id}>",
                )
                return

            respond(
                response_type="ephemeral",
                text="Route not recognized. Use a Slack user like @name or U12345678.",
            )
            return

        if normalized_text == "partner-register":
            client.views_open(
                trigger_id=command["trigger_id"],
                view=partner_registration.build_partner_registration_modal(command.get("channel_id", "")),
            )
            return

        if normalized_text in {"partner-pending", "partner-review"}:
            if not permissions.require_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            pending_partners = get_pending_review_partners()
            pending_candidates = database.list_partner_candidates(status="PENDING_REVIEW", limit=10)
            if not pending_partners and not pending_candidates:
                respond(
                    response_type="in_channel",
                    text="There are no partner reviews waiting right now.",
                )
                return
            include_actions = permissions.has_any_role(user_id, {permissions.APPROVER})
            blocks: list[dict] = []
            for index, pending_partner in enumerate(pending_partners[:10]):
                if index:
                    blocks.append({"type": "divider"})
                blocks.extend(
                    partner_registration.build_partner_review_blocks(
                        pending_partner,
                        include_actions=include_actions,
                    )
                )
            if pending_candidates:
                if blocks:
                    blocks.append({"type": "divider"})
                blocks.append(build_header_block("Detected provider candidates"))
                blocks.append(
                    build_text_section(
                        "What this queue means",
                        "These names were detected from live Slack messages. Review them, add the real route, then approve them before live use.",
                    )
                )
                for index, pending_candidate in enumerate(pending_candidates[:10]):
                    if index:
                        blocks.append({"type": "divider"})
                    source_channel_name = slack_refs.resolve_channel_display_name(
                        client,
                        str(pending_candidate.get("source_channel_id", "")).strip(),
                    )
                    blocks.extend(
                        build_partner_candidate_review_blocks(
                            pending_candidate,
                            source_channel_name or "unknown",
                        )
                    )
            respond(
                response_type="in_channel",
                text=f"Partner review queue: {len(pending_partners)} registration(s), {len(pending_candidates)} detected candidate(s)",
                blocks=blocks,
            )
            return

        if normalized_text in {"partners", "partner-list", "partner-directory"}:
            if not permissions.require_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            respond(
                response_type="in_channel",
                text="Partner directory",
                blocks=build_partner_directory_blocks(load_partners()),
            )
            return

        if normalized_text in {"villages", "village-list", "locations"}:
            if not permissions.require_any_role(user_id, {permissions.COORDINATOR, permissions.APPROVER}, respond):
                return
            respond(
                response_type="in_channel",
                text="Village directory",
                blocks=build_village_directory_blocks(database.get_all_cases()),
            )
            return


        if normalized_text == "dashboard":
            respond(
                response_type="in_channel",
                blocks=build_dashboard_card_blocks(get_active_risk_data()),
                text="Continuity Dashboard",
            )
            publish_app_home(client, user_id)
            return

        if normalized_text in {"case", "view"}:
            if not permissions.can_view(user_id):
                respond(response_type="ephemeral", text="You do not have permission to perform this action.")
                return
            respond(
                response_type="ephemeral",
                text="Use `/continuity case <location>` to open one case, or `/continuity locations` to see saved locations.",
            )
            return

        if normalized_text.startswith("case ") or normalized_text.startswith("view "):
            if not permissions.can_view(user_id):
                respond(response_type="ephemeral", text="You do not have permission to perform this action.")
                return
            if normalized_text.startswith("case "):
                location = raw_text[len("case "):].strip()
            else:
                location = raw_text[len("view "):].strip()
            case_state = database.get_case_by_location(location)
            if not case_state:
                respond(response_type="in_channel", text=f"No saved case found for {location}.")
                return
            set_active_case_location(location)
            case_state = enrich_case_with_recent_evidence(case_state)
            respond(
                response_type="in_channel",
                text=f"Case summary for {location}",
                blocks=build_case_summary_blocks(case_state),
            )
            return

        if normalized_text.startswith("partner-capacity"):
            if not permissions.require_any_role(user_id, {permissions.APPROVER}, respond):
                return
            match = re.match(r"partner-capacity\s+(.+?)\s+(AVAILABLE|LIMITED|FULL|UNKNOWN)$", raw_text, re.IGNORECASE)
            if not match:
                respond(response_type="ephemeral", text="Use /continuity partner-capacity PartnerName AVAILABLE|LIMITED|FULL|UNKNOWN")
                return
            partner_name = match.group(1).strip()
            capacity_status = match.group(2).strip().upper()
            updated_partner = update_partner_capacity_status(partner_name, capacity_status)
            if not updated_partner:
                respond(response_type="ephemeral", text="Partner not found.")
                return
            respond(response_type="in_channel", text=f"{updated_partner.get('name', 'Partner')} capacity is now {updated_partner.get('capacity_status', capacity_status)}.")
            return

        if normalized_text.startswith("partner-load"):
            if not permissions.require_any_role(user_id, {permissions.APPROVER}, respond):
                return
            match = re.match(r"partner-load\s+(.+?)\s+(\d+)\s+(\d+)$", raw_text, re.IGNORECASE)
            if not match:
                respond(response_type="ephemeral", text="Use /continuity partner-load PartnerName <current_load> <max_load>")
                return
            partner_name = match.group(1).strip()
            current_load = int(match.group(2))
            max_load = int(match.group(3))
            updated_partner = update_partner_load(partner_name, current_load, max_load)
            if not updated_partner:
                respond(response_type="ephemeral", text="Partner not found.")
                return
            respond(
                response_type="in_channel",
                text=f"{updated_partner.get('name', 'Partner')} load is now {updated_partner.get('current_load', 0)}/{updated_partner.get('max_load', 0)}.",
            )
            return

        if normalized_text == "reset":
            if not ensure_admin(user_id, respond):
                return
            respond(
                response_type="ephemeral",
                text="This will clear cases, signals, approvals, and activity history, but keep workspace setup and provider records. Run `/continuity reset confirm` to continue.",
            )
            return

        if normalized_text.startswith("delete-village confirm "):
            if not ensure_admin(user_id, respond):
                return
            location = raw_text[len("delete-village confirm "):].strip()
            if not location:
                respond(response_type="ephemeral", text="Use /continuity delete-village confirm LocationName")
                return
            existing_case = database.get_case_by_location(location)
            deleted = database.delete_case_bundle_by_location(location)
            if not existing_case and not any(deleted.values()):
                respond(response_type="ephemeral", text="No saved village or location data found for that name.")
                return
            for case_location in list(CASES.keys()):
                if str(case_location or "").strip().lower() == location.lower():
                    CASES.pop(case_location, None)
            if str(get_active_case_location() or "").strip().lower() == location.lower():
                set_active_case_location(None)
            autopilot_engine.clear_runtime_state()
            respond(
                response_type="in_channel",
                text=(
                    f"Deleted saved data for {location}. "
                    f"Removed {deleted.get('cases', 0)} cases, "
                    f"{deleted.get('signals', 0)} signals, "
                    f"{deleted.get('events', 0)} events, "
                    f"{deleted.get('partner_candidates', 0)} provider candidates, and "
                    f"{deleted.get('alert_controls', 0) + deleted.get('alert_state', 0)} alert records."
                ),
            )
            publish_app_home(client, user_id)
            return

        if normalized_text.startswith("delete-village "):
            if not ensure_admin(user_id, respond):
                return
            location = raw_text[len("delete-village "):].strip()
            if not location:
                respond(response_type="ephemeral", text="Use /continuity delete-village LocationName")
                return
            respond(
                response_type="ephemeral",
                text=f"This will permanently remove saved case, signal, and alert data for {location}. Run `/continuity delete-village confirm {location}` to continue.",
            )
            return

        if normalized_text == "reset confirm":
            if not ensure_admin(user_id, respond):
                return
            database.clear_operational_data()
            CASES.clear()
            autopilot_engine.clear_runtime_state()
            set_active_case_location(None)
            respond(
                response_type="in_channel",
                text="Continuity cases and activity history were cleared. Workspace setup and provider records were kept.",
            )
            publish_app_home(client, user_id)
            return

        if normalized_text == "reset all":
            if not ensure_admin(user_id, respond):
                return
            respond(
                response_type="ephemeral",
                text="This will wipe cases, history, watched channels, and workspace settings. Run `/continuity reset all confirm` to continue.",
            )
            return

        if normalized_text == "reset keep-partners":
            if not ensure_admin(user_id, respond):
                return
            respond(
                response_type="ephemeral",
                text="This will clear cases, signals, watched channels, workspace settings, candidates, and alerts, but keep registered partners and partner contacts. Run `/continuity reset keep-partners confirm` to continue.",
            )
            return

        if normalized_text == "reset keep-partners confirm":
            if not ensure_admin(user_id, respond):
                return
            database.clear_workspace_data_keep_partners()
            CASES.clear()
            autopilot_engine.clear_runtime_state()
            set_active_case_location(None)
            respond(
                response_type="in_channel",
                text="Continuity workspace data was cleared. Registered partners and partner contacts were kept.",
            )
            publish_app_home(client, user_id)
            return

        if normalized_text == "reset all confirm":
            if not ensure_admin(user_id, respond):
                return
            database.clear_all_data()
            CASES.clear()
            autopilot_engine.clear_runtime_state()
            set_active_case_location(None)
            respond(
                response_type="in_channel",
                text="All Continuity data and workspace setup were cleared.",
            )
            publish_app_home(client, user_id)
            return

        if normalized_text.startswith("close"):
            if not ensure_admin(user_id, respond):
                return
            location = raw_text[5:].strip() or get_active_case_location()
            if not location:
                respond(
                    response_type="ephemeral",
                    text="Use `/continuity close <location>` or open a case first with `/continuity case <location>`.",
                )
                return
            case_state = database.get_case_by_location(location)
            if not case_state:
                respond(response_type="in_channel", text=f"No saved case found for {location}.")
                return
            set_active_case_location(location)
            apply_case_transition(state_machine.CLOSED, actor=user_id or "user", reason="Case closed by admin.", force=True)
            respond(response_type="in_channel", text=f"Case for {location} was closed.")
            publish_app_home(client, user_id)
            return

        respond(
            response_type="ephemeral",
            text="Continuity command hub",
            blocks=build_command_hub_blocks(),
        )

    @app.event("message")
    def handle_message_events(event, say, client):
        if event.get("bot_id"):
            return
        if event.get("subtype"):
            return

        text = (event.get("text") or "").strip()
        if not text:
            return

        normalized_text = text.lower()
        if "<@" in text and ("hello" in normalized_text or "setup" in normalized_text):
            say(
                text="Let's get Continuity set up.",
                blocks=onboarding.build_setup_prompt_blocks(),
            )
            return

        channel = event.get("channel", "")
        if not channel or not database.is_channel_monitored(channel):
            print("NLP ignored unmonitored channel")
            return
        if not is_workspace_setup_complete():
            print("NLP ignored monitored channel because Continuity setup is incomplete")
            return

        print("NLP listening to monitored channel message")
        timestamp = event.get("ts", "")
        user_id = event.get("user", "")
        extracted_entities = extract_case_entities(
            text,
            known_locations=get_runtime_known_locations(),
            known_services=get_runtime_known_services(),
            allow_ai=False,
        )
        location = str(extracted_entities.get("location", "")).strip()
        if location == "Not confirmed":
            location = extract_location_from_text(text) or ""
        service = str(extracted_entities.get("service", "")).strip()
        if service == "Not confirmed":
            service = extract_service_from_text(text) or ""
        deadline = str(extracted_entities.get("deadline", "Not confirmed")).strip()
        risk_type = str(extracted_entities.get("risk_type", "UNKNOWN")).strip()
        risk_reason = str(extracted_entities.get("risk_reason", "Not confirmed")).strip()
        category = "normal_coordination"
        signal_type = "routine_update"
        partner_candidate_only = is_partner_candidate_only_message(text)

        try:
            result = nlp_detector.classify_message(text)
        except Exception:
            print("NLP classification failed")
            result = None

        if result:
            service_hint = str(result.get("service_hint", "Not confirmed")).strip()
            location_hint = str(result.get("location_hint", "Not confirmed")).strip()
            deadline_hint = str(result.get("deadline_hint", "Not confirmed")).strip()
            result_locations = [str(item).strip() for item in (result.get("locations") or []) if str(item).strip()]
            category = str(result.get("category", "normal_coordination")).strip() or "normal_coordination"
            signal_type = str(result.get("signal_type", "routine_update")).strip() or "routine_update"

            if (not location or location == "Not confirmed") and location_hint != "Not confirmed":
                location = location_hint
            if (not location or location == "Not confirmed") and result_locations:
                location = result_locations[0]
            if (not service or service == "Not confirmed") and service_hint != "Not confirmed":
                service = service_hint
            if (not deadline or deadline == "Not confirmed") and deadline_hint != "Not confirmed":
                deadline = deadline_hint

            if service_hint == "Not confirmed" and service and service != "Not confirmed":
                service_hint = service
            if location_hint == "Not confirmed" and location and location != "Not confirmed":
                location_hint = location
            if deadline_hint == "Not confirmed" and deadline and deadline != "Not confirmed":
                deadline_hint = deadline

            if (not risk_type or risk_type == "UNKNOWN") and str(result.get("risk_type", "")).strip():
                risk_type = str(result.get("risk_type", "UNKNOWN")).strip()
            if (
                (not risk_reason or risk_reason == "Not confirmed")
                and risk_type
                and risk_type != "UNKNOWN"
            ):
                risk_reason = risk_type.replace("_", " ").title()
        else:
            service_hint = service or "Not confirmed"
            location_hint = location or "Not confirmed"
            deadline_hint = deadline or "Not confirmed"

        if result and partner_candidate_only:
            result["risk_label"] = 0
            result["risk_score"] = 0.0
            result["should_store"] = False
            result["autopilot_single_message_trigger"] = False
            result["risk_type"] = "UNKNOWN"
            category = "normal_coordination"
            signal_type = "partner_candidate"
            print("NLP risk suppressed because message is a partner candidate suggestion")

        if result and result.get("should_store"):
            if not location:
                signal_match = autopilot_engine.extract_location_and_signal(text)
                location = signal_match.get("location")
            if location and not service:
                existing_case = database.get_case_by_location(location)
                existing_service = str((existing_case or {}).get("service", "")).strip()
                if existing_service:
                    service = existing_service

            signal_location = location or "Not confirmed"
            signal_service = service or "Not confirmed"
            signal_saved = False
            if signal_location:
                signal_channel = slack_refs.lookup_channel_name(client, channel)
                if database.has_recent_duplicate_signal(
                    location=signal_location,
                    service=signal_service,
                    channel=signal_channel,
                    text=text,
                    hours=24,
                ):
                    print("NLP duplicate signal skipped")
                else:
                    database.save_signal(
                        location=signal_location,
                        service=signal_service,
                        deadline=deadline,
                        risk_type=risk_type,
                        risk_reason=risk_reason,
                        channel=signal_channel,
                        text=text,
                        timestamp=timestamp,
                        user=user_id,
                        split="runtime",
                        category=category,
                        signal_type=signal_type,
                        service_hint=service_hint,
                        location_hint=location_hint,
                        deadline_hint=deadline_hint,
                        risk_score=float(result.get("risk_score", 0.0) or 0.0),
                        crisis_score=float(result.get("crisis_score", 0.0) or 0.0),
                        should_store=bool(result.get("should_store")),
                        autopilot_trigger=bool(result.get("autopilot_single_message_trigger")),
                        risk_label=int(result.get("risk_label", 0) or 0),
                        crisis_label=int(result.get("crisis_label", 0) or 0),
                    )
                    signal_saved = True
                    print("NLP signal stored")

                if signal_saved and location and service and location != "Not confirmed" and service != "Not confirmed":
                    evaluation = autopilot_engine.evaluate_location_service_from_db(location, service)
                    print("Autopilot evaluated DB signals")

                    if evaluation.get("crisis_signal_count", 0) >= 1 and evaluation.get("risk_signal_count", 0) == 0:
                        print("Crisis context stored only")
                    elif evaluation.get("can_post_alert"):
                        post_autopilot_alert(
                            client,
                            channel,
                            location,
                            service,
                            evaluation,
                        )
                        autopilot_engine.set_alert_active(
                            location,
                            service,
                            evaluation.get("risk_type"),
                            reason=str(evaluation.get("trigger_reason", "")).strip(),
                        )
                        autopilot_engine.mark_alert_sent(location, service)
                        print("Autopilot triggered from DB")
                    elif evaluation.get("should_trigger"):
                        print(f"Autopilot suppressed alert: {evaluation.get('suppression_reason', 'unknown')}")
                elif not signal_saved:
                    print("Autopilot skipped duplicate signal")
                else:
                    print("Stored evidence with missing service/location; autopilot alert deferred.")
            else:
                detector_health = nlp_detector.health_check()
                if (
                    str(detector_health.get("pipeline", "")).strip() == "hosted_remote"
                    or (
                        str(os.getenv("CONTINUITY_USE_HOSTED_NLP", "0")).strip().lower() in {"1", "true", "yes", "on"}
                        and not bool(detector_health.get("model_loaded"))
                    )
                ):
                    print("NLP did not trigger risk. Hosted NLP returned no usable result; check hosted endpoint logs.")
                else:
                    print("NLP ignored non-risk message")
        elif result:
            detector_health = nlp_detector.health_check()
            if (
                str(detector_health.get("pipeline", "")).strip() == "hosted_remote"
                or (
                    str(os.getenv("CONTINUITY_USE_HOSTED_NLP", "0")).strip().lower() in {"1", "true", "yes", "on"}
                    and not bool(detector_health.get("model_loaded"))
                )
            ):
                print("NLP did not trigger risk. Hosted NLP returned no usable result; check hosted endpoint logs.")
            else:
                print("NLP ignored non-risk message")

        if not partner_candidate_detector.has_partner_suggestion_trigger(text):
            print("Partner candidate detector skipped: no partner-support trigger")
            return

        known_locations = get_runtime_known_locations()
        partner_directory = load_partners()
        known_services = []
        for partner in partner_directory:
            known_services.extend(partner.get("services_supported", []))
        approved_partner_names = [
            partner.get("name", "")
            for partner in partner_directory
            if str(partner.get("approval_status", "")).strip().upper() == "APPROVED"
        ]
        candidate = partner_candidate_detector.detect_partner_candidate(
            text,
            known_locations=known_locations,
            known_services=known_services,
            approved_partner_names=approved_partner_names,
            has_pending_duplicate=False,
        )
        if not candidate:
            print("Partner candidate detector skipped: no reviewable candidate")
            return

        duplicate_candidate = database.get_pending_partner_candidate(
            partner_name=candidate.get("candidate_name", ""),
            service_hint=candidate.get("service_hint", ""),
            location_hint=candidate.get("location_hint", ""),
        )
        if duplicate_candidate:
            print("Partner candidate detector skipped: duplicate pending candidate")
            return

        saved_candidate = database.save_partner_candidate(
            partner_name=candidate.get("candidate_name", ""),
            service_hint=candidate.get("service_hint", ""),
            location_hint=candidate.get("location_hint", ""),
            source_channel_id=channel,
            source_user_id=user_id,
            source_text=text,
            confidence=float(candidate.get("confidence", 0.0) or 0.0),
            reason=candidate.get("reason", ""),
            status="PENDING_REVIEW",
        )
        review_channel = get_approval_channel_id() or channel
        source_channel_name = slack_refs.lookup_channel_name(client, channel)
        candidate_review_payload = {**saved_candidate, **candidate}
        print(f"Partner candidate detected: {candidate.get('candidate_name', 'unknown')}")
        review_result = safe_slack_call(
            client.chat_postMessage,
            channel=review_channel,
            text="Possible partner found",
            blocks=build_partner_candidate_review_blocks(candidate_review_payload, source_channel_name),
        )
        if review_result.get("ok"):
            print("Partner candidate review posted")
            return
        print(f"Partner candidate review post failed: {review_result.get('error', 'unknown_error')}")
        if review_channel != channel:
            fallback_result = safe_slack_call(
                client.chat_postMessage,
                channel=channel,
                text=(
                    "Possible partner found, but I could not post it to the approval channel. "
                    "Invite the app to the approval channel or re-run setup."
                ),
                blocks=build_partner_candidate_review_blocks(candidate_review_payload, source_channel_name),
            )
            if fallback_result.get("ok"):
                print("Partner candidate review posted to source channel fallback")

    @app.view("continuity_create_case_modal")
    def handle_workflow_test_modal_submission(ack, body, client):
        if workflow_step_module is None:
            ack()
            return
        values = body["view"]["state"]["values"]
        location = str(values["location_input"]["value"].get("value") or "").strip()
        service_type = str(values["service_type_input"]["value"].get("value") or "").strip()
        urgency_level = (
            values["urgency_level_input"]["value"]
            .get("selected_option", {})
            .get("value", "")
        )
        errors = {}
        if not location:
            errors["location_input"] = "Enter a location before creating the case."
        if not service_type:
            errors["service_type_input"] = "Enter the affected service before creating the case."
        if not urgency_level:
            errors["urgency_level_input"] = "Choose an urgency level before creating the case."
        if errors:
            ack(response_action="errors", errors=errors)
            return
        ack()
        case_data = workflow_step_module.create_case_from_workflow_inputs(location, service_type, urgency_level)
        CASES[case_data["location"]] = case_data
        set_active_case_location(case_data["location"])
        channel_id = body.get("view", {}).get("private_metadata") or body.get("user", {}).get("id")
        if channel_id:
            client.chat_postMessage(
                channel=channel_id,
                text="Continuity created a case.",
                blocks=workflow_step_module.build_workflow_confirmation_blocks(case_data),
            )
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.view(partner_registration.REGISTRATION_CALLBACK_ID)
    def handle_partner_registration_submission(ack, body, client):
        values = body["view"]["state"]["values"]
        metadata = partner_registration.decode_metadata(body.get("view", {}).get("private_metadata"))
        source_channel_id = str(metadata.get("source_channel_id", "")).strip()

        partner_name = str(values["partner_name_input"]["value"].get("value") or "").strip()
        services_supported = split_csv_values(str(values["services_supported_input"]["value"].get("value") or ""))
        coverage_locations = split_csv_values(str(values["locations_covered_input"]["value"].get("value") or ""))
        capacity_status = values["capacity_status_input"]["value"].get("selected_option", {}).get("value", "UNKNOWN")
        route_value = str(values["route_value_input"]["value"].get("value") or "").strip()
        constraints = split_csv_values(str(values["constraints_input"]["value"].get("value") or ""))
        resolved_notification_channel = ""
        slack_user_id = ""

        if route_value:
            slack_user_id = resolve_slack_user_id(client, route_value)
        errors = {}
        if not partner_name:
            errors["partner_name_input"] = "Enter the partner name."
        if not services_supported:
            errors["services_supported_input"] = "List at least one supported service."
        if not coverage_locations:
            errors["locations_covered_input"] = "List at least one covered location."
        if not route_value:
            errors["route_value_input"] = "Enter the selected route."
        elif not slack_user_id:
            errors["route_value_input"] = "Enter a valid Slack user mention or Slack user ID."
        if errors:
            ack(response_action="errors", errors=errors)
            return

        partner_record = build_partner_registration_record(
            name=partner_name,
            services_supported=services_supported,
            coverage_locations=coverage_locations,
            capacity_status=capacity_status,
            notification_channel=resolved_notification_channel or "",
            slack_user_id=slack_user_id or "",
            constraints=constraints,
        )
        saved_partner = register_partner(partner_record)

        ack(response_action="clear")

        submitter_channel = source_channel_id or body.get("user", {}).get("id", "")
        if submitter_channel:
            safe_slack_call(
                client.chat_postMessage,
                channel=submitter_channel,
                text="Partner registration received. A coordinator will review it before it can receive handoff requests.",
            )

        configured_review_channel = get_approval_channel_id()
        review_channel = configured_review_channel or source_channel_id or body.get("user", {}).get("id", "")
        if review_channel:
            review_result = safe_slack_call(
                client.chat_postMessage,
                channel=review_channel,
                text=(
                    "Partner review needed"
                    if configured_review_channel
                    else "Partner review needed. Approval channel is not configured."
                ),
                blocks=partner_registration.build_partner_review_blocks(saved_partner),
            )
            if not review_result.get("ok") and configured_review_channel:
                fallback_channel = source_channel_id or body.get("user", {}).get("id", "")
                if fallback_channel and fallback_channel != configured_review_channel:
                    safe_slack_call(
                        client.chat_postMessage,
                        channel=fallback_channel,
                        text=(
                            "Partner registration was saved, but I could not post the review card "
                            "to the approval channel. Invite the app to that channel, then run "
                            "`/continuity partner-review`."
                        ),
                        blocks=partner_registration.build_partner_review_blocks(saved_partner),
                    )

    @app.view("onboarding_welcome")
    @app.view(onboarding.WELCOME_CALLBACK_ID)
    def handle_onboarding_welcome(ack, body):
        values = body["view"]["state"]["values"]
        organization_name = values["organization_name_input"]["value"].get("value", "").strip()
        if not organization_name:
            ack(
                response_action="errors",
                errors={
                    "organization_name_input": "Please enter your organization name before continuing.",
                },
            )
            return
        metadata = onboarding.decode_metadata(body.get("view", {}).get("private_metadata"))
        metadata["organization_name"] = organization_name
        ack(response_action="update", view=onboarding.build_channels_modal(metadata))

    @app.view("onboarding_channels")
    @app.view(onboarding.CHANNELS_CALLBACK_ID)
    def handle_onboarding_channels(ack, body, client):
        metadata = onboarding.decode_metadata(body.get("view", {}).get("private_metadata"))
        values = body["view"]["state"]["values"]
        selected_channels = values["monitoring_channels_input"]["value"].get("selected_channels", [])
        if not selected_channels:
            ack(
                response_action="errors",
                errors={
                    "monitoring_channels_input": "Choose at least one channel to monitor before continuing.",
                },
            )
            return

        current_channels = {channel["channel_id"] for channel in database.get_monitored_channels()}
        selected_channel_records = []
        for channel_id in selected_channels:
            channel_name = slack_refs.lookup_channel_name(client, channel_id)
            selected_channel_records.append({"channel_id": channel_id, "channel_name": channel_name})
            database.add_monitored_channel(channel_id, channel_name, body.get("user", {}).get("id", "unknown"))

        for existing_channel_id in current_channels - set(selected_channels):
            database.remove_monitored_channel(existing_channel_id)

        metadata["monitored_channels"] = selected_channel_records
        ack(response_action="update", view=onboarding.build_digest_modal(metadata))

    @app.view("onboarding_digest")
    @app.view(onboarding.DIGEST_CALLBACK_ID)
    def handle_onboarding_digest(ack, body, client):
        metadata = onboarding.decode_metadata(body.get("view", {}).get("private_metadata"))
        values = body["view"]["state"]["values"]
        digest_channel_id = values["digest_channel_input"]["value"].get("selected_conversation", "")
        approval_channel_id = values["approval_channel_input"]["value"].get("selected_conversation", "")
        escalation_channel_id = values["escalation_channel_input"]["value"].get("selected_conversation", "")
        digest_time = values["digest_time_input"]["value"].get("value", "08:00").strip() or "08:00"
        errors = {}
        if not digest_channel_id:
            errors["digest_channel_input"] = "Choose a channel for the daily briefing."
        if not approval_channel_id:
            errors["approval_channel_input"] = "Choose a channel for approvals."
        if not escalation_channel_id:
            errors["escalation_channel_input"] = "Choose a channel for escalations."
        if not re.fullmatch(r"\d{2}:\d{2}", digest_time):
            errors["digest_time_input"] = "Use HH:MM format, for example 08:00."
        if errors:
            ack(response_action="errors", errors=errors)
            return
        metadata["digest_channel_id"] = digest_channel_id
        metadata["digest_channel_name"] = slack_refs.lookup_channel_name(client, digest_channel_id)
        metadata["digest_time"] = digest_time
        metadata["approval_channel_id"] = approval_channel_id
        metadata["approval_channel_name"] = slack_refs.lookup_channel_name(client, approval_channel_id)
        metadata["escalation_channel_id"] = escalation_channel_id
        metadata["escalation_channel_name"] = slack_refs.lookup_channel_name(client, escalation_channel_id)
        ack(response_action="update", view=onboarding.build_partners_modal(metadata))

    @app.view("onboarding_partners")
    @app.view(onboarding.PARTNERS_CALLBACK_ID)
    def handle_onboarding_partners(ack, body, client):
        ack()
        metadata = onboarding.decode_metadata(body.get("view", {}).get("private_metadata"))
        organization_name = metadata.get("organization_name", "")
        monitored_channels = metadata.get("monitored_channels", [])
        digest_channel_id = metadata.get("digest_channel_id", "")
        digest_channel_name = metadata.get("digest_channel_name", "") or slack_refs.lookup_channel_name(client, digest_channel_id)
        digest_time = metadata.get("digest_time", "08:00") or "08:00"
        approval_channel_id = metadata.get("approval_channel_id", "")
        approval_channel_name = metadata.get("approval_channel_name", "") or slack_refs.lookup_channel_name(client, approval_channel_id)
        escalation_channel_id = metadata.get("escalation_channel_id", "")
        escalation_channel_name = metadata.get("escalation_channel_name", "") or slack_refs.lookup_channel_name(client, escalation_channel_id)

        database.save_setting("organization_name", organization_name)
        database.save_setting("digest_channel_id", digest_channel_id)
        database.save_setting("digest_channel_name", digest_channel_name)
        database.save_setting("digest_time", digest_time)
        database.save_setting("approval_channel_id", approval_channel_id)
        database.save_setting("escalation_channel_id", escalation_channel_id)

        configure_daily_digest_scheduler(client)

        source_channel_id = metadata.get("source_channel_id") or body.get("user", {}).get("id")
        if source_channel_id:
            result = safe_slack_call(
                client.chat_postMessage,
                channel=source_channel_id,
                text="Continuity setup complete.",
                blocks=onboarding.build_setup_complete_card(
                    organization_name,
                    monitored_channels,
                    digest_channel_name,
                    digest_time,
                    approval_channel_name,
                    escalation_channel_name,
                ),
            )
            if not result.get("ok") and result.get("error") == "not_in_channel":
                safe_slack_call(
                    client.chat_postMessage,
                    channel=body.get("user", {}).get("id"),
                    text=(
                        "Continuity setup is saved. I could not post the setup card in the source channel "
                        "because the app is not a member there. Invite the app to the channel to post cards there."
                    ),
                )
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.view(SERVICE_RESUMED_MODAL_CALLBACK)
    def handle_service_resumed_confirmation(ack, body, client):
        location = str(json.loads(body.get("view", {}).get("private_metadata") or "{}").get("location", "")).strip()
        if location:
            set_active_case_location(location)
        active_case = get_active_case_state() or get_active_risk_data()
        actor_id = body.get("user", {}).get("id")
        if not (
            permissions.has_any_role(actor_id, {permissions.APPROVER})
            or can_user_act_for_partner(actor_id, active_case)
        ):
            ack()
            safe_slack_call(
                client.chat_postMessage,
                channel=actor_id,
                text="You do not have permission to confirm service resumed for this case.",
            )
            return
        values = body["view"]["state"]["values"]
        metadata = json.loads(body.get("view", {}).get("private_metadata") or "{}")
        location = str(metadata.get("location", "")).strip()
        source_channel_id = str(metadata.get("source_channel_id", "")).strip()
        source_message_ts = str(metadata.get("source_message_ts", "")).strip()
        proof_type = (
            values.get("proof_type_input", {})
            .get("value", {})
            .get("selected_option", {})
            .get("value", "")
        )
        proof_note = str(values.get("proof_note_input", {}).get("value", {}).get("value") or "").strip()
        proof_time = str(values.get("proof_time_input", {}).get("value", {}).get("value") or "").strip()
        if not proof_type or not proof_note:
            ack(
                response_action="errors",
                errors={"proof_note_input": "Please provide the proof type and a short note before confirming service resumed."},
            )
            return
        ack(response_action="clear")
        if location:
            set_active_case_location(location)
        updated_case = post_mark_covered_message(
            None,
            proof_type=proof_type,
            proof_note=proof_note,
            proof_time=proof_time,
            actor=body.get("user", {}).get("id", "approver"),
        )
        if not updated_case:
            return
        receipt_blocks = build_service_covered_receipt_blocks(updated_case)
        updated_original_message = False
        if source_channel_id and source_message_ts:
            update_result = safe_slack_call(
                client.chat_update,
                channel=source_channel_id,
                ts=source_message_ts,
                text=f"{updated_case.get('service', 'Service')} in {updated_case.get('location', 'Unknown')} is now covered.",
                blocks=receipt_blocks,
            )
            updated_original_message = bool(update_result.get("ok"))

        destination_channel = (
            source_channel_id
            or str(updated_case.get("coordinator_channel_id") or "").strip()
            or body.get("user", {}).get("id", "")
        )
        if destination_channel and not updated_original_message:
            safe_slack_call(
                client.chat_postMessage,
                channel=destination_channel,
                text=f"{updated_case.get('service', 'Service')} in {updated_case.get('location', 'Unknown')} is now covered.",
                blocks=receipt_blocks,
            )
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("view_current_risk")
    def handle_view_current_risk(ack, respond, body, client):
        ack()
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        show_action_loading(
            client,
            body,
            "Loading current risk",
            "Refreshing the latest case view.",
        )
        post_view_current_risk_message(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("find_replacement")
    def handle_find_replacement(ack, respond, body, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.COORDINATOR, permissions.APPROVER}, respond):
            return
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        update_interactive_message(
            client,
            body,
            text="Finding replacement provider",
            blocks=build_loading_blocks(
                "Finding replacement provider",
                "Reviewing approved providers, service fit, and route availability. Please wait...",
            ),
        )
        post_replacement_message(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("escalate")
    def handle_escalate(ack, respond, body, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.COORDINATOR, permissions.APPROVER}, respond):
            return
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        try:
            show_action_loading(
                client,
                body,
                "Escalating case",
                f"Preparing escalation for {action_location or 'this case'}.",
            )
            post_escalate_message(respond, client, get_channel_id_from_body(body))
        except Exception:
            safe_case_update_error(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("mark_not_critical")
    def handle_mark_not_critical(ack, respond, body, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.COORDINATOR, permissions.APPROVER}, respond):
            return
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        try:
            show_action_loading(
                client,
                body,
                "Closing case",
                f"Recording closure for {action_location or 'this case'}.",
            )
            post_mark_not_critical_message(respond)
        except Exception:
            safe_case_update_error(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("generate_handoff")
    def handle_generate_handoff(ack, respond, body, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.COORDINATOR, permissions.APPROVER}, respond):
            return
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        try:
            update_interactive_message(
                client,
                body,
                text="Preparing handoff",
                blocks=build_loading_blocks(
                    "Preparing handoff",
                    "Collecting current case details, provider context, and approval brief. Please wait...",
                ),
            )
            post_handoff_message(respond)
        except Exception:
            safe_case_update_error(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("request_handoff_approval")
    def handle_request_handoff_approval(ack, respond, body, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.COORDINATOR, permissions.APPROVER}, respond):
            return
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        try:
            show_action_loading(
                client,
                body,
                "Requesting approval",
                f"Sending the handoff approval request for {action_location or 'this case'}.",
            )
            post_request_handoff_approval_message(
                respond,
                client,
                get_channel_id_from_body(body),
                body.get("user", {}).get("id", ""),
            )
        except Exception:
            safe_case_update_error(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("approve_handoff")
    def handle_approve_handoff(ack, respond, body, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.APPROVER}, respond):
            return
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        try:
            show_action_loading(
                client,
                body,
                "Approving handoff",
                f"Recording approval for {action_location or 'this case'}.",
            )
            post_approve_handoff_message(respond, body.get("user", {}).get("id", ""))
        except Exception:
            safe_case_update_error(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("send_to_partner")
    def handle_send_to_partner(ack, respond, body, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.APPROVER}, respond):
            return
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        try:
            show_action_loading(
                client,
                body,
                "Sending to partner",
                "Opening the partner route and delivering the handoff request.",
            )
            post_send_to_partner_message(respond, client, get_channel_id_from_body(body))
        except Exception:
            safe_case_update_error(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("view_handoff_guide")
    def handle_view_handoff_guide(ack, respond, body, client):
        ack()
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        show_action_loading(
            client,
            body,
            "Preparing handoff guide",
            "Collecting recent risk context, rules, and contacts.",
        )
        active_risk_data = enrich_case_with_recent_evidence(get_active_risk_data())
        best_partner, tool_result = select_partner_for_case(active_risk_data)
        continuity_guide = str(active_risk_data.get("continuity_guide", "")).strip()
        handoff_brief = str(active_risk_data.get("handoff_brief", "")).strip()
        if not continuity_guide:
            continuity_guide = build_structured_handoff_guide_text(active_risk_data, best_partner)
            active_risk_data["continuity_guide"] = continuity_guide
        if not handoff_brief:
            handoff_brief = build_simple_handoff_brief(active_risk_data, best_partner)
            active_risk_data["handoff_brief"] = handoff_brief
        case_state = get_or_create_case(
            active_risk_data.get("location", RISK_LOCATION),
            {
                "evidence": active_risk_data.get("evidence", []),
                "continuity_guide": continuity_guide,
                "handoff_brief": handoff_brief,
            },
        )
        save_case_state(case_state)
        respond(
            response_type="in_channel",
            text="Handoff Guide",
            blocks=build_handoff_guide_blocks(active_risk_data, continuity_guide),
        )
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("view_partner_responsibilities")
    def handle_view_partner_responsibilities(ack, respond, body, client):
        ack()
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        show_action_loading(
            client,
            body,
            "Preparing partner responsibilities",
            "Loading the partner-facing checklist for this case.",
        )
        active_risk_data = get_active_risk_data()
        respond(
            response_type="in_channel",
            text="Partner Responsibilities",
            blocks=build_partner_responsibilities_blocks(active_risk_data),
        )
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("back_to_partner_request")
    def handle_back_to_partner_request(ack, respond, body, client):
        ack()
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        show_action_loading(
            client,
            body,
            "Restoring partner request",
            "Rebuilding the current handoff request card.",
        )
        active_risk_data = enrich_case_with_recent_evidence(get_active_risk_data())
        best_partner, tool_result = select_partner_for_case(active_risk_data)
        partner_name = best_partner.get("name", "Selected partner") if best_partner else str(active_risk_data.get("replacement_partner") or "Selected partner")
        partner_directory_entry = get_partner_directory_entry(partner_name)
        partner_contact_channel = (
            (partner_directory_entry or {}).get("notification_channel")
            or (best_partner or {}).get("contact_channel")
            or str(active_risk_data.get("partner_contact_channel") or "")
        )
        partner_slack_user_id = str((partner_directory_entry or {}).get("slack_user_id", "")).strip()
        continuity_guide = str(active_risk_data.get("continuity_guide", "")).strip()
        if not continuity_guide:
            continuity_guide = build_structured_handoff_guide_text(active_risk_data, best_partner)
            active_risk_data["continuity_guide"] = continuity_guide
            case_state = get_or_create_case(
                active_risk_data.get("location", RISK_LOCATION),
                {
                    "evidence": active_risk_data.get("evidence", []),
                    "continuity_guide": continuity_guide,
                },
            )
            save_case_state(case_state)
        respond(
            response_type="in_channel",
            text="Partner Handoff Request",
            blocks=build_partner_handoff_request_blocks(
                active_risk_data,
                partner_name,
                partner_contact_channel,
                continuity_guide,
                partner_slack_user_id,
            ),
        )
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("partner_accept_handoff")
    def handle_partner_accept_handoff(ack, respond, body, client):
        ack()
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        if not can_user_act_for_partner(body.get("user", {}).get("id"), get_active_case_state() or get_active_risk_data()):
            respond(
                response_type="ephemeral",
                text="You do not have permission to respond for this partner.",
            )
            return
        try:
            show_action_loading(
                client,
                body,
                "Recording partner acceptance",
                "Updating the case and notifying the coordinator.",
            )
            post_partner_accept_message(respond, client)
        except Exception:
            safe_case_update_error(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("partner_need_more_info")
    def handle_partner_need_more_info(ack, respond, body, client):
        ack()
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        if not can_user_act_for_partner(body.get("user", {}).get("id"), get_active_case_state() or get_active_risk_data()):
            respond(
                response_type="ephemeral",
                text="You do not have permission to respond for this partner.",
            )
            return
        try:
            show_action_loading(
                client,
                body,
                "Recording partner response",
                "Sending the request for more information to the coordinator.",
            )
            post_partner_need_more_info_message(respond, client)
        except Exception:
            safe_case_update_error(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("partner_decline_handoff")
    def handle_partner_decline_handoff(ack, respond, body, client):
        ack()
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        if not can_user_act_for_partner(body.get("user", {}).get("id"), get_active_case_state() or get_active_risk_data()):
            respond(
                response_type="ephemeral",
                text="You do not have permission to respond for this partner.",
            )
            return
        try:
            show_action_loading(
                client,
                body,
                "Recording partner decline",
                "Updating the case and preparing escalation follow-up.",
            )
            post_partner_decline_message(respond, client, get_channel_id_from_body(body))
        except Exception:
            safe_case_update_error(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("mark_covered")
    def handle_mark_covered(ack, respond, body, client):
        ack()
        action_location = get_location_from_action_body(body)
        if action_location:
            set_active_case_location(action_location)
        active_case = get_active_case_state() or get_active_risk_data()
        actor_id = body.get("user", {}).get("id")
        if not (
            permissions.has_any_role(actor_id, {permissions.APPROVER})
            or can_user_act_for_partner(actor_id, active_case)
        ):
            respond(response_type="ephemeral", text="You do not have permission to perform this action.")
            return
        active_case = get_active_case_state() or get_active_risk_data()
        if not is_case_ready_to_confirm_covered(active_case):
            not_ready_message(respond)
            return
        if state_machine.normalize_status(active_case.get("status")) == state_machine.PARTNER_ACCEPTED:
            apply_case_transition(
                state_machine.COVERAGE_CONFIRMATION_PENDING,
                actor=body.get("user", {}).get("id", "approver"),
                reason="Waiting for service resumption proof.",
                force=True,
            )
            active_case = get_active_case_state() or active_case
        try:
            source_message_ts = str(
                body.get("container", {}).get("message_ts")
                or body.get("message", {}).get("ts")
                or ""
            ).strip()
            client.views_open(
                trigger_id=body.get("trigger_id"),
                view=build_service_resumed_modal(
                    active_case.get("location", RISK_LOCATION),
                    get_channel_id_from_body(body),
                    source_message_ts,
                ),
            )
        except Exception:
            safe_case_update_error(respond)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("approve_partner_registration")
    def handle_approve_partner_registration(ack, respond, body, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.APPROVER}, respond):
            return
        show_action_loading(
            client,
            body,
            "Approving provider",
            "Updating provider approval status.",
        )
        partner_name = str((body.get("actions") or [{}])[0].get("value", "")).strip()
        existing_partner = get_partner_directory_entry(partner_name)
        if not existing_partner:
            respond(response_type="ephemeral", text="Partner not found.")
            return
        if not is_partner_routable(existing_partner):
            respond(
                response_type="ephemeral",
                text=(
                    "This partner needs a Slack user route before approval.\\n\\n"
                        f"Add one with:\\n`/continuity partner-route-set {partner_name} @username`"
                ),
            )
            return
        updated_partner = update_partner_approval_status(partner_name, "APPROVED", approved_by=body.get("user", {}).get("id", ""))
        if not updated_partner:
            respond(response_type="ephemeral", text="Partner not found.")
            return
        update_interactive_message(
            client,
            body,
            "Partner approved and available for future handoffs.",
            partner_registration.build_partner_review_blocks(updated_partner, include_actions=True),
        )
        respond(response_type="in_channel", text="Partner approved and available for future handoffs.")

    @app.action("deactivate_partner_registration")
    def handle_deactivate_partner_registration(ack, respond, body, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.APPROVER}, respond):
            return
        show_action_loading(
            client,
            body,
            "Deactivating provider",
            "Updating provider availability.",
        )
        partner_name = str((body.get("actions") or [{}])[0].get("value", "")).strip()
        updated_partner = update_partner_approval_status(partner_name, "INACTIVE", approved_by=body.get("user", {}).get("id", ""))
        if not updated_partner:
            respond(response_type="ephemeral", text="Partner not found.")
            return
        update_interactive_message(
            client,
            body,
            "Partner deactivated. It will not receive new handoff requests.",
            partner_registration.build_partner_review_blocks(updated_partner, include_actions=True),
        )
        respond(response_type="in_channel", text="Partner deactivated. It will not receive new handoff requests.")

    @app.action("approve_partner_candidate")
    def handle_approve_partner_candidate(ack, respond, body, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.APPROVER}, respond):
            return
        show_action_loading(
            client,
            body,
            "Approving provider candidate",
            "Saving the candidate and linking it to the provider directory.",
        )

        candidate_id = str((body.get("actions") or [{}])[0].get("value", "")).strip()
        if not candidate_id:
            respond(response_type="ephemeral", text="Candidate not found.")
            return

        candidate = database.get_partner_candidate_by_id(candidate_id)
        if not candidate:
            respond(response_type="ephemeral", text="Candidate not found.")
            return

        partner_name = str(candidate.get("partner_name", "")).strip()
        if not partner_name:
            respond(response_type="ephemeral", text="Candidate is missing a partner name.")
            return

        existing_partner = next(
            (
                partner
                for partner in load_partners()
                if str(partner.get("name", "")).strip().lower() == partner_name.lower()
            ),
            None,
        )

        service_hint = str(candidate.get("service_hint", "")).strip()
        location_hint = str(candidate.get("location_hint", "")).strip()

        if existing_partner:
            merged_services = list(existing_partner.get("services_supported", []) or [])
            merged_locations = list(existing_partner.get("coverage_locations", []) or [])
            if service_hint and service_hint not in merged_services:
                merged_services.append(service_hint)
            if location_hint and location_hint not in merged_locations:
                merged_locations.append(location_hint)
            partner_record = {
                **existing_partner,
                "partner_id": existing_partner.get("partner_id") or partner_name.lower().replace(" ", "-"),
                "name": partner_name,
                "approval_status": existing_partner.get("approval_status", "PENDING_REVIEW"),
                "services_supported": merged_services,
                "coverage_locations": merged_locations,
                "capacity_status": existing_partner.get("capacity_status", "UNKNOWN"),
                "current_load": existing_partner.get("current_load", 0),
                "max_load": existing_partner.get("max_load", 3),
                "notification_channel": existing_partner.get("notification_channel", ""),
                "slack_user_id": existing_partner.get("slack_user_id", ""),
                "constraints": existing_partner.get("constraints", []),
                "last_response_status": existing_partner.get("last_response_status", "NONE"),
                "last_response_at": existing_partner.get("last_response_at", ""),
                "approved_by": existing_partner.get("approved_by", ""),
                "approved_at": existing_partner.get("approved_at", ""),
                "score_weights": existing_partner.get("score_weights", {}),
            }
        else:
            partner_record = build_partner_registration_record(
                name=partner_name,
                services_supported=[service_hint] if service_hint else [],
                coverage_locations=[location_hint] if location_hint else [],
                capacity_status="UNKNOWN",
                notification_channel="",
                slack_user_id="",
                constraints=[],
            )

        saved_partner = register_partner(partner_record)
        database.update_partner_candidate_status(
            candidate_id,
            "APPROVED",
            reviewed_by=body.get("user", {}).get("id", ""),
            linked_partner_id=str(saved_partner.get("partner_id", "")).strip(),
        )
        if existing_partner:
            respond(response_type="in_channel", text="Candidate linked to the existing partner record.")
            return
        respond(
            response_type="in_channel",
            text="Candidate saved as a pending partner. Add a partner Slack user route, then approve it before live use.",
        )

    @app.action("reject_partner_candidate")
    def handle_reject_partner_candidate(ack, respond, body, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.APPROVER}, respond):
            return
        show_action_loading(
            client,
            body,
            "Rejecting provider candidate",
            "Recording the review decision.",
        )

        candidate_id = str((body.get("actions") or [{}])[0].get("value", "")).strip()
        if not candidate_id:
            respond(response_type="ephemeral", text="Candidate not found.")
            return

        candidate = database.get_partner_candidate_by_id(candidate_id)
        if not candidate:
            respond(response_type="ephemeral", text="Candidate not found.")
            return

        database.update_partner_candidate_status(
            candidate_id,
            "REJECTED",
            reviewed_by=body.get("user", {}).get("id", ""),
        )
        respond(response_type="in_channel", text="Candidate rejected.")

    @app.action("autopilot_investigate")
    def handle_autopilot_investigate(ack, body, respond, client):
        ack()
        action_value = body["actions"][0]["value"]
        location = extract_location_from_action_value(action_value)
        service = extract_service_from_action_value(action_value)
        update_interactive_message(
            client,
            body,
            "Investigating continuity risk...",
            build_loading_blocks(
                "Investigating continuity risk",
                f"Checking recent signals for {service or 'the service'} in {location}. Please wait...",
            ),
        )
        set_active_case_location(location)
        evaluation = autopilot_engine.evaluate_location_service_from_db(location, service)
        risk_data = build_case_for_location(location, evaluation.get("evidence", []))

        if not risk_data:
            if not update_interactive_message(client, body, f"No risk data could be built for {location}."):
                respond(text=f"No risk data could be built for {location}.")
            return

        if not update_interactive_message(client, body, "Service Continuity Risk", build_risk_card_blocks(risk_data)):
            respond(blocks=build_risk_card_blocks(risk_data), text="Service Continuity Risk")
        autopilot_engine.clear_location_service(location, service)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("autopilot_ignore")
    def handle_autopilot_ignore(ack, body, respond, client):
        ack()
        action_value = body["actions"][0]["value"]
        location = extract_location_from_action_value(action_value)
        service = extract_service_from_action_value(action_value)
        autopilot_engine.clear_location_service(location, service)
        respond(
            response_type="in_channel",
            text=f"Autopilot alert ignored for {location}.",
        )
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("snooze_alert_24h")
    def handle_snooze_alert_24h(ack, body, respond, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.COORDINATOR, permissions.APPROVER}, respond):
            return
        location = get_location_from_action_body(body) or ""
        service = get_service_from_action_body(body)
        risk_type = get_risk_type_from_action_body(body) or "service_continuity_risk"
        autopilot_engine.snooze_alert(
            location,
            service,
            risk_type,
            hours=24,
            user_id=body.get("user", {}).get("id", ""),
            reason="Alert snoozed for 24 hours.",
        )
        database.mark_signals_used(location, service)
        autopilot_engine.clear_location_service(location, service)
        blocks = build_alert_control_response_blocks("Snoozed for 24 hours", location, service, risk_type)
        if not update_interactive_message(client, body, "This alert is snoozed for 24 hours.", blocks):
            respond(text="This alert is snoozed for 24 hours.", blocks=blocks)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("mark_alert_not_risk")
    def handle_mark_alert_not_risk(ack, body, respond, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.COORDINATOR, permissions.APPROVER}, respond):
            return
        location = get_location_from_action_body(body) or ""
        service = get_service_from_action_body(body)
        risk_type = get_risk_type_from_action_body(body) or "service_continuity_risk"
        autopilot_engine.mark_alert_not_risk_control(
            location,
            service,
            risk_type,
            user_id=body.get("user", {}).get("id", ""),
            reason="Alert marked as not risk.",
        )
        database.mark_signals_used(location, service)
        case_state = database.get_case_by_location(location)
        if case_state:
            try:
                database.update_case_status(
                    case_state["id"],
                    state_machine.CLOSED,
                    actor=body.get("user", {}).get("id", "user"),
                    reason="Alert marked as not risk.",
                    force=True,
                )
            except Exception:
                pass
        autopilot_engine.clear_location_service(location, service)
        blocks = build_alert_control_response_blocks("Marked not risk", location, service, risk_type)
        if not update_interactive_message(
            client,
            body,
            "This alert was marked as not risk. Continuity will suppress similar alerts unless stronger evidence appears.",
            blocks,
        ):
            respond(
                text="This alert was marked as not risk. Continuity will suppress similar alerts unless stronger evidence appears.",
                blocks=blocks,
            )
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("reactivate_alert")
    def handle_reactivate_alert(ack, body, respond, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.COORDINATOR, permissions.APPROVER}, respond):
            return
        location = get_location_from_action_body(body) or ""
        service = get_service_from_action_body(body)
        risk_type = get_risk_type_from_action_body(body) or "service_continuity_risk"
        autopilot_engine.reactivate_alert_control(
            location,
            service,
            risk_type,
            user_id=body.get("user", {}).get("id", ""),
        )
        if not update_interactive_message(client, body, "This alert is active again."):
            respond(text="This alert is active again.")
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("approve_escalation")
    def handle_approve_escalation(ack, body, respond, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.APPROVER}, respond):
            return
        location = extract_location_from_action_value((body.get("actions") or [{}])[0].get("value", ""))
        if location:
            set_active_case_location(location)
        active_case = get_active_case_state() or get_active_risk_data()
        apply_case_transition(
            state_machine.ESCALATED,
            actor=body.get("user", {}).get("id", "coordinator"),
            reason="Escalation approved in the approval channel.",
            force=True,
        )
        reviewed_case = get_active_case_state() or active_case
        escalation_channel_id = escalation_router.get_escalation_channel()
        if client and escalation_channel_id:
            safe_slack_call(
                client.chat_postMessage,
                channel=escalation_channel_id,
                text="Escalated continuity case",
                blocks=escalation_router.build_escalation_summary_blocks(reviewed_case),
            )
        blocks = [
            build_header_block("Escalation approved"),
            build_text_section("Status", f"{display_service_name(reviewed_case.get('service'))} in {display_location_name(reviewed_case.get('location'))}"),
            build_text_section("Next", "Escalation approved here. A simple case summary has been sent to the escalation channel for active coordination."),
            build_footer_context(reviewed_case.get("id")),
        ]
        if not update_interactive_message(client, body, "Escalation approved.", blocks):
            respond(response_type="in_channel", text="Escalation approved.", blocks=blocks)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("deny_escalation")
    def handle_deny_escalation(ack, body, respond, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.APPROVER}, respond):
            return
        location = extract_location_from_action_value((body.get("actions") or [{}])[0].get("value", ""))
        if location:
            set_active_case_location(location)
        active_case = get_active_case_state() or get_active_risk_data()
        apply_case_transition(
            state_machine.INVESTIGATING,
            actor=body.get("user", {}).get("id", "coordinator"),
            reason="Escalation denied in the approval channel.",
            force=True,
        )
        updated_case = get_active_case_state() or active_case
        blocks = build_risk_card_blocks(updated_case)
        if not update_interactive_message(client, body, "Escalation denied. Case returned to investigation.", blocks):
            respond(response_type="in_channel", text="Escalation denied. Case returned to investigation.", blocks=blocks)
        publish_app_home(client, body.get("user", {}).get("id"))

    @app.action("autopilot_escalate")
    def handle_autopilot_escalate(ack, body, respond, client):
        ack()
        if not permissions.require_any_role(body.get("user", {}).get("id"), {permissions.COORDINATOR, permissions.APPROVER}, respond):
            return
        action_value = body["actions"][0]["value"]
        location = extract_location_from_action_value(action_value)
        service = extract_service_from_action_value(action_value)
        update_interactive_message(
            client,
            body,
            "Escalating continuity risk...",
            build_loading_blocks(
                "Escalating continuity risk",
                f"Preparing escalation for {service or 'the service'} in {location}.",
            ),
        )
        set_active_case_location(location)
        evaluation = autopilot_engine.evaluate_location_service_from_db(location, service)
        risk_data = build_case_for_location(location, evaluation.get("evidence", []))

        if not risk_data:
            if not update_interactive_message(client, body, f"No risk data could be built for {location}."):
                respond(text=f"No risk data could be built for {location}.")
            return

        apply_case_transition(state_machine.ESCALATION_REVIEW_PENDING, actor=body.get("user", {}).get("id", "user"), reason="Autopilot escalation requested.", force=True)
        autopilot_engine.clear_location_service(location, service)
        route_escalation_alert(
            client,
            get_channel_id_from_body(body),
            risk_data,
            "Autopilot escalation requested.",
        )
        escalation_blocks = [
            build_header_block("Waiting for escalation approval"),
            build_text_section("Status", f"{service or 'Service'} in {location}"),
            build_text_section("Next", "Open the approval channel or run `/continuity escalations`, then approve or deny this escalation request there."),
        ]
        if not update_interactive_message(client, body, f"{location} is waiting for escalation approval.", escalation_blocks):
            respond(text=f"{location} is waiting for escalation approval.", blocks=escalation_blocks)
        publish_app_home(client, body.get("user", {}).get("id"))

    return app


app = None

if __name__ == "__main__":
    app = build_app()
    handler = SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"])
    handler.start()

