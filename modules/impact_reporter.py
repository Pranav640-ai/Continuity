from __future__ import annotations

from datetime import datetime

from modules import state_machine


SERVICE_TYPE_MAP = {
    "TB Medicine Distribution": "health",
    "Maternal Health Mobile Clinic": "health",
    "School Feeding Program": "education",
    "Nutrition Support": "nutrition",
    "Emergency Supply Delivery": "logistics",
}

DEADLINE_PRIORITY_RULES = [
    ("today", 100),
    ("tonight", 100),
    ("this afternoon", 100),
    ("this evening", 100),
    ("within 24 hours", 98),
    ("24 hours", 96),
    ("tomorrow", 95),
    ("within 48 hours", 92),
    ("48 hours", 90),
    ("2 days", 88),
    ("in 2 days", 88),
    ("3 days", 85),
    ("by friday", 82),
    ("this week", 78),
    ("within a week", 76),
    ("7 days", 74),
    ("next week", 65),
    ("2 weeks", 40),
    ("two weeks", 40),
    ("14 days", 40),
    ("next month", 20),
    ("month", 12),
    ("july", 10),
]


def normalize_status(status: str | None) -> str:
    return state_machine.get_status_label(status).strip().lower()


def is_covered_status(status: str | None) -> bool:
    normalized = normalize_status(status)
    return any(token in normalized for token in ["covered", "partner accepted", "accepted"])


def is_at_risk_status(status: str | None) -> bool:
    normalized = normalize_status(status)
    return any(token in normalized for token in ["at risk", "risk detected", "pending", "handoff draft"])


def is_escalated_status(status: str | None) -> bool:
    normalized = normalize_status(status)
    return normalized in {"waiting coordinator review", "escalated"} or "partner declined" in normalized


def is_partner_notified_status(status: str | None) -> bool:
    return "partner notified" in normalize_status(status)


def is_more_info_status(status: str | None) -> bool:
    normalized = normalize_status(status)
    return "more info requested" in normalized or "partner needs info" in normalized


def is_waiting_approval_status(status: str | None) -> bool:
    return normalize_status(status) in {"handoff draft", "approved"}


def is_waiting_confirmation_status(status: str | None) -> bool:
    return normalize_status(status) in {"partner accepted", "coverage confirmation pending"}


def get_deadline_priority(case_or_deadline) -> int:
    if isinstance(case_or_deadline, dict):
        deadline_text = str(case_or_deadline.get("deadline", "")).lower()
    else:
        deadline_text = str(case_or_deadline or "").lower()

    for marker, score in DEADLINE_PRIORITY_RULES:
        if marker in deadline_text:
            return score
    return 0


def is_near_deadline(case: dict) -> bool:
    return get_deadline_priority(case) >= 65


def get_status_priority(status: str | None) -> int:
    normalized = normalize_status(status)
    if normalized == "escalated":
        return 100
    if normalized == "waiting coordinator review" or "declined" in normalized:
        return 96
    if normalized in {"partner accepted", "coverage confirmation pending"}:
        return 92
    if normalized in {"handoff draft", "approved"}:
        return 88
    if normalized in {"partner notified", "partner needs info", "more info requested"}:
        return 82
    if normalized == "cover found":
        return 76
    if normalized in {"detected", "investigating"} or "at risk" in normalized:
        return 72
    if "covered" in normalized:
        return 10
    return 40


def _case_recency(case: dict) -> float:
    event_time = parse_iso_datetime(case.get("updated_at")) or parse_iso_datetime(case.get("created_at"))
    return event_time.timestamp() if event_time else 0.0


def get_case_priority(case: dict) -> tuple[int, int, int, float, str, str]:
    confidence = int(case.get("confidence_score", case.get("confidence", 0)) or 0)
    return (
        get_status_priority(case.get("status")),
        get_deadline_priority(case),
        confidence,
        _case_recency(case),
        str(case.get("location", "")).strip().lower(),
        str(case.get("service", "")).strip().lower(),
    )


def sort_cases_by_priority(cases: list[dict]) -> list[dict]:
    return sorted(
        [case for case in (cases or []) if case],
        key=get_case_priority,
        reverse=True,
    )


def get_service_type(service: str | None) -> str:
    return SERVICE_TYPE_MAP.get(str(service or "").strip(), "nonprofit_ops")


