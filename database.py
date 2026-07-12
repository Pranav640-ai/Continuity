from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from modules import privacy, state_machine


DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data"
DEFAULT_DB_PATH = DEFAULT_DATA_DIR / "continuitybridge.db"

DB_PATH = Path(
    os.getenv("DB_PATH")
    or os.getenv("CONTINUITY_DB_PATH")
    or os.getenv("DATABASE_PATH")
    or os.getenv("SQLITE_DB_PATH")
    or DEFAULT_DB_PATH
).expanduser()
DATA_DIR = DB_PATH.parent
Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)


def get_db_path() -> Path:
    return Path(DB_PATH).expanduser()

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_connection() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def table_exists(table_name: str) -> bool:
    try:
        with get_connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
                (str(table_name),),
            ).fetchone()
        return row is not None
    except sqlite3.Error:
        return False


def init_db() -> None:
    get_db_path().parent.mkdir(parents=True, exist_ok=True)

    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS partners (
                partner_id TEXT PRIMARY KEY,
                name TEXT UNIQUE,
                approval_status TEXT,
                services_supported_json TEXT,
                coverage_locations_json TEXT,
                capacity_status TEXT,
                current_load INTEGER DEFAULT 0,
                max_load INTEGER DEFAULT 3,
                notification_channel TEXT,
                contact_channel TEXT,
                slack_user_id TEXT,
                constraints_json TEXT,
                last_response_status TEXT,
                last_response_at TEXT,
                approved_by TEXT,
                approved_at TEXT,
                score_weights_json TEXT,
                distance_km INTEGER DEFAULT 0,
                notes TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS cases (
                id TEXT PRIMARY KEY,
                location TEXT,
                service TEXT,
                affected_group TEXT,
                deadline TEXT,
                current_team TEXT,
                suggested_partner TEXT,
                partner_contact_channel TEXT,
                confidence INTEGER,
                status TEXT,
                risk_level TEXT,
                problem TEXT,
                needed_service_category TEXT,
                evidence_json TEXT,
                crisis_detected INTEGER DEFAULT 0,
                crisis_type TEXT,
                crisis_level INTEGER DEFAULT 0,
                urgency_label TEXT,
                crisis_keywords_json TEXT,
                ai_summary TEXT,
                handoff_brief TEXT,
                continuity_guide TEXT,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS signals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                split TEXT,
                location TEXT,
                service TEXT,
                deadline TEXT,
                category TEXT,
                signal_type TEXT,
                service_hint TEXT,
                location_hint TEXT,
                deadline_hint TEXT,
                risk_type TEXT,
                risk_reason TEXT,
                channel TEXT,
                text TEXT,
                timestamp TEXT,
                user TEXT,
                risk_score REAL DEFAULT 0,
                crisis_score REAL DEFAULT 0,
                should_store INTEGER DEFAULT 0,
                autopilot_trigger INTEGER DEFAULT 0,
                risk_label INTEGER DEFAULT 0,
                crisis_label INTEGER DEFAULT 0,
                used INTEGER DEFAULT 0
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                case_id TEXT,
                event_type TEXT,
                actor TEXT,
                timestamp TEXT,
                notes TEXT,
                old_status TEXT,
                new_status TEXT,
                reason TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS monitored_channels (
                channel_id TEXT PRIMARY KEY,
                channel_name TEXT,
                added_by TEXT,
                created_at TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS workspace_settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS alert_state (
                alert_key TEXT PRIMARY KEY,
                location TEXT,
                service TEXT,
                case_id TEXT,
                active INTEGER DEFAULT 1,
                created_at TEXT,
                updated_at TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS partner_candidates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                partner_name TEXT,
                service_hint TEXT,
                location_hint TEXT,
                source_channel_id TEXT,
                source_user_id TEXT,
                source_text TEXT,
                confidence REAL DEFAULT 0,
                reason TEXT,
                detected_at TEXT,
                status TEXT,
                reviewed_by TEXT,
                reviewed_at TEXT,
                linked_partner_id TEXT
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS alert_controls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                alert_key TEXT UNIQUE,
                location TEXT,
                service TEXT,
                risk_type TEXT,
                status TEXT,
                reason TEXT,
                created_by TEXT,
                created_at TEXT,
                updated_at TEXT,
                snoozed_until TEXT
            )
            """
        )
        init_permission_tables(connection)
        _ensure_partner_columns(connection)
        _ensure_case_columns(connection)
        _ensure_signal_columns(connection)
        _ensure_event_columns(connection)
        connection.commit()


def init_permission_tables(connection: sqlite3.Connection | None = None) -> None:
    owns_connection = connection is None
    connection = connection or get_connection()
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS user_roles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slack_user_id TEXT,
                role TEXT,
                display_name TEXT,
                assigned_by TEXT,
                assigned_at TEXT,
                is_active INTEGER DEFAULT 1
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS partner_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                partner_id TEXT,
                partner_name TEXT,
                slack_user_id TEXT,
                role TEXT,
                added_by TEXT,
                added_at TEXT,
                is_active INTEGER DEFAULT 1
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS handoff_approvals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                case_id TEXT,
                requested_by TEXT,
                requested_at TEXT,
                approval_status TEXT,
                approved_by TEXT,
                approved_at TEXT,
                note TEXT
            )
            """
        )
        if owns_connection:
            connection.commit()
    finally:
        if owns_connection:
            connection.close()


def _ensure_case_columns(connection: sqlite3.Connection) -> None:
    existing_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(cases)").fetchall()
    }
    required_columns = {
        "partner_contact_channel": "TEXT",
        "coordinator_channel_id": "TEXT",
        "partner_notification_destination": "TEXT",
        "risk_level": "TEXT",
        "problem": "TEXT",
        "needed_service_category": "TEXT",
        "evidence_json": "TEXT",
        "crisis_detected": "INTEGER DEFAULT 0",
        "crisis_type": "TEXT",
        "crisis_level": "INTEGER DEFAULT 0",
        "urgency_label": "TEXT",
        "crisis_keywords_json": "TEXT",
        "ai_summary": "TEXT",
        "handoff_brief": "TEXT",
        "continuity_guide": "TEXT",
        "continuity_strategy": "TEXT",
        "signal_stage": "TEXT",
        "resumption_confirmation_type": "TEXT",
        "resumption_confirmation_note": "TEXT",
        "resumption_confirmed_at": "TEXT",
    }
    for column_name, column_type in required_columns.items():
        if column_name in existing_columns:
            continue
        connection.execute(f"ALTER TABLE cases ADD COLUMN {column_name} {column_type}")


def _ensure_partner_columns(connection: sqlite3.Connection) -> None:
    existing_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(partners)").fetchall()
    }
    required_columns = {
        "name": "TEXT UNIQUE",
        "approval_status": "TEXT",
        "services_supported_json": "TEXT",
        "coverage_locations_json": "TEXT",
        "capacity_status": "TEXT",
        "current_load": "INTEGER DEFAULT 0",
        "max_load": "INTEGER DEFAULT 3",
        "notification_channel": "TEXT",
        "contact_channel": "TEXT",
        "slack_user_id": "TEXT",
        "constraints_json": "TEXT",
        "last_response_status": "TEXT",
        "last_response_at": "TEXT",
        "approved_by": "TEXT",
        "approved_at": "TEXT",
        "score_weights_json": "TEXT",
        "distance_km": "INTEGER DEFAULT 0",
        "notes": "TEXT",
        "created_at": "TEXT",
        "updated_at": "TEXT",
    }
    for column_name, column_type in required_columns.items():
        if column_name in existing_columns:
            continue
        connection.execute(f"ALTER TABLE partners ADD COLUMN {column_name} {column_type}")


