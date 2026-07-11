from __future__ import annotations

from modules import partner_candidate_detector


def test_generic_risk_message_does_not_create_partner_candidate():
    candidate = partner_candidate_detector.detect_partner_candidate(
        "Emergency supply delivery in West Camp may stop tomorrow because access is blocked and no replacement partner is confirmed.",
        known_locations=["West Camp"],
        known_services=["Emergency Supply Delivery"],
        approved_partner_names=[],
    )

    assert candidate is None


def test_service_name_is_not_partner_candidate():
    candidate = partner_candidate_detector.detect_partner_candidate(
        "Food distribution in Whitefield will pause next week because the supplier pulled out and no backup provider is available.",
        known_locations=["Whitefield"],
        known_services=["Food Distribution"],
        approved_partner_names=[],
    )

    assert candidate is None


def test_named_organization_candidate_is_detected_without_hosted_ai(monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("RISK_MAIN_URL", raising=False)
    monkeypatch.delenv("RISK_TYPE_URL", raising=False)
    monkeypatch.delenv("NER_URL", raising=False)

    candidate = partner_candidate_detector.detect_partner_candidate(
        "FoodLine can help cover school feeding in Village C this week.",
        known_locations=["Village C"],
        known_services=["School Feeding Program"],
        approved_partner_names=[],
    )

    assert candidate is not None
    assert candidate["candidate_name"] == "FoodLine"
