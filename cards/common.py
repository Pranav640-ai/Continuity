from __future__ import annotations

from datetime import datetime
from typing import Iterable

from modules import evidence_explainer, privacy, state_machine


MAX_MRKDWN_CHARS = 2900

HEADER_KEYWORD_EMOJIS = {
    "risk": "🚨",
    "alert": "🚨",
    "autopilot": "🚨",
    "investigating": "🔎",
    "provider": "🏢",
    "partner": "🤝",
    "directory": "📇",
    "village": "📍",
    "workspace": "⚙️",
    "settings": "⚙️",
    "command": "🧭",
    "case": "📁",
    "handoff": "📝",
    "approval": "✅",
    "approved": "✅",
    "service accepted": "🤝",
    "service covered": "✅",
    "overview": "📊",
    "dashboard": "📊",
    "candidates": "🧩",
    "escalated": "🔴",
    "escalation": "🔴",
    "daily briefing": "🌅",
    "health": "🩺",
    "external": "🌦️",
}

FIELD_LABEL_EMOJIS = {
    "service": "🧩",
    "location": "📍",
    "deadline": "⏰",
    "status": "📌",
    "request": "📨",
    "partner": "🤝",
    "provider": "🏢",
    "replacement provider": "🏢",
    "current provider/team": "🏠",
    "current provider": "🏠",
    "affected group": "👥",
    "people served": "👥",
    "confidence": "🎯",
    "capacity": "📦",
    "route": "📬",
    "organization": "🏢",
    "digest channel": "🌅",
    "digest time": "🌅",
    "approval channel": "✅",
    "escalation channel": "🔴",
    "external watch": "🌦️",
    "watch areas": "📍",
    "total cases": "📁",
    "active risks": "🚨",
    "pending handoffs": "📝",
    "services covered": "✅",
}

SECTION_TITLE_EMOJIS = {
    "summary": "🧾",
    "what happened": "🧾",
    "reason": "🔎",
    "evidence": "🔗",
    "missing": "⚠️",
    "next": "➡️",
    "request": "📨",
    "response options": "✅",
    "coverage": "🗺️",
    "constraints": "📋",
    "status": "📌",
    "route": "📬",
    "case": "📁",
}

KNOWN_ALIAS_PREFIXES = {
    ":stethoscope:": "🩺",
    ":large_green_circle:": "🟢",
    ":large_yellow_circle:": "🟡",
    ":large_orange_circle:": "🟠",
    ":red_circle:": "🔴",
    ":rotating_light:": "🚨",
}


def normalize_status(status: str | None) -> str:
    return state_machine.normalize_status(status)


def build_status_badge(status: str | None) -> str:
    emoji = state_machine.get_status_emoji(status)
    label = state_machine.get_status_label(status)
    return label if not emoji else f"{emoji} {label}"


def _clean_display_value(value: str | None) -> str:
    return str(value or "").strip()


def display_service_name(value: str | None) -> str:
    clean_value = _clean_display_value(value)
    if not clean_value or clean_value.lower() in {"unknown", "not confirmed", "not available"}:
        return "Service not confirmed"
    return clean_value


def display_location_name(value: str | None) -> str:
    clean_value = _clean_display_value(value)
    if not clean_value or clean_value.lower() in {"unknown", "not confirmed", "not available"}:
        return "Location not confirmed"
    return clean_value


def display_deadline(value: str | None) -> str:
    clean_value = _clean_display_value(value)
    if not clean_value or clean_value.lower() in {"unknown", "not confirmed", "not available"}:
        return "Deadline not confirmed"
    return clean_value


def format_count(value: int | str | None, cap: int = 99) -> str:
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        number = 0
    return f"{cap}+" if number > cap else str(max(number, 0))


def truncate_mrkdwn(text: str, limit: int = MAX_MRKDWN_CHARS) -> str:
    clean_text = str(text or "").strip()
    if len(clean_text) <= limit:
        return clean_text
    return clean_text[: max(limit - 18, 0)].rstrip() + "\n... _truncated_"


def _has_leading_icon(text: str) -> bool:
    clean_text = str(text or "").strip()
    if not clean_text:
        return False
    first = clean_text[0]
    return ord(first) > 127 or clean_text.startswith(":") or first in {"!", "?"}


def _replace_known_alias_prefix(text: str) -> str:
    clean_text = str(text or "").strip()
    for alias, emoji in KNOWN_ALIAS_PREFIXES.items():
        if clean_text.startswith(alias):
            return emoji + clean_text[len(alias):]
    return clean_text


def _decorate_text(text: str, emoji_map: dict[str, str]) -> str:
    clean_text = _replace_known_alias_prefix(str(text or "").strip())
    if not clean_text or _has_leading_icon(clean_text):
        return clean_text
    lower_text = clean_text.lower()
    for key, emoji in emoji_map.items():
        if key in lower_text:
            return f"{emoji} {clean_text}"
    return clean_text


def build_header_block(title: str) -> dict:
    decorated_title = _decorate_text(title, HEADER_KEYWORD_EMOJIS)
    return {
        "type": "header",
        "text": {"type": "plain_text", "text": decorated_title[:150]},
    }


def build_fields_section(field_pairs: Iterable[tuple[str, str]]) -> dict:
    fields = []
    for label, value in field_pairs:
        clean_label = _decorate_text(str(label or ""), FIELD_LABEL_EMOJIS)
        clean_value = truncate_mrkdwn(str(value or "Not available").strip() or "Not available", 650)
        fields.append({"type": "mrkdwn", "text": f"*{clean_label}*\n{clean_value}"})
    return {"type": "section", "fields": fields}


def build_text_section(title: str, body: str) -> dict:
    clean_title = _decorate_text(str(title or ""), SECTION_TITLE_EMOJIS)
    clean_body = truncate_mrkdwn(str(body or "Not available").strip() or "Not available")
    return {
        "type": "section",
        "text": {"type": "mrkdwn", "text": f"*{clean_title}*\n\n{clean_body}"},
    }


def format_evidence_lines(evidence: list[dict] | None, limit: int = 3) -> str:
    items = privacy.redact_evidence_items(evidence or [])
    if not items:
        return "No supporting evidence captured yet."

    lines = []
    for item in items[:limit]:
        lines.append(f"- {evidence_explainer.format_evidence_line(item, slack_markdown=True)}")
    return "\n\n".join(lines)


def format_case_footer(case_id: str | None) -> str:
    footer_case_id = str(case_id or "Pending").strip() or "Pending"
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    return f"Continuity | Case: {footer_case_id} | {timestamp}"


def build_footer_context(case_id: str | None) -> dict:
    return {
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": format_case_footer(case_id)}],
    }