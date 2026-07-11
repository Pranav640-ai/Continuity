from __future__ import annotations

import database
from core import partner_resource_tool


def test_partner_directory_bootstraps_from_legacy_json_then_uses_db(
    temp_db,
    temp_partners_file,
    monkeypatch,
):
    monkeypatch.setattr(partner_resource_tool, "PARTNERS_FILE", temp_partners_file)
    monkeypatch.setenv("CONTINUITY_BOOTSTRAP_PARTNERS_JSON", "1")

    partners = partner_resource_tool.load_partners(partner_resource_tool.PARTNERS_FILE)
    assert partners
    assert database.list_partners()

    temp_partners_file.unlink()

    updated_partner = partner_resource_tool.update_partner_capacity_status(
        "FoodLine",
        "limited",
        partner_resource_tool.PARTNERS_FILE,
    )

    assert updated_partner is not None
    assert updated_partner["capacity_status"] == "LIMITED"

    partners_after_bootstrap = partner_resource_tool.load_partners(partner_resource_tool.PARTNERS_FILE)
    foodline = next(partner for partner in partners_after_bootstrap if partner["name"] == "FoodLine")
    assert foodline["capacity_status"] == "LIMITED"


def test_default_partner_directory_does_not_bootstrap_legacy_json(
    temp_db,
    temp_partners_file,
    monkeypatch,
):
    monkeypatch.setattr(partner_resource_tool, "PARTNERS_FILE", temp_partners_file)
    monkeypatch.delenv("CONTINUITY_BOOTSTRAP_PARTNERS_JSON", raising=False)

    assert partner_resource_tool.load_partners(partner_resource_tool.PARTNERS_FILE) == []
    assert database.list_partners() == []


def test_pending_review_partners_show_newest_first(
    temp_db,
    temp_partners_file,
    monkeypatch,
):
    monkeypatch.setattr(partner_resource_tool, "PARTNERS_FILE", temp_partners_file)

    older_partner = partner_resource_tool.build_partner_registration_record(
        name="Alpha Relief",
        services_supported=["School Feeding Program"],
        coverage_locations=["Village C"],
        capacity_status="AVAILABLE",
        notification_channel="CALPHA",
        slack_user_id="",
        constraints=[],
    )
    newer_partner = partner_resource_tool.build_partner_registration_record(
        name="Zulu Relief",
        services_supported=["School Feeding Program"],
        coverage_locations=["Village C"],
        capacity_status="AVAILABLE",
        notification_channel="CZULU",
        slack_user_id="",
        constraints=[],
    )

    partner_resource_tool.register_partner(older_partner, partner_resource_tool.PARTNERS_FILE)
    partner_resource_tool.register_partner(newer_partner, partner_resource_tool.PARTNERS_FILE)

    pending = partner_resource_tool.get_pending_review_partners(partner_resource_tool.PARTNERS_FILE)
    pending_names = [partner["name"] for partner in pending]

    assert pending_names.index("Zulu Relief") < pending_names.index("Alpha Relief")


def test_clear_all_data_removes_partner_directory_and_user_links(temp_db):
    partner = partner_resource_tool.build_partner_registration_record(
        name="CareBridge",
        services_supported=["School Feeding Program"],
        coverage_locations=["Koramangala"],
        capacity_status="AVAILABLE",
        notification_channel="CCAREBRIDGE",
        slack_user_id="UPARTNER",
        constraints=[],
    )
    database.save_partner(partner)
    database.add_partner_user("CareBridge", "UPARTNER", added_by="UADMIN")
    database.add_user_role("UPARTNER", "PARTNER", assigned_by="UADMIN")
    database.add_user_role("UADMIN", "ADMIN", assigned_by="system")

    assert database.list_partners()
    assert database.get_partner_names_for_user("UPARTNER") == ["CareBridge"]
    assert "PARTNER" in database.get_user_roles("UPARTNER")

    database.clear_all_data()

    assert database.list_partners() == []
    assert database.get_partner_names_for_user("UPARTNER") == []
    assert "PARTNER" not in database.get_user_roles("UPARTNER")
    assert "ADMIN" in database.get_user_roles("UADMIN")


