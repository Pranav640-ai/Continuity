import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from core import crisis_context
from modules import evidence_explainer
from modules.json_extract import extract_first_json_object
from modules import remote_ai

try:
    from groq import Groq
except ImportError:
    Groq = None


SAMPLE_MESSAGES_FILE = Path(__file__).resolve().parents[1] / "data" / "sample_messages.json"
RISK_TAXONOMY_FILE = Path(__file__).resolve().parents[1] / "data" / "risk_taxonomy.json"
Message = str | dict[str, Any]
CaseDefinition = dict[str, str | list[str]]

SERVICE_PATTERNS: list[tuple[str, str, str]] = [
    (r"school feeding|school meals?", "School Feeding Program", "food distribution"),
    (r"community kitchen|hot meals?|meal service|feeding programme|feeding program", "Meal Support", "food distribution"),
    (r"mobile clinic", "Maternal Health Mobile Clinic", "maternal health"),
    (r"maternal health|antenatal|prenatal|postnatal|midwife", "Maternal Health Mobile Clinic", "maternal health"),
    (r"tb medicine|tb meds|tuberculosis medicine|medicine distribution", "TB Medicine Distribution", "tb medicine"),
    (r"medicine refill|medication delivery|drug supply|pharmacy support", "Medicine Distribution", "medicine distribution"),
    (r"child nutrition|nutrition support|nutrition", "Nutrition Support", "nutrition"),
    (r"water trucking|water delivery|drinking water|water point", "Water Trucking", "water trucking"),
    (r"emergency supply|supply delivery", "Emergency Supply Delivery", "emergency supply"),
    (r"field outreach|health outreach|community outreach|case worker visit", "Field Outreach", "health outreach"),
    (r"shelter support|temporary shelter|relocation shelter", "Shelter Support", "shelter support"),
    (r"cash transfer|voucher|cash assistance", "Cash Assistance", "cash assistance"),
    (r"transport support|ambulance|patient transport", "Transport Support", "transport"),
    (r"protection service|safe space|case management", "Protection Service", "protection"),
    (r"food distribution", "Food Distribution", "food distribution"),
]

RISK_REASON_PATTERNS: list[tuple[str, str, str]] = [
    (r"funding ending|funding ends|funding ended|donor pause|donor funding ends|donor funding ended|funding cut|grant closed|budget frozen", "Funding is ending or paused.", "FUNDING"),
    (r"stockout|stock out|zero stock|running out|stock will finish|stock is almost finished|last supply|supplies depleted|no inventory", "Supplies are running out or stock is nearly finished.", "STOCKOUT"),
    (r"no replacement partner|no partner|no confirmed partner|partner gap|provider cannot continue|provider pulled out|supplier cannot continue|coverage gap", "No replacement provider is confirmed.", "PARTNER_GAP"),
    (r"access blocked|road blocked|access disrupted|flooding|flood|transport issue|checkpoint|bridge closed|road washed out", "Access to the service area is blocked or disrupted.", "ACCESS"),
    (r"staff shortage|staffing gap|no staff|team withdrawn|volunteers unavailable|driver unavailable|nurse unavailable", "Staffing capacity is too low to continue service safely.", "STAFFING"),
    (r"fuel shortage|supplier delay|logistics issue|delivery delayed|vehicle broken|truck unavailable|procurement delayed", "Logistics constraints are delaying service continuity.", "LOGISTICS"),
    (r"security issue|security incident|armed|conflict|evacuation|staff safety|unsafe route|curfew", "Security conditions are disrupting service continuity.", "SECURITY"),
    (r"program shutdown|service stopped|service may stop|service will stop|closure|closed until further notice|operations suspended", "The program is stopping or may stop.", "PROGRAM_SHUTDOWN"),
]

DEADLINE_PATTERNS: list[str] = [
    r"today",
    r"tomorrow",
    r"tonight",
    r"this week",
    r"next week",
    r"in \d+ days",
    r"in \d+ weeks",
    r"within 48 hours",
    r"within \d+ hours",
    r"by end of day",
    r"by [A-Z][a-z]+",
    r"before end of month",
    r"next month",
    r"after july",
]

AFFECTED_GROUP_PATTERNS: list[tuple[str, str]] = [
    (r"mothers? and children", "Mothers and children"),
    (r"tb patients?", "TB patients"),
    (r"school children|school kids|students", "School children"),
    (r"malnourished children", "Malnourished children"),
    (r"pregnant women|new mothers|lactating mothers", "Pregnant women and new mothers"),
    (r"older people|elderly|seniors", "Older people"),
    (r"disabled people|people with disabilities", "People with disabilities"),
    (r"displaced families|displaced households|idp families", "Displaced families"),
    (r"patients?|clinic patients?", "Patients"),
    (r"affected households", "Affected households"),
    (r"children", "Children"),
]


