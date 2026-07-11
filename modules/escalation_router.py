from __future__ import annotations

import os
from typing import Any

import database
from cards.common import build_fields_section, build_footer_context, build_header_block, build_text_section, format_evidence_lines
from modules import privacy


def get_cluster_for_service(service: str) -> str:
    service_map = {
        "TB Medicine Distribution": "Health Cluster",
        "Maternal Health Mobile Clinic": "Health Cluster",
        "School Feeding Program": "Food Security / Education Cluster",
        "Nutrition Support": "Nutrition Cluster",
    }
    return service_map.get(str(service or "").strip(), "Coordination Cluster")


def get_escalation_channel() -> str | None:
    channel_id = str(
        database.get_setting("escalation_channel_id", os.getenv("ESCALATION_CHANNEL_ID", "")) or ""
    ).strip()
    return channel_id or None


def build_escalation_card(case_data: dict[str, Any]) -> list[dict[str, Any]]:
    case_data = privacy.sanitize_case_for_role(case_data, "escalation")
    cluster = get_cluster_for_service(case_data.get("service", ""))
    reason = str(
        case_data.get("escalation_reason")
        or "The coverage gap is still unresolved and cluster coordination support is needed."
    ).strip()

    return [
        build_header_block("🔴 Escalation needed"),
        build_fields_section(
            [
                ("🧩 Service", case_data.get("service", "Unknown")),
                ("📍 Location", case_data.get("location", "Unknown")),
                ("⏰ Deadline", case_data.get("deadline", "Unknown")),
                ("🏛️ Target cluster", cluster),
            ]
        ),
        {"type": "divider"},
        build_text_section("Reason", privacy.safe_public_summary(reason)),
        build_text_section("Evidence", format_evidence_lines(case_data.get("evidence", []))),
        build_text_section("Next", f"Escalate to {cluster} and confirm who will close the gap."),
        build_footer_context(case_data.get("id")),
    ]
