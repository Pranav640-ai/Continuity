from __future__ import annotations

from typing import Any


LEVEL_1_KEYWORDS = [
    "flooding",
    "flood",
    "road blocked",
    "supply delayed",
    "access disrupted",
    "logistics issue",
]

LEVEL_2_KEYWORDS = [
    "outbreak",
    "epidemic",
    "earthquake",
    "drought",
    "cyclone",
    "disease surge",
]

LEVEL_3_KEYWORDS = [
    "security incident",
    "armed",
    "conflict",
    "evacuation",
    "withdrawal",
    "staff safety",
]


def detect_crisis_signals(text: str) -> dict[str, Any]:
    normalized_text = (text or "").lower()
    level_3_matches = [keyword for keyword in LEVEL_3_KEYWORDS if keyword in normalized_text]
    level_2_matches = [keyword for keyword in LEVEL_2_KEYWORDS if keyword in normalized_text]
    level_1_matches = [keyword for keyword in LEVEL_1_KEYWORDS if keyword in normalized_text]

    if level_3_matches:
        return {
            "crisis_detected": True,
            "crisis_type": "Security / conflict / evacuation",
            "urgency_level": 3,
            "crisis_keywords_found": level_3_matches,
        }

    if level_2_matches:
        return {
            "crisis_detected": True,
            "crisis_type": "Disaster / disease outbreak",
            "urgency_level": 2,
            "crisis_keywords_found": level_2_matches,
        }

    if level_1_matches:
        return {
            "crisis_detected": True,
            "crisis_type": "Supply / logistics disruption",
            "urgency_level": 1,
            "crisis_keywords_found": level_1_matches,
        }

    return {
        "crisis_detected": False,
        "crisis_type": "None",
        "urgency_level": 0,
        "crisis_keywords_found": [],
    }


def get_urgency_label(level: int) -> str:
    labels = {
        0: "Normal",
        1: "⚠️ Elevated",
        2: "🔴 High Urgency",
        3: "🚨 Critical",
    }
    return labels.get(level, "Normal")


def format_crisis_banner(crisis_dict: dict[str, Any]) -> dict[str, Any] | None:
    if not crisis_dict.get("crisis_detected"):
        return None

    urgency_label = crisis_dict.get("urgency_label") or get_urgency_label(int(crisis_dict.get("urgency_level", 0)))
    crisis_type = crisis_dict.get("crisis_type", "None")
    return {
        "type": "section",
        "text": {
            "type": "mrkdwn",
            "text": f"🚨 *{urgency_label}* | Crisis: {crisis_type}",
        },
    }


def boost_confidence(base_confidence: int, urgency_level: int) -> int:
    final_confidence = int(base_confidence) + (max(0, int(urgency_level)) * 5)
    return min(final_confidence, 99)