@lru_cache(maxsize=1)
def _load_risk_taxonomy() -> dict[str, Any]:
    if not RISK_TAXONOMY_FILE.exists():
        return {}
    try:
        loaded = json.loads(RISK_TAXONOMY_FILE.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _taxonomy_service_patterns() -> list[tuple[str, str, str]]:
    patterns = []
    for item in _load_risk_taxonomy().get("services", []):
        if not isinstance(item, dict):
            continue
        pattern = str(item.get("pattern", "")).strip()
        service = str(item.get("service", "")).strip()
        category = str(item.get("category", "")).strip()
        if pattern and service and category:
            patterns.append((pattern, service, category))
    return patterns


def _taxonomy_reason_patterns() -> list[tuple[str, str, str]]:
    patterns = []
    for item in _load_risk_taxonomy().get("risk_reasons", []):
        if not isinstance(item, dict):
            continue
        pattern = str(item.get("pattern", "")).strip()
        reason = str(item.get("reason", "")).strip()
        risk_type = str(item.get("risk_type", "UNKNOWN")).strip().upper() or "UNKNOWN"
        if pattern and reason:
            patterns.append((pattern, reason, risk_type))
    return patterns


def _taxonomy_deadline_patterns() -> list[str]:
    return [
        str(pattern).strip()
        for pattern in _load_risk_taxonomy().get("deadlines", [])
        if str(pattern).strip()
    ]


def _taxonomy_affected_group_patterns() -> list[tuple[str, str]]:
    patterns = []
    for item in _load_risk_taxonomy().get("affected_groups", []):
        if not isinstance(item, dict):
            continue
        pattern = str(item.get("pattern", "")).strip()
        label = str(item.get("label", "")).strip()
        if pattern and label:
            patterns.append((pattern, label))
    return patterns

CASE_DEFINITIONS: dict[str, CaseDefinition] = {
    "Village A": {
        "service": "TB Medicine Distribution",
        "location": "Village A",
        "affected_group": "TB patients",
        "deadline": "10 days",
        "service_category": "TB medicine",
        "current_team": "TB Program Team",
        "problem": "Medicine stock will finish soon.",
        "risk_level": "High",
        "keyword": "TB medicine",
        "secondary_keywords": ["tb", "medicine distribution", "tb patients", "stock will finish"],
    },
    "Village B": {
        "service": "Maternal Health Mobile Clinic",
        "location": "Village B",
        "affected_group": "Mothers and children",
        "deadline": "3 weeks / 21 days",
        "service_category": "maternal health",
        "current_team": "Local Health Unit",
        "problem": "Funding ends soon and no replacement partner assigned.",
        "risk_level": "High",
        "keyword": "maternal health",
        "secondary_keywords": ["mothers and children", "replacement partner", "funding ends"],
    },
    "Village C": {
        "service": "School Feeding Program",
        "location": "Village C",
        "affected_group": "School children",
        "deadline": "next month",
        "service_category": "food distribution",
        "current_team": "School Support Team",
        "problem": "Donor funding ends next month and no replacement partner assigned.",
        "risk_level": "High",
        "keyword": "school feeding",
        "secondary_keywords": ["school children", "donor funding ends", "food distribution"],
    },
    "Village D": {
        "service": "Nutrition Support",
        "location": "Village D",
        "affected_group": "Malnourished children",
        "deadline": "after July",
        "service_category": "nutrition",
        "current_team": "Nutrition Program Team",
        "problem": "No confirmed partner after July.",
        "risk_level": "High",
        "keyword": "nutrition",
        "secondary_keywords": ["malnourished children", "confirmed partner", "after july"],
    },
}

AI_RESPONSE_SCHEMA = {
    "name": "Continuity_risk",
    "schema": {
        "type": "object",
        "properties": {
            "service": {"type": "string"},
            "location": {"type": "string"},
            "affected_group": {"type": "string"},
            "deadline": {"type": "string"},
            "risk_level": {"type": "string"},
            "confidence_score": {"type": "integer"},
            "problem": {"type": "string"},
            "needed_service_category": {"type": "string"},
            "current_team": {"type": "string"},
            "evidence": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "channel": {"type": "string"},
                        "text": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["channel", "text", "reason"],
                    "additionalProperties": False,
                },
            },
        },
        "required": [
            "service",
            "location",
            "affected_group",
            "deadline",
            "risk_level",
            "confidence_score",
            "problem",
            "needed_service_category",
            "current_team",
            "evidence",
        ],
        "additionalProperties": False,
    },
    "strict": True,
}


