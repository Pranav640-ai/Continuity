from __future__ import annotations

import app
import database
import pytest
from modules import state_machine


@pytest.fixture(autouse=True)
def clear_active_case_state():
    app.CASES.clear()
    app.set_active_case_location(None)
    yield
    app.CASES.clear()
    app.set_active_case_location(None)


def _case(location: str, service: str = "School Feeding Program", status: str = state_machine.DETECTED):
    return {
        "id": f"case_{location.lower().replace(' ', '_')}",
        "location": location,
        "service": service,
        "affected_group": "People in need",
        "deadline": "next week",
        "status": status,
        "confidence_score": 80,
        "problem": "Service may stop without replacement coverage.",
        "evidence": [],
    }


def _all_text(blocks: list[dict]) -> str:
    chunks: list[str] = []
    for block in blocks:
        text = ((block.get("text") or {}).get("text") or "")
        if text:
            chunks.append(text)
        for field in block.get("fields", []):
            field_text = str(field.get("text", "") or "")
            if field_text:
                chunks.append(field_text)
    return "\n".join(chunks)


def test_empty_workspace_does_not_surface_placeholder_case(temp_db):
    assert app.get_active_risk_data() == {}

    blocks = app.build_risk_card_blocks({})
    text = _all_text(blocks)

    assert "No active cases" in text
    assert "Service not confirmed at risk" not in text
    assert "Location not confirmed" not in text


def test_dashboard_caps_case_list_and_points_to_full_directory(temp_db):
    for index in range(6):
        database.save_case(_case(f"Village {index + 1}"))

    blocks = app.build_dashboard_card_blocks(app.get_active_risk_data())
    text = _all_text(blocks)

    assert "Village" in text
    assert "_+2 more case(s)." in text
    assert "/continuity locations" in text


def test_action_guard_reports_missing_active_case(temp_db):
    responses: list[dict] = []

    result = app.require_active_case_for_action(lambda **kwargs: responses.append(kwargs), "find cover")

    assert result is None
    assert responses
    assert "No active case is selected" in responses[0]["text"]


def test_route_display_drops_placeholder_when_user_route_exists():
    assert app.format_route_display("Unknown", "U123") == "<@U123>"
    assert app.format_route_display("not confirmed", "U123") == "<@U123>"


def test_linked_partner_user_can_manage_own_route(temp_db):
    database.add_partner_user("CareBridge", "U123", added_by="UADMIN")

    assert app.can_manage_partner_route("U123", "CareBridge") is True
    assert app.can_manage_partner_route("U999", "CareBridge") is False


def test_partner_route_reference_classification():
    assert app.classify_partner_route_reference("#partner-carebridge") == "CHANNEL"
    assert app.classify_partner_route_reference("C123ABC") == "CHANNEL"
    assert app.classify_partner_route_reference("@pranav") == "USER"
    assert app.classify_partner_route_reference("<@U123ABC>") == "USER"
    assert app.classify_partner_route_reference("carebridge") == "UNKNOWN"


def test_workspace_setup_requires_core_routing_before_workflow(temp_db):
    assert app.is_workspace_setup_complete() is False
    assert "approval channel" in app.get_setup_missing_items()
    assert app.is_command_allowed_before_setup("health") is True
    assert app.is_command_allowed_before_setup("setup") is True
    assert app.is_command_allowed_before_setup("partner-register") is False
    assert app.is_command_allowed_before_setup("dashboard") is False


def test_workspace_setup_complete_when_required_routing_exists(temp_db):
    database.save_setting("organization_name", "OneRoof Relief Network")
    database.save_setting("approval_channel_id", "CAPPROVALS")
    database.save_setting("escalation_channel_id", "CESCALATE")
    database.save_setting("digest_channel_id", "CDIGEST")
    database.add_monitored_channel("COPS", "ops-koramangala", added_by="UADMIN")

    assert app.get_setup_missing_items() == []
    assert app.is_workspace_setup_complete() is True


def test_partner_candidate_suggestion_is_not_treated_as_risk():
    text = "Sunrise Kitchens said they can help cover school feeding in Koramangala this week if the current provider drops out."

    assert app.is_partner_candidate_only_message(text) is True


def test_partner_candidate_review_card_includes_source_message():
    blocks = app.build_partner_candidate_review_blocks(
        {
            "id": "candidate_1",
            "partner_name": "Sunrise Kitchens",
            "service_hint": "School Feeding Program",
            "location_hint": "Koramangala",
            "confidence": 0.78,
            "source_text": "Sunrise Kitchens said they can help cover school feeding in Koramangala this week.",
            "reason": "Detected from partner-support wording in the message.",
        },
        "ops-koramangala",
    )

    text = _all_text(blocks)

    assert "Source message" in text
    assert "Sunrise Kitchens said they can help cover school feeding" in text


def test_command_hub_uses_real_external_watch_command():
    text = _all_text(app.build_command_hub_blocks())

    assert "/continuity external-watch" in text
    assert "/continuity external-check" not in text
    assert "/continuity partner-register" in text
    assert "/continuity partner-review" in text


def test_active_service_failure_is_still_treated_as_risk():
    text = "School feeding in Koramangala may stop by Friday because stock is almost finished and no replacement provider is confirmed."

    assert app.has_active_risk_language(text) is True
    assert app.is_partner_candidate_only_message(text) is False
