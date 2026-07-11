from __future__ import annotations

from modules import partner_registration


def _block_by_id(view: dict, block_id: str) -> dict:
    for block in view.get("blocks", []):
        if block.get("block_id") == block_id:
            return block
    raise AssertionError(f"Block {block_id!r} not found")


def test_partner_registration_route_type_is_explicit_and_placeholder_matches_default():
    view = partner_registration.build_partner_registration_modal("COPS")

    route_type = _block_by_id(view, "route_type_input")["element"]
    route_value = _block_by_id(view, "route_value_input")

    option_values = [option["value"] for option in route_type["options"]]
    option_labels = [option["text"]["text"] for option in route_type["options"]]

    assert route_type["initial_option"]["value"] == "CHANNEL"
    assert option_values == ["CHANNEL", "USER"]
    assert "Auto detect" not in option_labels
    assert route_value["element"]["placeholder"]["text"] == "#partner-carebridge or C12345678"
    assert "Slack user" in route_value["hint"]["text"]


def test_partner_review_card_uses_readable_sections():
    blocks = partner_registration.build_partner_review_blocks(
        {
            "name": "CareBridge",
            "capacity_status": "AVAILABLE",
            "services_supported": ["School Feeding Programme", "Food Security"],
            "coverage_locations": ["Koramangala"],
            "notification_channel": "",
            "slack_user_id": "U123",
            "approval_status": "PENDING_REVIEW",
            "constraints": [],
        },
        include_actions=False,
    )

    text_chunks = [
        (block.get("text") or {}).get("text", "")
        for block in blocks
        if block.get("type") == "section"
    ]
    joined = "\n".join(text_chunks)

    assert "*Coverage*" in joined
    assert "*Route*" in joined
    assert "*Services:* School Feeding Programme, Food Security" in joined
    assert "*Slack user:* U123" in joined


def test_approved_partner_review_card_has_no_approve_button():
    blocks = partner_registration.build_partner_review_blocks(
        {
            "name": "CareBridge",
            "capacity_status": "AVAILABLE",
            "approval_status": "APPROVED",
            "services_supported": ["School Feeding Programme"],
            "coverage_locations": ["Koramangala"],
            "notification_channel": "C123",
            "slack_user_id": "",
            "constraints": [],
        },
        include_actions=True,
    )

    header_text = blocks[0]["text"]["text"]
    action_blocks = [block for block in blocks if block.get("type") == "actions"]

    assert header_text == "Partner approved"
    assert action_blocks == []
