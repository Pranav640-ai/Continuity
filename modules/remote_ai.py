from __future__ import annotations

import json
import os
import re
from typing import Any

import requests


def get_remote_api_key() -> str:
    return str(os.getenv("API_KEY", "")).strip()


def get_remote_base_url() -> str:
    return get_llm_base_url()


def get_llm_base_url() -> str:
    return str(os.getenv("LLM_BASE_URL") or "").strip()


def get_risk_main_base_url() -> str:
    return str(os.getenv("RISK_MAIN_URL") or get_llm_base_url()).strip()


def get_risk_type_base_url() -> str:
    return str(os.getenv("RISK_TYPE_URL") or get_llm_base_url()).strip()


def get_ner_base_url() -> str:
    return str(os.getenv("NER_URL") or get_llm_base_url()).strip()


def get_remote_model_name() -> str:
    return "hosted endpoint default"


def is_remote_ai_configured() -> bool:
    return bool(get_remote_api_key() and (get_llm_base_url() or get_risk_main_base_url() or get_risk_type_base_url() or get_ner_base_url()))


def is_hosted_writing_configured() -> bool:
    return bool(get_remote_api_key() and get_llm_base_url())


def is_hosted_nlp_configured() -> bool:
    return bool(get_remote_api_key() and (get_risk_main_base_url() or get_risk_type_base_url() or get_ner_base_url()))


def _normalize_base_url(base_url: str) -> str:
    return str(base_url or "").strip().rstrip("/")


def _backend_label() -> str:
    return "HF AI"


def _headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "x-api-key": api_key,
        "Content-Type": "application/json",
    }


def _strip_wrappers(text: str) -> str:
    cleaned = str(text or "").strip()
    cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.IGNORECASE | re.DOTALL).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    return cleaned


def _extract_first_json_object(text: str) -> dict[str, Any]:
    cleaned = _strip_wrappers(text)
    if not cleaned:
        raise json.JSONDecodeError("Empty JSON payload", "", 0)

    start = cleaned.find("{")
    if start == -1:
        raise json.JSONDecodeError("No JSON object found", cleaned, 0)

    depth = 0
    in_string = False
    escape = False
    for index in range(start, len(cleaned)):
        char = cleaned[index]
        if escape:
            escape = False
            continue
        if char == "\\":
            escape = True
            continue
        if char == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return json.loads(cleaned[start : index + 1])

    raise json.JSONDecodeError("Incomplete JSON object", cleaned, start)


def _post_text(endpoint: str, text: str, purpose: str, base_url: str | None = None) -> dict[str, Any] | None:
    return _post_json(endpoint, {"text": str(text or "")}, purpose, base_url=base_url)


def _timeout_for_endpoint(endpoint: str) -> int:
    normalized_endpoint = str(endpoint or "").strip().lower().lstrip("/")
    endpoint_timeout_env_map = {
        "summarize-risk": ("HF_SUMMARIZE_RISK_TIMEOUT_SECONDS", "60"),
        "continuity-guide": ("HF_CONTINUITY_GUIDE_TIMEOUT_SECONDS", "75"),
        "handoff-brief": ("HF_HANDOFF_TIMEOUT_SECONDS", "90"),
        "extract-entities": ("HF_ENTITY_EXTRACTION_TIMEOUT_SECONDS", "45"),
        "extract-risk": ("HF_RISK_EXTRACTION_TIMEOUT_SECONDS", "45"),
        "partner-candidate": ("HF_PARTNER_DETECTION_TIMEOUT_SECONDS", "45"),
        "predict-main": ("HF_MAIN_DETECTOR_TIMEOUT_SECONDS", "45"),
        "predict-risk-type": ("HF_RISK_TYPE_TIMEOUT_SECONDS", "45"),
        "predict-ner": ("HF_NER_TIMEOUT_SECONDS", "45"),
        "predict": ("HF_NLP_TIMEOUT_SECONDS", "45"),
    }
    env_name, default_value = endpoint_timeout_env_map.get(
        normalized_endpoint,
        ("HF_DEFAULT_TIMEOUT_SECONDS", "60"),
    )
    try:
        return max(int(os.getenv(env_name, default_value) or default_value), 10)
    except (TypeError, ValueError):
        return max(int(default_value), 10)