def _ensure_signal_columns(connection: sqlite3.Connection) -> None:
    existing_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(signals)").fetchall()
    }
    required_columns = {
        "split": "TEXT",
        "service": "TEXT",
        "deadline": "TEXT",
        "category": "TEXT",
        "signal_type": "TEXT",
        "service_hint": "TEXT",
        "location_hint": "TEXT",
        "deadline_hint": "TEXT",
        "risk_type": "TEXT",
        "risk_reason": "TEXT",
        "user": "TEXT",
        "risk_score": "REAL DEFAULT 0",
        "crisis_score": "REAL DEFAULT 0",
        "should_store": "INTEGER DEFAULT 0",
        "autopilot_trigger": "INTEGER DEFAULT 0",
        "risk_label": "INTEGER DEFAULT 0",
        "crisis_label": "INTEGER DEFAULT 0",
        "created_at": "TEXT",
    }
    for column_name, column_type in required_columns.items():
        if column_name in existing_columns:
            continue
        connection.execute(f"ALTER TABLE signals ADD COLUMN {column_name} {column_type}")


def _ensure_event_columns(connection: sqlite3.Connection) -> None:
    existing_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(events)").fetchall()
    }
    required_columns = {
        "old_status": "TEXT",
        "new_status": "TEXT",
        "reason": "TEXT",
    }
    for column_name, column_type in required_columns.items():
        if column_name in existing_columns:
            continue
        connection.execute(f"ALTER TABLE events ADD COLUMN {column_name} {column_type}")


def row_to_case(case_row: sqlite3.Row | None) -> dict[str, Any] | None:
    if case_row is None:
        return None

    case_dict = dict(case_row)
    case_dict["replacement_partner"] = case_dict.get("suggested_partner")
    case_dict["confidence_score"] = case_dict.get("confidence", 0)
    evidence_json = case_dict.get("evidence_json") or "[]"
    crisis_keywords_json = case_dict.get("crisis_keywords_json") or "[]"
    try:
        case_dict["evidence"] = json.loads(evidence_json)
    except (TypeError, ValueError):
        case_dict["evidence"] = []
    try:
        case_dict["crisis_keywords_found"] = json.loads(crisis_keywords_json)
    except (TypeError, ValueError):
        case_dict["crisis_keywords_found"] = []
    case_dict["crisis_detected"] = bool(case_dict.get("crisis_detected", 0))
    return case_dict


def save_case(case_dict: dict[str, Any]) -> dict[str, Any]:
    case_id = str(case_dict["id"])
    existing_case = get_case(case_id)
    now = utc_now()
    created_at = existing_case.get("created_at", now) if existing_case else case_dict.get("created_at", now)
    updated_at = now

    record = {
        "id": case_id,
        "location": str(case_dict.get("location", "Unknown")),
        "service": str(case_dict.get("service", "Unknown")),
        "affected_group": str(case_dict.get("affected_group", "Unknown")),
        "deadline": str(case_dict.get("deadline", "Unknown")),
        "current_team": str(case_dict.get("current_team", "Unknown")),
        "suggested_partner": case_dict.get("replacement_partner") or case_dict.get("suggested_partner"),
        "partner_contact_channel": case_dict.get("partner_contact_channel"),
        "coordinator_channel_id": case_dict.get("coordinator_channel_id"),
        "partner_notification_destination": case_dict.get("partner_notification_destination"),
        "confidence": int(case_dict.get("confidence_score", case_dict.get("confidence", 0)) or 0),
        "status": state_machine.normalize_status(case_dict.get("status", state_machine.DETECTED)),
        "risk_level": str(case_dict.get("risk_level", "High")),
        "problem": privacy.safe_public_summary(str(case_dict.get("problem", ""))),
        "needed_service_category": str(case_dict.get("needed_service_category", "")),
        "evidence_json": json.dumps(privacy.redact_evidence_items(case_dict.get("evidence", [])), ensure_ascii=True),
        "crisis_detected": 1 if case_dict.get("crisis_detected") else 0,
        "crisis_type": str(case_dict.get("crisis_type", "None")),
        "crisis_level": int(case_dict.get("crisis_level", 0) or 0),
        "urgency_label": str(case_dict.get("urgency_label", "Normal")),
        "crisis_keywords_json": json.dumps(case_dict.get("crisis_keywords_found", []), ensure_ascii=True),
        "ai_summary": privacy.safe_public_summary(str(case_dict.get("ai_summary", ""))),
        "handoff_brief": privacy.safe_public_summary(str(case_dict.get("handoff_brief", ""))),
        "continuity_guide": privacy.safe_public_summary(str(case_dict.get("continuity_guide", ""))),
        "continuity_strategy": str(case_dict.get("continuity_strategy", "replace_provider")),
        "signal_stage": str(case_dict.get("signal_stage", "confirmed_risk")),
        "resumption_confirmation_type": str(case_dict.get("resumption_confirmation_type", "")),
        "resumption_confirmation_note": privacy.safe_public_summary(str(case_dict.get("resumption_confirmation_note", ""))),
        "resumption_confirmed_at": str(case_dict.get("resumption_confirmed_at", "")),
        "created_at": str(created_at),
        "updated_at": str(updated_at),
    }

    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO cases (
                id, location, service, affected_group, deadline, current_team,
                suggested_partner, partner_contact_channel, coordinator_channel_id, partner_notification_destination, confidence, status,
                risk_level, problem, needed_service_category, evidence_json,
                crisis_detected, crisis_type, crisis_level, urgency_label,
                crisis_keywords_json, ai_summary, handoff_brief, continuity_guide,
                continuity_strategy, signal_stage, resumption_confirmation_type,
                resumption_confirmation_note, resumption_confirmed_at,
                created_at, updated_at
            ) VALUES (
                :id, :location, :service, :affected_group, :deadline, :current_team,
                :suggested_partner, :partner_contact_channel, :coordinator_channel_id, :partner_notification_destination, :confidence, :status,
                :risk_level, :problem, :needed_service_category, :evidence_json,
                :crisis_detected, :crisis_type, :crisis_level, :urgency_label,
                :crisis_keywords_json, :ai_summary, :handoff_brief, :continuity_guide,
                :continuity_strategy, :signal_stage, :resumption_confirmation_type,
                :resumption_confirmation_note, :resumption_confirmed_at,
                :created_at, :updated_at
            )
            ON CONFLICT(id) DO UPDATE SET
                location=excluded.location,
                service=excluded.service,
                affected_group=excluded.affected_group,
                deadline=excluded.deadline,
                current_team=excluded.current_team,
                suggested_partner=excluded.suggested_partner,
                partner_contact_channel=excluded.partner_contact_channel,
                coordinator_channel_id=excluded.coordinator_channel_id,
                partner_notification_destination=excluded.partner_notification_destination,
                confidence=excluded.confidence,
                status=excluded.status,
                risk_level=excluded.risk_level,
                problem=excluded.problem,
                needed_service_category=excluded.needed_service_category,
                evidence_json=excluded.evidence_json,
                crisis_detected=excluded.crisis_detected,
                crisis_type=excluded.crisis_type,
                crisis_level=excluded.crisis_level,
                urgency_label=excluded.urgency_label,
                crisis_keywords_json=excluded.crisis_keywords_json,
                ai_summary=excluded.ai_summary,
                handoff_brief=excluded.handoff_brief,
                continuity_guide=excluded.continuity_guide,
                continuity_strategy=excluded.continuity_strategy,
                signal_stage=excluded.signal_stage,
                resumption_confirmation_type=excluded.resumption_confirmation_type,
                resumption_confirmation_note=excluded.resumption_confirmation_note,
                resumption_confirmed_at=excluded.resumption_confirmed_at,
                updated_at=excluded.updated_at
            """,
            record,
        )
        connection.commit()

    saved_case = dict(case_dict)
    saved_case.update(
        {
            "id": record["id"],
            "created_at": record["created_at"],
            "updated_at": record["updated_at"],
            "confidence": record["confidence"],
            "confidence_score": record["confidence"],
            "suggested_partner": record["suggested_partner"],
            "replacement_partner": record["suggested_partner"],
            "partner_contact_channel": record["partner_contact_channel"],
            "coordinator_channel_id": record["coordinator_channel_id"],
            "partner_notification_destination": record["partner_notification_destination"],
            "risk_level": record["risk_level"],
            "problem": record["problem"],
            "needed_service_category": record["needed_service_category"],
            "evidence": case_dict.get("evidence", []),
            "crisis_detected": bool(record["crisis_detected"]),
            "crisis_type": record["crisis_type"],
            "crisis_level": record["crisis_level"],
            "urgency_label": record["urgency_label"],
            "crisis_keywords_found": case_dict.get("crisis_keywords_found", []),
            "ai_summary": record["ai_summary"],
            "handoff_brief": record["handoff_brief"],
            "continuity_guide": record["continuity_guide"],
            "continuity_strategy": record["continuity_strategy"],
            "signal_stage": record["signal_stage"],
            "resumption_confirmation_type": record["resumption_confirmation_type"],
            "resumption_confirmation_note": record["resumption_confirmation_note"],
            "resumption_confirmed_at": record["resumption_confirmed_at"],
        }
    )
    return saved_case


def get_case(case_id: str) -> dict[str, Any] | None:
    with get_connection() as connection:
        case_row = connection.execute(
            "SELECT * FROM cases WHERE id = ?",
            (case_id,),
        ).fetchone()
    return row_to_case(case_row)


def get_case_by_location(location: str) -> dict[str, Any] | None:
    with get_connection() as connection:
        case_row = connection.execute(
            """
            SELECT * FROM cases
            WHERE location = ?
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (location,),
        ).fetchone()
    return row_to_case(case_row)


