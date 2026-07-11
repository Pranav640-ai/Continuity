from __future__ import annotations

import database
from modules import digest_builder, external_risk_watch


def test_parse_watch_areas_text_supports_simple_semicolon_format():
    areas = external_risk_watch.parse_watch_areas_text(
        "Village C|School Feeding Program;West Camp|Nutrition Support"
    )

    assert [area.name for area in areas] == ["Village C", "West Camp"]
    assert [area.service for area in areas] == ["School Feeding Program", "Nutrition Support"]


def test_run_external_risk_watch_returns_alerts_from_forecast(temp_db, monkeypatch):
    database.save_setting("external_risk_watch_enabled", "on")
    database.save_setting("external_risk_watch_areas_json", "Village C|School Feeding Program")

    def fake_safe_get_json(url: str, params: dict):
        if "geocoding-api" in url:
            return {
                "results": [
                    {
                        "latitude": 11.0168,
                        "longitude": 76.9558,
                    }
                ]
            }
        return {
            "daily": {
                "time": ["2026-07-09"],
                "weather_code": [95],
                "precipitation_sum": [42.0],
                "precipitation_probability_max": [92],
                "wind_gusts_10m_max": [61],
            }
        }

    monkeypatch.setattr(external_risk_watch, "_safe_get_json", fake_safe_get_json)

    result = external_risk_watch.run_external_risk_watch()

    assert result["enabled"] is True
    assert len(result["alerts"]) == 1
    assert result["alerts"][0]["area_name"] == "Village C"
    assert "School Feeding Program" in result["alerts"][0]["action"]


def test_daily_digest_includes_external_watch_when_enabled(temp_db, monkeypatch):
    monkeypatch.setattr(
        external_risk_watch,
        "run_external_risk_watch",
        lambda: {
            "enabled": True,
            "watch_areas": [{"name": "Village C"}],
            "alerts": [
                {
                    "area_name": "Village C",
                    "service": "School Feeding Program",
                    "date": "2026-07-09",
                    "summary": "Heavy rainfall may affect School Feeding Program.",
                    "action": "Check backup transport.",
                }
            ],
            "error": "",
        },
    )

    blocks = digest_builder.build_daily_digest([])

    external_section = next(
        ((block.get("text") or {}).get("text") or "")
        for block in blocks
        if ((block.get("text") or {}).get("text") or "").startswith("*🌦️ External watch*")
    )
    assert "Village C" in external_section
    assert "Check backup transport." in external_section


def test_search_city_options_formats_results(monkeypatch):
    monkeypatch.setattr(
        external_risk_watch,
        "_safe_get_json",
        lambda url, params: {
            "results": [
                {
                    "name": "Bengaluru",
                    "admin1": "Karnataka",
                    "country": "India",
                    "latitude": 12.97,
                    "longitude": 77.59,
                }
            ]
        },
    )

    options = external_risk_watch.search_city_options("Beng")

    assert len(options) == 1
    assert options[0]["text"]["text"] == "Bengaluru, Karnataka, India"


def test_add_configured_watch_area_saves_json(temp_db):
    external_risk_watch.add_configured_watch_area(
        external_risk_watch.WatchArea(
            name="Village C",
            service="School Feeding Program",
            latitude=11.0,
            longitude=76.0,
        )
    )

    saved = external_risk_watch.get_configured_watch_areas()

    assert len(saved) == 1
    assert saved[0].name == "Village C"
    assert saved[0].service == "School Feeding Program"