def test_clear_workspace_data_keep_partners_preserves_partner_directory_and_links(temp_db):
    partner = partner_resource_tool.build_partner_registration_record(
        name="CareBridge",
        services_supported=["School Feeding Program"],
        coverage_locations=["Koramangala"],
        capacity_status="AVAILABLE",
        notification_channel="CCAREBRIDGE",
        slack_user_id="UPARTNER",
        constraints=[],
    )
    database.save_partner(partner)
    database.add_partner_user("CareBridge", "UPARTNER", added_by="UADMIN")
    database.save_case(
        {
            "id": "case_koramangala",
            "location": "Koramangala",
            "service": "School Feeding Program",
            "status": "Detected",
        }
    )
    database.save_setting("organization_name", "Demo Org")
    database.add_monitored_channel("COPS", "ops-koramangala", added_by="UADMIN")

    database.clear_workspace_data_keep_partners()

    assert [partner["name"] for partner in database.list_partners()] == ["CareBridge"]
    assert database.get_partner_names_for_user("UPARTNER") == ["CareBridge"]
    assert database.get_all_cases() == []
    assert database.get_setting("organization_name") is None
    assert database.get_monitored_channels() == []


def test_clear_operational_data_preserves_partner_records_users_and_candidates(temp_db):
    partner = partner_resource_tool.build_partner_registration_record(
        name="CareBridge",
        services_supported=["School Feeding Program"],
        coverage_locations=["Koramangala"],
        capacity_status="AVAILABLE",
        notification_channel="CCAREBRIDGE",
        slack_user_id="UPARTNER",
        constraints=[],
    )
    database.save_partner(partner)
    database.add_partner_user("CareBridge", "UPARTNER", added_by="UADMIN")
    database.save_partner_candidate(
        partner_name="Hotel Kitchen Network",
        service_hint="School Feeding Program",
        location_hint="Koramangala",
        source_channel_id="COPS",
        source_user_id="UREPORTER",
        source_text="Hotel Kitchen Network may be able to cover meals.",
        confidence=0.85,
        reason="Possible provider mentioned in channel.",
    )
    database.save_case(
        {
            "id": "case_koramangala",
            "location": "Koramangala",
            "service": "School Feeding Program",
            "status": "Detected",
        }
    )

    database.clear_operational_data()

    assert [partner["name"] for partner in database.list_partners()] == ["CareBridge"]
    assert database.get_partner_names_for_user("UPARTNER") == ["CareBridge"]
    assert [candidate["partner_name"] for candidate in database.list_partner_candidates()] == ["Hotel Kitchen Network"]
    assert database.get_all_cases() == []


def test_delete_partner_removes_orphan_partner_role(temp_db):
    partner = partner_resource_tool.build_partner_registration_record(
        name="CareBridge",
        services_supported=["School Feeding Program"],
        coverage_locations=["Koramangala"],
        capacity_status="AVAILABLE",
        notification_channel="CCAREBRIDGE",
        slack_user_id="UPARTNER",
        constraints=[],
    )
    database.save_partner(partner)
    database.add_partner_user("CareBridge", "UPARTNER", added_by="UADMIN")
    database.add_user_role("UPARTNER", "PARTNER", assigned_by="UADMIN")

    deleted = database.delete_partner_by_name("CareBridge")

    assert deleted["partner_roles_removed"] == 1
    assert "PARTNER" not in database.get_user_roles("UPARTNER")


def test_delete_partner_keeps_partner_role_when_user_has_another_partner(temp_db):
    first_partner = partner_resource_tool.build_partner_registration_record(
        name="CareBridge",
        services_supported=["School Feeding Program"],
        coverage_locations=["Koramangala"],
        capacity_status="AVAILABLE",
        notification_channel="CCAREBRIDGE",
        slack_user_id="UPARTNER",
        constraints=[],
    )
    second_partner = partner_resource_tool.build_partner_registration_record(
        name="MedLink",
        services_supported=["Clinic Support"],
        coverage_locations=["Koramangala"],
        capacity_status="AVAILABLE",
        notification_channel="CMEDLINK",
        slack_user_id="UPARTNER",
        constraints=[],
    )
    database.save_partner(first_partner)
    database.save_partner(second_partner)
    database.add_partner_user("CareBridge", "UPARTNER", added_by="UADMIN")
    database.add_partner_user("MedLink", "UPARTNER", added_by="UADMIN")
    database.add_user_role("UPARTNER", "PARTNER", assigned_by="UADMIN")

    deleted = database.delete_partner_by_name("CareBridge")

    assert deleted["partner_roles_removed"] == 0
    assert "PARTNER" in database.get_user_roles("UPARTNER")