def _extract_json_object(text: str) -> dict[str, Any]:
    return extract_first_json_object(
        text,
        allowed_keys={
            "service",
            "location",
            "affected_group",
            "deadline",
            "risk_reason",
            "risk_type",
        },
    )


def _entity_ai_fallback_enabled() -> bool:
    return str(os.getenv("CONTINUITY_ENABLE_ENTITY_AI_FALLBACK", "0")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def load_sample_messages(messages_file: Path = SAMPLE_MESSAGES_FILE) -> list[Message]:
    with messages_file.open("r", encoding="utf-8") as file_handle:
        return json.load(file_handle)


def message_text(message: Message) -> str:
    if isinstance(message, dict):
        return str(message.get("text", ""))
    return str(message)


def message_channel(message: Message) -> str:
    if isinstance(message, dict):
        return str(message.get("channel", "unknown"))
    return "unknown"


def message_location(message: Message) -> str:
    if isinstance(message, dict):
        return str(message.get("location", ""))
    return ""


def message_source(message: Message) -> str:
    if isinstance(message, dict):
        return str(message.get("source", "Imported context"))
    return "Imported context"


def message_timestamp(message: Message) -> str:
    if isinstance(message, dict):
        return str(message.get("timestamp", ""))
    return ""


def message_permalink(message: Message) -> str:
    if isinstance(message, dict):
        return str(message.get("permalink", ""))
    return ""


def normalize_location(location: str) -> str:
    return location.strip().lower()


def get_case_definition(target_location: str) -> dict[str, Any] | None:
    for location, definition in CASE_DEFINITIONS.items():
        if normalize_location(location) == normalize_location(target_location):
            return definition
    return None


def case_keywords(case_definition: dict[str, Any]) -> list[str]:
    keywords = [str(case_definition.get("keyword", ""))]
    keywords.extend(str(value) for value in case_definition.get("secondary_keywords", []))
    keywords.extend(
        [
            str(case_definition.get("service", "")),
            str(case_definition.get("service_category", "")),
            str(case_definition.get("affected_group", "")),
            str(case_definition.get("problem", "")),
        ]
    )
    return [keyword.lower() for keyword in keywords if keyword]


def message_matches_case(message: Message, normalized_target: str, case_definition: dict[str, Any]) -> bool:
    text = message_text(message).lower()
    location = message_location(message).strip().lower()
    if location == normalized_target:
        return True
    return any(keyword in text for keyword in case_keywords(case_definition))


def collect_matching_messages(messages: list[Message], target_location: str, case_definition: dict[str, Any]) -> list[Message]:
    normalized_target = normalize_location(target_location)
    return [
        message
        for message in messages
        if message_matches_case(message, normalized_target, case_definition)
    ]


def infer_deadline(messages: list[Message]) -> str:
    for message in messages:
        match = re.search(r"(\d+)\s*weeks?", message_text(message), flags=re.IGNORECASE)
        if match:
            weeks = int(match.group(1))
            return f"{weeks} weeks / {weeks * 7} days"
    return "3 weeks / 21 days"


def build_evidence(messages: list[Message]) -> list[dict[str, str]]:
    evidence = []

    for message in messages:
        text = message_text(message)
        normalized_message = text.lower()
        source_label = message_source(message)
        evidence_base = {
            "channel": message_channel(message),
            "text": text,
            "timestamp": message_timestamp(message),
            "permalink": message_permalink(message),
        }

        if (
            "funding ends" in normalized_message
            or "running out" in normalized_message
            or "stock will finish" in normalized_message
            or "donor funding ends" in normalized_message
        ):
            evidence.append(
                {
                    **evidence_base,
                    "reason": f"{source_label} - Funding deadline signal",
                }
            )

        if (
            "replacement partner" in normalized_message
            or "no confirmed partner" in normalized_message
            or "no replacement" in normalized_message
        ):
            evidence.append(
                {
                    **evidence_base,
                    "reason": f"{source_label} - No replacement partner signal",
                }
            )

        if any(
            signal in normalized_message
            for signal in ["mothers and children", "tb patients", "school children", "malnourished children"]
        ):
            evidence.append(
                {
                    **evidence_base,
                    "reason": f"{source_label} - Affected group signal",
                }
            )

        crisis_result = crisis_context.detect_crisis_signals(text)
        if crisis_result["crisis_detected"]:
            evidence.append(
                {
                    **evidence_base,
                    "reason": f"{source_label} - Crisis signal",
                }
            )

    return evidence


def dedupe_messages(messages: list[Message]) -> list[Message]:
    deduped_messages = []
    seen = set()

    for message in messages:
        dedupe_key = (
            message_channel(message).strip().lower(),
            message_text(message).strip().lower(),
        )
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        deduped_messages.append(message)

    return deduped_messages


def calculate_confidence(messages: list[Message], target_location: str) -> int:
    normalized_target = normalize_location(target_location)
    confidence_score = 0
    normalized_messages = [message_text(message).lower() for message in messages]

    if any("10 days" in message for message in normalized_messages):
        confidence_score += 30
    elif any("3 weeks" in message for message in normalized_messages):
        confidence_score += 26
    elif any("next month" in message for message in normalized_messages):
        confidence_score += 22
    elif any("after july" in message for message in normalized_messages):
        confidence_score += 18
    elif any(
        any(signal in message for signal in ["funding ends", "stock will finish", "donor funding ends"])
        for message in normalized_messages
    ):
        confidence_score += 14

    if any(
        any(signal in message for signal in ["replacement partner", "no confirmed partner"])
        for message in normalized_messages
    ):
        confidence_score += 24
    if any(
        any(
            signal in message
            for signal in ["mothers and children", "tb patients", "school children", "malnourished children"]
        )
        for message in normalized_messages
    ):
        confidence_score += 10
    if any(message_location(message).strip().lower() == normalized_target for message in messages):
        confidence_score += 8

    return min(confidence_score, 100)


def normalize_evidence(evidence: Any) -> list[dict[str, Any]]:
    normalized_evidence = []

    if not isinstance(evidence, list):
        return normalized_evidence

    for item in evidence:
        if not isinstance(item, dict):
            continue
        normalized_evidence.append(
            {
                "channel": str(item.get("channel", "unknown")),
                "text": str(item.get("text", "")),
                "reason": str(item.get("reason", "Evidence")),
                "timestamp": str(item.get("timestamp", "")),
                "permalink": str(item.get("permalink", "")),
            }
        )

    return normalized_evidence


def get_known_locations(messages: list[Message] | None = None) -> list[str]:
    known_locations: list[str] = []
    for message in messages or []:
        text = message_text(message)
        for match in re.finditer(
            r"\b(?:Village\s+[A-Z]|North Camp|South Camp|East Camp|West Camp|Block\s+\d+|Zone\s+\d+|District\s+\d+|[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s+Camp)\b",
            text,
        ):
            location = str(match.group(0)).strip()
            if location not in known_locations:
                known_locations.append(location)
    return known_locations


def get_known_services(messages: list[Message] | None = None) -> list[str]:
    known_services: list[str] = []
    for message in messages or []:
        extracted = extract_case_entities(
            message_text(message),
            known_locations=get_known_locations(messages),
            allow_ai=False,
        )
        service = str(extracted.get("service", "")).strip()
        if service and service != "Not confirmed" and service not in known_services:
            known_services.append(service)
    return known_services


def _extract_location_candidate(text: str, known_locations: list[str] | None = None) -> str:
    for location in known_locations or []:
        if location and location.lower() in text.lower():
            return location
    patterns = [
        r"\bVillage\s+[A-Z]\b",
        r"\b(?:North|South|East|West)\s+Camp\b",
        r"\bBlock\s+\d+\b",
        r"\bZone\s+\d+\b",
        r"\bDistrict\s+\d+\b",
        r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\s+Camp\b",
        r"\b(?:in|at|for|near)\s+([A-Z][A-Za-z0-9]+(?:\s+[A-Z][A-Za-z0-9]+){0,3})\b",
        r"\b(?:in|at|for|near)\s+([A-Za-z][A-Za-z0-9]+(?:\s+[A-Za-z][A-Za-z0-9]+){0,4})\s+(?:may|will|because|due|is|was|has|have|needs|need|cannot|can't|could|should)\b",
    ]
    ignored_values = {
        "school feeding",
        "mobile clinic",
        "maternal health",
        "current provider",
        "the current provider",
        "current team",
        "the current team",
    }
    for pattern in patterns:
        match = re.search(pattern, text)
        if not match:
            continue
        value = match.group(1) if match.lastindex else match.group(0)
        value = value.strip()
        if value.lower() in ignored_values:
            continue
        return value
    return "Not confirmed"


def _extract_service_candidate(text: str) -> tuple[str, str]:
    normalized_text = text.lower()
    for pattern, service_name, category in _taxonomy_service_patterns() + SERVICE_PATTERNS:
        if re.search(pattern, normalized_text):
            return service_name, category
    return "Not confirmed", "Not confirmed"


def _extract_deadline_candidate(text: str) -> str:
    normalized_text = text.lower()
    for pattern in _taxonomy_deadline_patterns() + DEADLINE_PATTERNS:
        match = re.search(pattern, normalized_text, flags=re.IGNORECASE)
        if match:
            return match.group(0).strip()
    return "Not confirmed"


def _extract_affected_group_candidate(text: str) -> str:
    normalized_text = text.lower()
    for pattern, label in _taxonomy_affected_group_patterns() + AFFECTED_GROUP_PATTERNS:
        if re.search(pattern, normalized_text):
            return label
    return "Not confirmed"


def _extract_risk_reason_candidate(text: str) -> tuple[str, str]:
    normalized_text = text.lower()
    for pattern, reason, risk_type in _taxonomy_reason_patterns() + RISK_REASON_PATTERNS:
        if re.search(pattern, normalized_text):
            return reason, risk_type
    return "Not confirmed", "UNKNOWN"


def _generic_confidence(entities: dict[str, Any]) -> float:
    present = 0
    for key in ["service", "location", "deadline", "risk_reason", "risk_type"]:
        if str(entities.get(key, "")).strip() and str(entities.get(key, "")).strip() != "Not confirmed":
            present += 1
    return min(0.35 + (present * 0.12), 0.95)


def _generic_missing_information(entities: dict[str, Any]) -> list[str]:
    missing = []
    if entities.get("deadline") == "Not confirmed":
        missing.append("Deadline not confirmed.")
    if entities.get("affected_group") == "Not confirmed":
        missing.append("Affected group not confirmed.")
    if entities.get("service") == "Not confirmed":
        missing.append("Service not confirmed.")
    if entities.get("location") == "Not confirmed":
        missing.append("Location not confirmed.")
    return missing


def extract_case_entities(
    text: str,
    known_locations: list[str] | None = None,
    known_services: list[str] | None = None,
    allow_ai: bool = False,
) -> dict[str, Any]:
    service, service_category = _extract_service_candidate(text)
    location = _extract_location_candidate(text, known_locations)
    deadline = _extract_deadline_candidate(text)
    affected_group = _extract_affected_group_candidate(text)
    risk_reason, risk_type = _extract_risk_reason_candidate(text)

    entities = {
        "service": service,
        "location": location,
        "affected_group": affected_group,
        "deadline": deadline,
        "risk_reason": risk_reason,
        "risk_type": risk_type,
        "needed_service_category": service_category,
    }

    missing_core_fields = sum(
        1
        for value in [service, location, risk_reason, deadline]
        if value == "Not confirmed"
    )
    needs_ai = (
        len(str(text or "").split()) >= 8
        and missing_core_fields >= 1
    )
    if (
        allow_ai
        and _entity_ai_fallback_enabled()
        and needs_ai
        and (
            remote_ai.is_remote_ai_configured()
            or (os.getenv("GROQ_API_KEY") and Groq is not None)
        )
    ):
        try:
            print("AI entity extraction: call requested.")
            remote_content = remote_ai.extract_entities(
                (
                    "Extract the message into JSON only.\n"
                    "Allowed keys only: service, location, affected_group, deadline, risk_reason, risk_type.\n"
                    "Use exact string values from the message when possible.\n"
                    "If unclear, use \"Not confirmed\".\n"
                    f"Known locations: {', '.join(known_locations or [])}. "
                    f"Known services: {', '.join(known_services or [])}. "
                    f"Message: {text}"
                )
            )
            if remote_content is None and os.getenv("GROQ_API_KEY") and Groq is not None:
                client = Groq(api_key=os.getenv("GROQ_API_KEY"))
                response = client.chat.completions.create(
                    model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "You are a JSON-only extraction engine. "
                                "Return exactly one JSON object and nothing else. "
                                "Do not include markdown, code fences, commentary, headings, reasoning, or surrounding text. "
                                "Start with { and end with }. "
                                "Do not invent facts. Use \"Not confirmed\" when the message does not clearly provide a field."
                            ),
                        },
                        {
                            "role": "user",
                            "content": (
                                "Extract the message into JSON only.\n"
                                "Allowed keys only: service, location, affected_group, deadline, risk_reason, risk_type.\n"
                                "Use exact string values from the message when possible.\n"
                                "If unclear, use \"Not confirmed\".\n"
                                f"Known locations: {', '.join(known_locations or [])}. "
                                f"Known services: {', '.join(known_services or [])}. "
                                f"Message: {text}"
                            ),
                        },
                    ],
                    temperature=0,
                    max_completion_tokens=220,
                    top_p=1,
                    stream=False,
                    stop=None,
                )
                print("Secondary AI entity extraction: response received.")
                remote_content = str(response.choices[0].message.content or "").strip()
            if isinstance(remote_content, dict):
                parsed = remote_content
            else:
                content = str(remote_content or "").strip()
                if not content:
                    raise json.JSONDecodeError("Empty JSON payload", "", 0)
                parsed = _extract_json_object(content) if content else {}
            if not parsed:
                raise json.JSONDecodeError("Empty JSON payload", "", 0)
            for key in ["service", "location", "affected_group", "deadline", "risk_reason", "risk_type"]:
                parsed_value = str(parsed.get(key, "")).strip()
                if parsed_value and parsed_value.lower() != "not confirmed" and entities.get(key) == "Not confirmed":
                    entities[key] = parsed_value
        except Exception as error:
            print(f"Generic entity extraction fallback used ({error}).")

    entities["confidence"] = _generic_confidence(entities)
    entities["missing_information"] = _generic_missing_information(entities)
    return entities


