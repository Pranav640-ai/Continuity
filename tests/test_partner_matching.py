from __future__ import annotations

from core import partner_resource_tool


def test_partner_matching_prefers_approved_available_partner(monkeypatch, sample_partners):
    monkeypatch.setattr(
        partner_resource_tool,
        "load_partners",
        lambda partners_file=partner_resource_tool.PARTNERS_FILE: [
            partner_resource_tool.normalize_partner(partner) for partner in sample_partners
        ],
    )

    result = partner_resource_tool.find_replacement_partner_tool(
        {
            "service": "School Feeding Program",
            "location": "Village C",
            "needed_service_category": "food distribution",
            "crisis_level": 1,
        }
    )

    assert result["status"] == "success"
    assert result["selected_partner"]["name"] == "FoodLine"
    assert all(entry["name"] != "Test Relief" for entry in result["ranked_partners"])
    assert all(entry["name"] != "Inactive Line" for entry in result["ranked_partners"])


def test_full_partner_not_selected_when_available_partner_exists(monkeypatch, sample_partners):
    monkeypatch.setattr(
        partner_resource_tool,
        "load_partners",
        lambda partners_file=partner_resource_tool.PARTNERS_FILE: [
            partner_resource_tool.normalize_partner(partner) for partner in sample_partners
        ],
    )

    result = partner_resource_tool.find_replacement_partner_tool(
        {
            "service": "School Feeding Program",
            "location": "Village C",
            "needed_service_category": "School Feeding Program",
        }
    )

    ranked_names = [entry["name"] for entry in result["ranked_partners"]]
    assert "FullLine" not in ranked_names
