from __future__ import annotations

from core import partner_resource_tool


def test_is_partner_routable_accepts_channel_or_user():
    assert partner_resource_tool.is_partner_routable({"notification_channel": "CPARTNER", "slack_user_id": ""}) is True
    assert partner_resource_tool.is_partner_routable({"notification_channel": "", "slack_user_id": "U123"}) is True
    assert partner_resource_tool.is_partner_routable({"notification_channel": "", "slack_user_id": ""}) is False


def test_matcher_excludes_approved_partners_without_route(temp_db, temp_partners_file, monkeypatch):
    monkeypatch.setattr(partner_resource_tool, "PARTNERS_FILE", temp_partners_file)

    unroutable_partner = partner_resource_tool.build_partner_registration_record(
        name="NoRoute Relief",
        services_supported=["School Feeding Program"],
        coverage_locations=["Village C"],
        capacity_status="AVAILABLE",
        notification_channel="",
        slack_user_id="",
        constraints=[],
    )
    unroutable_partner["approval_status"] = "APPROVED"
    partner_resource_tool.register_partner(unroutable_partner, partner_resource_tool.PARTNERS_FILE)

    result = partner_resource_tool.find_replacement_partner_tool(
        {
            "location": "Village C",
            "needed_service_category": "School Feeding Program",
        }
    )

    selected_partner = result.get("selected_partner") or {}
    assert selected_partner.get("name") != "NoRoute Relief"


def test_update_partner_slack_user_makes_partner_routable(temp_db, temp_partners_file, monkeypatch):
    monkeypatch.setattr(partner_resource_tool, "PARTNERS_FILE", temp_partners_file)
    monkeypatch.setenv("CONTINUITY_BOOTSTRAP_PARTNERS_JSON", "1")

    updated_partner = partner_resource_tool.update_partner_slack_user(
        "Test Relief",
        "U_PARTNER_1",
        temp_partners_file,
    )

    assert updated_partner is not None
    assert updated_partner.get("slack_user_id") == "U_PARTNER_1"
    assert partner_resource_tool.is_partner_routable(updated_partner) is True