def explain_evidence(case_data: dict[str, Any]) -> dict[str, Any]:
    return evidence_explainer.build_explainability_summary(case_data, case_data.get("evidence", []))


def summarize_crisis_context(evidence: list[dict[str, str]]) -> dict[str, Any]:
    highest_crisis = {
        "crisis_detected": False,
        "crisis_type": "None",
        "urgency_level": 0,
        "crisis_keywords_found": [],
    }

    for item in evidence:
        crisis_result = crisis_context.detect_crisis_signals(str(item.get("text", "")))
        if crisis_result["urgency_level"] > highest_crisis["urgency_level"]:
            highest_crisis = crisis_result
        elif crisis_result["urgency_level"] == highest_crisis["urgency_level"] and crisis_result["urgency_level"] > 0:
            merged_keywords = highest_crisis["crisis_keywords_found"] + crisis_result["crisis_keywords_found"]
            highest_crisis["crisis_keywords_found"] = list(dict.fromkeys(merged_keywords))

    urgency_level = int(highest_crisis.get("urgency_level", 0))
    return {
        "crisis_detected": urgency_level >= 1,
        "crisis_type": highest_crisis.get("crisis_type", "None") if urgency_level >= 1 else "None",
        "crisis_level": urgency_level,
        "urgency_label": crisis_context.get_urgency_label(urgency_level),
        "crisis_keywords_found": highest_crisis.get("crisis_keywords_found", []) if urgency_level >= 1 else [],
    }


