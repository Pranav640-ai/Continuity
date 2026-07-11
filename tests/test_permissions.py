from __future__ import annotations

import database
from modules import permissions


def test_admin_can_do_everything(temp_db):
    database.add_user_role("UADMIN", permissions.ADMIN, assigned_by="system")

    assert permissions.is_admin("UADMIN")
    assert permissions.can_manage_roles("UADMIN")
    assert permissions.can_approve_handoff("UADMIN")
    assert permissions.can_send_partner_request("UADMIN")
    assert permissions.can_confirm_covered("UADMIN")
    assert permissions.can_manage_partners("UADMIN")
    assert permissions.can_manage_case("UADMIN")
    assert permissions.can_view("UADMIN")


def test_approver_and_coordinator_permissions(temp_db):
    database.add_user_role("UAPPROVER", permissions.APPROVER, assigned_by="system")
    database.add_user_role("UCOORD", permissions.COORDINATOR, assigned_by="system")
    database.add_user_role("UVIEW", permissions.VIEWER, assigned_by="system")

    assert permissions.can_approve_handoff("UAPPROVER")
    assert permissions.can_send_partner_request("UAPPROVER")
    assert permissions.can_manage_partners("UAPPROVER")
    assert permissions.can_confirm_covered("UAPPROVER")

    assert permissions.can_manage_case("UCOORD")
    assert not permissions.can_approve_handoff("UCOORD")
    assert not permissions.can_send_partner_request("UCOORD")

    assert not permissions.can_approve_handoff("UVIEW")
    assert not permissions.can_send_partner_request("UVIEW")
    assert permissions.can_view("UVIEW")


def test_partner_must_be_assigned_to_case(temp_db):
    database.add_user_role("UPARTNER", permissions.PARTNER, assigned_by="system")
    database.add_partner_user("FoodLine", "UPARTNER", added_by="system")

    assigned_case = {"replacement_partner": "FoodLine"}
    other_case = {"replacement_partner": "HopeAid"}

    assert database.is_partner_user_for_case("UPARTNER", assigned_case)
    assert not database.is_partner_user_for_case("UPARTNER", other_case)


def test_remove_user_role_returns_zero_when_role_not_assigned(temp_db):
    removed_count = database.remove_user_role("UNOBODY", permissions.PARTNER)

    assert removed_count == 0


def test_remove_user_role_returns_count_when_role_removed(temp_db):
    database.add_user_role("UPARTNER", permissions.PARTNER, assigned_by="system")

    removed_count = database.remove_user_role("UPARTNER", permissions.PARTNER)

    assert removed_count == 1
    assert permissions.PARTNER not in database.get_user_roles("UPARTNER")
