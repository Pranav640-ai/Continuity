from __future__ import annotations

import json
import re
from typing import Any

from modules.json_extract import extract_first_json_object
from modules import remote_ai

def _extract_json_object(text: str) -> dict[str, Any]:
    return extract_first_json_object(
        text,
        allowed_keys={
            "is_partner_candidate",
            "candidate_name",
            "candidate_type",
            "service_hint",
            "location_hint",
            "confidence",
            "reason",
        },
    )

try:
    from rapidfuzz import fuzz, process
except ImportError:
    fuzz = None
    process = None


TRIGGER_PHRASES = [
    "can help",
    "can support",
    "can cover temporarily",
    "can provide temporary cover",
    "may be able to cover",
    "may be able to help",
    "may be able to support",
    "may be able to step in",
    "has capacity",
    "has spare capacity",
    "has room for this",
    "has some room",
    "can take over",
    "ask",
    "check with",
    "available to support",
    "available to cover",
    "available for support",
    "available for this",
    "could cover",
    "could support",
    "could step in",
    "could take part",
    "could temporarily support",
    "might cover",
    "might support",
    "might step in",
    "reach out to",
    "contact",
    "can step in",
    "can fill the gap",
    "can assist",
    "can backstop",
    "can provide cover",
    "can provide support",
    "has room to help",
    "has room to support",
    "has space to support",
    "has bandwidth",
    "has team available",
    "could take over",
    "may cover",
    "may support",
    "is available",
    "is available to help",
    "is available to cover",
    "can bridge",
    "could bridge",
    "can backfill",
    "could backfill",
    "can absorb",
    "could absorb",
    "can fill in",
    "could fill in",
    "might be available",
    "may be available",
    "can respond",
    "could respond",
    "might respond",
    "loop in",
    "can continue service",
    "can maintain service",
    "can keep service running",
    "can keep this going",
    "can pick this up",
    "could pick this up",
    "can absorb this",
    "could absorb this",
    "can bridge this gap",
    "could bridge this gap",
    "can share coverage",
    "could share coverage",
    "can co deliver",
    "could co deliver",
    "can jointly support",
    "temporary cover",
    "shared coverage",
    "partial coverage",
    "backup provider",
    "alternate provider",
    "replacement partner",
    "replacement provider",
    "bridging support",
    "bridge support",
]

MISSPELLING_MAP = {
    "suport": "support",
    "supprot": "support",
    "supprt": "support",
    "spport": "support",
    "avaliable": "available",
    "avaiable": "available",
    "availble": "available",
    "capcity": "capacity",
    "capacitiy": "capacity",
    "abilty": "ability",
    "abel": "able",
    "hlep": "help",
    "hep": "help",
    "hlp": "help",
    "coevr": "cover",
    "cvoer": "cover",
    "tekeover": "takeover",
    "takover": "takeover",
    "partnr": "partner",
    "parnter": "partner",
    "replacment": "replacement",
    "repalcement": "replacement",
    "repacement": "replacement",
    "availabl": "available",
    "covere": "cover",
    "covr": "cover",
    "supoort": "support",
    "suppor": "support",
    "asist": "assist",
    "assit": "assist",
    "bridg": "bridge",
    "takeovr": "takeover",
    "orgnization": "organization",
    "coordnator": "coordinator",
    "availibility": "availability",
    "porvider": "provider",
    "providr": "provider",
    "replcement": "replacement",
    "replacemnt": "replacement",
    "temprary": "temporary",
    "temporay": "temporary",
    "continuty": "continuity",
    "respnse": "response",
    "suppot": "support",
    "capabale": "capable",
    "capble": "capable",
    "paertner": "partner",
    "patner": "partner",
    "ogr": "org",
    "bandwith": "bandwidth",
    "backfil": "backfill",
    "bakfill": "backfill",
}

TRIGGER_VERBS = {
    "help",
    "support",
    "cover",
    "assist",
    "backstop",
    "backfill",
    "bridge",
    "respond",
    "step",
    "take",
    "absorb",
    "fill",
    "provide",
    "maintain",
    "continue",
    "keep",
    "pick",
    "share",
    "co",
    "jointly",
}

