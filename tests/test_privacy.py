from modules import privacy


def test_redact_pii_removes_sensitive_values():
    message = "Contact child Ravi at +973 3333 4444 or ravi@test.com with patient ID AB1234567."
    redacted = privacy.redact_pii(message)

    assert "Ravi" not in redacted
    assert "+973" not in redacted
    assert "ravi@test.com" not in redacted
    assert "AB1234567" not in redacted
    assert "[name redacted]" in redacted
    assert "[phone redacted]" in redacted
    assert "[email redacted]" in redacted
    assert "[ID redacted]" in redacted
