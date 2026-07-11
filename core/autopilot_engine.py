from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import re
from typing import Any

import database
from cards.common import build_fields_section, build_footer_context, build_header_block, build_text_section, format_evidence_lines
from core import crisis_context
from modules import evidence_explainer, privacy
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError


HIGH_URGENCY_KEYWORDS = [
    "critical",
    "emergency",
    "no replacement",
    "last supply",
    "zero stock",
    "evacuation",
]

RISK_KEYWORDS = [
    "funding",
    "ends",
    "deadline",
    "no partner",
    "replacement",
    "stock",
    "closure",
    "stopped",
    "donor funding",
    "no replacement partner",
    "running out",
    "last supply",
]

KNOWN_LOCATIONS: list[str] = []

signals: dict[str, list[dict[str, Any]]] = {}
alert_sent: dict[str, bool] = {}


def _alert_key(location: str, service: str | None = None) -> str:
    return f"{location}::{service or ''}"


def _risk_type_from_evaluation(evaluation: dict[str, Any] | None = None) -> str:
    evaluation = evaluation or {}
    if evaluation.get("urgency") == "critical":
        return "crisis_linked_risk"
    return "service_continuity_risk"


def _control_key(location: str, service: str | None = None, risk_type: str | None = None) -> str:
    return database.build_alert_key(location, service, risk_type or "service_continuity_risk")


def _cooldown_hours() -> int:
    try:
        return max(int(os.getenv("CONTINUITY_ALERT_COOLDOWN_HOURS", "6")), 1)
    except ValueError:
        return 6


def _parse_iso_timestamp(value: str | None) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def resolve_live_channel_name(channel: str) -> str:
    normalized_channel = str(channel or "").strip()
    if not normalized_channel:
        return "unknown"

    if not re.fullmatch(r"[CGD][A-Z0-9]+", normalized_channel):
        return normalized_channel

    token = os.getenv("SLACK_USER_TOKEN") or os.getenv("SLACK_BOT_TOKEN")
    if not token:
        return normalized_channel

    client = WebClient(token=token)
    try:
        response = client.conversations_info(channel=normalized_channel)
        channel_info = response.get("channel", {}) or {}
        resolved_name = str(channel_info.get("name") or "").strip()
        if resolved_name:
            return resolved_name
    except SlackApiError:
        pass
    except Exception:
        pass

    return normalized_channel


def receive_signal(location: str, channel: str, text: str, timestamp: str) -> list[dict[str, Any]]:
    location_signals = signals.setdefault(location, [])
    signal = {
        "channel": resolve_live_channel_name(channel),
        "text": text,
        "timestamp": timestamp,
        "service": "",
        "risk_score": 0.0,
        "crisis_score": 0.0,
        "risk_label": 0,
        "crisis_label": 0,
    }
    location_signals.append(signal)
    database.save_signal(location, "", "", "", "", signal["channel"], text, timestamp)
    return get_signals(location)


def check_threshold(location: str) -> bool:
    location_signals = get_signals(location)
    if len(location_signals) >= 2:
        return True

    for signal in location_signals:
        normalized_text = signal.get("text", "").lower()
        if any(keyword in normalized_text for keyword in HIGH_URGENCY_KEYWORDS):
            return True

    return False


def calculate_signal_confidence(location_signals: list[dict[str, Any]]) -> int:
    signal_count = len(location_signals)
    confidence = min(signal_count * 24, 55)

    urgency_hits = 0
    for signal in location_signals:
        normalized_text = signal.get("text", "").lower()
        urgency_hits += sum(1 for keyword in HIGH_URGENCY_KEYWORDS if keyword in normalized_text)
        urgency_hits += sum(1 for keyword in RISK_KEYWORDS if keyword in normalized_text)

    confidence += min(urgency_hits * 6, 35)
    return max(25, min(confidence, 95))


def _independent_signal_count(evidence: list[dict[str, Any]]) -> int:
    seen = set()
    for signal in evidence:
        key = (
            str(signal.get("channel", "")).strip().lower(),
            str(signal.get("text", "")).strip().lower(),
        )
        seen.add(key)
    return len(seen)


