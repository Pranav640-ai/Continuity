from __future__ import annotations

import assistant_tool_router


def test_route_open_cases_uses_database(monkeypatch):
    monkeypatch.setattr(
        assistant_tool_router.database,
        "get_all_cases",
        lambda: [
            {
                "id": "case_village_c_1",
                "location": "Village C",
                "service": "School Feeding Program",
                "status": "Detected",
                "deadline": "tomorrow",
                "confidence_score": 88,
            },
            {
                "id": "case_village_a_1",
                "location": "Village A",
                "service": "TB Medicine",
                "status": "Covered",
                "deadline": "next week",
                "confidence_score": 77,
            },
        ],
    )

    result = assistant_tool_router.route_assistant_request("Show open continuity cases")
    text = assistant_tool_router.format_tool_result_for_slack(result)

    assert result["intent"] == "open_cases"
    assert "Village C" in text
    assert "Village A" not in text


def test_route_partner_match_formats_fallback_message(monkeypatch):
    monkeypatch.setattr(
        assistant_tool_router.mcp_client,
        "match_partner",
        lambda service_type, location, urgency_level=1: {
            "ok": True,
            "tool": "partner_resource_matcher",
            "result": {},
            "fallback_used": True,
            "error": "mcp_unreachable",
            "status": "success",
            "confidence_score": 92,
            "reasoning": ["Supports school feeding", "Covers Village C"],
            "selected_partner": {
                "name": "FoodLine",
                "capacity_status": "AVAILABLE",
                "contact_channel": "#foodline-ops",
            },
        },
    )

    result = assistant_tool_router.route_assistant_request(
        "Find replacement partner for Village C school feeding"
    )
    text = assistant_tool_router.format_tool_result_for_slack(result)

    assert result["intent"] == "partner_match"
    assert "MCP tools are not reachable" in text
    assert "FoodLine" in text
    assert "92%" in text


def test_route_handoff_ready_uses_most_recent_open_case(monkeypatch):
    monkeypatch.setattr(
        assistant_tool_router.database,
        "get_all_cases",
        lambda: [
            {
                "id": "case_village_c_123",
                "location": "Village C",
                "service": "School Feeding Program",
                "status": "Approved",
                "replacement_partner": "FoodLine",
            }
        ],
    )
    monkeypatch.setattr(
        assistant_tool_router.mcp_client,
        "check_handoff_ready",
        lambda case_id, partner_name=None: {
            "ok": True,
            "tool": "handoff_requirements_checker",
            "result": {"ready": True, "missing_fields": [], "warnings": []},
            "fallback_used": False,
            "ready": True,
            "missing_fields": [],
            "warnings": [],
        },
    )

    result = assistant_tool_router.route_assistant_request("Check handoff readiness")
    text = assistant_tool_router.format_tool_result_for_slack(result)

    assert result["intent"] == "handoff_ready"
    assert result["case_id"] == "case_village_c_123"
    assert "Ready: Yes" in text


def test_route_crisis_context_uses_location_and_formats_keywords(monkeypatch):
    monkeypatch.setattr(
        assistant_tool_router.database,
        "get_signals_for_location",
        lambda location: [{"text": "Flooding blocked road access near Village C"}],
    )
    monkeypatch.setattr(
        assistant_tool_router.mcp_client,
        "fetch_crisis_context",
        lambda location, signals=None: {
            "ok": True,
            "tool": "crisis_context_fetcher",
            "result": {},
            "fallback_used": False,
            "crisis_detected": True,
            "crisis_type": "Flood/access disruption",
            "urgency_level": 2,
            "keywords_found": ["flooding"],
        },
    )

    result = assistant_tool_router.route_assistant_request("Get crisis context for Village C")
    text = assistant_tool_router.format_tool_result_for_slack(result)

    assert result["intent"] == "crisis_context"
    assert "Flood/access disruption" in text
    assert "flooding" in text
