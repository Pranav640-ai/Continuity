from __future__ import annotations

from core.risk_extractor import extract_risk_from_messages
from cards.common import format_evidence_lines
from modules import evidence_explainer


def test_explainability_summary_includes_timestamp_and_link_for_display():
    summary = evidence_explainer.build_explainability_summary(
        {"problem": "Funding may end soon."},
        [
            {
                "channel": "ops-village-b",
                "text": "Fuel stock ends tomorrow for the mobile clinic.",
                "reason": "Real Slack Search",
                "timestamp": "1718500000.000001",
                "permalink": "https://example.slack.com/archives/C123/p1718500000000001",
            }
        ],
    )

    assert summary["evidence_bullets"][0].startswith("#ops-village-b | 2024-06-16 01:06 UTC | Open message available")
    assert "<https://example.slack.com/archives/C123/p1718500000000001|Open message>" in summary["evidence_display_bullets"][0]
    assert "Fuel stock ends tomorrow for the mobile clinic." in summary["evidence_display_bullets"][0]


def test_format_evidence_lines_shows_channel_timestamp_and_link():
    rendered = format_evidence_lines(
        [
            {
                "channel": "field-alerts",
                "text": "No replacement partner is confirmed.",
                "reason": "Real Slack Search",
                "timestamp": "2026-06-29T10:15:00+00:00",
                "permalink": "https://example.slack.com/archives/C456/p1718500000000002",
            }
        ]
    )

    assert "#field-alerts | 2026-06-29 10:15 UTC | <https://example.slack.com/archives/C456/p1718500000000002|Open message>" in rendered
    assert "No replacement partner is confirmed. (Real Slack Search)" in rendered


def test_risk_extractor_preserves_rts_metadata_in_evidence():
    risk_data = extract_risk_from_messages(
        [
            {
                "channel": "ops-village-b",
                "location": "Village B",
                "text": "Village B maternal health funding ends soon and no replacement partner is confirmed.",
                "timestamp": "1718500000.000001",
                "permalink": "https://example.slack.com/archives/C123/p1718500000000001",
                "source": "Real Slack Search",
            }
        ],
        "Village B",
        allow_ai=False,
    )

    assert risk_data is not None
    assert risk_data["evidence"]
    assert risk_data["evidence"][0]["timestamp"] == "1718500000.000001"
    assert risk_data["evidence"][0]["permalink"] == "https://example.slack.com/archives/C123/p1718500000000001"


def test_explainability_summary_dedupes_repeated_evidence_items():
    summary = evidence_explainer.build_explainability_summary(
        {"problem": "Funding may end soon."},
        [
            {
                "channel": "field-alerts",
                "text": "School feeding may stop Friday.",
                "reason": "Autopilot live signal",
            },
            {
                "channel": "field-alerts",
                "text": "School feeding may stop Friday.",
                "reason": "Autopilot live signal",
            },
        ],
    )

    assert len(summary["evidence_bullets"]) == 1
