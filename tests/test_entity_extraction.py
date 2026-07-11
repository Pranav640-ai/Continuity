from core import risk_extractor


def test_generic_entity_extraction_for_custom_location():
    result = risk_extractor.extract_case_entities(
        "North Camp mobile clinic may stop next week because fuel funding ended.",
        known_locations=["North Camp"],
    )

    assert result["location"] == "North Camp"
    assert "mobile clinic" in result["service"].lower()
    assert result["deadline"].lower() == "next week"
    assert result["risk_type"] in {"FUNDING", "LOGISTICS"}
    assert "fuel" in result["risk_reason"].lower() or "fund" in result["risk_reason"].lower()


def test_known_location_still_extracts():
    result = risk_extractor.extract_case_entities(
        "Village C school feeding donor funding ends next month.",
        known_locations=["Village C"],
    )

    assert result["location"] == "Village C"
    assert result["service"] == "School Feeding Program"
    assert result["deadline"].lower() == "next month"


def test_taxonomy_file_extends_rule_based_detection():
    result = risk_extractor.extract_case_entities(
        "Immunization outreach in North Camp may stop before the next clinic because the vaccine fridge failed.",
        known_locations=["North Camp"],
    )

    assert result["location"] == "North Camp"
    assert result["service"] == "Immunization Outreach"
    assert result["risk_type"] == "LOGISTICS"
    assert "cold-chain" in result["risk_reason"].lower()


def test_extract_json_object_accepts_fenced_json():
    parsed = risk_extractor._extract_json_object(
        """```json
        {"service":"School Feeding Program","location":"Village C"}
        ```"""
    )

    assert parsed["service"] == "School Feeding Program"
    assert parsed["location"] == "Village C"


def test_extract_json_object_accepts_wrapped_text():
    parsed = risk_extractor._extract_json_object(
        'Here is the result: {"service":"Maternal Health Mobile Clinic","location":"Village B"}'
    )

    assert parsed["service"] == "Maternal Health Mobile Clinic"
    assert parsed["location"] == "Village B"
