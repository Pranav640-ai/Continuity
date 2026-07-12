import shutil
from pathlib import Path

import pytest

from modules import nlp_detector


def test_normalize_tokenizer_payload_handles_legacy_metaspace_schema():
    payload = {
        "type": "Sequence",
        "pretokenizers": [
            {
                "type": "Metaspace",
                "replacement": "\u2581",
                "prepend_scheme": "always",
                "split": True,
            }
        ],
    }

    normalized = nlp_detector._normalize_tokenizer_payload(payload)

    metaspace = normalized["pretokenizers"][0]
    assert metaspace["add_prefix_space"] is True
    assert "split" not in metaspace


def test_prepare_runtime_bundle_makes_suffixed_export_loadable(monkeypatch):
    repo_root = Path(__file__).resolve().parents[1]
    source_dir = repo_root / "model2"
    runtime_root = repo_root / ".test_model_runtime"

    if not source_dir.exists():
        pytest.skip("Optional local model2 export is not present in this workspace.")

    if runtime_root.exists():
        shutil.rmtree(runtime_root)

    monkeypatch.setattr(nlp_detector, "_RUNTIME_BUNDLE_ROOT", runtime_root)
    try:
        bundle_dir = nlp_detector._prepare_runtime_bundle(source_dir)

        assert bundle_dir is not None
        assert (bundle_dir / "config.json").exists()
        assert (bundle_dir / "label_maps.json").exists()
        assert (bundle_dir / "model.safetensors").exists()
        assert (bundle_dir / "tokenizer.json").exists()
        assert (bundle_dir / "tokenizer_config.json").exists()

        pytest.importorskip("transformers", reason="Local tokenizer validation is optional in hosted-only runtime.")
        from transformers import AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(bundle_dir, local_files_only=True)
        encoded = tokenizer("Fuel shortage in Village C", return_tensors="pt")

        assert encoded["input_ids"].shape[0] == 1
        assert encoded["input_ids"].shape[1] > 0
    finally:
        if runtime_root.exists():
            shutil.rmtree(runtime_root)


def test_apply_ensemble_binary_predictions_uses_threshold_union_and_max_score():
    result = nlp_detector._safe_zero_output("Funding ends next week")
    detector_outputs = [
        {
            "name": "models2",
            "probs_by_label": {
                "risk_label": 0.61,
                "crisis_label": 0.18,
                "autopilot_single_message_trigger": 0.20,
            },
            "thresholds": {
                "risk_label": 0.70,
                "crisis_label": 0.50,
                "autopilot_single_message_trigger": 0.50,
            },
        },
        {
            "name": "model1",
            "probs_by_label": {
                "risk_label": 0.76,
                "crisis_label": 0.22,
                "autopilot_single_message_trigger": 0.58,
            },
            "thresholds": {
                "risk_label": 0.70,
                "crisis_label": 0.50,
                "autopilot_single_message_trigger": 0.50,
            },
        },
    ]

    nlp_detector._apply_ensemble_binary_predictions(result, detector_outputs)

    assert result["risk_label"] == 1
    assert result["risk_score"] == 0.76
    assert result["should_store"] is True
    assert result["autopilot_single_message_trigger"] is True
    assert result["detector_models"] == ["models2", "model1"]
    assert result["fusion_strategy"] == "threshold_union_max_score"


def test_apply_case_entity_fallback_fills_missing_case_hints(monkeypatch):
    result = nlp_detector._safe_zero_output("Village B maternal health funding ends next week")
    result["risk_label"] = 1
    result["risk_type"] = "UNKNOWN"
    result["risk_type_raw"] = "UNKNOWN"

    hint_values = {
        "service_hint": "Not confirmed",
        "location_hint": "Not confirmed",
        "deadline_hint": "Not confirmed",
    }
    entities = nlp_detector._empty_entities()

    monkeypatch.setattr(
        nlp_detector,
        "extract_case_entities",
        lambda text, known_locations=None, known_services=None: {
            "service": "Maternal Health Mobile Clinic",
            "location": "Village B",
            "affected_group": "Mothers and children",
            "deadline": "next week",
            "risk_reason": "Funding is ending or paused.",
            "risk_type": "FUNDING",
        },
    )

    used = nlp_detector._apply_case_entity_fallback(result, "sample text", hint_values, entities)

    assert used is True
    assert hint_values["service_hint"] == "Maternal Health Mobile Clinic"
    assert hint_values["location_hint"] == "Village B"
    assert hint_values["deadline_hint"] == "next week"
    assert entities["locations"] == ["Village B"]
    assert entities["affected_groups"] == ["Mothers and children"]
    assert result["risk_type_raw"] == "FUNDING"
    assert result["risk_type"] == "FUNDING"


def test_apply_case_entity_fallback_skips_when_hosted_entities_already_cover_location_and_service():
    result = nlp_detector._safe_zero_output(
        "School feeding in Koramangala may stop by Friday because current stock is almost finished."
    )
    result["risk_label"] = 1
    result["risk_type"] = "STOCKOUT"
    result["risk_type_raw"] = "STOCKOUT"

    hint_values = {
        "service_hint": "School Feeding Program",
        "location_hint": "Not confirmed",
        "deadline_hint": "by friday",
    }
    entities = nlp_detector._empty_entities()
    entities["locations"] = ["Koramangala"]

    used = nlp_detector._apply_case_entity_fallback(result, "sample text", hint_values, entities)

    assert used is False


def test_hosted_pipeline_keeps_main_result_when_entity_fallback_errors(monkeypatch):
    monkeypatch.setattr(
        nlp_detector.remote_ai,
        "predict_all",
        lambda text: {
            "main": {
                "risk_label": 1,
                "risk_label_score": 0.9999,
                "crisis_label": 0,
                "crisis_label_score": 0.0,
                "autopilot_single_message_trigger": 0,
                "autopilot_single_message_trigger_score": 0.0001,
            },
            "risk_type": {
                "risk_type": "STOCKOUT",
                "confidence": 0.9999,
            },
            "ner": {
                "entities": [
                    {"token": "▁Kora", "label": "B-LOC"},
                    {"token": "mangala", "label": "I-LOC"},
                ]
            },
        },
    )
    monkeypatch.setattr(
        nlp_detector,
        "_apply_case_entity_fallback",
        lambda result, text, hint_values, entities: (_ for _ in ()).throw(RuntimeError("boom")),
    )

    result = nlp_detector._classify_with_hosted_pipeline(
        "School feeding in Koramangala may stop by Friday because current stock is almost finished."
    )

    assert result["risk_label"] == 1
    assert result["should_store"] is True
    assert result["risk_type"] == "STOCKOUT"
    assert result["location_hint"] == "Koramangala"


def test_recover_location_from_text_handles_lowercase_multiword_place():
    text = "School feeding in kundu uppalavadi may stop by Friday because current stock is almost finished."

    recovered = nlp_detector._recover_location_from_text(text, ["kundu", "uppalavadi"])

    assert recovered == "kundu uppalavadi"