def get_all_cases() -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT * FROM cases ORDER BY updated_at DESC"
        ).fetchall()
    return [row_to_case(row) for row in rows if row is not None]


def list_pending_handoff_approvals() -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT ha.id, ha.case_id, ha.requested_by, ha.requested_at, ha.approval_status, ha.approved_by, ha.approved_at, ha.note
            FROM handoff_approvals ha
            INNER JOIN (
                SELECT case_id, MAX(id) AS latest_id
                FROM handoff_approvals
                GROUP BY case_id
            ) latest ON latest.latest_id = ha.id
            WHERE ha.approval_status = 'PENDING'
            ORDER BY ha.requested_at DESC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def count_pending_partner_reviews() -> int:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT COUNT(1) AS total
            FROM partner_candidates
            WHERE status = 'PENDING_REVIEW'
            """
        ).fetchone()
    return int((row["total"] if row else 0) or 0)


def update_case_status(
    case_id: str,
    new_status: str,
    actor: str = "system",
    reason: str = "",
    force: bool = False,
) -> dict[str, Any] | None:
    existing_case = get_case(case_id)
    if not existing_case:
        return None

    old_status = state_machine.normalize_status(existing_case.get("status"))
    normalized_new_status = state_machine.normalize_status(new_status)
    if not force and not state_machine.is_valid_transition(old_status, normalized_new_status):
        raise ValueError(f"Invalid case transition: {old_status} -> {normalized_new_status}")

    now = utc_now()
    with get_connection() as connection:
        connection.execute(
            """
            UPDATE cases
            SET status = ?, updated_at = ?
            WHERE id = ?
            """,
            (normalized_new_status, now, case_id),
        )
        connection.execute(
            """
            INSERT INTO events (case_id, event_type, actor, timestamp, notes, old_status, new_status, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                case_id,
                "status_transition",
                actor,
                now,
                f"Status changed to {state_machine.get_status_label(normalized_new_status)}",
                old_status,
                normalized_new_status,
                reason,
            ),
        )
        connection.commit()
    return get_case(case_id)


def save_signal(
    location: str,
    service: str,
    deadline: str,
    risk_type: str,
    risk_reason: str,
    channel: str,
    text: str,
    timestamp: str,
    user: str = "",
    split: str = "runtime",
    category: str = "",
    signal_type: str = "",
    service_hint: str = "",
    location_hint: str = "",
    deadline_hint: str = "",
    risk_score: float = 0.0,
    crisis_score: float = 0.0,
    should_store: bool = False,
    autopilot_trigger: bool = False,
    risk_label: int = 0,
    crisis_label: int = 0,
) -> None:
    created_at = utc_now()
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO signals (
                split, location, service, deadline, category, signal_type, service_hint, location_hint, deadline_hint,
                risk_type, risk_reason, channel, text, timestamp, user,
                risk_score, crisis_score, should_store, autopilot_trigger,
                risk_label, crisis_label, used, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (
                str(split or "runtime").strip(),
                location,
                service,
                deadline,
                str(category or "").strip(),
                str(signal_type or "").strip(),
                str(service_hint or "").strip(),
                str(location_hint or "").strip(),
                str(deadline_hint or "").strip(),
                risk_type,
                privacy.safe_public_summary(str(risk_reason or "")),
                channel,
                privacy.redact_pii(text),
                timestamp,
                user,
                float(risk_score or 0.0),
                float(crisis_score or 0.0),
                1 if should_store else 0,
                1 if autopilot_trigger else 0,
                int(risk_label or 0),
                int(crisis_label or 0),
                created_at,
            ),
        )
        connection.commit()


