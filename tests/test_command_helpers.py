from __future__ import annotations

from modules import slack_refs


class DummySlackClient:
    def __init__(self):
        self.channels = [
            {"id": "COPS123", "name": "ops-briefing"},
            {"id": "CAPPR123", "name": "approvals"},
        ]

    def conversations_info(self, channel: str):
        for known_channel in self.channels:
            if known_channel["id"] == channel:
                return {"channel": known_channel}
        raise RuntimeError("channel not found")

    def conversations_list(self, limit: int = 200, cursor: str | None = None, types: str = ""):
        return {"channels": self.channels, "response_metadata": {}}


def test_extract_channel_reference_id_supports_slack_mentions():
    channel_id, channel_name = slack_refs.extract_channel_reference_id("<#COPS123|ops-briefing>")

    assert channel_id == "COPS123"
    assert channel_name == "ops-briefing"


def test_resolve_channel_reference_supports_name_and_mention_inputs():
    client = DummySlackClient()

    name_channel_id, name_channel_name = slack_refs.resolve_channel_reference(client, "#ops-briefing")
    mention_channel_id, mention_channel_name = slack_refs.resolve_channel_reference(client, "<#CAPPR123|approvals>")

    assert (name_channel_id, name_channel_name) == ("COPS123", "ops-briefing")
    assert (mention_channel_id, mention_channel_name) == ("CAPPR123", "approvals")


def test_resolve_channel_reference_rejects_unknown_named_channel():
    client = DummySlackClient()

    assert slack_refs.resolve_channel_reference(client, "#missing-channel") == (None, None)
