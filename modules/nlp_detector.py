import json
import os
import re
import shutil
import tempfile
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from hashlib import md5
from pathlib import Path
from typing import Any

import torch
import torch.nn as nn
from safetensors.torch import load_file
from transformers import AutoConfig, AutoModel, AutoModelForSequenceClassification, AutoTokenizer

from core import crisis_context
from core.risk_extractor import extract_case_entities, get_known_locations, get_known_services
from modules import remote_ai


DEFAULT_THRESHOLD = 0.50
DEFAULT_BINARY_COLS = [
    "risk_label",
    "crisis_label",
    "autopilot_single_message_trigger",
]
DEFAULT_RISK_TYPES = [
    "FUNDING",
    "STOCKOUT",
    "PARTNER_GAP",
    "ACCESS",
    "STAFFING",
    "LOGISTICS",
    "SECURITY",
    "PROGRAM_SHUTDOWN",
    "UNKNOWN",
]

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_RUNTIME_BUNDLE_ROOT = Path(tempfile.gettempdir()) / "continuitybridge_model_bundles"

_LEGACY_MODEL_DIR = _PROJECT_ROOT / "models2"
_PREFERRED_MODEL_DIR = _PROJECT_ROOT / "models" / "continuitybridge_deberta_detector"
_FALLBACK_MODEL_DIR = _PROJECT_ROOT / "models"

_MAIN_MODEL_SOURCE_DIR = _LEGACY_MODEL_DIR
_MAIN_MODEL_FALLBACK_SOURCE_DIR = _PROJECT_ROOT / "model1"
_RISK_TYPE_MODEL_SOURCE_DIR = _PROJECT_ROOT / "model2"
_NER_MODEL_SOURCE_DIR = _PROJECT_ROOT / "model3"

_MODEL_DIR: Path | None = None
_MODEL_BUNDLE_DIR: Path | None = None
_RISK_TYPE_BUNDLE_DIR: Path | None = None
_NER_BUNDLE_DIR: Path | None = None
_MAIN_BINARY_DETECTORS: list["MainBinaryDetectorRuntime"] = []

_TOKENIZER = None
_MODEL = None
_RISK_TYPE_TOKENIZER = None
_RISK_TYPE_MODEL = None
_NER_TOKENIZER = None
_NER_MODEL = None

_MODEL_LOADED = False
_MODEL_KIND = "custom"
_THRESHOLDS: dict[str, float] = {}
_BINARY_COLS: list[str] = list(DEFAULT_BINARY_COLS)
_RISK_TYPES: list[str] = list(DEFAULT_RISK_TYPES)
_NER_ID_TO_LABEL: dict[int, str] = {}
_MAX_LEN = 160
_RISK_TYPE_MAX_LEN = 160
_NER_MAX_LEN = 160
_DEVICE = torch.device("cpu")


@dataclass
class MainBinaryDetectorRuntime:
    name: str
    source_dir: Path
    bundle_dir: Path
    tokenizer: Any
    model: Any
    model_kind: str
    binary_cols: list[str]
    thresholds: dict[str, float]
    max_len: int


@lru_cache(maxsize=1)
def _cached_known_locations() -> tuple[str, ...]:
    return tuple(get_known_locations())


@lru_cache(maxsize=1)
def _cached_known_services() -> tuple[str, ...]:
    return tuple(get_known_services())


class ContinuityBridgeModel(nn.Module):
    def __init__(self, model_dir: Path, num_binary: int, num_urgency: int, num_risk_types: int, dropout: float):
        super().__init__()
        config = AutoConfig.from_pretrained(model_dir, local_files_only=True)
        self.encoder = AutoModel.from_config(config)
        hidden_size = int(config.hidden_size)
        self.dropout = nn.Dropout(float(dropout))
        self.binary_head = nn.Linear(hidden_size, num_binary)
        self.urgency_head = nn.Linear(hidden_size, num_urgency)
        self.risk_type_head = nn.Linear(hidden_size, num_risk_types)

    def forward(self, input_ids, attention_mask, token_type_ids=None):
        kwargs = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if token_type_ids is not None:
            kwargs["token_type_ids"] = token_type_ids

        outputs = self.encoder(**kwargs)
        pooled = outputs.last_hidden_state[:, 0]
        pooled = self.dropout(pooled)
        return {
            "binary_logits": self.binary_head(pooled),
            "urgency_logits": self.urgency_head(pooled),
            "risk_type_logits": self.risk_type_head(pooled),
        }


class BinaryRiskModel(nn.Module):
    def __init__(self, model_dir: Path, num_labels: int, dropout: float):
        super().__init__()
        config = AutoConfig.from_pretrained(model_dir, local_files_only=True)
        self.encoder = AutoModel.from_config(config)
        hidden_size = int(config.hidden_size)
        self.dropout = nn.Dropout(float(dropout))
        self.classifier = nn.Linear(hidden_size, num_labels)

    def forward(self, input_ids, attention_mask, token_type_ids=None):
        kwargs = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if token_type_ids is not None:
            kwargs["token_type_ids"] = token_type_ids

        outputs = self.encoder(**kwargs)
        pooled = outputs.last_hidden_state[:, 0]
        pooled = self.dropout(pooled)
        return self.classifier(pooled)


class RiskTypeClassifier(nn.Module):
    def __init__(self, model_dir: Path, num_classes: int, dropout: float):
        super().__init__()
        config = AutoConfig.from_pretrained(model_dir, local_files_only=True)
        self.encoder = AutoModel.from_config(config)
        hidden_size = int(config.hidden_size)
        self.dropout = nn.Dropout(float(dropout))
        self.classifier = nn.Linear(hidden_size, num_classes)

    def forward(self, input_ids, attention_mask, token_type_ids=None):
        kwargs = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if token_type_ids is not None:
            kwargs["token_type_ids"] = token_type_ids

        outputs = self.encoder(**kwargs)
        pooled = outputs.last_hidden_state[:, 0]
        pooled = self.dropout(pooled)
        return self.classifier(pooled)


class NERModel(nn.Module):
    def __init__(self, model_dir: Path, num_labels: int, dropout: float):
        super().__init__()
        config = AutoConfig.from_pretrained(model_dir, local_files_only=True)
        self.encoder = AutoModel.from_config(config)
        hidden_size = int(config.hidden_size)
        self.dropout = nn.Dropout(float(dropout))
        self.classifier = nn.Linear(hidden_size, num_labels)

    def forward(self, input_ids, attention_mask, token_type_ids=None):
        kwargs = {
            "input_ids": input_ids,
            "attention_mask": attention_mask,
        }
        if token_type_ids is not None:
            kwargs["token_type_ids"] = token_type_ids

        outputs = self.encoder(**kwargs)
        sequence_output = self.dropout(outputs.last_hidden_state)
        return self.classifier(sequence_output)


def _resolve_single_model_dir() -> Path:
    if _LEGACY_MODEL_DIR.exists():
        return _LEGACY_MODEL_DIR
    if _PREFERRED_MODEL_DIR.exists():
        return _PREFERRED_MODEL_DIR
    return _FALLBACK_MODEL_DIR


def _resolve_enrichment_main_model_dir() -> Path | None:
    for candidate in (_MAIN_MODEL_SOURCE_DIR, _MAIN_MODEL_FALLBACK_SOURCE_DIR):
        if candidate.exists():
            return candidate
    return None


def _safe_zero_output(text: str) -> dict[str, Any]:
    return {
        "id": "",
        "split": "runtime",
        "text": text,
        "risk_score": 0.0,
        "crisis_score": 0.0,
        "autopilot_single_trigger_score": 0.0,
        "risk_label": 0,
        "crisis_label": 0,
        "should_store": False,
        "autopilot_single_message_trigger": False,
        "detector_models": [],
        "fusion_strategy": "",
        "entity_fallback_used": False,
        "urgency_level": 0,
        "urgency_confidence": 0.0,
        "category": "normal_coordination",
        "signal_type": "routine_update",
        "service_hint": "Not confirmed",
        "location_hint": "Not confirmed",
        "deadline_hint": "Not confirmed",
        "risk_type": "UNKNOWN",
        "risk_type_raw": "UNKNOWN",
        "risk_type_confidence": 0.0,
        "organizations": [],
        "people": [],
        "locations": [],
        "affected_groups": [],
        "quantities": [],
        "named_entities": {
            "organizations": [],
            "people": [],
            "locations": [],
            "affected_groups": [],
            "quantities": [],
        },
    }


def _read_json_file(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}


def _use_hosted_nlp() -> bool:
    return str(os.getenv("CONTINUITY_USE_HOSTED_NLP", "0")).strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _find_bundle_file(source_dir: Path, canonical_name: str) -> Path | None:
    exact_path = source_dir / canonical_name
    if exact_path.exists():
        return exact_path

    canonical_path = Path(canonical_name)
    pattern = f"{canonical_path.stem}*{canonical_path.suffix}"
    matches = sorted(source_dir.glob(pattern), key=lambda value: (len(value.name), value.name.lower()))
    return matches[0] if matches else None


