from __future__ import annotations

import os

import database


ADMIN = "ADMIN"
APPROVER = "APPROVER"
COORDINATOR = "COORDINATOR"
FIELD_REPORTER = "FIELD_REPORTER"
PARTNER = "PARTNER"
VIEWER = "VIEWER"

VALID_ROLES = {
    ADMIN,
    APPROVER,
    COORDINATOR,
    FIELD_REPORTER,
    PARTNER,
    VIEWER,
}


def _open_demo_access_enabled() -> bool:
    return str(os.getenv("CONTINUITY_OPEN_DEMO_ACCESS", "0")).strip().lower() in {"1", "true", "yes", "on"}


def normalize_role(role: str) -> str:
    return str(role or "").strip().upper()


def get_roles(user_id: str | None) -> list[str]:
    if not user_id:
        return []
    return database.get_user_roles(str(user_id).strip())


def has_any_role(user_id: str | None, allowed_roles: list[str] | set[str] | tuple[str, ...]) -> bool:
    normalized_roles = {normalize_role(role) for role in allowed_roles if normalize_role(role)}
    if not normalized_roles:
        return False
    if _open_demo_access_enabled():
        return True
    user_roles = set(get_roles(user_id))
    if ADMIN in user_roles:
        return True
    return bool(user_roles & normalized_roles)


def require_any_role(user_id: str | None, allowed_roles: list[str] | set[str] | tuple[str, ...], respond) -> bool:
    if has_any_role(user_id, allowed_roles):
        return True
    respond(
        response_type="ephemeral",
        text="You do not have permission to perform this action.",
    )
    return False


def require_admin(user_id: str | None, respond) -> bool:
    return require_any_role(user_id, {ADMIN}, respond)


def is_admin(user_id: str | None) -> bool:
    return has_any_role(user_id, {ADMIN})


def can_manage_roles(user_id: str | None) -> bool:
    return has_any_role(user_id, {ADMIN})


def can_approve_handoff(user_id: str | None) -> bool:
    return has_any_role(user_id, {APPROVER})


def can_send_partner_request(user_id: str | None) -> bool:
    return has_any_role(user_id, {APPROVER})


def can_confirm_covered(user_id: str | None) -> bool:
    return has_any_role(user_id, {APPROVER})


def can_manage_partners(user_id: str | None) -> bool:
    return has_any_role(user_id, {APPROVER})


def can_manage_case(user_id: str | None) -> bool:
    return has_any_role(user_id, {COORDINATOR, APPROVER})


def can_view(user_id: str | None) -> bool:
    if has_any_role(user_id, VALID_ROLES):
        return True
    return True