def get_signals_for_location(location: str) -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM signals
            WHERE location = ? AND used = 0
            ORDER BY id ASC
            """,
            (location,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_all_signals_for_location(location: str) -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM signals
            WHERE location = ?
            ORDER BY id ASC
            """,
            (location,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_all_signals(limit: int = 500) -> list[dict[str, Any]]:
    try:
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM signals
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error:
        return []


def get_recent_signals_for_location(location: str, limit: int = 20) -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM signals
            WHERE location = ? AND used = 0
            ORDER BY id DESC
            LIMIT ?
            """,
            (location, int(limit)),
        ).fetchall()
    return [dict(row) for row in rows]


def get_recent_signals_for_location_service(location: str, service: str, limit: int = 20) -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM signals
            WHERE location = ? AND service = ? AND used = 0
            ORDER BY id DESC
            LIMIT ?
            """,
            (location, service, int(limit)),
        ).fetchall()
    return [dict(row) for row in rows]


def has_recent_duplicate_signal(
    location: str,
    service: str,
    channel: str,
    text: str,
    hours: int = 24,
) -> bool:
    normalized_location = str(location or "").strip()
    normalized_service = str(service or "").strip()
    normalized_channel = str(channel or "").strip()
    normalized_text = privacy.redact_pii(str(text or "").strip())
    if not normalized_location or not normalized_text:
        return False

    lookback = datetime.now(timezone.utc) - timedelta(hours=max(int(hours or 24), 1))
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT 1
            FROM signals
            WHERE lower(location) = lower(?)
              AND lower(coalesce(service, '')) = lower(?)
              AND lower(coalesce(channel, '')) = lower(?)
              AND lower(coalesce(text, '')) = lower(?)
              AND datetime(created_at) >= datetime(?)
            LIMIT 1
            """,
            (
                normalized_location,
                normalized_service,
                normalized_channel,
                normalized_text,
                lookback.isoformat(),
            ),
        ).fetchone()
    return row is not None


def get_recent_signals_for_channel(
    channel_name: str | None = None,
    channel_id: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    normalized_channel_name = str(channel_name or "").strip()
    normalized_channel_id = str(channel_id or "").strip()
    if not normalized_channel_name and not normalized_channel_id:
        return []

    query = """
        SELECT *
        FROM signals
        WHERE used = 0
    """
    params: list[Any] = []

    if normalized_channel_name and normalized_channel_id:
        query += " AND (lower(channel) = lower(?) OR channel = ?)"
        params.extend([normalized_channel_name, normalized_channel_id])
    elif normalized_channel_name:
        query += " AND lower(channel) = lower(?)"
        params.append(normalized_channel_name)
    else:
        query += " AND channel = ?"
        params.append(normalized_channel_id)

    query += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit))

    with get_connection() as connection:
        rows = connection.execute(query, tuple(params)).fetchall()
    return [dict(row) for row in rows]


def get_case_evidence(
    case_id: str | None = None,
    location: str | None = None,
    service: str | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    query = """
        SELECT channel, text, timestamp, service, deadline, category, signal_type, service_hint, location_hint, deadline_hint,
               risk_score, crisis_score, risk_reason, risk_type
        FROM signals
        WHERE 1 = 1
    """
    params: list[Any] = []
    if location:
        query += " AND location = ?"
        params.append(str(location))
    if service:
        query += " AND service = ?"
        params.append(str(service))
    query += " ORDER BY id DESC LIMIT ?"
    params.append(int(limit))
    with get_connection() as connection:
        rows = connection.execute(query, tuple(params)).fetchall()
    return [
        {
            "source_channel": str(row["channel"] or "unknown"),
            "message_text": privacy.redact_pii(str(row["text"] or "")),
            "timestamp": str(row["timestamp"] or ""),
            "service_hint": str(row["service_hint"] or ""),
            "location_hint": str(row["location_hint"] or ""),
            "deadline_hint": str(row["deadline_hint"] or ""),
            "category": str(row["category"] or ""),
            "signal_type": str(row["signal_type"] or ""),
            "reason": privacy.safe_public_summary(str(row["risk_reason"] or "Recent evidence")),
            "risk_type": str(row["risk_type"] or ""),
            "confidence": float(row["risk_score"] or row["crisis_score"] or 0.0),
        }
        for row in rows
    ]


def mark_signals_used(location: str, service: str | None = None) -> None:
    with get_connection() as connection:
        if service:
            connection.execute(
                "UPDATE signals SET used = 1 WHERE location = ? AND service = ?",
                (location, service),
            )
        else:
            connection.execute(
                "UPDATE signals SET used = 1 WHERE location = ?",
                (location,),
            )
        connection.commit()


def log_event(case_id: str, event_type: str, actor: str, notes: str = "") -> None:
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO events (case_id, event_type, actor, timestamp, notes, old_status, new_status, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (case_id, event_type, actor, utc_now(), notes, None, None, ""),
        )
        connection.commit()


def get_events_for_case(case_id: str) -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, case_id, event_type, actor, timestamp, notes, old_status, new_status, reason
            FROM events
            WHERE case_id = ?
            ORDER BY id ASC
            """,
            (case_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_recent_events(limit: int = 500) -> list[dict[str, Any]]:
    try:
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT id, case_id, event_type, actor, timestamp, notes, old_status, new_status, reason
                FROM events
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error:
        return []


def clear_all_data() -> None:
    with get_connection() as connection:
        connection.execute("DELETE FROM events")
        connection.execute("DELETE FROM signals")
        connection.execute("DELETE FROM cases")
        connection.execute("DELETE FROM handoff_approvals")
        connection.execute("DELETE FROM partners")
        connection.execute("DELETE FROM partner_users")
        connection.execute("DELETE FROM partner_candidates")
        connection.execute("UPDATE user_roles SET is_active = 0 WHERE role = 'PARTNER'")
        connection.execute("DELETE FROM alert_controls")
        connection.execute("DELETE FROM alert_state")
        connection.execute("DELETE FROM monitored_channels")
        connection.execute("DELETE FROM workspace_settings")
        connection.commit()


def clear_operational_data() -> None:
    with get_connection() as connection:
        connection.execute("DELETE FROM events")
        connection.execute("DELETE FROM signals")
        connection.execute("DELETE FROM cases")
        connection.execute("DELETE FROM handoff_approvals")
        connection.execute("DELETE FROM alert_controls")
        connection.execute("DELETE FROM alert_state")
        connection.commit()


def clear_workspace_data_keep_partners() -> None:
    with get_connection() as connection:
        connection.execute("DELETE FROM events")
        connection.execute("DELETE FROM signals")
        connection.execute("DELETE FROM cases")
        connection.execute("DELETE FROM handoff_approvals")
        connection.execute("DELETE FROM partner_candidates")
        connection.execute("DELETE FROM alert_controls")
        connection.execute("DELETE FROM alert_state")
        connection.execute("DELETE FROM monitored_channels")
        connection.execute("DELETE FROM workspace_settings")
        connection.commit()


def delete_case_bundle_by_location(location: str) -> dict[str, int]:
    normalized_location = str(location or "").strip()
    if not normalized_location:
        return {"cases": 0, "signals": 0, "events": 0, "partner_candidates": 0, "alert_controls": 0, "alert_state": 0}

    with get_connection() as connection:
        case_rows = connection.execute(
            """
            SELECT id
            FROM cases
            WHERE lower(location) = lower(?)
            """,
            (normalized_location,),
        ).fetchall()
        case_ids = [str(row["id"]).strip() for row in case_rows if str(row["id"]).strip()]

        event_count = 0
        approval_count = 0
        if case_ids:
            placeholders = ", ".join("?" for _ in case_ids)
            event_count = connection.execute(
                f"SELECT COUNT(1) AS total FROM events WHERE case_id IN ({placeholders})",
                case_ids,
            ).fetchone()["total"] or 0
            approval_count = connection.execute(
                f"SELECT COUNT(1) AS total FROM handoff_approvals WHERE case_id IN ({placeholders})",
                case_ids,
            ).fetchone()["total"] or 0
            connection.execute(
                f"DELETE FROM events WHERE case_id IN ({placeholders})",
                case_ids,
            )
            connection.execute(
                f"DELETE FROM handoff_approvals WHERE case_id IN ({placeholders})",
                case_ids,
            )

        case_count = connection.execute(
            "SELECT COUNT(1) AS total FROM cases WHERE lower(location) = lower(?)",
            (normalized_location,),
        ).fetchone()["total"] or 0
        signal_count = connection.execute(
            "SELECT COUNT(1) AS total FROM signals WHERE lower(location) = lower(?)",
            (normalized_location,),
        ).fetchone()["total"] or 0
        candidate_count = connection.execute(
            "SELECT COUNT(1) AS total FROM partner_candidates WHERE lower(coalesce(location_hint, '')) = lower(?)",
            (normalized_location,),
        ).fetchone()["total"] or 0
        alert_control_count = connection.execute(
            "SELECT COUNT(1) AS total FROM alert_controls WHERE lower(location) = lower(?)",
            (normalized_location,),
        ).fetchone()["total"] or 0
        alert_state_count = connection.execute(
            "SELECT COUNT(1) AS total FROM alert_state WHERE lower(location) = lower(?)",
            (normalized_location,),
        ).fetchone()["total"] or 0

        connection.execute("DELETE FROM cases WHERE lower(location) = lower(?)", (normalized_location,))
        connection.execute("DELETE FROM signals WHERE lower(location) = lower(?)", (normalized_location,))
        connection.execute(
            "DELETE FROM partner_candidates WHERE lower(coalesce(location_hint, '')) = lower(?)",
            (normalized_location,),
        )
        connection.execute("DELETE FROM alert_controls WHERE lower(location) = lower(?)", (normalized_location,))
        connection.execute("DELETE FROM alert_state WHERE lower(location) = lower(?)", (normalized_location,))
        connection.commit()

    return {
        "cases": int(case_count),
        "signals": int(signal_count),
        "events": int(event_count),
        "handoff_approvals": int(approval_count),
        "partner_candidates": int(candidate_count),
        "alert_controls": int(alert_control_count),
        "alert_state": int(alert_state_count),
    }


def add_monitored_channel(channel_id: str, channel_name: str, added_by: str) -> None:
    created_at = utc_now()
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO monitored_channels (channel_id, channel_name, added_by, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(channel_id) DO UPDATE SET
                channel_name=excluded.channel_name,
                added_by=excluded.added_by
            """,
            (channel_id, channel_name, added_by, created_at),
        )
        connection.commit()


def remove_monitored_channel(channel_id: str) -> None:
    with get_connection() as connection:
        connection.execute(
            "DELETE FROM monitored_channels WHERE channel_id = ?",
            (channel_id,),
        )
        connection.commit()


def get_monitored_channels() -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT channel_id, channel_name, added_by, created_at
            FROM monitored_channels
            ORDER BY created_at ASC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def is_channel_monitored(channel_id: str) -> bool:
    with get_connection() as connection:
        row = connection.execute(
            "SELECT 1 FROM monitored_channels WHERE channel_id = ? LIMIT 1",
            (channel_id,),
        ).fetchone()
    return row is not None


def save_setting(key: str, value: str) -> None:
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO workspace_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value=excluded.value,
                updated_at=excluded.updated_at
            """,
            (str(key), str(value), utc_now()),
        )
        connection.commit()


def get_setting(key: str, default: Any = None) -> Any:
    with get_connection() as connection:
        row = connection.execute(
            "SELECT value FROM workspace_settings WHERE key = ? LIMIT 1",
            (str(key),),
        ).fetchone()
    if not row:
        return default
    return row["value"]


def list_settings() -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT key, value, updated_at
            FROM workspace_settings
            ORDER BY key ASC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def clear_setting(key: str) -> None:
    with get_connection() as connection:
        connection.execute(
            "DELETE FROM workspace_settings WHERE key = ?",
            (str(key),),
        )
        connection.commit()


def _safe_json_loads(value: Any, default: Any) -> Any:
    try:
        return json.loads(value) if value else default
    except (TypeError, ValueError):
        return default


def partner_row_to_dict(partner_row: sqlite3.Row | None) -> dict[str, Any] | None:
    if partner_row is None:
        return None

    partner_dict = dict(partner_row)
    partner_dict["services_supported"] = _safe_json_loads(
        partner_dict.pop("services_supported_json", "[]"),
        [],
    )
    partner_dict["coverage_locations"] = _safe_json_loads(
        partner_dict.pop("coverage_locations_json", "[]"),
        [],
    )
    partner_dict["constraints"] = _safe_json_loads(
        partner_dict.pop("constraints_json", "[]"),
        [],
    )
    partner_dict["score_weights"] = _safe_json_loads(
        partner_dict.pop("score_weights_json", "{}"),
        {},
    )
    return partner_dict


def get_partner_by_name(partner_name: str) -> dict[str, Any] | None:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM partners
            WHERE lower(name) = lower(?)
            LIMIT 1
            """,
            (str(partner_name or "").strip(),),
        ).fetchone()
    return partner_row_to_dict(row)


def list_partners() -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM partners
            ORDER BY lower(name) ASC
            """
        ).fetchall()
    return [partner_row_to_dict(row) for row in rows if row is not None]