def _build_bundle_fingerprint(source_dir: Path) -> str:
    fingerprint_parts: list[str] = []
    for path in sorted(source_dir.iterdir(), key=lambda value: value.name.lower()):
        if not path.is_file():
            continue
        try:
            stat = path.stat()
            fingerprint_parts.append(f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}")
        except OSError:
            fingerprint_parts.append(path.name)
    payload = "|".join(fingerprint_parts) or source_dir.name
    return md5(payload.encode("utf-8")).hexdigest()[:12]


def _normalize_tokenizer_payload(payload: Any) -> Any:
    if isinstance(payload, dict):
        if payload.get("type") == "Metaspace" and "split" in payload and "add_prefix_space" not in payload:
            payload["add_prefix_space"] = bool(payload.pop("split"))
        for key, value in list(payload.items()):
            payload[key] = _normalize_tokenizer_payload(value)
        return payload
    if isinstance(payload, list):
        return [_normalize_tokenizer_payload(item) for item in payload]
    return payload


def _prepare_runtime_bundle(source_dir: Path) -> Path | None:
    if not source_dir.exists():
        return None

    bundle_dir = _RUNTIME_BUNDLE_ROOT / f"{source_dir.name}_{_build_bundle_fingerprint(source_dir)}"
    bundle_dir.mkdir(parents=True, exist_ok=True)

    canonical_files = [
        "config.json",
        "tokenizer_config.json",
        "tokenizer.json",
        "label_maps.json",
        "model_meta.json",
        "thresholds.json",
        "special_tokens_map.json",
        "model.safetensors",
    ]

    for canonical_name in canonical_files:
        source_path = _find_bundle_file(source_dir, canonical_name)
        target_path = bundle_dir / canonical_name

        if source_path is None:
            continue

        if target_path.exists():
            continue

        if source_path.suffix == ".json":
            try:
                raw_json = json.loads(source_path.read_text(encoding="utf-8"))
                if source_path.name.startswith("tokenizer"):
                    raw_json = _normalize_tokenizer_payload(raw_json)
                target_path.write_text(json.dumps(raw_json, ensure_ascii=False), encoding="utf-8")
                continue
            except (OSError, ValueError, TypeError):
                pass

        try:
            shutil.copy2(source_path, target_path)
        except PermissionError:
            if not target_path.exists():
                raise

    required_paths = [
        bundle_dir / "config.json",
        bundle_dir / "tokenizer_config.json",
        bundle_dir / "tokenizer.json",
        bundle_dir / "model.safetensors",
    ]
    if not all(path.exists() for path in required_paths):
        return None

    return bundle_dir


def _load_thresholds(model_dir: Path) -> dict[str, float]:
    raw_data = _read_json_file(model_dir / "thresholds.json")
    thresholds: dict[str, float] = {}
    for label_name in _BINARY_COLS:
        raw_value = raw_data.get(label_name, DEFAULT_THRESHOLD)
        if isinstance(raw_value, dict):
            raw_value = raw_value.get("threshold", DEFAULT_THRESHOLD)
        try:
            thresholds[label_name] = float(raw_value)
        except (TypeError, ValueError):
            thresholds[label_name] = DEFAULT_THRESHOLD
    return thresholds


def _load_max_len(model_dir: Path, default_value: int = 160) -> int:
    model_meta = _read_json_file(model_dir / "model_meta.json")
    raw_max_len = model_meta.get("max_len")
    if raw_max_len is None:
        tokenizer_data = _read_json_file(model_dir / "tokenizer.json")
        raw_max_len = ((tokenizer_data.get("truncation") or {}).get("max_length"))
    try:
        return int(raw_max_len)
    except (TypeError, ValueError):
        return default_value


def _load_label_metadata(model_dir: Path) -> None:
    global _BINARY_COLS, _RISK_TYPES, _MAX_LEN

    config_data = _read_json_file(model_dir / "config.json")
    label_maps = _read_json_file(model_dir / "label_maps.json")
    model_meta = _read_json_file(model_dir / "model_meta.json")

    config_id2label = config_data.get("id2label") or {}
    ordered_config_labels: list[str] = []
    if isinstance(config_id2label, dict):
        try:
            ordered_config_labels = [
                str(config_id2label[key]).strip()
                for key in sorted(config_id2label.keys(), key=lambda value: int(value))
                if str(config_id2label[key]).strip()
            ]
        except Exception:
            ordered_config_labels = []

    binary_cols = (
        label_maps.get("binary_cols")
        or model_meta.get("binary_cols")
        or ordered_config_labels
        or DEFAULT_BINARY_COLS
    )
    risk_types = label_maps.get("risk_types") or model_meta.get("risk_types") or DEFAULT_RISK_TYPES

    _BINARY_COLS = [str(value).strip() for value in binary_cols if str(value).strip()] or list(DEFAULT_BINARY_COLS)
    _RISK_TYPES = [str(value).strip() for value in risk_types if str(value).strip()] or list(DEFAULT_RISK_TYPES)
    _MAX_LEN = _load_max_len(model_dir, 160)


def _load_binary_cols_for_model(model_dir: Path) -> list[str]:
    config_data = _read_json_file(model_dir / "config.json")
    label_maps = _read_json_file(model_dir / "label_maps.json")
    model_meta = _read_json_file(model_dir / "model_meta.json")

    config_id2label = config_data.get("id2label") or {}
    ordered_config_labels: list[str] = []
    if isinstance(config_id2label, dict):
        try:
            ordered_config_labels = [
                str(config_id2label[key]).strip()
                for key in sorted(config_id2label.keys(), key=lambda value: int(value))
                if str(config_id2label[key]).strip()
            ]
        except Exception:
            ordered_config_labels = []

    binary_cols = (
        label_maps.get("binary_cols")
        or model_meta.get("binary_cols")
        or ordered_config_labels
        or DEFAULT_BINARY_COLS
    )
    return [str(value).strip() for value in binary_cols if str(value).strip()] or list(DEFAULT_BINARY_COLS)


def _merge_binary_columns(detectors: list[MainBinaryDetectorRuntime]) -> list[str]:
    merged: list[str] = []
    for detector in detectors:
        for label_name in detector.binary_cols:
            if label_name not in merged:
                merged.append(label_name)
    return merged or list(DEFAULT_BINARY_COLS)


def _load_three_model_metadata(main_dir: Path, risk_type_dir: Path | None, ner_dir: Path | None) -> None:
    global _BINARY_COLS, _RISK_TYPES, _NER_ID_TO_LABEL, _MAX_LEN, _RISK_TYPE_MAX_LEN, _NER_MAX_LEN

    _load_label_metadata(main_dir)
    _MAX_LEN = _load_max_len(main_dir, _MAX_LEN)

    if risk_type_dir is not None:
        risk_type_label_maps = _read_json_file(risk_type_dir / "label_maps.json")
        risk_types = risk_type_label_maps.get("risk_types") or DEFAULT_RISK_TYPES
        _RISK_TYPES = [str(value).strip() for value in risk_types if str(value).strip()] or list(DEFAULT_RISK_TYPES)
        _RISK_TYPE_MAX_LEN = _load_max_len(risk_type_dir, _MAX_LEN)
    else:
        _RISK_TYPES = list(DEFAULT_RISK_TYPES)
        _RISK_TYPE_MAX_LEN = _MAX_LEN

    if ner_dir is not None:
        ner_label_maps = _read_json_file(ner_dir / "label_maps.json")
        raw_entity_labels = ner_label_maps.get("entity_labels") or {}
        parsed_labels: dict[int, str] = {}
        if isinstance(raw_entity_labels, dict):
            for key, value in raw_entity_labels.items():
                try:
                    parsed_labels[int(key)] = str(value).strip()
                except (TypeError, ValueError):
                    continue
        _NER_ID_TO_LABEL = parsed_labels
        _NER_MAX_LEN = _load_max_len(ner_dir, _MAX_LEN)
    else:
        _NER_ID_TO_LABEL = {}
        _NER_MAX_LEN = _MAX_LEN


def _load_main_binary_detector(source_dir: Path, detector_name: str) -> MainBinaryDetectorRuntime | None:
    bundle_dir = _prepare_runtime_bundle(source_dir)
    if bundle_dir is None:
        return None

    binary_cols = _load_binary_cols_for_model(bundle_dir)
    thresholds = _load_thresholds(bundle_dir)
    max_len = _load_max_len(bundle_dir, 160)
    model_kind = _detect_model_kind(bundle_dir)
    model_meta = _read_json_file(bundle_dir / "model_meta.json")
    dropout = float(model_meta.get("dropout", 0.10) or 0.10)

    try:
        tokenizer = AutoTokenizer.from_pretrained(bundle_dir, local_files_only=True)
        if model_kind == "sequence_classification":
            model = AutoModelForSequenceClassification.from_pretrained(bundle_dir, local_files_only=True)
        else:
            model = BinaryRiskModel(
                model_dir=bundle_dir,
                num_labels=len(binary_cols),
                dropout=dropout,
            )
            state_dict = load_file(str(bundle_dir / "model.safetensors"))
            model.load_state_dict(state_dict, strict=True)
        model.to(_DEVICE)
        if _DEVICE.type == "cpu":
            model.float()
        model.eval()
        return MainBinaryDetectorRuntime(
            name=detector_name,
            source_dir=source_dir,
            bundle_dir=bundle_dir,
            tokenizer=tokenizer,
            model=model,
            model_kind=model_kind,
            binary_cols=binary_cols,
            thresholds=thresholds,
            max_len=max_len,
        )
    except Exception:
        return None


