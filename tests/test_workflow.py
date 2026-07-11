from __future__ import annotations

import pytest

import database
from core import partner_resource_tool
from modules import permissions, state_machine


def _sample_case():
    return {
        "id": "case_village_c_1718500000",
        "location": "Village C",
        "service": "School Feeding Program",
        "affected_group": "School children",
        "deadline": "next month",
        "current_team": "Local Health Unit",
        "needed_service_category": "food distribution",
        "confidence_score": 88,
        "status": state_machine.DETECTED,
        "problem": "Funding ends and no replacement partner is confirmed.",
        "evidence": [],
    }


def test_end_to_end_case_workflow(temp_db, monkeypatch, sample_partners):
    database.add_user_role("UCOORD", permissions.COORDINATOR, assigned_by="system")
    database.add_user_role("UAPPROVER", permissions.APPROVER, assigned_by="system")
    database.add_user_role("UPARTNER", permissions.PARTNER, assigned_by="system")
    database.add_partner_user("FoodLine", "UPARTNER", added_by="UAPPROVER")

    monkeypatch.setattr(
        partner_resource_tool,
        "load_partners",
        lambda partners_file=partner_resource_tool.PARTNERS_FILE: [
            partner_resource_tool.normalize_partner(partner) for partner in sample_partners
        ],
    )

    case = database.save_case(_sample_case())
    case_id = case["id"]

    assert not permissions.can_approve_handoff("UCOORD")
    assert not permissions.can_send_partner_request("UCOORD")
    assert permissions.can_approve_handoff("UAPPROVER")
    assert permissions.can_send_partner_request("UAPPROVER")

    database.update_case_status(case_id, state_machine.INVESTIGATING, actor="UCOORD")

    current_case = database.get_case(case_id)
    partner_result = partner_resource_tool.find_replacement_partner_tool(current_case)
    assert partner_result["selected_partner"]["name"] == "FoodLine"
    current_case["replacement_partner"] = partner_result["selected_partner"]["name"]
    database.save_case(current_case)

    database.update_case_status(case_id, state_machine.COVER_FOUND, actor="UCOORD")
    database.update_case_status(case_id, state_machine.HANDOFF_DRAFT, actor="UCOORD")
    database.create_handoff_approval(case_id, "UCOORD")

    database.update_case_status(case_id, state_machine.APPROVED, actor="UAPPROVER")
    database.update_handoff_approval(case_id, "APPROVED", approved_by="UAPPROVER")

    database.update_case_status(case_id, state_machine.PARTNER_NOTIFIED, actor="UAPPROVER")
    assert database.is_partner_user_for_case("UPARTNER", database.get_case(case_id))

    database.update_case_status(case_id, state_machine.PARTNER_ACCEPTED, actor="UPARTNER")
    assert database.get_case(case_id)["status"] == state_machine.PARTNER_ACCEPTED

    with pytest.raises(ValueError):
        database.update_case_status(case_id, state_machine.COVERED, actor="UAPPROVER")

    database.update_case_status(
        case_id,
        state_machine.COVERAGE_CONFIRMATION_PENDING,
        actor="UAPPROVER",
    )
    database.update_case_status(case_id, state_machine.COVERED, actor="UAPPROVER")

    final_case = database.get_case(case_id)
    assert final_case["status"] == state_machine.COVERED
