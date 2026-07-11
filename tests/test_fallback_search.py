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


def test_build_search_results_text_delegates_to_enterprise_search(monkeypatch):
    monkeypatch.setattr(
        app.enterprise_search,
        "search_all",
        lambda query, limit=50, filters=None: [
            {
                "type": "case",
                "id": "case_village_c_123",
                "title": "Case: Village C - School Feeding Program",
                "description": "Status: Approved | Partner: FoodLine | Deadline: Tomorrow | Confidence: 92",
                "content": "Funding ends tomorrow",
                "date_updated": "2026-06-29",
            }
        ],
    )
    monkeypatch.setattr(
        app.enterprise_search,
        "format_results_for_slack",
        lambda results, query=None, limit=10: f"formatted:{query}:{results[0]['id']}",
    )

    text = app.build_search_results_text("Village C")
    assert text == "formatted:Village C:case_village_c_123"
