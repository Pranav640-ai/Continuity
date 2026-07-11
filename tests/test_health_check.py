from __future__ import annotations

import json

import database
from modules import health_check


def test_health_check_returns_structured_readiness(
    temp_db,
    monkeypatch,
    temp_partners_file,
    sample_health_partners,
):
    partners_path = temp_partners_file
    partners_path.write_text(json.dumps(sample_health_partners, indent=2), encoding="utf-8")

    database.add_monitored_channel("CFIELD", "field-updates", "UADMIN")

    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-test")
    monkeypatch.setenv("SLACK_APP_TOKEN", "xapp-test")
    monkeypatch.delenv("ESCALATION_CHANNEL_ID", raising=False)

    monkeypatch.setattr(health_check, "PARTNERS_PATH", partners_path)
    monkeypatch.setattr(
        health_check,
        "load_partners",
        lambda: sample_health_partners,
    )

    health = health_check.run_health_checks()

    assert isinstance(health, dict)
    assert "checks" in health

    checks_by_label = {item["label"]: item for item in health["checks"]}
    assert checks_by_label["Workspace connection"]["status"] == health_check.READY
    assert checks_by_label["Case storage"]["status"] == health_check.READY
    assert checks_by_label["Risk memory"]["status"] == health_check.READY
    assert checks_by_label["Watched channels"]["status"] == health_check.READY
    assert checks_by_label["Partner directory"]["status"] == health_check.READY
    assert checks_by_label["Escalation channel"]["status"] == health_check.NEEDS_SETUP
    assert checks_by_label["AI writing assistant"]["status"] == health_check.FALLBACK_READY

    blocks = health_check.build_health_card(health)
    block_text = "\n".join(
        ((block.get("text") or {}).get("text") or "")
        for block in blocks
        if isinstance(block, dict)
    )

    assert "*Next actions*" in block_text
    assert "Escalation destination needs setup." in block_text