def _detect_model_kind(model_dir: Path) -> str:
    config = _read_json_file(model_dir / "config.json")
    architectures = config.get("architectures") or []
    if any("SequenceClassification" in str(value) for value in architectures):
        return "sequence_classification"
    return "custom"


def _extract_basic_hints(text: str) -> dict[str, str]:
    normalized_text = str(text or "").strip()
    lowered = normalized_text.lower()

    service_hint = "Not confirmed"
    service_patterns = [
        ("School Feeding Program", ["school feeding", "school meals", "feeding program"]),
        ("Food Distribution", ["food distribution", "food stock", "meal supply", "meals supply", "meal stock"]),
        ("Maternal Health Mobile Clinic", ["maternal health mobile clinic", "maternal health", "mobile clinic"]),
        ("TB Medicine Distribution", ["tb medicine", "medicine distribution", "tb drug", "tb meds"]),
        ("Nutrition Support", ["nutrition support", "child nutrition", "nutrition program"]),
        ("Water Trucking", ["water trucking", "water truck", "wash trucking"]),
        ("Emergency Supply Delivery", ["emergency supply", "supply delivery", "relief delivery"]),
        ("Health Outreach", ["health outreach", "medical outreach", "clinic outreach"]),
    ]
    for service_name, patterns in service_patterns:
        if any(pattern in lowered for pattern in patterns):
            service_hint = service_name
            break

    location_hint = "Not confirmed"
    location_patterns = [
        r"\bVillage\s+[A-Z0-9]+\b",
        r"\bNorth Camp\b",
        r"\bSouth Camp\b",
        r"\bBlock\s+\d+\b",
        r"\bZone\s+\d+\b",
        r"\bDistrict\s+\d+\b",
        r"\b[A-Z][a-z]+\s+Camp\b",
    ]
    for pattern in location_patterns:
        match = re.search(pattern, normalized_text)
        if match:
            location_hint = match.group(0)
            break

    deadline_hint = "Not confirmed"
    deadline_patterns = [
        "today",
        "tomorrow",
        "this week",
        "next week",
        "next month",
        "within 48 hours",
        "in 3 days",
        "before end of month",
        "after july",
        "by friday",
    ]
    for pattern in deadline_patterns:
        if pattern in lowered:
            deadline_hint = pattern
            break

    return {
        "service_hint": service_hint,
        "location_hint": location_hint,
        "deadline_hint": deadline_hint,
    }


def _infer_risk_type_from_text(text: str) -> str:
    lowered = str(text or "").lower()
    risk_patterns = [
        ("FUNDING", ["funding ending", "funding ends", "funding ended", "donor pause", "donor funding", "funding cut", "budget gap"]),
        ("STOCKOUT", ["stockout", "stock out", "running out", "stock will finish", "food stock", "medicine stock", "last supply", "supplies exhausted"]),
        ("PARTNER_GAP", ["no partner", "no confirmed partner", "no replacement partner", "partner gap", "replacement not confirmed"]),
        ("ACCESS", ["access blocked", "road blocked", "flooding", "flooded road", "cannot reach", "access disrupted"]),
        ("STAFFING", ["staff shortage", "staffing gap", "team withdrawn", "no staff", "not enough staff"]),
        ("LOGISTICS", ["fuel shortage", "delivery delayed", "supplier delay", "truck breakdown", "logistics issue", "transport issue"]),
        ("SECURITY", ["security issue", "security incident", "conflict", "armed", "evacuation", "unsafe", "staff safety"]),
        ("PROGRAM_SHUTDOWN", ["program shutdown", "service stopped", "closure", "closing", "will stop", "paused indefinitely"]),
    ]
    for risk_type, patterns in risk_patterns:
        if any(pattern in lowered for pattern in patterns):
            return risk_type
    return "UNKNOWN"


def _infer_urgency_level(text: str, deadline_hint: str, risk_score: float, crisis_score: float) -> int:
    lowered = str(text or "").lower()
    deadline_value = str(deadline_hint or "").lower()

    if risk_score < 0.20 and crisis_score < 0.20:
        return 0
    if crisis_score >= 0.80 or any(term in lowered for term in ["today", "within 24 hours", "tonight", "immediately"]):
        return 3
    if (
        risk_score >= 0.90
        or any(term in deadline_value for term in ["tomorrow", "within 48 hours"])
        or any(term in lowered for term in ["tomorrow", "within 48 hours", "urgent", "critical"])
    ):
        return 3
    if (
        risk_score >= 0.70
        or any(term in deadline_value for term in ["this week", "in 3 days", "by friday"])
        or any(term in lowered for term in ["this week", "in 3 days", "by friday", "next 7 days"])
    ):
        return 2
    if (
        risk_score >= 0.45
        or any(term in deadline_value for term in ["next week", "next month", "before end of month"])
        or any(term in lowered for term in ["next week", "next month", "before end of month"])
    ):
        return 1
    return 0


def _derive_category(risk_label: int, crisis_label: int, should_store: bool, autopilot_trigger: bool) -> str:
    if risk_label and crisis_label:
        return "crisis_plus_service_risk"
    if crisis_label:
        return "crisis_only"
    if risk_label and autopilot_trigger:
        return "service_risk_high"
    if risk_label and should_store:
        return "service_risk_medium"
    if should_store:
        return "weak_signal"
    return "normal_coordination"


def _derive_signal_type(risk_type: str, crisis_label: int, should_store: bool) -> str:
    risk_type_map = {
        "FUNDING": "funding_gap",
        "STOCKOUT": "stockout",
        "PARTNER_GAP": "no_replacement_partner",
        "ACCESS": "access_blocked",
        "STAFFING": "staff_shortage",
        "LOGISTICS": "logistics_disruption",
        "SECURITY": "security_incident",
        "PROGRAM_SHUTDOWN": "program_shutdown",
        "UNKNOWN": "routine_update",
    }
    if crisis_label and risk_type == "UNKNOWN":
        return "crisis_context"
    if should_store:
        return risk_type_map.get(str(risk_type).strip().upper(), "operational_signal")
    return "routine_update"


def _append_unique(values: list[str], candidate: str) -> None:
    cleaned = str(candidate or "").strip()
    if cleaned and cleaned not in values:
        values.append(cleaned)


def _empty_entities() -> dict[str, list[str]]:
    return {
        "organizations": [],
        "people": [],
        "locations": [],
        "affected_groups": [],
        "quantities": [],
    }


def _decode_ner_entities(text: str, offsets: list[list[int]], pred_ids: list[int], attention_mask: list[int]) -> dict[str, list[str]]:
    label_to_key = {
        "ORG": "organizations",
        "PER": "people",
        "LOC": "locations",
        "AFF": "affected_groups",
        "QTY": "quantities",
    }
    entities = _empty_entities()
    active_label = ""
    active_start = 0
    active_end = 0

    def flush() -> None:
        nonlocal active_label, active_start, active_end
        if not active_label or active_end <= active_start:
            active_label = ""
            active_start = 0
            active_end = 0
            return
        entity_key = label_to_key.get(active_label)
        if entity_key:
            value = text[active_start:active_end].strip(" \n\r\t,.;:-")
            _append_unique(entities[entity_key], value)
        active_label = ""
        active_start = 0
        active_end = 0

    for index, pred_id in enumerate(pred_ids):
        if index >= len(offsets) or index >= len(attention_mask) or not int(attention_mask[index]):
            flush()
            continue

        start, end = offsets[index]
        if int(end) <= int(start):
            flush()
            continue

        label_name = _NER_ID_TO_LABEL.get(int(pred_id), "O")
        if not label_name or label_name == "O" or "-" not in label_name:
            flush()
            continue

        prefix, entity_label = label_name.split("-", 1)
        entity_label = entity_label.strip().upper()
        if prefix == "B" or entity_label != active_label or int(start) > active_end + 1:
            flush()
            active_label = entity_label
            active_start = int(start)
            active_end = int(end)
            continue

        active_end = int(end)

    flush()
    return entities