AVAILABILITY_WORDS = {
    "available",
    "capacity",
    "room",
    "space",
    "able",
    "ready",
    "open",
    "bandwidth",
    "spare",
    "free",
    "capable",
}

SUGGESTION_WORDS = {
    "ask",
    "check",
    "contact",
    "reach",
    "maybe",
    "might",
    "could",
    "may",
    "can",
    "should",
    "try",
    "loop",
    "perhaps",
    "recommend",
    "suggest",
    "consider",
    "maybe",
}

SERVICE_GAP_WORDS = {
    "replacement",
    "takeover",
    "handoff",
    "gap",
    "covering",
    "coverage",
    "provider",
    "service",
    "continuity",
    "bridge",
    "temporary",
    "backup",
    "alternate",
    "partial",
    "shared",
    "maintain",
    "continue",
}

BANNED_PERSON_PREFIXES = {
    "patient",
    "child",
    "mother",
    "beneficiary",
    "mr",
    "ms",
    "mrs",
    "dr",
}

ORG_HINT_WORDS = {
    "aid",
    "relief",
    "care",
    "food",
    "line",
    "health",
    "ngo",
    "team",
    "group",
    "foundation",
    "partners",
    "services",
    "network",
    "committee",
    "society",
    "coalition",
    "unit",
    "association",
    "organization",
    "collective",
    "mission",
    "response",
    "initiative",
    "trust",
    "center",
    "centre",
    "church",
    "council",
    "community",
}

NON_PROVIDER_NAMES = {
    "backup provider",
    "current provider",
    "emergency food distribution",
    "feeding",
    "food",
    "food distribution",
    "food security",
    "health",
    "health outreach",
    "maternal health",
    "medicine",
    "nutrition",
    "nutrition support",
    "partner",
    "program",
    "programme",
    "provider",
    "replacement partner",
    "replacement provider",
    "school",
    "school feeding",
    "school feeding program",
    "school feeding programme",
    "service",
    "services",
    "supplier",
    "tb medicine",
}

NAME_AFTER_TRIGGER_PATTERNS = [
    re.compile(r"\b(?:ask|check with|contact|reach out to)\s+([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,4})"),
    re.compile(r"\b([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,4})\s+(?:can help|can support|could support|could cover|has capacity|can take over|can assist|can step in)"),
    re.compile(r"\b([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,4})\s+(?:could|might|may|can)\s+(?:step in|take over|bridge|backfill|help|support|cover|assist|respond)"),
    re.compile(r"\b(?:maybe|perhaps|try|loop in)\s+([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,4})"),
    re.compile(r"\b([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,4})\s+has\s+(?:capacity|room|space)"),
]


def normalize_text(text: str) -> str:
    normalized = str(text or "").lower()
    normalized = re.sub(r"[^\w\s]", " ", normalized)
    tokens = []
    for token in normalized.split():
        token = re.sub(r"(.)\1{2,}", r"\1", token)
        token = MISSPELLING_MAP.get(token, token)
        tokens.append(token)
    return " ".join(tokens)


def _phrase_match_score(text: str, phrase: str) -> float:
    if fuzz is None:
        return 0.0
    return fuzz.ratio(text, phrase) / 100.0


def _best_token_match(token: str, vocabulary: set[str]) -> tuple[str, float]:
    if process is None or fuzz is None or not vocabulary:
        return token, 0.0
    result = process.extractOne(token, list(vocabulary), scorer=fuzz.ratio)
    if not result:
        return token, 0.0
    best_word, best_score, _ = result
    return str(best_word), float(best_score) / 100.0


def _normalize_token(token: str) -> str:
    token = re.sub(r"(.)\1{2,}", r"\1", token.lower())
    token = MISSPELLING_MAP.get(token, token)
    vocabulary = TRIGGER_VERBS | AVAILABILITY_WORDS | SUGGESTION_WORDS | SERVICE_GAP_WORDS | {"partner", "organization", "team", "group", "provider"}
    best_word, best_score = _best_token_match(token, vocabulary)
    if best_score >= 0.84:
        return best_word
    return token


