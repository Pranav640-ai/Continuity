from modules import state_machine


def test_allowed_state_transitions():
    expected_flow = [
        (state_machine.DETECTED, state_machine.INVESTIGATING),
        (state_machine.INVESTIGATING, state_machine.COVER_FOUND),
        (state_machine.COVER_FOUND, state_machine.HANDOFF_DRAFT),
        (state_machine.HANDOFF_DRAFT, state_machine.APPROVED),
        (state_machine.APPROVED, state_machine.PARTNER_NOTIFIED),
        (state_machine.PARTNER_NOTIFIED, state_machine.PARTNER_ACCEPTED),
        (state_machine.PARTNER_ACCEPTED, state_machine.COVERAGE_CONFIRMATION_PENDING),
        (state_machine.COVERAGE_CONFIRMATION_PENDING, state_machine.COVERED),
    ]

    for old_status, new_status in expected_flow:
        assert state_machine.is_valid_transition(old_status, new_status)


def test_invalid_state_transition_rejected():
    assert not state_machine.is_valid_transition(
        state_machine.DETECTED,
        state_machine.COVERED,
    )