def _decode_hosted_ner_entities(payload: dict[str, Any] | None) -> dict[str, list[str]]:
    entities = _empty_entities()
    if not isinstance(payload, dict):
        return entities

    named_entities = payload.get("named_entities")
    if isinstance(named_entities, dict):
        for key in entities:
            values = named_entities.get(key, [])
            if isinstance(values, list):
                for value in values:
                    _append_unique(entities[key], str(value))
        return entities

    for key in entities:
        values = payload.get(key, [])
        if isinstance(values, list):
            for value in values:
                _append_unique(entities[key], str(value))

    raw_entities = payload.get("entities", [])
    if not isinstance(raw_entities, list):
        return entities

    current_label = ""
    current_tokens: list[str] = []
    label_to_key = {
        "ORG": "organizations",
        "PER": "people",
        "LOC": "locations",
        "AFF": "affected_groups",
        "QTY": "quantities",
    }

    def flush_hosted() -> None:
        nonlocal current_label, current_tokens
        if not current_label or not current_tokens:
            current_label = ""
            current_tokens = []
            return
        entity_key = label_to_key.get(current_label)
        if entity_key:
            value = "".join(current_tokens).replace("##", "").replace("▁", " ").strip(" \n\r\t,.;:-")
            value = re.sub(r"\s+", " ", value).strip()
            if value:
                _append_unique(entities[entity_key], value)
        current_label = ""
        current_tokens = []

    for item in raw_entities:
        if not isinstance(item, dict):
            continue
        token = str(item.get("token", "")).strip()
        label_name = str(item.get("label", "O")).strip().upper()
        if not token or label_name in {"", "O"}:
            flush_hosted()
            continue
        if "-" in label_name:
            prefix, entity_label = label_name.split("-", 1)
        else:
            prefix, entity_label = "B", label_name
        entity_label = entity_label.strip().upper()
        clean_token = token.replace("Ġ", " ").replace("▁", " ")
        if prefix == "B" or entity_label != current_label:
            flush_hosted()
            current_label = entity_label
            current_tokens = [clean_token]
        else:
            current_tokens.append(clean_token)

    flush_hosted()
    return entities


def _should_run_ner(result: dict[str, Any]) -> bool:
    return bool(
        result.get("should_store")
        or float(result.get("risk_score", 0.0) or 0.0) >= 0.45
        or float(result.get("crisis_score", 0.0) or 0.0) >= 0.45
    )


def _promote_obvious_risk_from_text(result: dict[str, Any], text: str) -> str | None:
    if int(result.get("risk_label", 0) or 0) == 1:
        return None

    inferred_risk_type = _infer_risk_type_from_text(text)
    if inferred_risk_type == "UNKNOWN":
        return None

    result["risk_label"] = 1
    result["risk_score"] = max(float(result.get("risk_score", 0.0) or 0.0), 0.55)
    result["should_store"] = True
    result["should_store_model_score"] = max(float(result.get("should_store_model_score", 0.0) or 0.0), 0.55)
    return inferred_risk_type


def _apply_rule_based_autopilot_and_crisis_backstop(
    result: dict[str, Any],
    text: str,
    hint_values: dict[str, str],
) -> str | None:
    lowered = str(text or "").lower()
    service_hint = str(hint_values.get("service_hint", "Not confirmed")).strip()
    location_hint = str(hint_values.get("location_hint", "Not confirmed")).strip()
    deadline_hint = str(hint_values.get("deadline_hint", "Not confirmed")).strip()

    inferred_risk_type = _infer_risk_type_from_text(text)
    crisis = crisis_context.detect_crisis_signals(text)

    crisis_level = int(crisis.get("urgency_level", 0) or 0)
    if crisis_level >= 1:
        result["crisis_label"] = 1
        result["crisis_score"] = max(float(result.get("crisis_score", 0.0) or 0.0), min(0.65 + (crisis_level * 0.10), 0.95))

    strong_risk_phrases = [
        "may stop",
        "will stop",
        "service stopped",
        "stopped",
        "cannot continue",
        "can't continue",
        "current provider cannot continue",
        "current team cannot continue",
        "stock is almost finished",
        "stock almost finished",
        "running out",
        "last supply",
        "no replacement partner",
        "no confirmed partner",
        "funding ends",
        "funding ending",
        "delivery delayed",
        "fuel shortage",
        "road blocked",
    ]
    matched_strong_phrases = [phrase for phrase in strong_risk_phrases if phrase in lowered]

    has_case_shape = service_hint != "Not confirmed" and location_hint != "Not confirmed"
    has_deadline = deadline_hint != "Not confirmed"
    explicit_service_continuity_risk = any(
        phrase in lowered
        for phrase in ["may stop", "will stop", "cannot continue", "service stopped", "stopped"]
    )

    if has_case_shape and (inferred_risk_type != "UNKNOWN" or matched_strong_phrases):
        result["should_store"] = True
        result["should_store_model_score"] = max(float(result.get("should_store_model_score", 0.0) or 0.0), 0.60)

    if has_case_shape and (explicit_service_continuity_risk or (has_deadline and len(matched_strong_phrases) >= 1)):
        result["risk_label"] = 1
        result["risk_score"] = max(float(result.get("risk_score", 0.0) or 0.0), 0.72)
        result["should_store"] = True
        result["should_store_model_score"] = max(float(result.get("should_store_model_score", 0.0) or 0.0), 0.72)

    if has_case_shape and (
        explicit_service_continuity_risk
        or len(matched_strong_phrases) >= 2
        or (inferred_risk_type != "UNKNOWN" and has_deadline)
        or crisis_level >= 2
    ):
        result["autopilot_single_message_trigger"] = True
        result["autopilot_single_trigger_score"] = max(float(result.get("autopilot_single_trigger_score", 0.0) or 0.0), 0.75)

    if inferred_risk_type != "UNKNOWN" and str(result.get("risk_type_raw", "UNKNOWN")).strip().upper() == "UNKNOWN":
        result["risk_type_raw"] = inferred_risk_type
    if inferred_risk_type != "UNKNOWN" and int(result.get("risk_label", 0) or 0) == 1 and str(result.get("risk_type", "UNKNOWN")).strip().upper() == "UNKNOWN":
        result["risk_type"] = inferred_risk_type

    return inferred_risk_type if inferred_risk_type != "UNKNOWN" else None


def _extract_quantity_hints(text: str) -> list[str]:
    matches = re.findall(
        r"\b\d[\d,]*(?:\s*(?:people|households|families|children|patients|staff|trucks|days|weeks|months))?\b",
        str(text or ""),
        flags=re.IGNORECASE,
    )
    quantities: list[str] = []
    for match in matches:
        _append_unique(quantities, match)
    return quantities