def calculate_ai_confidence(
    risk_data: dict[str, Any],
    evidence: list[dict[str, str]],
    fallback_messages: list[Message],
    target_location: str,
) -> int:
    base_signal_score = calculate_confidence(fallback_messages, target_location)
    required_fields = [
        risk_data.get("service"),
        risk_data.get("location"),
        risk_data.get("affected_group"),
        risk_data.get("deadline"),
        risk_data.get("problem"),
        risk_data.get("needed_service_category") or risk_data.get("service_category"),
    ]
    populated_field_count = sum(1 for value in required_fields if str(value or "").strip())
    completeness_bonus = int((populated_field_count / len(required_fields)) * 6)
    evidence_bonus = min(len(evidence), 3) * 2

    if any(str(item.get("reason", "")).strip() for item in evidence):
        evidence_bonus += 1

    if str(risk_data.get("risk_level", "")).strip().lower() == "high" and str(risk_data.get("problem", "")).strip():
        evidence_bonus += 1

    return min(base_signal_score + completeness_bonus + evidence_bonus, 100)


def normalize_risk_data(risk_data: dict[str, Any], case_definition: dict[str, Any], fallback_messages: list[Message]) -> dict[str, Any]:
    needed_service_category = (
        risk_data.get("needed_service_category")
        or risk_data.get("service_category")
        or case_definition["service_category"]
    )
    normalized_evidence = normalize_evidence(risk_data.get("evidence")) or build_evidence(fallback_messages)
    confidence_score = calculate_ai_confidence(
        risk_data,
        normalized_evidence,
        fallback_messages,
        str(case_definition["location"]),
    )
    crisis_summary = summarize_crisis_context(normalized_evidence)
    boosted_confidence = crisis_context.boost_confidence(confidence_score, crisis_summary["crisis_level"])

    normalized = {
        "service": str(risk_data.get("service", case_definition["service"])),
        "location": str(risk_data.get("location", case_definition["location"])),
        "affected_group": str(risk_data.get("affected_group", case_definition["affected_group"])),
        "deadline": str(risk_data.get("deadline", case_definition["deadline"])),
        "risk_level": str(risk_data.get("risk_level", case_definition["risk_level"])),
        "confidence_score": max(0, min(int(boosted_confidence), 99)),
        "problem": str(risk_data.get("problem", case_definition["problem"])),
        "needed_service_category": str(needed_service_category),
        "service_category": str(needed_service_category),
        "current_team": str(risk_data.get("current_team", case_definition["current_team"])),
        "evidence": normalized_evidence,
        "crisis_detected": crisis_summary["crisis_detected"],
        "crisis_type": crisis_summary["crisis_type"],
        "crisis_level": crisis_summary["crisis_level"],
        "urgency_label": crisis_summary["urgency_label"],
        "crisis_keywords_found": crisis_summary["crisis_keywords_found"],
    }

    return normalized


