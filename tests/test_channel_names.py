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
        return {"channel": {"name": "stubbed-channel"}}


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


def test_enrich_case_with_recent_evidence_resolves_channel_ids_to_names(monkeypatch):
    monkeypatch.setattr(
        app.database,
        "get_case_evidence",
        lambda location, service, limit=5: [
            {
                "source_channel": "C12345",
                "message_text": "Funding ends next week.",
                "reason": "Recent evidence",
                "timestamp": "1718500000.000001",
                "risk_type": "FUNDING",
                "confidence": 0.91,
            }
        ],
    )
    monkeypatch.setattr(
        app.autopilot_engine,
        "resolve_live_channel_name",
        lambda channel: "ops-village-b" if channel == "C12345" else channel,
    )

    enriched = app.enrich_case_with_recent_evidence(
        {
            "location": "Village B",
            "service": "Maternal Health Mobile Clinic",
            "evidence": [],
        }
    )

    assert enriched["evidence"][0]["channel"] == "ops-village-b"