def _recover_location_from_text(text: str, location_fragments: list[str] | None = None) -> str:
    normalized_text = str(text or "").strip()
    if not normalized_text:
        return "Not confirmed"

    patterns = [
        r"\b(?:in|at|for|near)\s+([A-Za-z][A-Za-z0-9]+(?:\s+[A-Za-z][A-Za-z0-9]+){0,4})\s+(?:may|will|because|due|is|was|has|have|needs|need|cannot|can't|could|should)\b",
        r"\b(?:in|at|for|near)\s+([A-Za-z][A-Za-z0-9]+(?:\s+[A-Za-z][A-Za-z0-9]+){0,4})\b",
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
    condensed_fragments = [
        re.sub(r"\s+", "", str(fragment or "").lower())
        for fragment in (location_fragments or [])
        if str(fragment or "").strip()
    ]

    for pattern in patterns:
        for match in re.finditer(pattern, normalized_text, flags=re.IGNORECASE):
            candidate = str(match.group(1) if match.lastindex else match.group(0)).strip()
            if not candidate or candidate.lower() in ignored_values:
                continue
            condensed_candidate = re.sub(r"\s+", "", candidate.lower())
            if condensed_fragments:
                if all(fragment in condensed_candidate for fragment in condensed_fragments):
                    return candidate
            else:
                return candidate
    return "Not confirmed"


def _reset_runtime_state() -> None:
    global _MODEL_DIR, _MODEL_BUNDLE_DIR, _RISK_TYPE_BUNDLE_DIR, _NER_BUNDLE_DIR
    global _MAIN_BINARY_DETECTORS
    global _TOKENIZER, _MODEL, _RISK_TYPE_TOKENIZER, _RISK_TYPE_MODEL, _NER_TOKENIZER, _NER_MODEL
    global _MODEL_LOADED, _MODEL_KIND, _THRESHOLDS, _BINARY_COLS, _RISK_TYPES, _NER_ID_TO_LABEL
    global _MAX_LEN, _RISK_TYPE_MAX_LEN, _NER_MAX_LEN

    _MODEL_DIR = None
    _MODEL_BUNDLE_DIR = None
    _RISK_TYPE_BUNDLE_DIR = None
    _NER_BUNDLE_DIR = None
    _MAIN_BINARY_DETECTORS = []

    _TOKENIZER = None
    _MODEL = None
    _RISK_TYPE_TOKENIZER = None
    _RISK_TYPE_MODEL = None
    _NER_TOKENIZER = None
    _NER_MODEL = None

    _MODEL_LOADED = False
    _MODEL_KIND = "custom"
    _THRESHOLDS = {}
    _BINARY_COLS = list(DEFAULT_BINARY_COLS)
    _RISK_TYPES = list(DEFAULT_RISK_TYPES)
    _NER_ID_TO_LABEL = {}
    _cached_known_locations.cache_clear()
    _cached_known_services.cache_clear()
    _classify_message_cached.cache_clear()
    _MAX_LEN = 160
    _RISK_TYPE_MAX_LEN = 160
    _NER_MAX_LEN = 160


def _load_three_model_pipeline() -> bool:
    global _MODEL_DIR, _MODEL_BUNDLE_DIR, _RISK_TYPE_BUNDLE_DIR, _NER_BUNDLE_DIR
    global _MAIN_BINARY_DETECTORS
    global _TOKENIZER, _MODEL, _MODEL_LOADED, _MODEL_KIND, _THRESHOLDS, _BINARY_COLS, _MAX_LEN

    detector_candidates: list[tuple[str, Path]] = []
    if _MAIN_MODEL_SOURCE_DIR.exists():
        detector_candidates.append(("models2", _MAIN_MODEL_SOURCE_DIR))
    if _MAIN_MODEL_FALLBACK_SOURCE_DIR.exists():
        detector_candidates.append(("model1", _MAIN_MODEL_FALLBACK_SOURCE_DIR))

    if not detector_candidates:
        return False

    loaded_detectors: list[MainBinaryDetectorRuntime] = []
    for detector_name, detector_dir in detector_candidates:
        loaded_detector = _load_main_binary_detector(detector_dir, detector_name)
        if loaded_detector is not None:
            loaded_detectors.append(loaded_detector)

    if not loaded_detectors:
        return False

    primary_detector = loaded_detectors[0]
    risk_type_bundle_dir = _prepare_runtime_bundle(_RISK_TYPE_MODEL_SOURCE_DIR)
    ner_bundle_dir = _prepare_runtime_bundle(_NER_MODEL_SOURCE_DIR)

    _load_three_model_metadata(primary_detector.bundle_dir, risk_type_bundle_dir, ner_bundle_dir)
    _MAIN_BINARY_DETECTORS = loaded_detectors
    _BINARY_COLS = _merge_binary_columns(loaded_detectors)
    _MAX_LEN = max(detector.max_len for detector in loaded_detectors)
    _THRESHOLDS = dict(primary_detector.thresholds)

    _MODEL_DIR = primary_detector.source_dir
    _MODEL_BUNDLE_DIR = primary_detector.bundle_dir
    _RISK_TYPE_BUNDLE_DIR = risk_type_bundle_dir
    _NER_BUNDLE_DIR = ner_bundle_dir
    _TOKENIZER = primary_detector.tokenizer
    _MODEL = primary_detector.model
    _MODEL_KIND = "hybrid_ensemble_enrichment"
    _MODEL_LOADED = True
    return True


def _load_single_model_pipeline() -> bool:
    global _MODEL_DIR, _MODEL_BUNDLE_DIR, _TOKENIZER, _MODEL, _MODEL_LOADED, _MODEL_KIND, _THRESHOLDS

    model_dir = _resolve_single_model_dir()
    bundle_dir = _prepare_runtime_bundle(model_dir)
    if bundle_dir is None:
        return False

    _MODEL_DIR = model_dir
    _MODEL_BUNDLE_DIR = bundle_dir
    _load_label_metadata(bundle_dir)
    _THRESHOLDS = _load_thresholds(bundle_dir)
    _MODEL_KIND = _detect_model_kind(bundle_dir)

    try:
        _TOKENIZER = AutoTokenizer.from_pretrained(bundle_dir, local_files_only=True)
        if _MODEL_KIND == "sequence_classification":
            _MODEL = AutoModelForSequenceClassification.from_pretrained(bundle_dir, local_files_only=True)
        else:
            _MODEL = ContinuityBridgeModel(
                model_dir=bundle_dir,
                num_binary=len(_BINARY_COLS),
                num_urgency=4,
                num_risk_types=len(_RISK_TYPES),
                dropout=float(_read_json_file(bundle_dir / "model_meta.json").get("dropout", 0.20) or 0.20),
            )
            state_dict = load_file(str(bundle_dir / "model.safetensors"))
            _MODEL.load_state_dict(state_dict, strict=True)
        _MODEL.to(_DEVICE)
        if _DEVICE.type == "cpu":
            _MODEL.float()
        _MODEL.eval()
        _MODEL_LOADED = True
        return True
    except Exception:
        _TOKENIZER = None
        _MODEL = None
        _MODEL_LOADED = False
        return False


def _ensure_risk_type_model_loaded() -> bool:
    global _RISK_TYPE_TOKENIZER, _RISK_TYPE_MODEL

    if _RISK_TYPE_MODEL is not None and _RISK_TYPE_TOKENIZER is not None:
        return True
    if _RISK_TYPE_BUNDLE_DIR is None or not _RISK_TYPE_BUNDLE_DIR.exists():
        return False

    model_meta = _read_json_file(_RISK_TYPE_BUNDLE_DIR / "model_meta.json")
    dropout = float(model_meta.get("dropout", 0.10) or 0.10)

    try:
        _RISK_TYPE_TOKENIZER = AutoTokenizer.from_pretrained(_RISK_TYPE_BUNDLE_DIR, local_files_only=True)
        _RISK_TYPE_MODEL = RiskTypeClassifier(
            model_dir=_RISK_TYPE_BUNDLE_DIR,
            num_classes=len(_RISK_TYPES),
            dropout=dropout,
        )
        state_dict = load_file(str(_RISK_TYPE_BUNDLE_DIR / "model.safetensors"))
        _RISK_TYPE_MODEL.load_state_dict(state_dict, strict=True)
        _RISK_TYPE_MODEL.to(_DEVICE)
        if _DEVICE.type == "cpu":
            _RISK_TYPE_MODEL.float()
        _RISK_TYPE_MODEL.eval()
        return True
    except Exception:
        _RISK_TYPE_TOKENIZER = None
        _RISK_TYPE_MODEL = None
        return False


def _ensure_ner_model_loaded() -> bool:
    global _NER_TOKENIZER, _NER_MODEL

    if _NER_MODEL is not None and _NER_TOKENIZER is not None:
        return True
    if _NER_BUNDLE_DIR is None or not _NER_BUNDLE_DIR.exists() or not _NER_ID_TO_LABEL:
        return False

    model_meta = _read_json_file(_NER_BUNDLE_DIR / "model_meta.json")
    dropout = float(model_meta.get("dropout", 0.10) or 0.10)

    try:
        _NER_TOKENIZER = AutoTokenizer.from_pretrained(_NER_BUNDLE_DIR, local_files_only=True)
        _NER_MODEL = NERModel(
            model_dir=_NER_BUNDLE_DIR,
            num_labels=len(_NER_ID_TO_LABEL),
            dropout=dropout,
        )
        state_dict = load_file(str(_NER_BUNDLE_DIR / "model.safetensors"))
        _NER_MODEL.load_state_dict(state_dict, strict=True)
        _NER_MODEL.to(_DEVICE)
        if _DEVICE.type == "cpu":
            _NER_MODEL.float()
        _NER_MODEL.eval()
        return True
    except Exception:
        _NER_TOKENIZER = None
        _NER_MODEL = None
        return False


def load_model() -> bool:
    if _MODEL_LOADED and _TOKENIZER is not None and _MODEL is not None:
        return True

    _reset_runtime_state()

    if _resolve_enrichment_main_model_dir() is not None and _load_three_model_pipeline():
        return True

    _reset_runtime_state()
    return _load_single_model_pipeline()


def _apply_binary_predictions(result: dict[str, Any], binary_probs: torch.Tensor) -> None:
    for i, column_name in enumerate(_BINARY_COLS):
        probability = float(binary_probs[i])
        threshold = float(_THRESHOLDS.get(column_name, DEFAULT_THRESHOLD))
        predicted_label = int(probability >= threshold)

        if column_name == "risk_label":
            result["risk_score"] = probability
            result["risk_label"] = predicted_label
        elif column_name == "crisis_label":
            result["crisis_score"] = probability
            result["crisis_label"] = predicted_label
        elif column_name == "autopilot_single_message_trigger":
            result["autopilot_single_trigger_score"] = probability
            result["autopilot_single_message_trigger"] = bool(predicted_label)
        else:
            result[column_name] = predicted_label
            result[f"{column_name}_score"] = probability

    if "should_store" in _BINARY_COLS:
        result["should_store"] = bool(result.get("should_store", False))
        result["should_store_model_score"] = float(result.get("should_store_score", 0.0))
    else:
        result["should_store"] = bool(
            result["risk_score"] >= 0.70
            or result["crisis_score"] >= 0.65
            or result["autopilot_single_trigger_score"] >= 0.80
        )

    result["autopilot_single_message_trigger"] = bool(
        result["risk_score"] >= 0.90
        or result["autopilot_single_trigger_score"] >= float(_THRESHOLDS.get("autopilot_single_message_trigger", DEFAULT_THRESHOLD))
    )


def _predict_binary_probs_with_detector(detector: MainBinaryDetectorRuntime, text: str) -> dict[str, Any]:
    encoded = detector.tokenizer(
        text,
        padding=True,
        truncation=True,
        max_length=detector.max_len,
        return_tensors="pt",
    )
    encoded = {key: value.to(_DEVICE) for key, value in encoded.items()}

    with torch.no_grad():
        if detector.model_kind == "sequence_classification":
            outputs = detector.model(
                input_ids=encoded["input_ids"],
                attention_mask=encoded["attention_mask"],
                token_type_ids=encoded.get("token_type_ids"),
            )
            probabilities = torch.sigmoid(outputs.logits)[0].detach().cpu().tolist()
        else:
            logits = detector.model(
                input_ids=encoded["input_ids"],
                attention_mask=encoded["attention_mask"],
                token_type_ids=encoded.get("token_type_ids"),
            )
            probabilities = torch.sigmoid(logits)[0].detach().cpu().tolist()

    probs_by_label = {
        label_name: float(probabilities[index])
        for index, label_name in enumerate(detector.binary_cols)
        if index < len(probabilities)
    }
    return {
        "name": detector.name,
        "probs_by_label": probs_by_label,
        "thresholds": dict(detector.thresholds),
    }


def _apply_ensemble_binary_predictions(result: dict[str, Any], detector_outputs: list[dict[str, Any]]) -> None:
    fused_scores: dict[str, float] = {}
    fused_labels: dict[str, int] = {}

    for label_name in _BINARY_COLS:
        label_scores: list[float] = []
        threshold_hits: list[bool] = []
        for detector_output in detector_outputs:
            if label_name not in detector_output.get("probs_by_label", {}):
                continue
            probability = float(detector_output["probs_by_label"][label_name])
            threshold = float(detector_output.get("thresholds", {}).get(label_name, DEFAULT_THRESHOLD))
            label_scores.append(probability)
            threshold_hits.append(probability >= threshold)

        if not label_scores:
            continue

        fused_scores[label_name] = max(label_scores)
        fused_labels[label_name] = int(any(threshold_hits))

    result["detector_models"] = [str(item.get("name", "")).strip() for item in detector_outputs if str(item.get("name", "")).strip()]
    result["fusion_strategy"] = "threshold_union_max_score"

    result["risk_score"] = fused_scores.get("risk_label", 0.0)
    result["risk_label"] = fused_labels.get("risk_label", 0)
    result["crisis_score"] = fused_scores.get("crisis_label", 0.0)
    result["crisis_label"] = fused_labels.get("crisis_label", 0)
    result["autopilot_single_trigger_score"] = fused_scores.get("autopilot_single_message_trigger", 0.0)

    if "should_store" in fused_scores:
        result["should_store_score"] = fused_scores["should_store"]
        result["should_store_model_score"] = fused_scores["should_store"]
        result["should_store"] = bool(fused_labels.get("should_store", 0))
    else:
        result["should_store_score"] = 0.0
        result["should_store_model_score"] = max(
            float(result.get("risk_score", 0.0) or 0.0),
            float(result.get("crisis_score", 0.0) or 0.0),
            float(result.get("autopilot_single_trigger_score", 0.0) or 0.0),
        )
        result["should_store"] = bool(
            result["risk_score"] >= 0.45
            or result["crisis_score"] >= 0.45
            or result["autopilot_single_trigger_score"] >= 0.55
            or result["risk_label"] == 1
            or result["crisis_label"] == 1
        )

    result["autopilot_single_message_trigger"] = bool(
        fused_labels.get("autopilot_single_message_trigger", 0)
        or result["risk_score"] >= 0.90
        or result["autopilot_single_trigger_score"] >= 0.55
    )


def _entities_are_weak(entities: dict[str, list[str]]) -> bool:
    return sum(len(values) for values in entities.values()) == 0


def _apply_case_entity_fallback(
    result: dict[str, Any],
    text: str,
    hint_values: dict[str, str],
    entities: dict[str, list[str]],
) -> bool:
    has_service_signal = (
        hint_values.get("service_hint") != "Not confirmed"
        or bool(entities.get("organizations"))
    )
    has_location_signal = (
        hint_values.get("location_hint") != "Not confirmed"
        or bool(entities.get("locations"))
    )
    has_deadline_signal = hint_values.get("deadline_hint") != "Not confirmed"
    needs_fallback = (
        _entities_are_weak(entities)
        or not has_service_signal
        or not has_location_signal
        or not has_deadline_signal
        or (str(result.get("risk_type_raw", "UNKNOWN")).strip().upper() == "UNKNOWN")
    )
    if not needs_fallback:
        return False

    try:
        extracted = extract_case_entities(
            text,
            known_locations=list(_cached_known_locations()),
            known_services=list(_cached_known_services()),
            allow_ai=True,
        )
    except TypeError:
        extracted = extract_case_entities(
            text,
            known_locations=list(_cached_known_locations()),
            known_services=list(_cached_known_services()),
        )
    fallback_used = False

    fallback_service = str(extracted.get("service", "Not confirmed")).strip()
    if hint_values.get("service_hint") == "Not confirmed" and fallback_service != "Not confirmed":
        hint_values["service_hint"] = fallback_service
        fallback_used = True

    fallback_location = str(extracted.get("location", "Not confirmed")).strip()
    if hint_values.get("location_hint") == "Not confirmed" and fallback_location != "Not confirmed":
        hint_values["location_hint"] = fallback_location
        fallback_used = True
    if fallback_location != "Not confirmed" and not entities["locations"]:
        _append_unique(entities["locations"], fallback_location)
        fallback_used = True

    fallback_deadline = str(extracted.get("deadline", "Not confirmed")).strip()
    if hint_values.get("deadline_hint") == "Not confirmed" and fallback_deadline != "Not confirmed":
        hint_values["deadline_hint"] = fallback_deadline
        fallback_used = True

    fallback_affected_group = str(extracted.get("affected_group", "Not confirmed")).strip()
    if fallback_affected_group != "Not confirmed" and not entities["affected_groups"]:
        _append_unique(entities["affected_groups"], fallback_affected_group)
        fallback_used = True

    fallback_risk_type = str(extracted.get("risk_type", "UNKNOWN")).strip().upper() or "UNKNOWN"
    if str(result.get("risk_type_raw", "UNKNOWN")).strip().upper() == "UNKNOWN" and fallback_risk_type != "UNKNOWN":
        result["risk_type_raw"] = fallback_risk_type
        if int(result.get("risk_label", 0) or 0) == 1:
            result["risk_type"] = fallback_risk_type
        result["risk_type_confidence"] = max(float(result.get("risk_type_confidence", 0.0) or 0.0), 0.35)
        fallback_used = True

    if str(result.get("risk_type", "UNKNOWN")).strip().upper() == "UNKNOWN" and int(result.get("risk_label", 0) or 0) == 1 and fallback_risk_type != "UNKNOWN":
        result["risk_type"] = fallback_risk_type
        fallback_used = True

    return fallback_used


def _classify_with_three_model_pipeline(text: str) -> dict[str, Any]:
    result = _safe_zero_output(text)
    hint_values = _extract_basic_hints(text)
    result["id"] = f"runtime_{md5(text.encode('utf-8')).hexdigest()[:12]}"
    detector_outputs = [
        _predict_binary_probs_with_detector(detector, text)
        for detector in _MAIN_BINARY_DETECTORS
    ]
    _apply_ensemble_binary_predictions(result, detector_outputs)
    promoted_risk_type = _promote_obvious_risk_from_text(result, text)
    rule_based_risk_type = _apply_rule_based_autopilot_and_crisis_backstop(result, text, hint_values)
    promoted_risk_type = promoted_risk_type or rule_based_risk_type

    result["urgency_level"] = _infer_urgency_level(
        text,
        hint_values["deadline_hint"],
        float(result["risk_score"]),
        float(result["crisis_score"]),
    )
    result["urgency_confidence"] = 0.0

    if int(result["risk_label"]) == 1 and _ensure_risk_type_model_loaded():
        risk_encoded = _RISK_TYPE_TOKENIZER(
            text,
            padding=True,
            truncation=True,
            max_length=_RISK_TYPE_MAX_LEN,
            return_tensors="pt",
        )
        risk_encoded = {key: value.to(_DEVICE) for key, value in risk_encoded.items()}
        with torch.no_grad():
            risk_logits = _RISK_TYPE_MODEL(
                input_ids=risk_encoded["input_ids"],
                attention_mask=risk_encoded["attention_mask"],
                token_type_ids=risk_encoded.get("token_type_ids"),
            )
            risk_type_probs = torch.softmax(risk_logits, dim=-1)[0].detach().cpu()

        risk_type_id = int(torch.argmax(risk_type_probs).item())
        risk_type_raw = _RISK_TYPES[risk_type_id] if 0 <= risk_type_id < len(_RISK_TYPES) else "UNKNOWN"
        result["risk_type_raw"] = risk_type_raw
        result["risk_type_confidence"] = float(torch.max(risk_type_probs).item())
        result["risk_type"] = risk_type_raw
    else:
        inferred_risk_type = promoted_risk_type or _infer_risk_type_from_text(text)
        result["risk_type_raw"] = inferred_risk_type
        result["risk_type_confidence"] = 0.0
        result["risk_type"] = inferred_risk_type if result["risk_label"] == 1 else "UNKNOWN"

    entities = _empty_entities()
    if _should_run_ner(result) and _ensure_ner_model_loaded():
        ner_encoded = _NER_TOKENIZER(
            text,
            padding=True,
            truncation=True,
            max_length=_NER_MAX_LEN,
            return_offsets_mapping=True,
            return_tensors="pt",
        )
        offsets = ner_encoded.pop("offset_mapping")[0].detach().cpu().tolist()
        attention_mask = ner_encoded["attention_mask"][0].detach().cpu().tolist()
        ner_inputs = {key: value.to(_DEVICE) for key, value in ner_encoded.items()}

        with torch.no_grad():
            ner_logits = _NER_MODEL(
                input_ids=ner_inputs["input_ids"],
                attention_mask=ner_inputs["attention_mask"],
                token_type_ids=ner_inputs.get("token_type_ids"),
            )
            pred_ids = torch.argmax(ner_logits, dim=-1)[0].detach().cpu().tolist()
        entities = _decode_ner_entities(text, offsets, pred_ids, attention_mask)

    result["entity_fallback_used"] = _apply_case_entity_fallback(result, text, hint_values, entities)

    for key, values in entities.items():
        result[key] = values
    result["named_entities"] = dict(entities)

    recovered_location = _recover_location_from_text(text, entities.get("locations", []))
    if recovered_location != "Not confirmed":
        entities["locations"] = [recovered_location]
        result["locations"] = [recovered_location]
        result["named_entities"]["locations"] = [recovered_location]
        if hint_values["location_hint"] == "Not confirmed":
            hint_values["location_hint"] = recovered_location

    if hint_values["location_hint"] == "Not confirmed" and entities["locations"]:
        hint_values["location_hint"] = entities["locations"][0]
    if not result["locations"] and hint_values["location_hint"] != "Not confirmed":
        result["locations"] = [hint_values["location_hint"]]
        result["named_entities"]["locations"] = list(result["locations"])
    if not result["quantities"]:
        result["quantities"] = _extract_quantity_hints(text)
        result["named_entities"]["quantities"] = list(result["quantities"])

    result["category"] = _derive_category(
        int(result["risk_label"]),
        int(result["crisis_label"]),
        bool(result["should_store"]),
        bool(result["autopilot_single_message_trigger"]),
    )
    result["signal_type"] = _derive_signal_type(
        str(result["risk_type"]),
        int(result["crisis_label"]),
        bool(result["should_store"]),
    )
    result["service_hint"] = hint_values["service_hint"]
    result["location_hint"] = hint_values["location_hint"]
    result["deadline_hint"] = hint_values["deadline_hint"]
    return result


def _classify_with_single_model_pipeline(text: str) -> dict[str, Any]:
    encoded = _TOKENIZER(
        text,
        padding=True,
        truncation=True,
        max_length=_MAX_LEN,
        return_tensors="pt",
    )
    encoded = {key: value.to(_DEVICE) for key, value in encoded.items()}

    with torch.no_grad():
        if _MODEL_KIND == "sequence_classification":
            outputs = _MODEL(
                input_ids=encoded["input_ids"],
                attention_mask=encoded["attention_mask"],
                token_type_ids=encoded.get("token_type_ids"),
            )
            binary_probs = torch.sigmoid(outputs.logits)[0].detach().cpu()
            urgency_probs = None
            risk_type_probs = None
        else:
            outputs = _MODEL(
                input_ids=encoded["input_ids"],
                attention_mask=encoded["attention_mask"],
                token_type_ids=encoded.get("token_type_ids"),
            )
            binary_probs = torch.sigmoid(outputs["binary_logits"])[0].detach().cpu()
            urgency_probs = torch.softmax(outputs["urgency_logits"], dim=-1)[0].detach().cpu()
            risk_type_probs = torch.softmax(outputs["risk_type_logits"], dim=-1)[0].detach().cpu()

    result = _safe_zero_output(text)
    hint_values = _extract_basic_hints(text)
    result["id"] = f"runtime_{md5(text.encode('utf-8')).hexdigest()[:12]}"
    _apply_binary_predictions(result, binary_probs)
    rule_based_risk_type = _apply_rule_based_autopilot_and_crisis_backstop(result, text, hint_values)

    if urgency_probs is not None:
        result["urgency_level"] = int(torch.argmax(urgency_probs).item())
        result["urgency_confidence"] = float(torch.max(urgency_probs).item())
    else:
        result["urgency_level"] = _infer_urgency_level(
            text,
            hint_values["deadline_hint"],
            float(result["risk_score"]),
            float(result["crisis_score"]),
        )
        result["urgency_confidence"] = 0.0

    if risk_type_probs is not None:
        risk_type_id = int(torch.argmax(risk_type_probs).item())
        risk_type_raw = _RISK_TYPES[risk_type_id] if 0 <= risk_type_id < len(_RISK_TYPES) else "UNKNOWN"
        result["risk_type_raw"] = risk_type_raw
        result["risk_type_confidence"] = float(torch.max(risk_type_probs).item())
        result["risk_type"] = risk_type_raw if result["risk_label"] == 1 else "UNKNOWN"
    else:
        inferred_risk_type = rule_based_risk_type or _infer_risk_type_from_text(text)
        result["risk_type_raw"] = inferred_risk_type
        result["risk_type_confidence"] = 0.0
        result["risk_type"] = inferred_risk_type if result["risk_label"] == 1 else "UNKNOWN"

    result["category"] = _derive_category(
        int(result["risk_label"]),
        int(result["crisis_label"]),
        bool(result["should_store"]),
        bool(result["autopilot_single_message_trigger"]),
    )
    result["signal_type"] = _derive_signal_type(
        str(result["risk_type"]),
        int(result["crisis_label"]),
        bool(result["should_store"]),
    )
    result["service_hint"] = hint_values["service_hint"]
    result["location_hint"] = hint_values["location_hint"]
    result["deadline_hint"] = hint_values["deadline_hint"]
    return result


def _classify_with_hosted_pipeline(text: str) -> dict[str, Any]:
    payload = remote_ai.predict_all(text)
    if not isinstance(payload, dict):
        raise RuntimeError("Hosted NLP returned no usable payload")

    main = payload.get("main", payload if "risk_label" in payload else {})
    risk_type_payload = payload.get("risk_type", {})
    ner_payload = payload.get("ner", {})

    result = _safe_zero_output(text)
    hint_values = _extract_basic_hints(text)
    result["id"] = f"runtime_{md5(text.encode('utf-8')).hexdigest()[:12]}"
    result["text"] = text
    result["detector_models"] = ["hosted_nlp"]
    result["fusion_strategy"] = "hosted_remote_pipeline"

    if isinstance(main, dict):
        result["risk_score"] = float(main.get("risk_label_score", main.get("risk_score", 0.0)) or 0.0)
        result["crisis_score"] = float(main.get("crisis_label_score", main.get("crisis_score", 0.0)) or 0.0)
        result["autopilot_single_trigger_score"] = float(
            main.get("autopilot_single_message_trigger_score", main.get("autopilot_single_trigger_score", 0.0)) or 0.0
        )
        result["risk_label"] = int(main.get("risk_label", 0) or 0)
        result["crisis_label"] = int(main.get("crisis_label", 0) or 0)
        result["should_store"] = bool(
            main.get("should_store", False)
            or result["risk_label"] == 1
            or result["crisis_label"] == 1
            or result["risk_score"] >= 0.45
            or result["crisis_score"] >= 0.45
            or result["autopilot_single_trigger_score"] >= 0.55
        )
        result["autopilot_single_message_trigger"] = bool(
            main.get("autopilot_single_message_trigger", False)
            or result["risk_score"] >= 0.90
            or result["autopilot_single_trigger_score"] >= 0.55
        )
    rule_based_risk_type = _apply_rule_based_autopilot_and_crisis_backstop(result, text, hint_values)

    result["urgency_level"] = _infer_urgency_level(
        text,
        hint_values["deadline_hint"],
        float(result["risk_score"]),
        float(result["crisis_score"]),
    )
    result["urgency_confidence"] = 0.0

    if isinstance(risk_type_payload, dict):
        hosted_risk_type = str(risk_type_payload.get("risk_type", "")).strip().upper()
        if hosted_risk_type:
            result["risk_type_raw"] = hosted_risk_type
            result["risk_type_confidence"] = float(risk_type_payload.get("confidence", 0.0) or 0.0)
            result["risk_type"] = hosted_risk_type if result["risk_label"] == 1 else "UNKNOWN"
        else:
            inferred_risk_type = rule_based_risk_type or _infer_risk_type_from_text(text)
            result["risk_type_raw"] = inferred_risk_type
            result["risk_type_confidence"] = 0.0
            result["risk_type"] = inferred_risk_type if result["risk_label"] == 1 else "UNKNOWN"
    else:
        inferred_risk_type = rule_based_risk_type or _infer_risk_type_from_text(text)
        result["risk_type_raw"] = inferred_risk_type
        result["risk_type_confidence"] = 0.0
        result["risk_type"] = inferred_risk_type if result["risk_label"] == 1 else "UNKNOWN"

    entities = _decode_hosted_ner_entities(ner_payload)
    try:
        result["entity_fallback_used"] = _apply_case_entity_fallback(result, text, hint_values, entities)
    except Exception as error:
        print(f"Hosted NLP entity fallback skipped ({error}).")
        result["entity_fallback_used"] = False

    for key, values in entities.items():
        result[key] = values
    result["named_entities"] = dict(entities)

    if hint_values["location_hint"] == "Not confirmed" and entities["locations"]:
        hint_values["location_hint"] = entities["locations"][0]
    if not result["locations"] and hint_values["location_hint"] != "Not confirmed":
        result["locations"] = [hint_values["location_hint"]]
        result["named_entities"]["locations"] = list(result["locations"])
    if not result["quantities"]:
        result["quantities"] = _extract_quantity_hints(text)
        result["named_entities"]["quantities"] = list(result["quantities"])

    result["category"] = _derive_category(
        int(result["risk_label"]),
        int(result["crisis_label"]),
        bool(result["should_store"]),
        bool(result["autopilot_single_message_trigger"]),
    )
    result["signal_type"] = _derive_signal_type(
        str(result["risk_type"]),
        int(result["crisis_label"]),
        bool(result["should_store"]),
    )
    result["service_hint"] = hint_values["service_hint"]
    result["location_hint"] = hint_values["location_hint"]
    result["deadline_hint"] = hint_values["deadline_hint"]
    return result


@lru_cache(maxsize=256)
def _classify_message_cached(text: str) -> dict[str, Any]:
    if _use_hosted_nlp() and remote_ai.is_hosted_nlp_configured():
        try:
            return _classify_with_hosted_pipeline(text)
        except Exception as error:
            print(f"Hosted NLP pipeline failed ({error}). Falling back to local pipeline.")

    if not load_model():
        return _safe_zero_output(text)

    try:
        if _MODEL_KIND == "hybrid_ensemble_enrichment":
            return _classify_with_three_model_pipeline(text)
        return _classify_with_single_model_pipeline(text)
    except Exception:
        return _safe_zero_output(text)


def classify_message(text: str) -> dict[str, Any]:
    normalized_text = str(text or "")
    if not normalized_text.strip():
        return _safe_zero_output(normalized_text)
    return deepcopy(_classify_message_cached(normalized_text))


def health_check() -> dict[str, Any]:
    if _use_hosted_nlp() and remote_ai.is_hosted_nlp_configured():
        return {
            "pipeline": "hosted_remote",
            "model_path": remote_ai.get_risk_main_base_url(),
            "bundle_path": "",
            "model.safetensors exists": True,
            "tokenizer files exist": True,
            "thresholds.json exists": True,
            "label_maps.json exists": True,
            "model_meta.json exists": True,
            "binary_cols": _BINARY_COLS,
            "risk_types_count": len(_RISK_TYPES),
            "entity_labels_count": len(_NER_ID_TO_LABEL),
            "max_len": _MAX_LEN,
            "model_kind": "hosted_remote",
            "model_loaded": True,
            "ensemble_main_models": ["hosted_nlp"],
            "risk_type_model_path": remote_ai.get_risk_type_base_url(),
            "risk_type_model_bundle_path": "",
            "risk_type_model_weights_exist": True,
            "risk_type_model_loaded": True,
            "ner_model_path": remote_ai.get_ner_base_url(),
            "ner_model_bundle_path": "",
            "ner_model_weights_exist": True,
            "ner_model_loaded": True,
        }

    enrichment_main_model_dir = _resolve_enrichment_main_model_dir()
    using_three_model_pipeline = enrichment_main_model_dir is not None
    model_dir = enrichment_main_model_dir if using_three_model_pipeline else _resolve_single_model_dir()
    bundle_dir = _prepare_runtime_bundle(model_dir) if model_dir.exists() else None
    risk_type_bundle_dir = _prepare_runtime_bundle(_RISK_TYPE_MODEL_SOURCE_DIR) if _RISK_TYPE_MODEL_SOURCE_DIR.exists() else None
    ner_bundle_dir = _prepare_runtime_bundle(_NER_MODEL_SOURCE_DIR) if _NER_MODEL_SOURCE_DIR.exists() else None

    load_attempt = load_model()
    active_bundle_dir = _MODEL_BUNDLE_DIR or bundle_dir
    tokenizer_files_exist = bool(
        active_bundle_dir
        and (active_bundle_dir / "tokenizer_config.json").exists()
        and (active_bundle_dir / "tokenizer.json").exists()
    )

    if active_bundle_dir is not None:
        config_data = _read_json_file(active_bundle_dir / "config.json")
        metadata = _read_json_file(active_bundle_dir / "model_meta.json")
        label_maps = _read_json_file(active_bundle_dir / "label_maps.json")
    else:
        config_data = {}
        metadata = {}
        label_maps = {}

    config_id2label = config_data.get("id2label") or {}
    config_binary_cols: list[str] = []
    if isinstance(config_id2label, dict):
        try:
            config_binary_cols = [
                str(config_id2label[key]).strip()
                for key in sorted(config_id2label.keys(), key=lambda value: int(value))
                if str(config_id2label[key]).strip()
            ]
        except Exception:
            config_binary_cols = []

    main_weights_exist = bool(active_bundle_dir and (active_bundle_dir / "model.safetensors").exists())
    risk_type_weights_exist = bool(risk_type_bundle_dir and (risk_type_bundle_dir / "model.safetensors").exists())
    ner_weights_exist = bool(ner_bundle_dir and (ner_bundle_dir / "model.safetensors").exists())

    return {
        "pipeline": _MODEL_KIND if load_attempt else ("hybrid_ensemble_enrichment" if using_three_model_pipeline else _detect_model_kind(bundle_dir or model_dir)),
        "model_path": str(model_dir),
        "bundle_path": str(active_bundle_dir) if active_bundle_dir else "",
        "model.safetensors exists": main_weights_exist,
        "tokenizer files exist": tokenizer_files_exist,
        "thresholds.json exists": bool(active_bundle_dir and (active_bundle_dir / "thresholds.json").exists()),
        "label_maps.json exists": bool(active_bundle_dir and (active_bundle_dir / "label_maps.json").exists()),
        "model_meta.json exists": bool(active_bundle_dir and (active_bundle_dir / "model_meta.json").exists()),
        "binary_cols": label_maps.get("binary_cols") or metadata.get("binary_cols") or config_binary_cols or DEFAULT_BINARY_COLS,
        "risk_types_count": len(_RISK_TYPES if _RISK_TYPES else label_maps.get("risk_types", DEFAULT_RISK_TYPES)),
        "entity_labels_count": len(_NER_ID_TO_LABEL),
        "max_len": _MAX_LEN if load_attempt else _load_max_len(active_bundle_dir or model_dir, 160),
        "model_kind": _MODEL_KIND if load_attempt else _detect_model_kind(bundle_dir or model_dir),
        "model_loaded": bool(load_attempt and _MODEL_LOADED and _TOKENIZER is not None and _MODEL is not None),
        "ensemble_main_models": [detector.name for detector in _MAIN_BINARY_DETECTORS],
        "risk_type_model_path": str(_RISK_TYPE_MODEL_SOURCE_DIR) if _RISK_TYPE_MODEL_SOURCE_DIR.exists() else "",
        "risk_type_model_bundle_path": str(risk_type_bundle_dir) if risk_type_bundle_dir else "",
        "risk_type_model_weights_exist": risk_type_weights_exist,
        "risk_type_model_loaded": bool(_RISK_TYPE_MODEL is not None and _RISK_TYPE_TOKENIZER is not None),
        "ner_model_path": str(_NER_MODEL_SOURCE_DIR) if _NER_MODEL_SOURCE_DIR.exists() else "",
        "ner_model_bundle_path": str(ner_bundle_dir) if ner_bundle_dir else "",
        "ner_model_weights_exist": ner_weights_exist,
        "ner_model_loaded": bool(_NER_MODEL is not None and _NER_TOKENIZER is not None),
        "device": str(_DEVICE),
    }
