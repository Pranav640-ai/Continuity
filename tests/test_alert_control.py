from __future__ import annotations

import sys
import types

import database


slack_sdk_module = types.ModuleType("slack_sdk")
slack_sdk_errors = types.ModuleType("slack_sdk.errors")


class _FakeWebClient:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs

    def conversations_info(self, *args, **kwargs):
        return {"ok": False}


class _FakeSlackApiError(Exception):
    pass


slack_sdk_module.WebClient = _FakeWebClient
slack_sdk_errors.SlackApiError = _FakeSlackApiError
sys.modules.setdefault("slack_sdk", slack_sdk_module)
sys.modules.setdefault("slack_sdk.errors", slack_sdk_errors)

from core import autopilot_engine


def _store_signal(
    location: str,
    service: str,
    text: str,
    risk_score: float,
    crisis_score: float = 0.0,
    risk_label: int = 1,
    crisis_label: int = 0,
):
    database.save_signal(
        location=location,
        service=service,
        deadline="next week",
        risk_type="service_continuity",
        risk_reason="Funding may end",
        channel="CFIELD",
        text=text,
        timestamp="1718500000.000001",
        user="U1",
        risk_score=risk_score,
        crisis_score=crisis_score,
        should_store=True,
        autopilot_trigger=False,
        risk_label=risk_label,
        crisis_label=crisis_label,
    )


def test_same_alert_respects_cooldown(temp_db, monkeypatch):
    monkeypatch.setenv("CONTINUITY_ALERT_COOLDOWN_HOURS", "6")
    _store_signal("Village C", "School Feeding Program", "Funding ends next month", 0.91)

    first = autopilot_engine.evaluate_location_service_from_db("Village C", "School Feeding Program")
    assert first["should_trigger"] is True
    assert first["can_post_alert"] is True

    database.set_alert_control(
        first["alert_key"],
        "Village C",
        "School Feeding Program",
        first["risk_type"],
        "ACTIVE",
        reason="Posted",
        created_by="UCOORD",
    )

    second = autopilot_engine.evaluate_location_service_from_db("Village C", "School Feeding Program")
    assert second["should_trigger"] is True
    assert second["can_post_alert"] is False
    assert second["suppression_reason"] == "cooldown"


def test_snoozed_and_not_risk_controls(temp_db):
    _store_signal("Village C", "School Feeding Program", "Funding ends next month", 0.91)
    evaluation = autopilot_engine.evaluate_location_service_from_db("Village C", "School Feeding Program")

    database.set_alert_control(
        evaluation["alert_key"],
        "Village C",
        "School Feeding Program",
        evaluation["risk_type"],
        "ACTIVE",
        created_by="UCOORD",
    )
    database.mark_alert_snoozed(evaluation["alert_key"], 24, "UCOORD")

    snoozed = autopilot_engine.evaluate_location_service_from_db("Village C", "School Feeding Program")
    assert snoozed["can_post_alert"] is False
    assert snoozed["suppression_reason"] == "snoozed"

    database.reactivate_alert(evaluation["alert_key"], "UCOORD")
    database.mark_alert_not_risk(evaluation["alert_key"], "UCOORD")
    database.mark_signals_used("Village C", "School Feeding Program")
    _store_signal("Village C", "School Feeding Program", "Funding may end soon", 0.88)

    suppressed = autopilot_engine.evaluate_location_service_from_db("Village C", "School Feeding Program")
    assert suppressed["can_post_alert"] is False
    assert suppressed["suppression_reason"] == "marked_not_risk"

    _store_signal("Village C", "School Feeding Program", "No replacement partner and service may stop", 0.95)
    reactivated = autopilot_engine.evaluate_location_service_from_db("Village C", "School Feeding Program")
    assert reactivated["should_trigger"] is True
    assert reactivated["can_post_alert"] is True


def test_autopilot_alert_card_includes_investigate_before_control_actions(temp_db):
    _store_signal("Village C", "School Feeding Program", "Funding ends next month", 0.91)
    evaluation = autopilot_engine.evaluate_location_service_from_db("Village C", "School Feeding Program")

    blocks = autopilot_engine.build_autopilot_alert_card(
        "Village C",
        service="School Feeding Program",
        evaluation=evaluation,
    )

    action_block = next(block for block in blocks if block.get("type") == "actions")
    button_texts = [element["text"]["text"] for element in action_block.get("elements", [])]
    button_action_ids = [element["action_id"] for element in action_block.get("elements", [])]

    assert button_texts == ["Investigate", "Snooze 24h", "Mark not risk", "Escalate"]
    assert button_action_ids[0] == "autopilot_investigate"