def _normalized_tokens(text: str) -> list[str]:
    normalized = str(text or "").lower()
    normalized = re.sub(r"[^\w\s]", " ", normalized)
    return [_normalize_token(token) for token in normalized.split() if token]


def has_partner_suggestion_trigger(text: str) -> bool:
    normalized = normalize_text(text)
    tokens = _normalized_tokens(text)
    if not normalized or not tokens:
        return False

    for phrase in TRIGGER_PHRASES:
        if phrase in normalized:
            return True
        phrase_tokens = phrase.split()
        phrase_length = len(phrase_tokens)
        for start_index in range(0, max(len(tokens) - phrase_length + 1, 0) + 1):
            window = " ".join(tokens[start_index : start_index + phrase_length])
            if _phrase_match_score(window, phrase) >= 0.84:
                return True

    token_set = set(tokens)
    verb_hits = sum(1 for token in tokens if token in TRIGGER_VERBS)
    suggestion_hits = sum(1 for token in tokens if token in SUGGESTION_WORDS)
    availability_hits = sum(1 for token in tokens if token in AVAILABILITY_WORDS)
    gap_hits = sum(1 for token in tokens if token in SERVICE_GAP_WORDS)

    org_shape_match = bool(
        re.search(r"\b[A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,4}\b", text)
    )

    weighted_score = 0.0
    if verb_hits:
        weighted_score += min(0.45, verb_hits * 0.2)
    if suggestion_hits:
        weighted_score += min(0.25, suggestion_hits * 0.12)
    if availability_hits:
        weighted_score += min(0.2, availability_hits * 0.1)
    if gap_hits:
        weighted_score += min(0.2, gap_hits * 0.1)
    if org_shape_match:
        weighted_score += 0.15
    if "partner" in token_set:
        weighted_score += 0.1

    paired_patterns = [
        {"check", "with"},
        {"reach", "out"},
        {"step", "in"},
        {"take", "over"},
        {"fill", "gap"},
        {"fill", "in"},
        {"loop", "in"},
        {"share", "coverage"},
        {"temporary", "cover"},
        {"replacement", "partner"},
        {"replacement", "provider"},
        {"bridge", "support"},
        {"backup", "provider"},
        {"alternate", "provider"},
        {"keep", "service"},
        {"continue", "service"},
    ]
    for pair in paired_patterns:
        if pair.issubset(token_set):
            weighted_score += 0.12
            break

    org_context_patterns = [
        r"\b(?:ask|check with|contact|reach out to|loop in|consider)\s+[A-Z][A-Za-z0-9&.\-]+",
        r"\b[A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,4}\s+(?:could|can|may|might)\s+(?:help|support|cover|assist|respond|bridge|backfill|take over|step in|continue)",
        r"\b[A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,4}\s+has\s+(?:capacity|room|space|bandwidth)",
    ]
    if any(re.search(pattern, text) for pattern in org_context_patterns):
        weighted_score += 0.18

    return weighted_score >= 0.55


def _looks_like_person(name: str) -> bool:
    cleaned = str(name or "").strip()
    if not cleaned:
        return True
    first_word = cleaned.split()[0].rstrip(".").lower()
    if first_word in BANNED_PERSON_PREFIXES:
        return True
    words = cleaned.split()
    if len(words) == 1:
        lowered = words[0].lower()
        return not any(hint in lowered for hint in ORG_HINT_WORDS)
    return False


def _is_non_provider_name(name: str) -> bool:
    cleaned = " ".join(str(name or "").strip(" .,-").split())
    if not cleaned:
        return True
    lowered = cleaned.lower()
    if lowered in NON_PROVIDER_NAMES:
        return True
    if len(lowered.split()) == 1 and lowered in {word for phrase in NON_PROVIDER_NAMES for word in phrase.split()}:
        return True
    return False


