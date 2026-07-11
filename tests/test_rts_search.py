from __future__ import annotations

import rts_search


class FakeClient:
    def __init__(self, token: str):
        self.token = token
        self.api_calls = []

    def api_call(self, method: str, json: dict):
        self.api_calls.append((method, json))
        return {
            "ok": True,
            "results": {
                "messages": [
                    {
                        "content": "School feeding stock is running out.",
                        "channel_name": "ops-koramangala",
                        "channel_id": "C123",
                        "message_ts": "123.456",
                        "permalink": "https://example.slack.com/archives/C123/p123456",
                    }
                ]
            },
        }


class FallbackClient:
    def __init__(self, token: str):
        self.token = token

    def api_call(self, method: str, json: dict):
        return {"ok": True, "results": {"messages": []}}

    def search_messages(self, **kwargs):
        return {
            "ok": True,
            "messages": {
                "matches": [
                    {
                        "text": "Legacy evidence message",
                        "channel": {"id": "C999", "name": "ops-fallback"},
                        "ts": "999.000",
                        "permalink": "https://example.slack.com/archives/C999/p999000",
                    }
                ]
            },
        }


def test_search_workspace_uses_assistant_search_context_first(monkeypatch):
    created_clients = []

    def make_client(token: str):
        client = FakeClient(token)
        created_clients.append(client)
        return client

    monkeypatch.setenv("SLACK_USER_TOKEN", "xoxp-test")
    monkeypatch.setattr(rts_search, "WebClient", make_client)

    results = rts_search.search_workspace_for_signals("Koramangala", "School Feeding")

    assert results[0]["source"] == "assistant.search.context"
    assert results[0]["channel_name"] == "ops-koramangala"
    assert created_clients[0].api_calls[0][0] == "assistant.search.context"


def test_search_workspace_falls_back_to_legacy_search(monkeypatch):
    monkeypatch.setenv("SLACK_USER_TOKEN", "xoxp-test")
    monkeypatch.setattr(rts_search, "WebClient", lambda token: FallbackClient(token))

    results = rts_search.search_workspace_for_signals("Koramangala", "School Feeding")

    assert results[0]["source"] == "search.messages"
    assert results[0]["channel_name"] == "ops-fallback"


def test_format_rts_evidence_labels_source():
    evidence = rts_search.format_rts_evidence(
        [{"source": "assistant.search.context", "channel_name": "ops", "text": "risk"}]
    )

    assert evidence[0]["reason"] == "Slack Real-Time Search"