def save_partner(partner: dict[str, Any]) -> dict[str, Any]:
    init_db()

    now = utc_now()
    existing = get_partner_by_name(str(partner.get("name", "")).strip())
    partner_id = str(
        partner.get("partner_id")
        or (existing or {}).get("partner_id")
        or ""
    ).strip()
    if not partner_id:
        raise ValueError("partner_id is required")

    created_at = str((existing or {}).get("created_at", now))
    updated_at = now

    record = {
        "partner_id": partner_id,
        "name": str(partner.get("name", "")).strip(),
        "approval_status": str(partner.get("approval_status", "")).strip(),
        "services_supported_json": json.dumps(partner.get("services_supported", []), ensure_ascii=True),
        "coverage_locations_json": json.dumps(partner.get("coverage_locations", []), ensure_ascii=True),
        "capacity_status": str(partner.get("capacity_status", "")).strip(),
        "current_load": int(partner.get("current_load", 0) or 0),
        "max_load": int(partner.get("max_load", 3) or 3),
        "notification_channel": str(partner.get("notification_channel", "")).strip(),
        "contact_channel": str(
            partner.get("contact_channel")
            or partner.get("notification_channel")
            or ""
        ).strip(),
        "slack_user_id": str(partner.get("slack_user_id", "")).strip(),
        "constraints_json": json.dumps(partner.get("constraints", []), ensure_ascii=True),
        "last_response_status": str(partner.get("last_response_status", "")).strip(),
        "last_response_at": str(partner.get("last_response_at", "")).strip(),
        "approved_by": str(partner.get("approved_by", "")).strip(),
        "approved_at": str(partner.get("approved_at", "")).strip(),
        "score_weights_json": json.dumps(partner.get("score_weights", {}), ensure_ascii=True),
        "distance_km": int(partner.get("distance_km", 0) or 0),
        "notes": str(partner.get("notes", "")).strip(),
        "created_at": created_at,
        "updated_at": updated_at,
    }

    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO partners (
                partner_id, name, approval_status, services_supported_json,
                coverage_locations_json, capacity_status, current_load, max_load,
                notification_channel, contact_channel, slack_user_id,
                constraints_json, last_response_status, last_response_at,
                approved_by, approved_at, score_weights_json, distance_km,
                notes, created_at, updated_at
            ) VALUES (
                :partner_id, :name, :approval_status, :services_supported_json,
                :coverage_locations_json, :capacity_status, :current_load, :max_load,
                :notification_channel, :contact_channel, :slack_user_id,
                :constraints_json, :last_response_status, :last_response_at,
                :approved_by, :approved_at, :score_weights_json, :distance_km,
                :notes, :created_at, :updated_at
            )
            ON CONFLICT(partner_id) DO UPDATE SET
                name=excluded.name,
                approval_status=excluded.approval_status,
                services_supported_json=excluded.services_supported_json,
                coverage_locations_json=excluded.coverage_locations_json,
                capacity_status=excluded.capacity_status,
                current_load=excluded.current_load,
                max_load=excluded.max_load,
                notification_channel=excluded.notification_channel,
                contact_channel=excluded.contact_channel,
                slack_user_id=excluded.slack_user_id,
                constraints_json=excluded.constraints_json,
                last_response_status=excluded.last_response_status,
                last_response_at=excluded.last_response_at,
                approved_by=excluded.approved_by,
                approved_at=excluded.approved_at,
                score_weights_json=excluded.score_weights_json,
                distance_km=excluded.distance_km,
                notes=excluded.notes,
                updated_at=excluded.updated_at
            """,
            record,
        )
        connection.commit()

    return get_partner_by_name(record["name"]) or {}


def replace_all_partners(partners: list[dict[str, Any]]) -> None:
    init_db()

    with get_connection() as connection:
        connection.execute("DELETE FROM partners")
        connection.commit()

    for partner in partners:
        save_partner(partner)


def delete_partner_by_name(partner_name: str) -> dict[str, int]:
    normalized_partner_name = str(partner_name or "").strip()
    if not normalized_partner_name:
        return {"partners": 0, "partner_users": 0, "partner_candidates": 0, "partner_roles_removed": 0, "cases_updated": 0}

    with get_connection() as connection:
        partner_user_rows = connection.execute(
            """
            SELECT DISTINCT slack_user_id
            FROM partner_users
            WHERE lower(partner_name) = lower(?) AND is_active = 1
            """,
            (normalized_partner_name,),
        ).fetchall()
        affected_user_ids = [
            str(row["slack_user_id"] or "").strip()
            for row in partner_user_rows
            if str(row["slack_user_id"] or "").strip()
        ]
        partner_count = connection.execute(
            "SELECT COUNT(1) AS total FROM partners WHERE lower(name) = lower(?)",
            (normalized_partner_name,),
        ).fetchone()["total"] or 0
        partner_user_count = connection.execute(
            "SELECT COUNT(1) AS total FROM partner_users WHERE lower(partner_name) = lower(?)",
            (normalized_partner_name,),
        ).fetchone()["total"] or 0
        candidate_count = connection.execute(
            "SELECT COUNT(1) AS total FROM partner_candidates WHERE lower(partner_name) = lower(?)",
            (normalized_partner_name,),
        ).fetchone()["total"] or 0
        case_update_count = connection.execute(
            """
            SELECT COUNT(1) AS total
            FROM cases
            WHERE lower(coalesce(suggested_partner, '')) = lower(?)
            """,
            (normalized_partner_name,),
        ).fetchone()["total"] or 0

        connection.execute("DELETE FROM partners WHERE lower(name) = lower(?)", (normalized_partner_name,))
        connection.execute("DELETE FROM partner_users WHERE lower(partner_name) = lower(?)", (normalized_partner_name,))
        connection.execute("DELETE FROM partner_candidates WHERE lower(partner_name) = lower(?)", (normalized_partner_name,))
        partner_roles_removed = 0
        for slack_user_id in affected_user_ids:
            remaining_partner_link = connection.execute(
                """
                SELECT 1
                FROM partner_users
                WHERE slack_user_id = ? AND is_active = 1
                LIMIT 1
                """,
                (slack_user_id,),
            ).fetchone()
            if remaining_partner_link:
                continue
            cursor = connection.execute(
                """
                UPDATE user_roles
                SET is_active = 0
                WHERE slack_user_id = ? AND role = 'PARTNER' AND is_active = 1
                """,
                (slack_user_id,),
            )
            partner_roles_removed += int(cursor.rowcount or 0)
        connection.execute(
            """
            UPDATE cases
            SET suggested_partner = '', partner_contact_channel = '', partner_notification_destination = '', updated_at = ?
            WHERE lower(coalesce(suggested_partner, '')) = lower(?)
            """,
            (utc_now(), normalized_partner_name),
        )
        connection.commit()

    return {
        "partners": int(partner_count),
        "partner_users": int(partner_user_count),
        "partner_candidates": int(candidate_count),
        "partner_roles_removed": int(partner_roles_removed),
        "cases_updated": int(case_update_count),
    }


def save_partner_candidate(
    partner_name: str,
    service_hint: str,
    location_hint: str,
    source_channel_id: str,
    source_user_id: str,
    source_text: str,
    confidence: float,
    reason: str,
    status: str = "PENDING_REVIEW",
    linked_partner_id: str = "",
) -> dict[str, Any]:
    detected_at = utc_now()
    reviewed_by = ""
    reviewed_at = ""
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO partner_candidates (
                partner_name, service_hint, location_hint, source_channel_id, source_user_id,
                source_text, confidence, reason, detected_at, status, reviewed_by, reviewed_at, linked_partner_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(partner_name or "").strip(),
                str(service_hint or "").strip(),
                str(location_hint or "").strip(),
                str(source_channel_id or "").strip(),
                str(source_user_id or "").strip(),
                privacy.redact_pii(str(source_text or "").strip()),
                float(confidence or 0.0),
                privacy.safe_public_summary(str(reason or "").strip()),
                detected_at,
                str(status or "PENDING_REVIEW").strip().upper(),
                reviewed_by,
                reviewed_at,
                str(linked_partner_id or "").strip(),
            ),
        )
        candidate_id = cursor.lastrowid
        connection.commit()
    return get_partner_candidate_by_id(candidate_id) or {}


def get_partner_candidate_by_id(candidate_id: int | str) -> dict[str, Any] | None:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM partner_candidates
            WHERE id = ?
            LIMIT 1
            """,
            (int(candidate_id),),
        ).fetchone()
    return dict(row) if row else None