def extract_risk_rule_based(messages: list[Message], target_location: str) -> dict[str, Any] | None:
    case_definition = get_case_definition(target_location)
    if not case_definition:
        return None

    matching_messages = collect_matching_messages(messages, target_location, case_definition)
    if not matching_messages:
        return None

    rule_based_risk = {
        "service": str(case_definition["service"]),
        "location": str(case_definition["location"]),
        "affected_group": str(case_definition["affected_group"]),
        "deadline": str(case_definition["deadline"] or infer_deadline(matching_messages)),
        "risk_level": str(case_definition["risk_level"]),
        "confidence_score": calculate_confidence(matching_messages, target_location),
        "problem": str(case_definition["problem"]),
        "needed_service_category": str(case_definition["service_category"]),
        "current_team": str(case_definition["current_team"]),
        "evidence": build_evidence(matching_messages),
    }
    return normalize_risk_data(rule_based_risk, case_definition, matching_messages)


def build_ai_prompt(messages: list[Message], location: str, case_definition: dict[str, Any]) -> str:
    serialized_messages = json.dumps(
        [
            {
                "channel": message_channel(message),
                "location": message_location(message) or location,
                "text": message_text(message),
            }
            for message in messages
        ],
        ensure_ascii=True,
        separators=(",", ":"),
    )
    return (
        "Continuity detects humanitarian services at risk of stopping. "
        "Given Slack-like messages, identify the service continuity risk for the target location. "
        "Return only valid JSON matching the schema. "
        "Use the strongest evidence from the messages. "
        f"Target location: {location}. "
        f"Known case hints: service={case_definition['service']}, needed_service_category={case_definition['service_category']}. "
        f"Messages: {serialized_messages}"
    )


