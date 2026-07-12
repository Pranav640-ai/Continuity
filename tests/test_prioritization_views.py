from __future__ import annotations

import app
import app_home
from modules import digest_builder, impact_reporter, state_machine


def _case(
    *,
    location: str,
    service: str = "School Feeding Program",
    deadline: str = "next month",
    status: str = state_machine.DETECTED,
    confidence_score: int = 50,
    replacement_partner: str = "",
):
    return {
        "id": f"case_{location.lower().replace(' ', '_')}",
        "location": location,
        "service": service,
        "affected_group": "People in need",
        "deadline": deadline,
        "status": status,
        "confidence_score": confidence_score,
        "continuity_strategy": "replace_provider",
        "replacement_partner": replacement_partner,
    }


def _section_text_by_title(blocks: list[dict], title: str) -> str:
    acceptable_titles = {
        title,
        f"⏰ {title}",
        f"🟡 {title}",
        f"🟠 {title}",
        f"🟣 {title}",
        f"🔴 {title}",
        f"✅ {title}",
        f"📈 {title}",
        f"📡 {title}",
        f"📌 {title}",
        f"🗂️ {title}",
        f"🟤 {title}",
    }
    for index, block in enumerate(blocks):
        text = ((block.get("text") or {}).get("text") or "")
        for candidate_title in acceptable_titles:
            prefix = f"*{candidate_title}*\n"
            if text.startswith(prefix):
                return text[len(prefix):]
            if text == f"*{candidate_title}*" and index + 1 < len(blocks):
                return ((blocks[index + 1].get("text") or {}).get("text") or "")
    raise AssertionError(f"Section {title!r} not found")


def test_impact_reporter_near_deadline_and_priority_sorting():
    immediate_case = _case(location="Village C", deadline="tomorrow", confidence_score=88)
    later_case = _case(location="Village B", deadline="next month", confidence_score=99)
    escalated_case = _case(location="Village A", deadline="next week", status=state_machine.ESCALATED, confidence_score=40)

    assert impact_reporter.is_near_deadline(immediate_case) is True
    assert impact_reporter.is_near_deadline(later_case) is False

    prioritized = impact_reporter.sort_cases_by_priority([later_case, immediate_case, escalated_case])
    assert [case["location"] for case in prioritized] == ["Village A", "Village C", "Village B"]


def test_daily_digest_uses_consistent_status_and_deadline_filters(temp_db):
    cases = [
        _case(location="Village C", deadline="tomorrow", status=state_machine.HANDOFF_DRAFT),
        _case(location="Village B", deadline="next month", status=state_machine.APPROVED),
        _case(location="Village A", deadline="next month", status=state_machine.PARTNER_NOTIFIED),
    ]

    blocks = digest_builder.build_daily_digest(cases)

    near_deadline_text = _section_text_by_title(blocks, "Near deadline cases")
    waiting_approval_text = _section_text_by_title(blocks, "Waiting approval")

    assert "Village C" in near_deadline_text
    assert "Village B" not in near_deadline_text
    assert "Village C" in waiting_approval_text
    assert "Village B" in waiting_approval_text


def test_home_view_prioritizes_urgent_case_and_sorts_channels(temp_db):
    cases = [
        _case(location="Village B", deadline="next month", status=state_machine.DETECTED, confidence_score=60),
        _case(location="Village C", deadline="tomorrow", status=state_machine.APPROVED, confidence_score=90),
    ]
    monitored_channels = [
        {"channel_id": "C2", "channel_name": "z-updates"},
        {"channel_id": "C1", "channel_name": "a-alerts"},
    ]

    view = app_home.build_home_view(cases, monitored_channels=monitored_channels, user_id=None)
    blocks = view["blocks"]

    active_cases_index = next(
        index for index, block in enumerate(blocks)
        if ((block.get("text") or {}).get("text") or "") == "*🗂️ Open cases*"
    )
    first_active_text = ((blocks[active_cases_index + 1].get("text") or {}).get("text") or "")

    monitored_text = _section_text_by_title(blocks, "Monitored channels")

    assert "Village C" in first_active_text
    assert monitored_text.splitlines() == [":satellite_antenna: #a-alerts", ":satellite_antenna: #z-updates"]


def test_home_view_waiting_approval_uses_pending_approval_records(temp_db):
    import database

    cases = [
        _case(location="Koramangala", status=state_machine.APPROVED),
        _case(location="Chengalpattu", status=state_machine.HANDOFF_DRAFT),
    ]
    database.create_handoff_approval("case_chengalpattu", requested_by="UCOORD")

    view = app_home.build_home_view(cases, monitored_channels=[], user_id=None)
    field_texts = [
        field.get("text", "")
        for block in view["blocks"]
        for field in block.get("fields", [])
    ]

    assert any("Waiting approval*\n1" in field_text for field_text in field_texts)