def get_pending_partner_candidate(
    partner_name: str,
    service_hint: str = "",
    location_hint: str = "",
) -> dict[str, Any] | None:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM partner_candidates
            WHERE lower(partner_name) = lower(?)
              AND lower(coalesce(service_hint, '')) = lower(?)
              AND lower(coalesce(location_hint, '')) = lower(?)
              AND status = 'PENDING_REVIEW'
            ORDER BY detected_at DESC
            LIMIT 1
            """,
            (
                str(partner_name or "").strip(),
                str(service_hint or "").strip(),
                str(location_hint or "").strip(),
            ),
        ).fetchone()
    return dict(row) if row else None


def update_partner_candidate_status(
    candidate_id: int | str,
    status: str,
    reviewed_by: str = "",
    linked_partner_id: str = "",
) -> dict[str, Any] | None:
    reviewed_at = utc_now()
    with get_connection() as connection:
        connection.execute(
            """
            UPDATE partner_candidates
            SET status = ?, reviewed_by = ?, reviewed_at = ?, linked_partner_id = ?
            WHERE id = ?
            """,
            (
                str(status or "").strip().upper(),
                str(reviewed_by or "").strip(),
                reviewed_at,
                str(linked_partner_id or "").strip(),
                int(candidate_id),
            ),
        )
        connection.commit()
    return get_partner_candidate_by_id(candidate_id)


def list_partner_candidates(
    status: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    query = "SELECT * FROM partner_candidates"
    params: list[Any] = []
    if status:
        query += " WHERE status = ?"
        params.append(str(status).strip().upper())
    query += " ORDER BY detected_at DESC LIMIT ?"
    params.append(int(limit))
    with get_connection() as connection:
        rows = connection.execute(query, tuple(params)).fetchall()
    return [dict(row) for row in rows]


def _build_alert_key(location: str, service: str | None = None) -> str:
    normalized_location = str(location or "").strip().lower()
    normalized_service = str(service or "").strip().lower()
    return f"{normalized_location}::{normalized_service}"


def build_alert_key(location: str, service: str | None = None, risk_type: str | None = None) -> str:
    normalized_location = str(location or "").strip().lower()
    normalized_service = str(service or "").strip().lower()
    normalized_risk_type = str(risk_type or "service_continuity").strip().lower()
    return f"{normalized_location}::{normalized_service}::{normalized_risk_type}"


def get_alert_control(alert_key: str) -> dict[str, Any] | None:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM alert_controls
            WHERE alert_key = ?
            LIMIT 1
            """,
            (str(alert_key or "").strip(),),
        ).fetchone()
    return dict(row) if row else None