def extract_risk_with_ai(messages: list[Message], location: str) -> dict[str, Any] | None:
    case_definition = get_case_definition(location)
    if not case_definition or not messages:
        return None

    print("Using AI extractor.")
    messages_payload = [
        {
            "role": "system",
            "content": (
                "You are a humanitarian service continuity analyst. "
                "Return only valid JSON that matches the provided schema."
            ),
        },
        {
            "role": "user",
            "content": build_ai_prompt(messages, location, case_definition),
        },
    ]

    content = remote_ai.extract_risk(build_ai_prompt(messages, location, case_definition))
    if content is None and os.getenv("GROQ_API_KEY") and Groq is not None:
        client = Groq(api_key=os.getenv("GROQ_API_KEY"))
        model = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
        response = client.chat.completions.create(
            model=model,
            messages=messages_payload,
            response_format={
                "type": "json_schema",
                "json_schema": AI_RESPONSE_SCHEMA,
            },
            temperature=0.2,
            max_completion_tokens=600,
            top_p=1,
            stream=False,
            stop=None,
        )
        content = str(response.choices[0].message.content or "").strip()
    if not content:
        return None
    parsed = content if isinstance(content, dict) else _extract_json_object(content)
    return normalize_risk_data(parsed, case_definition, messages)


def extract_risk_from_messages(
    messages: list[Message],
    target_location: str,
    allow_ai: bool = True,
    use_case_definitions: bool = False,
) -> dict[str, Any] | None:
    case_definition = get_case_definition(target_location) if use_case_definitions else None
    if not case_definition:
        known_locations = get_known_locations(messages)
        known_services = get_known_services(messages)
        query_entities = extract_case_entities(
            target_location,
            known_locations=known_locations,
            known_services=known_services,
            allow_ai=False,
        )
        matching_messages: list[Message] = []
        for message in messages:
            text = message_text(message)
            message_entities = extract_case_entities(
                text,
                known_locations=known_locations,
                known_services=known_services,
                allow_ai=False,
            )
            location_match = (
                query_entities.get("location") != "Not confirmed"
                and str(message_entities.get("location", "")).strip().lower() == str(query_entities.get("location", "")).strip().lower()
            )
            service_match = (
                query_entities.get("service") != "Not confirmed"
                and str(message_entities.get("service", "")).strip().lower() == str(query_entities.get("service", "")).strip().lower()
            )
            query_text_match = str(target_location or "").strip().lower() in text.lower()
            if location_match or service_match or query_text_match:
                matching_messages.append(message)

        if not matching_messages and str(query_entities.get("location", "")).strip() == "Not confirmed":
            return None

        combined_entities = dict(query_entities)
        for message in matching_messages:
            extracted = extract_case_entities(
                message_text(message),
                known_locations=known_locations,
                known_services=known_services,
                allow_ai=False,
            )
            for key in ["service", "location", "affected_group", "deadline", "risk_reason", "risk_type", "needed_service_category"]:
                current_value = str(combined_entities.get(key, "Not confirmed")).strip()
                if current_value in {"Not confirmed", "UNKNOWN"}:
                    combined_entities[key] = extracted.get(key, "Not confirmed")

        combined_entities["confidence"] = _generic_confidence(combined_entities)
        combined_entities["missing_information"] = _generic_missing_information(combined_entities)

        evidence = build_evidence(matching_messages)
        if not evidence:
            evidence = [
                {
                    "channel": message_channel(message),
                    "text": message_text(message),
                    "timestamp": message_timestamp(message),
                    "permalink": message_permalink(message),
                    "reason": f"{message_source(message)} - Matching risk evidence",
                }
                for message in matching_messages[:3]
            ]

        crisis_summary = summarize_crisis_context(evidence)
        confidence = int(round(max(combined_entities.get("confidence", 0.0), 0.45) * 100))
        confidence = crisis_context.boost_confidence(confidence, crisis_summary["crisis_level"])

        return {
            "service": str(combined_entities.get("service", "Not confirmed")),
            "location": str(combined_entities.get("location", target_location or "Not confirmed")),
            "affected_group": str(combined_entities.get("affected_group", "Not confirmed")),
            "deadline": str(combined_entities.get("deadline", "Not confirmed")),
            "risk_level": "High",
            "confidence_score": min(int(confidence), 99),
            "problem": str(combined_entities.get("risk_reason", "Not confirmed")),
            "risk_type": str(combined_entities.get("risk_type", "UNKNOWN")),
            "needed_service_category": str(combined_entities.get("needed_service_category", combined_entities.get("service", "Not confirmed"))),
            "service_category": str(combined_entities.get("needed_service_category", combined_entities.get("service", "Not confirmed"))),
            "current_team": "Not confirmed",
            "evidence": evidence,
            "crisis_detected": crisis_summary["crisis_detected"],
            "crisis_type": crisis_summary["crisis_type"],
            "crisis_level": crisis_summary["crisis_level"],
            "urgency_label": crisis_summary["urgency_label"],
            "crisis_keywords_found": crisis_summary["crisis_keywords_found"],
            "missing_information": combined_entities.get("missing_information", []),
        }

    matching_messages = collect_matching_messages(messages, target_location, case_definition)
    if not matching_messages:
        return None

    if not allow_ai:
        return extract_risk_rule_based(messages, target_location)

    if not remote_ai.is_remote_ai_configured() and not os.getenv("GROQ_API_KEY"):
        print("No remote AI credentials found. Using rule-based extractor.")
        return extract_risk_rule_based(messages, target_location)

    if not remote_ai.is_remote_ai_configured() and Groq is None:
        print("Fallback AI client not available. Using rule-based extractor.")
        return extract_risk_rule_based(messages, target_location)

    try:
        ai_risk = extract_risk_with_ai(matching_messages, target_location)
        if ai_risk:
            return ai_risk
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as error:
        print(f"AI extraction failed ({error}). Using rule-based extractor.")
    except Exception as error:
        print(f"AI extraction failed ({error}). Using rule-based extractor.")

    return extract_risk_rule_based(messages, target_location)