def parse_iso_datetime(value: str | None):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def calculate_impact_stats(cases_list, events_list=None):
    cases = [case for case in (cases_list or []) if case]
    total_cases = len(cases)
    covered_cases = [case for case in cases if is_covered_status(case.get("status"))]
    at_risk_cases = [case for case in cases if is_at_risk_status(case.get("status"))]
    escalated_cases = [case for case in cases if is_escalated_status(case.get("status"))]
    partner_notified_cases = [case for case in cases if is_partner_notified_status(case.get("status"))]
    more_info_cases = [case for case in cases if is_more_info_status(case.get("status"))]
    waiting_approval_cases = [case for case in cases if is_waiting_approval_status(case.get("status"))]
    waiting_confirmation_cases = [case for case in cases if is_waiting_confirmation_status(case.get("status"))]
    near_deadline_cases = [case for case in cases if is_near_deadline(case)]

    services_saved = [
        {
            "service": case.get("service", "Unknown"),
            "location": case.get("location", "Unknown"),
            "partner": case.get("replacement_partner") or case.get("suggested_partner") or "Not selected",
        }
        for case in covered_cases
    ]

    estimated_people_protected = 0
    response_hours = []
    cases_by_type = {
        "health": 0,
        "education": 0,
        "nutrition": 0,
        "logistics": 0,
        "nonprofit_ops": 0,
    }
    cases_by_status: dict[str, int] = {}

    for case in cases:
        cases_by_type[get_service_type(case.get("service"))] += 1
        status_label = str(case.get("status", "Unknown")).strip() or "Unknown"
        cases_by_status[status_label] = cases_by_status.get(status_label, 0) + 1

    for case in covered_cases:
        people_count = case.get("people_count")
        if people_count:
            try:
                estimated_people_protected += int(people_count)
            except (TypeError, ValueError):
                estimated_people_protected += 500
        else:
            estimated_people_protected += 500

        created_at = parse_iso_datetime(case.get("created_at"))
        updated_at = parse_iso_datetime(case.get("updated_at"))
        if created_at and updated_at:
            response_hours.append(max((updated_at - created_at).total_seconds() / 3600, 0))

    avg_response_time_hours = round(sum(response_hours) / len(response_hours), 1) if response_hours else 0

    return {
        "total_cases": total_cases,
        "covered": len(covered_cases),
        "service_confirmations_completed": len([case for case in covered_cases if str(case.get("resumption_confirmed_at", "")).strip()]),
        "at_risk": len(at_risk_cases),
        "escalated": len(escalated_cases),
        "partner_notified": len(partner_notified_cases),
        "more_info_requested": len(more_info_cases),
        "waiting_approval": len(waiting_approval_cases),
        "waiting_confirmation": len(waiting_confirmation_cases),
        "near_deadline": len(near_deadline_cases),
        "services_saved": services_saved,
        "estimated_people_protected": estimated_people_protected,
        "avg_response_time_hours": avg_response_time_hours,
        "cases_by_type": cases_by_type,
        "cases_by_status": cases_by_status,
    }


def build_impact_card(stats):
    if not stats or stats.get("total_cases", 0) == 0:
        return [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": "Continuity impact"},
            },
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "No continuity cases yet. Post a real field update in a watched channel or create a new case to get started.",
                },
            },
        ]

    services_saved_lines = [
        f"{item['service']} - {item['location']} - Partner: {item['partner']}"
        for item in stats.get("services_saved", [])[:5]
    ] or ["No covered services yet."]

    cases_by_type = stats.get("cases_by_type", {})
    cases_by_status = stats.get("cases_by_status", {})
    top_status_lines = [f"- {status}: {count}" for status, count in list(cases_by_status.items())[:5]]

    return [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": "Continuity impact"},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Total cases*\n{stats.get('total_cases', 0)}"},
                {"type": "mrkdwn", "text": f"*Services saved*\n{stats.get('covered', 0)}"},
                {"type": "mrkdwn", "text": f"*People protected*\n{stats.get('estimated_people_protected', 0)}"},
                {"type": "mrkdwn", "text": f"*Escalated cases*\n{stats.get('escalated', 0)}"},
            ],
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Waiting approval*\n{stats.get('waiting_approval', 0)}"},
                {"type": "mrkdwn", "text": f"*Waiting partner response*\n{stats.get('partner_notified', 0) + stats.get('more_info_requested', 0)}"},
                {"type": "mrkdwn", "text": f"*Waiting service confirmation*\n{stats.get('waiting_confirmation', 0)}"},
                {"type": "mrkdwn", "text": f"*Service confirmations*\n{stats.get('service_confirmations_completed', 0)}"},
            ],
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "*Services covered*\n" + "\n".join(services_saved_lines)},
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    "*Case mix*\n"
                    f"Health: {cases_by_type.get('health', 0)} | "
                    f"Education: {cases_by_type.get('education', 0)} | "
                    f"Nutrition: {cases_by_type.get('nutrition', 0)} | "
                    f"Logistics: {cases_by_type.get('logistics', 0)}"
                ),
            },
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "*Status snapshot*\n" + "\n".join(top_status_lines)},
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"Continuity | Impact report generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
                }
            ],
        },
    ]
