from __future__ import annotations

import database
import enterprise_search


def test_search_all_finds_cases_signals_events_partners_and_candidates(temp_db, monkeypatch):
    database.save_case(
        {
            "id": "case_village_c_123",
            "location": "Village C",
            "service": "School Feeding",
            "affected_group": "Children",
            "deadline": "2026-07-15",
            "current_team": "Education Cluster",
            "suggested_partner": "FoodLine",
            "partner_contact_channel": "#partner-foodline",
            "confidence": 92,
            "status": "AT_RISK",
            "risk_level": "HIGH",
            "problem": "School feeding may stop in Village C",
            "needed_service_category": "food distribution",
        }
    )
    database.save_signal(
        location="Village C",
        service="School Feeding",
        deadline="2026-07-15",
        risk_type="STOCKOUT",
        risk_reason="Food stock runs out tomorrow",
        channel="#ops-village-c",
        text="Food stock runs out tomorrow in Village C",
        timestamp="2026-06-29T08:00:00Z",
        should_store=True,
        risk_label=1,
    )
    database.log_event("case_village_c_123", "Handoff Approved", "coordinator", "Approved for partner outreach")
    database.save_partner_candidate(
        partner_name="Village C Relief",
        service_hint="School Feeding",
        location_hint="Village C",
        source_channel_id="C123",
        source_user_id="U123",
        source_text="Village C Relief can help",
        confidence=0.81,
        reason="Suggested during review",
    )

    monkeypatch.setattr(
        enterprise_search,
        "load_partners",
        lambda: [
            {
                "partner_id": "foodline",
                "name": "FoodLine",
                "approval_status": "APPROVED",
                "services_supported": ["School Feeding"],
                "coverage_locations": ["Village C"],
                "capacity_status": "AVAILABLE",
                "contact_channel": "#partner-foodline",
                "notification_channel": "#partner-foodline",
                "notes": "Ready for immediate coverage",
            }
        ],
    )

    village_results = enterprise_search.search_all("Village C")
    result_types = {result["type"] for result in village_results}
    assert "case" in result_types
    assert "risk_signal" in result_types
    assert "partner" in result_types

    approved_results = enterprise_search.search_all("approved")
    assert any(result["type"] == "handoff" for result in approved_results)

    candidate_results = enterprise_search.search_all("Village C Relief")
    assert any("Partner Candidate" in result["title"] for result in candidate_results)


def test_format_results_for_slack_handles_empty():
    assert enterprise_search.format_results_for_slack([], query="Village C") == "No Continuity records found for this search."