def _post_json(endpoint: str, payload: dict[str, Any], purpose: str, base_url: str | None = None) -> dict[str, Any] | None:
    api_key = get_remote_api_key()
    resolved_base_url = _normalize_base_url(base_url or "")
    if not api_key or not resolved_base_url:
        print(f"{purpose}: skipped because API key or endpoint URL is not configured.")
        return None

    path_candidates = [endpoint.lstrip("/")]
    if endpoint.startswith("predict-"):
        path_candidates.append("predict")
        path_candidates.append("")

    last_error = ""
    timeout_seconds = _timeout_for_endpoint(endpoint)
    for path in path_candidates:
        url = resolved_base_url if not path else f"{resolved_base_url}/{path}"
        try:
            print(f"{_backend_label()} {purpose}: call requested via {url}")
            response = requests.post(
                url,
                headers=_headers(api_key),
                json=payload,
                timeout=timeout_seconds,
            )
            print(f"{_backend_label()} {purpose}: response received ({response.status_code})")
            response.raise_for_status()
            return response.json()
        except Exception as error:
            last_error = str(error)
            print(f"{_backend_label()} {purpose}: call failed via {url}: {error}")

    return None


def _extract_text_result(body: dict[str, Any] | None) -> str | None:
    if not isinstance(body, dict):
        return None

    for key in ("summary", "brief", "guide", "result", "response", "output", "content", "text"):
        value = body.get(key)
        if isinstance(value, str):
            cleaned = _strip_wrappers(value)
            if cleaned:
                return cleaned
    return None


def _print_pretty_response(label: str, payload: Any) -> None:
    try:
        if isinstance(payload, (dict, list)):
            pretty = json.dumps(payload, indent=2, ensure_ascii=False)
        else:
            pretty = str(payload or "").strip()
        if pretty:
            print(f"{_backend_label()} {label} result:\n{pretty}")
    except Exception:
        pass