def evaluate_location_service_from_db(location: str, service: str | None = None) -> dict[str, Any]:
    if service:
        raw_signals = database.get_recent_signals_for_location_service(location, service, limit=20)
    else:
        raw_signals = database.get_recent_signals_for_location(location, limit=20)

    evidence = [
        {
            "channel": resolve_live_channel_name(signal.get("channel", "unknown")),
            "text": signal.get("text", ""),
            "timestamp": signal.get("timestamp", ""),
            "reason": "Autopilot live signal",
            "service": signal.get("service", ""),
            "risk_score": float(signal.get("risk_score", 0.0) or 0.0),
            "crisis_score": float(signal.get("crisis_score", 0.0) or 0.0),
            "risk_label": int(signal.get("risk_label", 0) or 0),
            "crisis_label": int(signal.get("crisis_label", 0) or 0),
        }
        for signal in raw_signals
    ]

    risk_signal_count = sum(
        1
        for signal in evidence
        if signal["risk_label"] == 1 or signal["risk_score"] >= 0.70
    )
    crisis_signal_count = sum(
        1
        for signal in evidence
        if signal["crisis_label"] == 1 or signal["crisis_score"] >= 0.70
    )
    max_risk_score = max((signal["risk_score"] for signal in evidence), default=0.0)
    max_crisis_score = max((signal["crisis_score"] for signal in evidence), default=0.0)
    independent_signals = _independent_signal_count(evidence)
    base_threshold = 0.60 if crisis_signal_count >= 1 else 0.70
    risk_confidence = max(
        max_risk_score,
        max_crisis_score if crisis_signal_count >= 1 and risk_signal_count >= 1 else 0.0,
        min(0.95, 0.52 + (independent_signals * 0.12) + (0.10 if crisis_signal_count else 0.0)),
    )

    should_trigger = False
    trigger_reason = "stored_only"
    urgency = "normal"

    if crisis_signal_count >= 1 and risk_signal_count >= 1:
        should_trigger = True
        trigger_reason = "crisis_plus_service_risk"
        urgency = "critical"
    elif max_risk_score >= 0.90:
        should_trigger = True
        trigger_reason = "high_single_risk_score"
        urgency = "high"
    elif risk_signal_count >= 2:
        should_trigger = True
        trigger_reason = "multiple_related_risk_signals"
        urgency = "high"

    if not should_trigger and independent_signals >= 2 and risk_confidence >= base_threshold:
        should_trigger = True
        trigger_reason = "multiple_independent_signals"
        urgency = "high"

    risk_type = _risk_type_from_evaluation({"urgency": urgency})
    alert_key = _control_key(location, service, risk_type)
    control = database.get_alert_control(alert_key)
    suppression_reason = ""
    can_post_alert = should_trigger
    threshold_used = base_threshold

    if should_trigger and risk_confidence < base_threshold and independent_signals < 2:
        can_post_alert = False
        suppression_reason = "below_threshold"

    if control and str(control.get("status", "")).strip().upper() == "NOT_RISK":
        if risk_confidence >= 0.90 or independent_signals >= 3:
            can_post_alert = True
            suppression_reason = ""
        else:
            can_post_alert = False
            suppression_reason = "marked_not_risk"

    if can_post_alert and database.is_alert_snoozed(alert_key):
        can_post_alert = False
        suppression_reason = "snoozed"

    if can_post_alert and control:
        updated_at = _parse_iso_timestamp(control.get("updated_at"))
        if updated_at and updated_at > (datetime.now(timezone.utc) - timedelta(hours=_cooldown_hours())):
            if str(control.get("status", "")).strip().upper() == "ACTIVE":
                can_post_alert = False
                suppression_reason = "cooldown"

    if risk_confidence >= 0.90 or urgency == "critical":
        signal_stage = "imminent_interruption"
    elif should_trigger:
        signal_stage = "confirmed_risk"
    elif independent_signals >= 1 or risk_confidence >= 0.55:
        signal_stage = "under_review"
    else:
        signal_stage = "weak_signal"

    return {
        "should_trigger": should_trigger,
        "can_post_alert": can_post_alert,
        "suppression_reason": suppression_reason,
        "trigger_reason": trigger_reason,
        "risk_type": risk_type,
        "alert_key": alert_key,
        "alert_control": control,
        "risk_signal_count": risk_signal_count,
        "crisis_signal_count": crisis_signal_count,
        "independent_signal_count": independent_signals,
        "max_risk_score": max_risk_score,
        "max_crisis_score": max_crisis_score,
        "risk_confidence": risk_confidence,
        "threshold_used": threshold_used,
        "urgency": urgency,
        "signal_stage": signal_stage,
        "evidence": evidence,
    }


