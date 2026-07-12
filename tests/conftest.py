from __future__ import annotations

import json
import shutil
import tempfile
import uuid
from pathlib import Path

import pytest

import database


@pytest.fixture()
def workspace_tmp_dir():
    root = Path(tempfile.gettempdir())
    temp_dir = root / f"cb_test_{uuid.uuid4().hex}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    try:
        yield temp_dir
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


@pytest.fixture()
def temp_db(monkeypatch, workspace_tmp_dir):
    db_path = workspace_tmp_dir / f"test_continuitybridge_{uuid.uuid4().hex}.db"
    monkeypatch.setattr(database, "DATA_DIR", workspace_tmp_dir)
    monkeypatch.setattr(database, "DB_PATH", db_path)
    try:
        database.init_db()
        yield db_path
    finally:
        if db_path.exists():
            try:
                db_path.unlink()
            except PermissionError:
                pass


@pytest.fixture()
def sample_partners():
    return [
        {
            "partner_id": "foodline",
            "name": "FoodLine",
            "approval_status": "APPROVED",
            "services_supported": ["School Feeding Program", "Food Security"],
            "coverage_locations": ["Village C"],
            "capacity_status": "AVAILABLE",
            "current_load": 0,
            "max_load": 3,
            "notification_channel": "CFOODLINE",
            "slack_user_id": "UPARTNER",
            "constraints": [],
            "last_response_status": "NONE",
            "last_response_at": "",
            "score_weights": {
                "service_match": 40,
                "location_match": 30,
                "capacity": 15,
                "past_response": 10,
                "urgency": 5,
            },
        },
        {
            "partner_id": "test-relief",
            "name": "Test Relief",
            "approval_status": "PENDING_REVIEW",
            "services_supported": ["School Feeding Program"],
            "coverage_locations": ["Village C"],
            "capacity_status": "AVAILABLE",
            "current_load": 0,
            "max_load": 3,
            "notification_channel": "CTESTRELIEF",
            "slack_user_id": "",
            "constraints": [],
            "last_response_status": "NONE",
            "last_response_at": "",
        },
        {
            "partner_id": "full-line",
            "name": "FullLine",
            "approval_status": "APPROVED",
            "services_supported": ["School Feeding Program"],
            "coverage_locations": ["Village C"],
            "capacity_status": "FULL",
            "current_load": 3,
            "max_load": 3,
            "notification_channel": "CFULLLINE",
            "slack_user_id": "",
            "constraints": [],
            "last_response_status": "NONE",
            "last_response_at": "",
        },
        {
            "partner_id": "inactive-line",
            "name": "Inactive Line",
            "approval_status": "INACTIVE",
            "services_supported": ["School Feeding Program"],
            "coverage_locations": ["Village C"],
            "capacity_status": "AVAILABLE",
            "current_load": 0,
            "max_load": 3,
            "notification_channel": "CINACTIVE",
            "slack_user_id": "",
            "constraints": [],
            "last_response_status": "NONE",
            "last_response_at": "",
        },
    ]


@pytest.fixture()
def temp_partners_file(sample_partners, workspace_tmp_dir):
    partners_file = workspace_tmp_dir / f"test_partners_{uuid.uuid4().hex}.json"
    partners_file.write_text(json.dumps(sample_partners, indent=2), encoding="utf-8")
    try:
        yield partners_file
    finally:
        if partners_file.exists():
            partners_file.unlink()


@pytest.fixture()
def sample_health_partners():
    return [
        {
            "name": "MedReach",
            "approval_status": "APPROVED",
            "services_supported": ["TB Medicine Distribution", "Health"],
            "coverage_locations": ["Village A"],
            "notification_channel": "CMEDREACH",
            "capacity_status": "AVAILABLE",
        },
        {
            "name": "HopeAid",
            "approval_status": "APPROVED",
            "services_supported": ["Maternal Health Mobile Clinic", "Health Outreach"],
            "coverage_locations": ["Village B"],
            "notification_channel": "CHOPEAID",
            "capacity_status": "AVAILABLE",
        },
        {
            "name": "FoodLine",
            "approval_status": "APPROVED",
            "services_supported": ["School Feeding Program", "Food Security"],
            "coverage_locations": ["Village C"],
            "notification_channel": "CFOODLINE",
            "capacity_status": "AVAILABLE",
        },
        {
            "name": "ChildCare Relief",
            "approval_status": "APPROVED",
            "services_supported": ["Nutrition Support", "Child Nutrition"],
            "coverage_locations": ["Village D"],
            "notification_channel": "CCHILDCARE",
            "capacity_status": "AVAILABLE",
        },
    ]


def write_json(path: Path, payload):
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
