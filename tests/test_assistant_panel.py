from __future__ import annotations

import sys
import types

slack_bolt_module = types.ModuleType("slack_bolt")
slack_bolt_adapter_module = types.ModuleType("slack_bolt.adapter")
slack_bolt_socket_mode_module = types.ModuleType("slack_bolt.adapter.socket_mode")
slack_sdk_module = types.ModuleType("slack_sdk")
slack_sdk_errors = types.ModuleType("slack_sdk.errors")


class _FakeApp:
    pass


class _FakeSocketModeHandler:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs


class _FakeWebClient:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs

    def conversations_info(self, *args, **kwargs):
        return {"channel": {"name": "ops-village-c"}}


class _FakeSlackApiError(Exception):
    pass


slack_bolt_module.App = _FakeApp
slack_bolt_socket_mode_module.SocketModeHandler = _FakeSocketModeHandler
slack_sdk_module.WebClient = _FakeWebClient
slack_sdk_errors.SlackApiError = _FakeSlackApiError

sys.modules.setdefault("slack_bolt", slack_bolt_module)
sys.modules.setdefault("slack_bolt.adapter", slack_bolt_adapter_module)
sys.modules.setdefault("slack_bolt.adapter.socket_mode", slack_bolt_socket_mode_module)
sys.modules.setdefault("slack_sdk", slack_sdk_module)
sys.modules.setdefault("slack_sdk.errors", slack_sdk_errors)

import app


def test_build_assistant_investigation_text_builds_case(monkeypatch):
    monkeypatch.setattr(
        app,
        "extract_assistant_signal_details",
        lambda text: {
            "classifier_result": {
                "should_store": True,
                "risk_label": 1,
                "autopilot_single_message_trigger": True,
                "urgency_level": 2,
                "risk_score": 0.87,
                "crisis_score": 0.22,
                "crisis_label": 0,
            },
            "location": "Village C",
            "service": "School Feeding Program",
            "deadline": "tomorrow",
            "risk_type": "FUNDING",
            "risk_reason": "Funding interruption",
            "category": "service_continuity_risk",
            "signal_type": "funding_risk",
            "service_hint": "School Feeding Program",
            "location_hint": "Village C",
            "deadline_hint": "tomorrow",
        },
    )
    monkeypatch.setattr(app.database, "save_signal", lambda **kwargs: None)
    monkeypatch.setattr(
        app.autopilot_engine,
        "evaluate_location_service_from_db",
        lambda location, service: {"evidence": [{"channel": "ops-village-c", "text": "Funding ends tomorrow."}]},
    )
    monkeypatch.setattr(
        app,
        "build_case_for_location",
        lambda location, autopilot_signals=None: {
            "location": "Village C",
            "service": "School Feeding Program",
            "status": "Detected",
            "risk_type": "FUNDING",
            "urgency_label": "High",
            "confidence_score": 91,
            "evidence": [{"channel": "ops-village-c", "text": "Funding ends tomorrow."}],
            "ai_summary": "Funding ends tomorrow and school feeding may stop without replacement support.",
        },
    )
    monkeypatch.setattr(app, "enrich_case_with_recent_evidence", lambda case_data, limit=5: case_data)

    text = app.build_assistant_investigation_text(
        "Investigate a continuity risk: school feeding in Village C will stop tomorrow because donor funding ends.",
        channel_name="ops-village-c",
        user_id="U123",
    )

    assert "*Risk Investigation*" in text
    assert "Village C" in text
    assert "School Feeding Program" in text
    assert "Funding ends tomorrow" in text


def test_build_assistant_partner_text_returns_partner_match(monkeypatch):
    monkeypatch.setattr(
        app,
        "get_active_case_state",
        lambda: {
            "location": "Village C",
            "service": "School Feeding Program",
            "needed_service_category": "food distribution",
            "crisis_level": 2,
        },
    )
    monkeypatch.setattr(
        app.mcp_client,
        "match_partner",
        lambda needed_service_category, location, crisis_level: {
            "score": 93,
            "reasoning": ["Supports school feeding", "Covers Village C", "Capacity is AVAILABLE"],
            "selected_partner": {
                "name": "FoodLine",
                "capacity_status": "AVAILABLE",
                "contact_channel": "#foodline-ops",
            },
        },
    )
    monkeypatch.setattr(app, "set_case_from_partner", lambda partner, status: None)

    text = app.build_assistant_partner_text("Find a replacement partner")

    assert "*Replacement Partner Search*" in text
    assert "FoodLine" in text
    assert "93%" in text
    assert "Village C" in text


def test_build_assistant_channel_summary_uses_recent_channel_signals(monkeypatch):
    monkeypatch.setattr(
        app.database,
        "get_recent_signals_for_channel",
        lambda channel_name="", channel_id="", limit=8: [
            {
                "location": "Village C",
                "service": "School Feeding Program",
                "risk_type": "FUNDING",
                "risk_reason": "Donor funding ends tomorrow",
                "risk_label": 1,
                "crisis_label": 0,
                "autopilot_trigger": 1,
            },
            {
                "location": "Village C",
                "service": "School Feeding Program",
                "risk_type": "PARTNER_GAP",
                "risk_reason": "No replacement partner confirmed",
                "risk_label": 1,
                "crisis_label": 1,
                "autopilot_trigger": 1,
            },
        ],
    )

    text = app.build_assistant_channel_summary_text(channel_name="ops-village-c", channel_id="C123")

    assert "*Channel Risk Summary for #ops-village-c*" in text
    assert "Signals reviewed: 2" in text
    assert "Risk-labeled messages: 2" in text
    assert "Autopilot triggers: 2" in text
    assert "Village C" in text
