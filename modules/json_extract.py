from __future__ import annotations

import json
import re
from typing import Any


def _clean_json_candidate(text: str) -> str:
    normalized_text = str(text or "").strip()
    normalized_text = re.sub(r"<think>.*?</think>", "", normalized_text, flags=re.IGNORECASE | re.DOTALL).strip()
    normalized_text = re.sub(r"^```(?:json)?\s*", "", normalized_text, flags=re.IGNORECASE).strip()
    normalized_text = re.sub(r"\s*```$", "", normalized_text).strip()
    return normalized_text


def _find_matching_brace(text: str, start_index: int) -> int:
    depth = 0
    in_string = False
    escape = False

    for index in range(start_index, len(text)):
        char = text[index]

        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
            continue

        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index

    return -1


def _normalize_field_key(raw_key: str) -> str:
    normalized_key = re.sub(r"[^a-z0-9]+", "_", str(raw_key or "").strip().lower())
    return normalized_key.strip("_")


def _extract_key_value_fields(text: str, allowed_keys: set[str] | None = None) -> dict[str, Any]:
    allowed = {str(item).strip().lower() for item in (allowed_keys or set()) if str(item).strip()}
    extracted: dict[str, Any] = {}

    for raw_line in str(text or "").splitlines():
        line = str(raw_line or "").strip()
        if not line:
            continue

        line = re.sub(r"^[\-\*\u2022\>\s]+", "", line).strip()
        match = re.match(r'^"?([A-Za-z0-9 _-]+)"?\s*[:=-]\s*(.+?)\s*[,]?$', line)
        if not match:
            continue

        key = _normalize_field_key(match.group(1))
        if allowed and key not in allowed:
            continue

        value = str(match.group(2) or "").strip()
        value = value.strip("`").strip()
        value = re.sub(r'^[\'"]|[\'"]$', "", value).strip()
        if value:
            extracted[key] = value

    return extracted


def extract_first_json_object(text: str, allowed_keys: set[str] | None = None) -> dict[str, Any]:
    normalized_text = _clean_json_candidate(text)
    if not normalized_text:
        raise json.JSONDecodeError("Empty JSON payload", normalized_text, 0)

    try:
        parsed = json.loads(normalized_text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", normalized_text):
        start_index = match.start()
        end_index = _find_matching_brace(normalized_text, start_index)
        if end_index == -1:
            continue

        candidate = normalized_text[start_index : end_index + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            try:
                parsed, _ = decoder.raw_decode(candidate)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue

    extracted_fields = _extract_key_value_fields(normalized_text, allowed_keys=allowed_keys)
    if extracted_fields:
        return extracted_fields

    raise json.JSONDecodeError("No JSON object found", normalized_text, 0)
