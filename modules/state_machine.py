from __future__ import annotations

DETECTED = "DETECTED"
INVESTIGATING = "INVESTIGATING"
COVER_FOUND = "COVER_FOUND"
HANDOFF_DRAFT = "HANDOFF_DRAFT"
APPROVED = "APPROVED"
PARTNER_NOTIFIED = "PARTNER_NOTIFIED"
MORE_INFO_REQUESTED = "MORE_INFO_REQUESTED"
PARTNER_ACCEPTED = "PARTNER_ACCEPTED"
COVERAGE_CONFIRMATION_PENDING = "COVERAGE_CONFIRMATION_PENDING"
COVERED = "COVERED"
PARTNER_DECLINED = "PARTNER_DECLINED"
ESCALATED = "ESCALATED"
CLOSED = "CLOSED"

STATUS_LABELS = {
    DETECTED: "Detected",
    INVESTIGATING: "Investigating",
    COVER_FOUND: "Cover Found",
    HANDOFF_DRAFT: "Handoff Draft",
    APPROVED: "Approved",
    PARTNER_NOTIFIED: "Partner Notified",
    MORE_INFO_REQUESTED: "More Info Requested",
    PARTNER_ACCEPTED: "Partner Accepted",
    COVERAGE_CONFIRMATION_PENDING: "Coverage Confirmation Pending",
    COVERED: "Covered",
    PARTNER_DECLINED: "Partner Declined",
    ESCALATED: "Escalated",
    CLOSED: "Closed",
}

STATUS_EMOJIS = {
    DETECTED: "",
    INVESTIGATING: "",
    COVER_FOUND: "",
    HANDOFF_DRAFT: "",
    APPROVED: "",
    PARTNER_NOTIFIED: "",
    MORE_INFO_REQUESTED: "",
    PARTNER_ACCEPTED: "",
    COVERAGE_CONFIRMATION_PENDING: "",
    COVERED: "",
    PARTNER_DECLINED: "",
    ESCALATED: "",
    CLOSED: "",
}

LEGACY_STATUS_MAP = {
    "at risk": DETECTED,
    "detected": DETECTED,
    "investigating": INVESTIGATING,
    "replacement found": COVER_FOUND,
    "cover found": COVER_FOUND,
    "handoff drafted": HANDOFF_DRAFT,
    "handoff draft": HANDOFF_DRAFT,
    "handoff approved": APPROVED,
    "approved": APPROVED,
    "partner notified": PARTNER_NOTIFIED,
    "partner needs info": MORE_INFO_REQUESTED,
    "more info requested": MORE_INFO_REQUESTED,
    "partner accepted": PARTNER_ACCEPTED,
    "coverage confirmation pending": COVERAGE_CONFIRMATION_PENDING,
    "covered": COVERED,
    "partner declined": PARTNER_DECLINED,
    "escalated": ESCALATED,
    "closed": CLOSED,
    "not critical": CLOSED,
}

ALLOWED_TRANSITIONS = {
    DETECTED: {INVESTIGATING, ESCALATED, CLOSED},
    INVESTIGATING: {COVER_FOUND, ESCALATED, CLOSED},
    COVER_FOUND: {HANDOFF_DRAFT, ESCALATED, CLOSED},
    HANDOFF_DRAFT: {APPROVED, ESCALATED, CLOSED},
    APPROVED: {PARTNER_NOTIFIED, ESCALATED, CLOSED},
    PARTNER_NOTIFIED: {MORE_INFO_REQUESTED, PARTNER_ACCEPTED, PARTNER_DECLINED, ESCALATED, CLOSED},
    MORE_INFO_REQUESTED: {APPROVED, PARTNER_NOTIFIED, ESCALATED, CLOSED},
    PARTNER_ACCEPTED: {COVERAGE_CONFIRMATION_PENDING, ESCALATED, CLOSED},
    COVERAGE_CONFIRMATION_PENDING: {COVERED, ESCALATED, CLOSED},
    COVERED: {CLOSED},
    PARTNER_DECLINED: {ESCALATED, CLOSED},
    ESCALATED: {INVESTIGATING, CLOSED},
    CLOSED: set(),
}


def normalize_status(status: str | None) -> str:
    raw_status = " ".join(str(status or "").strip().replace("_", " ").split()).lower()
    if not raw_status:
        return DETECTED
    return LEGACY_STATUS_MAP.get(raw_status, raw_status.upper().replace(" ", "_"))


def get_status_label(status: str | None) -> str:
    normalized = normalize_status(status)
    return STATUS_LABELS.get(normalized, normalized.replace("_", " ").title())


def get_status_emoji(status: str | None) -> str:
    normalized = normalize_status(status)
    return STATUS_EMOJIS.get(normalized, "")


def is_valid_transition(old_status: str | None, new_status: str | None) -> bool:
    old_normalized = normalize_status(old_status)
    new_normalized = normalize_status(new_status)
    if old_normalized == new_normalized:
        return True
    return new_normalized in ALLOWED_TRANSITIONS.get(old_normalized, set())