def _classify_candidate_type(name: str) -> str:
    cleaned = str(name or "").strip()
    if not cleaned:
        return "unknown"
    if _looks_like_person(cleaned):
        return "person"
    lowered = cleaned.lower()
    if any(hint in lowered for hint in ORG_HINT_WORDS):
        return "organization"
    return "team" if len(cleaned.split()) > 1 else "unknown"


def _extract_location_hint(text: str, known_locations: list[str] | None = None) -> str:
    known_locations = known_locations or []
    for location in known_locations:
        if location and location.lower() in text.lower():
            return location
    match = re.search(r"\bVillage\s+[A-Z]\b", text)
    return match.group(0) if match else ""


def _sanitize_location_hint(location_hint: str, text: str, known_locations: list[str] | None = None) -> str:
    candidate = str(location_hint or "").strip()
    if not candidate:
        return ""
    known_locations = known_locations or []
    lowered_text = text.lower()
    if candidate.lower() in lowered_text:
        return candidate
    for location in known_locations:
        normalized_location = str(location or "").strip()
        if normalized_location and normalized_location.lower() == candidate.lower() and normalized_location.lower() in lowered_text:
            return normalized_location
    return ""


def _extract_service_hint(text: str, known_services: list[str] | None = None) -> str:
    known_services = known_services or []
    normalized = normalize_text(text)
    for service in known_services:
        if not service:
            continue
        if normalize_text(service) in normalized:
            return service
    service_keywords = [
        "school feeding",
        "tb medicine",
        "maternal health",
        "nutrition support",
        "emergency food distribution",
        "food security",
        "health outreach",
    ]
    for keyword in service_keywords:
        if keyword in normalized:
            return keyword.title()
    return ""


def _extract_candidate_name_from_context(text: str) -> str:
    matches = re.findall(r"\b[A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,4}\b", text)
    for match in matches:
        candidate_name = str(match or "").strip(" .,-")
        if (
            not candidate_name
            or candidate_name.startswith("Village ")
            or re.fullmatch(r"(?:North|South|East|West)\s+Camp", candidate_name)
            or re.fullmatch(r"Block\s+\d+", candidate_name)
            or re.fullmatch(r"Zone\s+\d+", candidate_name)
            or re.fullmatch(r"District\s+\d+", candidate_name)
        ):
            continue
        if _looks_like_person(candidate_name):
            continue
        if _is_non_provider_name(candidate_name):
            continue
        return candidate_name

    lowered_text = str(text or "")
    org_phrase_patterns = [
        r"\b(local\s+(?:church|community|health|relief|aid)\s+(?:network|group|team|committee|council|association))\b",
        r"\b((?:community|church|health|relief|aid)\s+(?:network|group|team|committee|council|association))\b",
    ]
    for pattern in org_phrase_patterns:
        match = re.search(pattern, lowered_text, re.IGNORECASE)
        if not match:
            continue
        candidate_name = str(match.group(1) or "").strip(" .,-")
        if candidate_name and not _looks_like_person(candidate_name):
            return " ".join(word.capitalize() for word in candidate_name.split())
    return ""


def _extract_partner_candidate_with_regex(
    text: str,
    known_locations: list[str] | None = None,
    known_services: list[str] | None = None,
) -> dict[str, Any]:
    for pattern in NAME_AFTER_TRIGGER_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        candidate_name = str(match.group(1) or "").strip(" .,-")
        if _is_non_provider_name(candidate_name):
            continue
        candidate_type = _classify_candidate_type(candidate_name)
        return {
            "is_partner_candidate": candidate_type != "person",
            "candidate_name": candidate_name,
            "candidate_type": candidate_type,
            "service_hint": _extract_service_hint(text, known_services),
            "location_hint": _extract_location_hint(text, known_locations),
            "confidence": 0.7 if candidate_type != "person" else 0.1,
            "reason": "Detected from partner-support wording in the message.",
            "ai_used": False,
        }

    candidate_name = _extract_candidate_name_from_context(text)
    if candidate_name:
        candidate_type = _classify_candidate_type(candidate_name)
        return {
            "is_partner_candidate": candidate_type != "person",
            "candidate_name": candidate_name,
            "candidate_type": candidate_type,
            "service_hint": _extract_service_hint(text, known_services),
            "location_hint": _extract_location_hint(text, known_locations),
            "confidence": 0.68 if candidate_type != "person" else 0.1,
            "reason": "Detected from organization-style name near partner-support language.",
            "ai_used": False,
        }

    return {
        "is_partner_candidate": False,
        "candidate_name": "",
        "candidate_type": "unknown",
        "service_hint": _extract_service_hint(text, known_services),
        "location_hint": _extract_location_hint(text, known_locations),
        "confidence": 0.0,
        "reason": "",
        "ai_used": False,
    }