def _extract_json_result(body: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(body, dict):
        return None

    direct_json_keys = {
        "risk_label",
        "risk_label_score",
        "risk_score",
        "crisis_label",
        "crisis_label_score",
        "crisis_score",
        "should_store",
        "should_store_score",
        "autopilot_single_message_trigger",
        "autopilot_single_message_trigger_score",
        "autopilot_single_trigger_score",
        "service",
        "location",
        "affected_group",
        "deadline",
        "risk_reason",
        "risk_type",
        "risk_level",
        "confidence_score",
        "problem",
        "needed_service_category",
        "current_team",
        "evidence",
        "is_partner_candidate",
        "candidate_name",
        "candidate_type",
        "service_hint",
        "location_hint",
        "confidence",
        "reason",
    }
    if any(key in body for key in direct_json_keys):
        return body

    for key in ("result", "response", "output", "content", "text"):
        value = body.get(key)
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            try:
                return _extract_first_json_object(value)
            except json.JSONDecodeError:
                continue
    return None


def extract_entities(text: str) -> dict[str, Any] | None:
    body = _post_text("extract-entities", text, "AI entity extraction", base_url=get_llm_base_url())
    result = _extract_json_result(body)
    if result is None:
        print("HF AI AI entity extraction: no usable JSON response.")
    else:
        _print_pretty_response("AI entity extraction", result)
    return result


def extract_risk(text: str) -> dict[str, Any] | None:
    body = _post_text("extract-risk", text, "AI risk extractor", base_url=get_llm_base_url())
    result = _extract_json_result(body)
    if result is None:
        print("HF AI AI risk extractor: no usable JSON response.")
    else:
        _print_pretty_response("AI risk extractor", result)
    return result


def detect_partner_candidate(text: str) -> dict[str, Any] | None:
    body = _post_text("partner-candidate", text, "AI partner detection", base_url=get_llm_base_url())
    result = _extract_json_result(body)
    if result is None:
        print("HF AI AI partner detection: no usable JSON response.")
    else:
        _print_pretty_response("AI partner detection", result)
    return result


def summarize_risk(text: str) -> str | None:
    body = _post_text("summarize-risk", text, "AI risk summary", base_url=get_llm_base_url())
    result = _extract_text_result(body)
    if result is None:
        print("HF AI AI risk summary: no usable text response.")
    else:
        _print_pretty_response("AI risk summary", result)
    return result


def generate_continuity_guide(text: str) -> str | None:
    body = _post_text("continuity-guide", text, "AI continuity guide", base_url=get_llm_base_url())
    result = _extract_text_result(body)
    if result is None:
        print("HF AI AI continuity guide: no usable text response.")
    else:
        _print_pretty_response("AI continuity guide", result)
    return result


def generate_handoff_brief(text: str) -> str | None:
    body = _post_text("handoff-brief", text, "AI handoff brief", base_url=get_llm_base_url())
    result = _extract_text_result(body)
    if result is None:
        print("HF AI AI handoff brief: no usable text response.")
    else:
        _print_pretty_response("AI handoff brief", result)
    return result


def predict_main(text: str) -> dict[str, Any] | None:
    body = _post_text("predict-main", text, "Hosted NLP main detector", base_url=get_risk_main_base_url())
    result = _extract_json_result(body)
    if result is None:
        print("HF AI Hosted NLP main detector: no usable JSON response.")
    else:
        _print_pretty_response("Hosted NLP main detector", result)
    return result


def predict_risk_type(text: str) -> dict[str, Any] | None:
    body = _post_text("predict-risk-type", text, "Hosted NLP risk type", base_url=get_risk_type_base_url())
    result = _extract_json_result(body)
    if result is None:
        print("HF AI Hosted NLP risk type: no usable JSON response.")
    else:
        _print_pretty_response("Hosted NLP risk type", result)
    return result


def predict_ner(text: str) -> dict[str, Any] | None:
    body = _post_text("predict-ner", text, "Hosted NLP NER", base_url=get_ner_base_url())
    result = _extract_json_result(body)
    if result is None and isinstance(body, dict):
        result = body
    if result is None:
        print("HF AI Hosted NLP NER: no usable JSON response.")
    else:
        _print_pretty_response("Hosted NLP NER", result)
    return result


def _should_run_hosted_followups(main: dict[str, Any] | None) -> bool:
    if not isinstance(main, dict):
        return False

    risk_label = int(main.get("risk_label", 0) or 0)
    crisis_label = int(main.get("crisis_label", 0) or 0)
    should_store = bool(main.get("should_store", False))
    risk_score = float(main.get("risk_label_score", main.get("risk_score", 0.0)) or 0.0)
    crisis_score = float(main.get("crisis_label_score", main.get("crisis_score", 0.0)) or 0.0)
    autopilot_score = float(
        main.get("autopilot_single_message_trigger_score", main.get("autopilot_single_trigger_score", 0.0)) or 0.0
    )

    return bool(
        risk_label == 1
        or crisis_label == 1
        or should_store
        or risk_score >= 0.45
        or crisis_score >= 0.45
        or autopilot_score >= 0.55
    )


def predict_all(text: str) -> dict[str, Any] | None:
    main = predict_main(text)
    if main is None:
        return None

    risk_type: dict[str, Any] | None = None
    ner: dict[str, Any] | None = None

    if _should_run_hosted_followups(main):
        risk_type = predict_risk_type(text)
        ner = predict_ner(text)

    return {
        "main": main or {},
        "risk_type": risk_type or {},
        "ner": ner or {},
    }


def warm_up_hosted_services() -> dict[str, bool]:
    sample_text = (
        "School feeding in Village K may stop by Friday because current stock is almost finished "
        "and the current provider cannot continue next week."
    )
    results = {
        "writing": False,
        "main_detector": False,
        "risk_type": False,
        "ner": False,
    }

    print("Hosted AI warm-up: starting")

    if is_hosted_writing_configured():
        try:
            results["writing"] = bool(summarize_risk(sample_text))
        except Exception as error:
            print(f"Hosted AI warm-up: writing failed ({error})")

    if is_hosted_nlp_configured():
        try:
            results["main_detector"] = bool(predict_main(sample_text))
        except Exception as error:
            print(f"Hosted AI warm-up: main detector failed ({error})")

        try:
            results["risk_type"] = bool(predict_risk_type(sample_text))
        except Exception as error:
            print(f"Hosted AI warm-up: risk type failed ({error})")

        try:
            results["ner"] = bool(predict_ner(sample_text))
        except Exception as error:
            print(f"Hosted AI warm-up: NER failed ({error})")

    print(f"Hosted AI warm-up: complete {results}")
    return results
