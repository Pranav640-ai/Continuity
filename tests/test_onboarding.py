from __future__ import annotations

from modules import onboarding


def test_setup_complete_card_sorts_monitored_channels():
    blocks = onboarding.build_setup_complete_card(
        organization_name="Demo Relief",
        monitored_channels=[
            {"channel_id": "C2", "channel_name": "z-updates"},
            {"channel_id": "C1", "channel_name": "a-alerts"},
        ],
        digest_channel_name="ops-briefing",
        digest_time="08:00",
        approval_channel_name="continuity-approvals",
        escalation_channel_name="continuity-escalations",
    )

    monitored_block = next(
        block for block in blocks
        if ((block.get("text") or {}).get("text") or "").startswith("*Monitored channels*")
    )
    monitored_text = monitored_block["text"]["text"]

    assert monitored_text.splitlines() == ["*Monitored channels*", "📡 #a-alerts", "📡 #z-updates"]


def test_help_blocks_include_setup_and_readiness_commands():
    text_chunks: list[str] = []
    for block in onboarding.build_help_blocks():
        if not isinstance(block, dict):
            continue
        text_value = ((block.get("text") or {}).get("text") or "")
        if text_value:
            text_chunks.append(text_value)
        for element in block.get("elements", []):
            element_text = str(element.get("text", "") or "")
            if element_text:
                text_chunks.append(element_text)
    help_text = "\n".join(text_chunks)

    assert "/continuity setup" in help_text
    assert "/continuity health" in help_text
    assert "/continuity digest" in help_text
    assert "/continuity partners" in help_text
    assert "/continuity partner-review" in help_text
    assert "/continuity external-watch" in help_text
    assert "/continuity external-check" not in help_text
    assert "/continuity search FoodLine" in help_text
    assert "does not create confirmed cases by itself" in help_text


def test_welcome_modal_requires_organization_name():
    modal = onboarding.build_welcome_modal()
    organization_block = next(
        block for block in modal["blocks"]
        if block.get("block_id") == "organization_name_input"
    )

    assert organization_block.get("optional") is not True


def test_digest_modal_requires_digest_approval_and_escalation_channels():
    modal = onboarding.build_digest_modal(onboarding.decode_metadata(None))
    block_ids = {
        block.get("block_id")
        for block in modal["blocks"]
        if isinstance(block, dict) and block.get("block_id")
    }

    assert "digest_channel_input" in block_ids
    assert "approval_channel_input" in block_ids
    assert "escalation_channel_input" in block_ids