def build_autopilot_alert_card(
    location: str,
    location_signals: list[dict[str, Any]] | None = None,
    service: str | None = None,
    evaluation: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    location_signals = location_signals or []
    evaluation = evaluation or {}
    evidence = evaluation.get("evidence") or location_signals

    combined_signal_text = "\n".join(signal.get("text", "") for signal in evidence)
    crisis = crisis_context.detect_crisis_signals(combined_signal_text)
    print("AUTOPILOT CRISIS DEBUG:", location, crisis)

    confidence = calculate_signal_confidence(evidence)
    service_title = service or "Service"
    blocks = [build_header_block(f"{service_title} may stop in {location}")]
    risk_type = evaluation.get("risk_type") or _risk_type_from_evaluation(evaluation)

    crisis_banner = crisis_context.format_crisis_banner(
        {
            "crisis_detected": crisis["crisis_detected"],
            "crisis_type": crisis["crisis_type"],
            "urgency_level": crisis["urgency_level"],
            "urgency_label": crisis_context.get_urgency_label(crisis["urgency_level"]),
        }
    )
    if crisis_banner:
        blocks.append(crisis_banner)

    display_evidence = privacy.redact_evidence_items([
        {
            "channel": signal.get("channel", "unknown"),
            "text": signal.get("text", ""),
            "reason": signal.get("reason", "Autopilot live signal"),
        }
        for signal in evidence[:5]
    ])
    explainability = evidence_explainer.build_explainability_summary(
        {
            "service": service or "Unknown",
            "location": location,
            "deadline": "",
            "affected_group": "",
            "problem": str(evaluation.get("trigger_reason", "Recent signals suggest a coverage gap.")).replace("_", " "),
            "confidence_score": int(round(float(evaluation.get("risk_confidence", 0.0) or 0.0) * 100)),
            "evidence": display_evidence,
        },
        display_evidence,
    )

    blocks.extend(
        [
            build_fields_section(
                [
                    ("📍 Location", location),
                    ("🧩 Service", service or "Unknown"),
                    ("⚠️ Urgency", str(evaluation.get("urgency", "normal")).title()),
                ]
            ),
            {"type": "divider"},
            build_text_section("Reason", explainability.get("why_flagged", "Recent signals suggest the service may stop.")),
            build_text_section("Evidence", "\n".join(f"• {line}" for line in explainability.get("evidence_display_bullets", [])) or "No supporting evidence captured yet."),
            build_text_section(
                "Next",
                (
                    "Investigate, snooze, mark not risk, or escalate.\n\n"
                    f"Confidence: {int(round(float(evaluation.get('risk_confidence', confidence / 100.0) or 0.0) * 100))}%"
                ),
            ),
            {"type": "divider"},
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Investigate"},
                        "action_id": "autopilot_investigate",
                        "value": f"autopilot_investigate|{location}||{service or ''}||{risk_type}",
                        "style": "primary",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Snooze 24h"},
                        "action_id": "snooze_alert_24h",
                        "value": f"snooze_alert_24h|{location}||{service or ''}||{risk_type}",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Mark not risk"},
                        "action_id": "mark_alert_not_risk",
                        "value": f"mark_alert_not_risk|{location}||{service or ''}||{risk_type}",
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Escalate"},
                        "action_id": "autopilot_escalate",
                        "value": f"escalate|{location}||{service or ''}||{risk_type}",
                        "style": "danger",
                    },
                ],
            },
            build_footer_context(f"pending_{location.replace(' ', '_')}_{(service or 'unknown').replace(' ', '_')}"),
        ]
    )

    return blocks


def extract_location_and_signal(text: str) -> dict[str, Any]:
    normalized_text = (text or "").lower()
    matched_location = None
    crisis = crisis_context.detect_crisis_signals(text)

    for location in KNOWN_LOCATIONS:
        if location.lower() in normalized_text:
            matched_location = location
            break

    if not matched_location:
        return {"location": None, "matched": False}

    if any(keyword in normalized_text for keyword in RISK_KEYWORDS) or crisis["crisis_detected"]:
        return {"location": matched_location, "matched": True}

    return {"location": None, "matched": False}