def set_alert_control(
    alert_key: str,
    location: str,
    service: str | None,
    risk_type: str,
    status: str,
    reason: str = "",
    created_by: str = "",
    snoozed_until: str | None = None,
) -> dict[str, Any] | None:
    existing = get_alert_control(alert_key)
    now = utc_now()
    created_at = existing.get("created_at", now) if existing else now
    creator = existing.get("created_by", created_by) if existing else created_by
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO alert_controls (
                alert_key, location, service, risk_type, status, reason,
                created_by, created_at, updated_at, snoozed_until
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(alert_key) DO UPDATE SET
                location=excluded.location,
                service=excluded.service,
                risk_type=excluded.risk_type,
                status=excluded.status,
                reason=excluded.reason,
                updated_at=excluded.updated_at,
                snoozed_until=excluded.snoozed_until
            """,
            (
                str(alert_key or "").strip(),
                str(location or "").strip(),
                str(service or "").strip(),
                str(risk_type or "service_continuity").strip(),
                str(status or "ACTIVE").strip().upper(),
                str(reason or "").strip(),
                str(creator or created_by or "").strip(),
                created_at,
                now,
                str(snoozed_until or "").strip(),
            ),
        )
        connection.commit()
    return get_alert_control(alert_key)


def is_alert_snoozed(alert_key: str) -> bool:
    control = get_alert_control(alert_key)
    if not control or str(control.get("status", "")).strip().upper() != "SNOOZED":
        return False
    snoozed_until = str(control.get("snoozed_until", "")).strip()
    if not snoozed_until:
        return False
    try:
        return datetime.fromisoformat(snoozed_until) > datetime.now(timezone.utc)
    except ValueError:
        return False


def is_alert_marked_not_risk(alert_key: str) -> bool:
    control = get_alert_control(alert_key)
    return bool(control and str(control.get("status", "")).strip().upper() == "NOT_RISK")


def mark_alert_snoozed(alert_key: str, hours: int, user_id: str, reason: str = "") -> dict[str, Any] | None:
    control = get_alert_control(alert_key)
    if not control:
        return None
    snoozed_until = datetime.now(timezone.utc) + timedelta(hours=max(int(hours or 0), 1))
    return set_alert_control(
        alert_key=alert_key,
        location=str(control.get("location", "")).strip(),
        service=str(control.get("service", "")).strip(),
        risk_type=str(control.get("risk_type", "service_continuity")).strip(),
        status="SNOOZED",
        reason=reason,
        created_by=user_id,
        snoozed_until=snoozed_until.isoformat(),
    )


def mark_alert_not_risk(alert_key: str, user_id: str, reason: str = "") -> dict[str, Any] | None:
    control = get_alert_control(alert_key)
    if not control:
        return None
    return set_alert_control(
        alert_key=alert_key,
        location=str(control.get("location", "")).strip(),
        service=str(control.get("service", "")).strip(),
        risk_type=str(control.get("risk_type", "service_continuity")).strip(),
        status="NOT_RISK",
        reason=reason,
        created_by=user_id,
        snoozed_until="",
    )


def reactivate_alert(alert_key: str, user_id: str) -> dict[str, Any] | None:
    control = get_alert_control(alert_key)
    if not control:
        return None
    return set_alert_control(
        alert_key=alert_key,
        location=str(control.get("location", "")).strip(),
        service=str(control.get("service", "")).strip(),
        risk_type=str(control.get("risk_type", "service_continuity")).strip(),
        status="ACTIVE",
        reason="Alert reactivated.",
        created_by=user_id,
        snoozed_until="",
    )


def has_active_alert(location: str, service: str | None = None) -> bool:
    alert_key = _build_alert_key(location, service)
    with get_connection() as connection:
        row = connection.execute(
            "SELECT 1 FROM alert_state WHERE alert_key = ? AND active = 1 LIMIT 1",
            (alert_key,),
        ).fetchone()
    return row is not None


def mark_alert_sent(location: str, service: str | None = None, case_id: str | None = None) -> None:
    alert_key = _build_alert_key(location, service)
    now = utc_now()
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO alert_state (alert_key, location, service, case_id, active, created_at, updated_at)
            VALUES (?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT(alert_key) DO UPDATE SET
                case_id=excluded.case_id,
                active=1,
                updated_at=excluded.updated_at
            """,
            (alert_key, location, service, case_id, now, now),
        )
        connection.commit()


