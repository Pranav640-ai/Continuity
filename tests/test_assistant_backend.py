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


class DummyClient:
    def conversations_history(self, **kwargs):
        return {
            "messages": [
                {"text": "ok", "ts": "1"},
                {"text": "Village C school feeding stock ends Friday", "ts": "2"},
                {"text": "FoodLine may help as replacement partner", "ts": "3"},
            ]
        }

    def conversations_replies(self, **kwargs):
        return {
            "messages": [
                {"text": "Village C school feeding may stop Friday", "ts": "10", "thread_ts": "10"},
                {"text": "No replacement partner confirmed yet", "ts": "11", "thread_ts": "10"},
            ]
        }


def test_build_assistant_response_show_open_cases(monkeypatch):
    monkeypatch.setattr(
        app.database,
        "get_all_cases",
        lambda: [
            {
                "id": "case_village_c_1",
                "location": "Village C",
                "service": "School Feeding Program",
                "status": "Detected",
                "deadline": "Friday",
                "confidence_score": 88,
                "suggested_partner": "FoodLine",
            },
            {
                "id": "case_village_a_1",
                "location": "Village A",
                "service": "TB Medicine",
                "status": "Covered",
            },
        ],
    )
    text = app.build_assistant_response("Show Open Cases", context={}, client=DummyClient())
    assert "Village C" in text
    assert "Village A" not in text


def test_build_assistant_response_summarize_channel_risks(monkeypatch):
    monkeypatch.setattr(
        app.continuity_summarizer,
        "summarize_for_continuity",
        lambda messages, mode: {
            "mode": mode,
            "services": ["School Feeding Program"],
            "weak_evidence": False,
            "risk_items": [
                {
                    "service": "School Feeding Program",
                    "location": "Village C",
                    "risk_reason": "Stock ends Friday",
                    "confidence": 84,
                    "evidence": "Village C school feeding stock ends Friday",
                    "suggested_action": "Start replacement partner outreach now.",
                }
            ],
            "top_risk": {
                "service": "School Feeding Program",
                "location": "Village C",
                "risk_reason": "Stock ends Friday",
                "confidence": 84,
                "suggested_action": "Start replacement partner outreach now.",
            },
        },
    )
    text = app.build_assistant_response(
        "Summarize this channel for service continuity risks",
        context={"channel_id": "C123", "channel_name": "ops-village-c"},
        client=DummyClient(),
    )
    assert "*Continuity Channel Risk Summary*" in text
    assert "*Key Risks*" in text
    assert "Village C" in text


def test_build_assistant_response_find_partner_from_typed_message(monkeypatch):
    monkeypatch.setattr(
        app,
        "extract_assistant_signal_details",
        lambda text: {
            "location": "Village C",
            "service": "School Feeding Program",
            "risk_type": "STOCKOUT",
            "service_hint": "School Feeding Program",
            "classifier_result": {"urgency_level": 2},
        },
    )
    monkeypatch.setattr(
        app.mcp_client,
        "match_partner",
        lambda needed_service_category, location, urgency_level: {
            "confidence_score": 91,
            "reasoning": ["Supports school feeding", "Covers Village C"],
            "selected_partner": {
                "name": "FoodLine",
                "capacity_status": "AVAILABLE",
                "contact_channel": "#foodline-ops",
            },
        },
    )
    monkeypatch.setattr(app, "set_case_from_partner", lambda partner, status: None)

    text = app.build_assistant_response(
        "Find replacement partner for Village C school feeding",
        context={},
        client=DummyClient(),
    )
    assert "FoodLine" in text
    assert "Village C" in text
    assert "91%" in text


def test_build_assistant_response_thread_summary():
    text = app.build_assistant_response(
        "Thread summary",
        context={"channel_id": "C123", "thread_ts": "10"},
        client=DummyClient(),
    )
    assert "*Continuity Thread Summary*" in text
    assert "Village C" in text


def test_build_assistant_response_meeting_recap(monkeypatch):
    monkeypatch.setattr(
        app.continuity_summarizer,
        "summarize_for_continuity",
        lambda messages, mode: {
            "mode": mode,
            "services": ["School Feeding Program"],
            "weak_evidence": False,
            "risk_items": [
                {
                    "service": "School Feeding Program",
                    "location": "Village C",
                    "risk_reason": "Stock ends Friday",
                    "confidence": 80,
                    "evidence": "Village C school feeding stock ends Friday. FoodLine may help.",
                    "suggested_action": "Verify stock level and confirm FoodLine coverage.",
                }
            ],
            "top_risk": {
                "service": "School Feeding Program",
                "location": "Village C",
                "risk_reason": "Stock ends Friday",
                "confidence": 80,
                "suggested_action": "Verify stock level and confirm FoodLine coverage.",
            },
        },
    )
    text = app.build_assistant_response(
        "Meeting recap Village C school feeding stock ends Friday. FoodLine may help.",
        context={},
        client=DummyClient(),
    )
    assert "*Continuity Meeting Recap*" in text
    assert "Village C" in text
    assert "FoodLine" not in text or "Suggested action" in text