def extract_partner_candidate_with_ai(
    text: str,
    known_locations: list[str] | None = None,
    known_services: list[str] | None = None,
) -> dict[str, Any]:
    fallback = _extract_partner_candidate_with_regex(text, known_locations, known_services)

    prompt = (
        "Return exactly one JSON object and nothing else.\n"
        "No markdown. No code fences. No prose. No explanation. No headings. No surrounding text.\n"
        "Detect whether this Slack-like message suggests an organization, team, or group may provide service coverage.\n"
        "If the candidate is only an individual person name, return false.\n"
        "Do not invent partners.\n"
        "Extract only from the message text.\n"
        "Return this exact schema and no extra keys:\n"
        '{'
        '"is_partner_candidate": true, '
        '"candidate_name": "", '
        '"candidate_type": "organization|team|person|unknown", '
        '"service_hint": "", '
        '"location_hint": "", '
        '"confidence": 0.0, '
        '"reason": ""'
        '}\n'
        f"Known locations: {', '.join(known_locations or [])}\n"
        f"Known services: {', '.join(known_services or [])}\n"
        f"Message: {text}"
    )

    try:
        content = remote_ai.detect_partner_candidate(prompt)
        if not content:
            print("AI partner detection: empty response, using fallback.")
            return fallback
        parsed = content if isinstance(content, dict) else _extract_json_object(str(content))
        return {
            "is_partner_candidate": bool(parsed.get("is_partner_candidate", False)),
            "candidate_name": str(parsed.get("candidate_name", "")).strip(),
            "candidate_type": str(parsed.get("candidate_type", "unknown")).strip().lower(),
            "service_hint": str(parsed.get("service_hint", "")).strip(),
            "location_hint": _sanitize_location_hint(str(parsed.get("location_hint", "")).strip(), text, known_locations),
            "confidence": float(parsed.get("confidence", 0.0) or 0.0),
            "reason": str(parsed.get("reason", "")).strip(),
            "ai_used": True,
        }
    except Exception as error:
        print(f"AI partner detection failed: {error}")
        return fallback


def detect_partner_candidate(
    text: str,
    known_locations: list[str] | None = None,
    known_services: list[str] | None = None,
    approved_partner_names: list[str] | None = None,
    has_pending_duplicate: bool = False,
) -> dict[str, Any] | None:
    if not has_partner_suggestion_trigger(text):
        return None

    fallback_candidate = _extract_partner_candidate_with_regex(text, known_locations, known_services)
    if not str(fallback_candidate.get("candidate_name", "")).strip():
        return None

    candidate = fallback_candidate
    if remote_ai.is_remote_ai_configured():
        ai_candidate = extract_partner_candidate_with_ai(text, known_locations, known_services)
        if str(ai_candidate.get("candidate_name", "")).strip():
            candidate = ai_candidate
    candidate_name = str(candidate.get("candidate_name", "")).strip()
    candidate_type = str(candidate.get("candidate_type", "unknown")).strip().lower()
    confidence = float(candidate.get("confidence", 0.0) or 0.0)
    approved_partner_names = [str(name).strip().lower() for name in (approved_partner_names or []) if str(name).strip()]

    if confidence < 0.65:
        return None
    if not candidate_name:
        return None
    if candidate_type == "person":
        return None
    if _looks_like_person(candidate_name):
        return None
    if _is_non_provider_name(candidate_name):
        return None
    if candidate_name.lower() in approved_partner_names:
        return None
    if has_pending_duplicate:
        return None

    return candidate