def test_home_view_compacts_inbox_sections_when_cases_stack_up(temp_db, monkeypatch):
    import database
    from modules import permissions

    monkeypatch.setattr(permissions, "has_any_role", lambda user_id, roles: True)
    monkeypatch.setattr(database, "get_partner_names_for_user", lambda user_id: ["CareBridge"])
    monkeypatch.setattr(database, "list_pending_handoff_approvals", lambda: [])
    monkeypatch.setattr(database, "list_partner_candidates", lambda status="PENDING_REVIEW", limit=50: [])

    cases = [
        _case(location=f"Village {name}", deadline="tomorrow", status=state_machine.DETECTED, confidence_score=90)
        for name in ["A", "B", "C", "D"]
    ]
    cases.append(
        _case(
            location="Village Partner",
            deadline="next week",
            status=state_machine.PARTNER_NOTIFIED,
            confidence_score=80,
            replacement_partner="CareBridge",
        )
    )

    view = app_home.build_home_view(cases, monitored_channels=[], user_id="U1")
    text_chunks: list[str] = []
    for block in view["blocks"]:
        if not isinstance(block, dict):
            continue
        text_value = ((block.get("text") or {}).get("text") or "")
        if text_value:
            text_chunks.append(text_value)
        for field in block.get("fields", []):
            field_text = str(field.get("text", "") or "")
            if field_text:
                text_chunks.append(field_text)
    joined_text = "\n".join(text_chunks)

    assert "*🧭 Coordinator inbox*" in joined_text
    assert "*Needs review*\n4" in joined_text
    assert "*Needs review (4)*" in joined_text
    assert "_+1 more item(s)._" in joined_text


def test_pending_handoff_statuses_use_current_labels():
    assert app_home.is_pending_handoff(_case(location="Village C", status=state_machine.HANDOFF_DRAFT))
    assert app_home.is_pending_handoff(_case(location="Village C", status=state_machine.APPROVED))
    assert app_home.is_pending_handoff(_case(location="Village C", status=state_machine.COVERAGE_CONFIRMATION_PENDING))


def test_home_view_prefers_saved_digest_channel_name(temp_db):
    import database

    database.save_setting("digest_channel_id", "COPSBRIEF")
    database.save_setting("digest_channel_name", "ops-briefing")
    database.save_setting("digest_time", "08:00")

    view = app_home.build_home_view([], monitored_channels=[], user_id=None)
    daily_briefing_field = next(
        field["text"]
        for block in view["blocks"]
        for field in block.get("fields", [])
        if field.get("text", "").startswith("*🌅 Daily briefing*")
    )

    assert "#ops-briefing at 08:00" in daily_briefing_field


def test_home_view_merges_passed_and_saved_monitored_channels(temp_db):
    import database

    database.add_monitored_channel("C2", "z-updates", "U1")

    view = app_home.build_home_view(
        [],
        monitored_channels=[{"channel_id": "C1", "channel_name": "a-alerts"}],
        user_id=None,
    )
    monitored_text = _section_text_by_title(view["blocks"], "Monitored channels")

    assert monitored_text.splitlines() == [":satellite_antenna: #a-alerts", ":satellite_antenna: #z-updates"]



def test_next_case_action_text_distinguishes_escalation_review_from_escalated():
    review_text = app.next_case_action_text(_case(location="Village Review", status=state_machine.ESCALATION_REVIEW_PENDING))
    escalated_text = app.next_case_action_text(_case(location="Village Escalated", status=state_machine.ESCALATED))

    assert "wait for approval in the approval channel" in review_text.lower()
    assert "/continuity escalations" in review_text.lower()
    assert "open the escalation channel" in escalated_text.lower()


def test_daily_digest_separates_waiting_review_from_escalated(temp_db):
    cases = [
        _case(location="Village Review", status=state_machine.ESCALATION_REVIEW_PENDING),
        _case(location="Village Escalated", status=state_machine.ESCALATED),
    ]

    blocks = digest_builder.build_daily_digest(cases)

    review_text = _section_text_by_title(blocks, "Waiting coordinator review")
    escalated_text = _section_text_by_title(blocks, "Escalated")

    assert "Village Review" in review_text
    assert "Village Escalated" not in review_text
    assert "Village Escalated" in escalated_text
