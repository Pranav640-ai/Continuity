from __future__ import annotations

from typing import Any

from core.risk_extractor import extract_case_entities, get_known_locations, get_known_services


_RISK_KEYWORDS = (
    "stop",
    "closed",
    "stock",
    "stockout",
    "funding",
    "partner",
    "replacement",
    "delayed",
    "blocked",
    "shortage",
    "suspended",
    "fuel",
    "security",
    "access",
    "supply",
    "run out",
)


def _normalize_text(value: object) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _as_messages(messages_or_text) -> list[dict[str, Any]]:
    if isinstance(messages_or_text, str):
        text = str(messages_or_text or "").strip()
        return [{"text": text}] if text else []
    return [item for item in (messages_or_text or []) if isinstance(item, dict)]


def _extract_entities(text: str) -> dict[str, str]:
    entities = extract_case_entities(
        str(text or ""),
        known_locations=get_known_locations(),
        known_services=get_known_services(),
    )
    location = str(entities.get("location") or "").strip()
    service = str(entities.get("service") or "").strip()
    deadline = str(entities.get("deadline") or "").strip()
    risk_type = str(entities.get("risk_type") or "").strip()
    risk_reason = str(entities.get("risk_reason") or "").strip()
    return {
        "location": "" if location == "Not confirmed" else location,
        "service": "" if service == "Not confirmed" else service,
        "deadline": "" if deadline == "Not confirmed" else deadline,
        "risk_type": "" if risk_type == "UNKNOWN" else risk_type,
        "risk_reason": "" if risk_reason == "Not confirmed" else risk_reason,
    }


def _classify_message(text: str) -> dict[str, Any]:
    normalized = _normalize_text(text)
    matched_keywords = [keyword for keyword in _RISK_KEYWORDS if keyword in normalized]
    score = min(0.35 + (0.12 * len(matched_keywords)), 0.95) if matched_keywords else 0.0

    category = "service_continuity_risk" if matched_keywords else "normal_coordination"
    signal_type = matched_keywords[0].replace(" ", "_") if matched_keywords else "routine_update"
    risk_type = "UNKNOWN"
    if any(keyword in normalized for keyword in ("funding", "donor")):
        risk_type = "FUNDING"
    elif any(keyword in normalized for keyword in ("stock", "stockout", "supply", "run out")):
        risk_type = "STOCKOUT"
    elif any(keyword in normalized for keyword in ("partner", "replacement")):
        risk_type = "PARTNER_GAP"
    elif any(keyword in normalized for keyword in ("access", "blocked", "road")):
        risk_type = "ACCESS"
    elif any(keyword in normalized for keyword in ("security", "violence")):
        risk_type = "SECURITY"
    elif any(keyword in normalized for keyword in ("fuel", "transport", "logistics")):
        risk_type = "LOGISTICS"

    return {
        "risk_label": 1 if matched_keywords else 0,
        "should_store": bool(matched_keywords),
        "autopilot_single_message_trigger": len(matched_keywords) >= 2,
        "category": category,
        "signal_type": signal_type,
        "risk_type": risk_type,
        "risk_score": score,
    }


def _is_risk_message(text: str, classification: dict[str, Any]) -> bool:
    if classification:
        if bool(classification.get("risk_label")):
            return True
        if bool(classification.get("should_store")):
            return True
        if bool(classification.get("autopilot_single_message_trigger")):
            return True
        if str(classification.get("category") or "").strip() == "service_continuity_risk":
            return True
    normalized = _normalize_text(text)
    return any(keyword in normalized for keyword in _RISK_KEYWORDS)


def summarize_for_continuity(messages_or_text, mode: str) -> dict[str, Any]:
    messages = _as_messages(messages_or_text)
    risk_items: list[dict[str, Any]] = []
    services_seen: list[str] = []
    weak_evidence = False

    for message in messages:
        text = str(message.get("text") or "").strip()
        if not text:
            continue

        classification = _classify_message(text)
        if not _is_risk_message(text, classification):
            continue

        entities = _extract_entities(text)
        location = entities.get("location") or str(classification.get("location_hint") or "").strip()
        service = entities.get("service") or str(classification.get("service_hint") or "").strip()
        risk_reason = (
            entities.get("risk_reason")
            or str(classification.get("risk_reason") or "").strip()
            or str(classification.get("signal_type") or "").replace("_", " ").strip()
        )
        risk_type = entities.get("risk_type") or str(classification.get("risk_type") or "").strip()
        confidence = int(round(float(classification.get("risk_score", 0.0) or 0.0) * 100))
        if confidence <= 0 and risk_type:
            confidence = 55
        if confidence <= 0:
            weak_evidence = True
            confidence = 35
        if service:
            services_seen.append(service)

        risk_items.append(
            {
                "location": location or "Not confirmed",
                "service": service or "Not confirmed",
                "risk_reason": risk_reason or "Potential service continuity risk mentioned",
                "risk_type": risk_type or "UNKNOWN",
                "confidence": confidence,
                "evidence": text,
                "suggested_action": (
                    f"Verify {service or 'the service'} continuity at {location or 'the affected location'} and start partner backup check."
                ),
            }
        )

    unique_services = sorted({item for item in services_seen if item})
    summary = {
        "mode": str(mode or "").strip().lower(),
        "risk_items": risk_items,
        "services": unique_services,
        "weak_evidence": weak_evidence or bool(risk_items and max(item.get("confidence", 0) for item in risk_items) < 60),
    }

    if risk_items:
        top_risk = sorted(
            risk_items,
            key=lambda item: (-int(item.get("confidence", 0)), item.get("location", ""), item.get("service", "")),
        )[0]
        summary["top_risk"] = top_risk
    else:
        summary["top_risk"] = {}

    return summary