def get_signals(location: str) -> list[dict[str, Any]]:
    db_signals = database.get_signals_for_location(location)
    signals[location] = [
        {
            "channel": resolve_live_channel_name(signal.get("channel", "unknown")),
            "text": signal.get("text", ""),
            "timestamp": signal.get("timestamp", ""),
            "service": signal.get("service", ""),
            "risk_score": float(signal.get("risk_score", 0.0) or 0.0),
            "crisis_score": float(signal.get("crisis_score", 0.0) or 0.0),
            "risk_label": int(signal.get("risk_label", 0) or 0),
            "crisis_label": int(signal.get("crisis_label", 0) or 0),
        }
        for signal in db_signals
    ]
    return list(signals.get(location, []))


def get_all_signals(location: str) -> list[dict[str, Any]]:
    db_signals = database.get_all_signals_for_location(location)
    return [
        {
            "channel": resolve_live_channel_name(signal.get("channel", "unknown")),
            "text": signal.get("text", ""),
            "timestamp": signal.get("timestamp", ""),
            "service": signal.get("service", ""),
            "risk_score": float(signal.get("risk_score", 0.0) or 0.0),
            "crisis_score": float(signal.get("crisis_score", 0.0) or 0.0),
            "risk_label": int(signal.get("risk_label", 0) or 0),
            "crisis_label": int(signal.get("crisis_label", 0) or 0),
        }
        for signal in db_signals
    ]


def mark_alert_sent(location: str, service: str | None = None, case_id: str | None = None) -> None:
    alert_sent[_alert_key(location, service)] = True
    database.mark_alert_sent(location, service, case_id)


def was_alert_sent(location: str, service: str | None = None) -> bool:
    return bool(alert_sent.get(_alert_key(location, service))) or database.has_active_alert(location, service)


def get_alert_control(location: str, service: str | None = None, risk_type: str | None = None) -> dict[str, Any] | None:
    return database.get_alert_control(_control_key(location, service, risk_type or "service_continuity_risk"))


def set_alert_active(location: str, service: str | None = None, risk_type: str | None = None, reason: str = "") -> dict[str, Any] | None:
    return database.set_alert_control(
        alert_key=_control_key(location, service, risk_type or "service_continuity_risk"),
        location=location,
        service=service,
        risk_type=risk_type or "service_continuity_risk",
        status="ACTIVE",
        reason=reason,
    )


def snooze_alert(location: str, service: str | None = None, risk_type: str | None = None, hours: int = 24, user_id: str = "", reason: str = "") -> dict[str, Any] | None:
    alert_key = _control_key(location, service, risk_type or "service_continuity_risk")
    if not database.get_alert_control(alert_key):
        set_alert_active(location, service, risk_type, reason="Alert created before snooze.")
    return database.mark_alert_snoozed(alert_key, hours, user_id, reason)


def mark_alert_not_risk_control(location: str, service: str | None = None, risk_type: str | None = None, user_id: str = "", reason: str = "") -> dict[str, Any] | None:
    alert_key = _control_key(location, service, risk_type or "service_continuity_risk")
    if not database.get_alert_control(alert_key):
        set_alert_active(location, service, risk_type, reason="Alert created before suppression.")
    return database.mark_alert_not_risk(alert_key, user_id, reason)


def reactivate_alert_control(location: str, service: str | None = None, risk_type: str | None = None, user_id: str = "") -> dict[str, Any] | None:
    alert_key = _control_key(location, service, risk_type or "service_continuity_risk")
    if not database.get_alert_control(alert_key):
        return set_alert_active(location, service, risk_type, reason="Alert activated.")
    return database.reactivate_alert(alert_key, user_id)


def clear_location(location: str) -> None:
    signals.pop(location, None)
    keys_to_remove = [key for key in alert_sent if key.startswith(f"{location}::")]
    for key in keys_to_remove:
        alert_sent.pop(key, None)
    database.mark_signals_used(location)
    database.clear_active_alert(location)


def clear_location_service(location: str, service: str | None = None) -> None:
    alert_sent.pop(_alert_key(location, service), None)
    database.mark_signals_used(location, service)
    database.clear_active_alert(location, service)


def clear_runtime_state() -> None:
    signals.clear()
    alert_sent.clear()