def clear_active_alert(location: str, service: str | None = None) -> None:
    alert_key = _build_alert_key(location, service)
    with get_connection() as connection:
        connection.execute(
            "UPDATE alert_state SET active = 0, updated_at = ? WHERE alert_key = ?",
            (utc_now(), alert_key),
        )
        connection.commit()


def normalize_existing_case_statuses() -> int:
    if not table_exists("cases"):
        return 0

    updated_count = 0
    now = utc_now()
    with get_connection() as connection:
        rows = connection.execute("SELECT id, status FROM cases").fetchall()
        for row in rows:
            current_status = row["status"]
            normalized_status = state_machine.normalize_status(current_status)
            if normalized_status == current_status:
                continue
            connection.execute(
                "UPDATE cases SET status = ?, updated_at = ? WHERE id = ?",
                (normalized_status, now, row["id"]),
            )
            updated_count += 1
        connection.commit()
    return updated_count


def _normalize_role(role: str) -> str:
    return str(role or "").strip().upper()


def add_user_role(slack_user_id: str, role: str, display_name: str = "", assigned_by: str = "") -> None:
    normalized_role = _normalize_role(role)
    if not slack_user_id or not normalized_role:
        return
    with get_connection() as connection:
        existing = connection.execute(
            """
            SELECT id FROM user_roles
            WHERE slack_user_id = ? AND role = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (slack_user_id, normalized_role),
        ).fetchone()
        now = utc_now()
        if existing:
            connection.execute(
                """
                UPDATE user_roles
                SET display_name = ?, assigned_by = ?, assigned_at = ?, is_active = 1
                WHERE id = ?
                """,
                (display_name, assigned_by, now, existing["id"]),
            )
        else:
            connection.execute(
                """
                INSERT INTO user_roles (slack_user_id, role, display_name, assigned_by, assigned_at, is_active)
                VALUES (?, ?, ?, ?, ?, 1)
                """,
                (slack_user_id, normalized_role, display_name, assigned_by, now),
            )
        connection.commit()


def remove_user_role(slack_user_id: str, role: str) -> int:
    normalized_role = _normalize_role(role)
    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE user_roles
            SET is_active = 0
            WHERE slack_user_id = ? AND role = ? AND is_active = 1
            """,
            (slack_user_id, normalized_role),
        )
        connection.commit()
    return int(cursor.rowcount or 0)


def get_user_roles(slack_user_id: str) -> list[str]:
    if not slack_user_id:
        return []
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT DISTINCT role
            FROM user_roles
            WHERE slack_user_id = ? AND is_active = 1
            ORDER BY role ASC
            """,
            (slack_user_id,),
        ).fetchall()
    return [str(row["role"]) for row in rows]


def list_user_roles() -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, slack_user_id, role, display_name, assigned_by, assigned_at, is_active
            FROM user_roles
            WHERE is_active = 1
            ORDER BY role ASC, assigned_at ASC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def has_role(slack_user_id: str, role: str) -> bool:
    normalized_role = _normalize_role(role)
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT 1
            FROM user_roles
            WHERE slack_user_id = ? AND role = ? AND is_active = 1
            LIMIT 1
            """,
            (slack_user_id, normalized_role),
        ).fetchone()
    return row is not None


def add_partner_user(partner_name: str, slack_user_id: str, added_by: str = "") -> None:
    normalized_partner_name = str(partner_name or "").strip()
    if not normalized_partner_name or not slack_user_id:
        return
    with get_connection() as connection:
        existing = connection.execute(
            """
            SELECT id FROM partner_users
            WHERE partner_name = ? AND slack_user_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (normalized_partner_name, slack_user_id),
        ).fetchone()
        now = utc_now()
        if existing:
            connection.execute(
                """
                UPDATE partner_users
                SET added_by = ?, added_at = ?, role = ?, is_active = 1
                WHERE id = ?
                """,
                (added_by, now, "PARTNER", existing["id"]),
            )
        else:
            connection.execute(
                """
                INSERT INTO partner_users (partner_id, partner_name, slack_user_id, role, added_by, added_at, is_active)
                VALUES (?, ?, ?, ?, ?, ?, 1)
                """,
                (normalized_partner_name.lower().replace(" ", "-"), normalized_partner_name, slack_user_id, "PARTNER", added_by, now),
            )
        connection.commit()


def get_partner_users(partner_name: str) -> list[dict[str, Any]]:
    normalized_partner_name = str(partner_name or "").strip()
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, partner_id, partner_name, slack_user_id, role, added_by, added_at, is_active
            FROM partner_users
            WHERE partner_name = ? AND is_active = 1
            ORDER BY added_at ASC
            """,
            (normalized_partner_name,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_partner_names_for_user(slack_user_id: str) -> list[str]:
    normalized_user_id = str(slack_user_id or "").strip()
    if not normalized_user_id:
        return []
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT DISTINCT partner_name
            FROM partner_users
            WHERE slack_user_id = ? AND is_active = 1
            ORDER BY partner_name ASC
            """,
            (normalized_user_id,),
        ).fetchall()
    return [str(row["partner_name"]).strip() for row in rows if str(row["partner_name"]).strip()]


def is_partner_user_for_case(slack_user_id: str, case_state: dict[str, Any] | None) -> bool:
    if not slack_user_id or not case_state:
        return False
    partner_name = str(case_state.get("replacement_partner") or case_state.get("suggested_partner") or "").strip()
    if not partner_name:
        return False
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT 1
            FROM partner_users
            WHERE partner_name = ? AND slack_user_id = ? AND is_active = 1
            LIMIT 1
            """,
            (partner_name, slack_user_id),
        ).fetchone()
    return row is not None


def create_handoff_approval(case_id: str, requested_by: str) -> None:
    if not case_id:
        return
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO handoff_approvals (
                case_id, requested_by, requested_at, approval_status, approved_by, approved_at, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (case_id, requested_by, utc_now(), "PENDING", "", "", ""),
        )
        connection.commit()


def update_handoff_approval(case_id: str, status: str, approved_by: str = "", note: str = "") -> None:
    if not case_id:
        return
    normalized_status = str(status or "").strip().upper()
    now = utc_now()
    with get_connection() as connection:
        existing = connection.execute(
            """
            SELECT id FROM handoff_approvals
            WHERE case_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (case_id,),
        ).fetchone()
        if existing:
            connection.execute(
                """
                UPDATE handoff_approvals
                SET approval_status = ?, approved_by = ?, approved_at = ?, note = ?
                WHERE id = ?
                """,
                (normalized_status, approved_by, now, note, existing["id"]),
            )
        else:
            connection.execute(
                """
                INSERT INTO handoff_approvals (
                    case_id, requested_by, requested_at, approval_status, approved_by, approved_at, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (case_id, "", now, normalized_status, approved_by, now, note),
            )
        connection.commit()


def get_latest_handoff_approval(case_id: str) -> dict[str, Any] | None:
    if not case_id:
        return None
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, case_id, requested_by, requested_at, approval_status, approved_by, approved_at, note
            FROM handoff_approvals
            WHERE case_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (case_id,),
        ).fetchone()
    return dict(row) if row else None
