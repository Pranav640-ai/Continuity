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


def test_extract_service_from_autopilot_action_value():
    value = "autopilot_investigate|Village F||Nutrition Support||service_continuity_risk"

    assert app.extract_location_from_action_value(value) == "Village F"
    assert app.extract_service_from_action_value(value) == "Nutrition Support"
    assert app.extract_risk_type_from_action_value(value) == "service_continuity_risk"
