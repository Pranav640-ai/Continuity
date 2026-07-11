from __future__ import annotations

import json
import os
from dataclasses import dataclass
from math import radians, sin, cos, sqrt, atan2
from typing import Any

import requests

import database
from cards.common import build_footer_context, build_header_block, build_text_section


GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
DEFAULT_FORECAST_DAYS = 3
DEFAULT_MAX_AREAS = 8
DEFAULT_WIND_GUST_KPH = 50.0
DEFAULT_PRECIP_MM = 35.0
DEFAULT_PRECIP_PROBABILITY = 80.0

SEVERE_WEATHER_CODES = {
    65: "heavy rain",
    67: "freezing rain",
    75: "heavy snowfall",
    82: "violent rain showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with hail",
    99: "severe hail thunderstorm",
}


@dataclass
class WatchArea:
    name: str
    service: str = ""
    latitude: float | None = None
    longitude: float | None = None
    radius_km: float = 75.0
    source: str = "configured"


def _to_bool(value: str | None, default: bool = False) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return default
    return text in {"1", "true", "yes", "on", "enabled"}


def is_enabled() -> bool:
    setting_value = str(database.get_setting("external_risk_watch_enabled", "") or "").strip()
    if setting_value:
        return _to_bool(setting_value)
    return _to_bool(os.getenv("EXTERNAL_RISK_WATCH_ENABLED"), default=False)


def _get_forecast_days() -> int:
    raw_value = str(
        database.get_setting(
            "external_risk_watch_days",
            os.getenv("EXTERNAL_RISK_WATCH_DAYS", str(DEFAULT_FORECAST_DAYS)),
        )
        or DEFAULT_FORECAST_DAYS
    ).strip()
    try:
        days = int(raw_value)
    except ValueError:
        return DEFAULT_FORECAST_DAYS
    return max(1, min(days, 7))


def _get_max_areas() -> int:
    raw_value = str(os.getenv("EXTERNAL_RISK_WATCH_MAX_AREAS", str(DEFAULT_MAX_AREAS)) or DEFAULT_MAX_AREAS).strip()
    try:
        max_areas = int(raw_value)
    except ValueError:
        return DEFAULT_MAX_AREAS
    return max(1, min(max_areas, 20))


def _get_threshold(name: str, default: float) -> float:
    setting_value = str(database.get_setting(name, "") or "").strip()
    env_map = {
        "external_risk_watch_wind_gust_kph": "EXTERNAL_RISK_WATCH_WIND_GUST_KPH",
        "external_risk_watch_precip_mm": "EXTERNAL_RISK_WATCH_PRECIP_MM",
        "external_risk_watch_precip_probability": "EXTERNAL_RISK_WATCH_PRECIP_PROBABILITY",
    }
    raw_value = setting_value or str(os.getenv(env_map.get(name, ""), default) or default).strip()
    try:
        return float(raw_value)
    except ValueError:
        return default


def _safe_get_json(url: str, params: dict[str, Any]) -> dict[str, Any] | None:
    response = requests.get(url, params=params, timeout=12)
    response.raise_for_status()
    payload = response.json()
    return payload if isinstance(payload, dict) else None


def _normalize_area_name(value: str) -> str:
    return " ".join(str(value or "").strip().split())


def _coerce_area_entry(raw_entry: Any) -> WatchArea | None:
    if isinstance(raw_entry, str):
        name = _normalize_area_name(raw_entry)
        return WatchArea(name=name) if name else None
    if not isinstance(raw_entry, dict):
        return None

    name = _normalize_area_name(raw_entry.get("name") or raw_entry.get("location") or "")
    if not name:
        return None
    service = str(raw_entry.get("service") or raw_entry.get("service_hint") or "").strip()
    latitude = raw_entry.get("latitude")
    longitude = raw_entry.get("longitude")
    radius_km = raw_entry.get("radius_km", 75.0)

    try:
        latitude = float(latitude) if latitude not in {None, ""} else None
        longitude = float(longitude) if longitude not in {None, ""} else None
        radius_km = float(radius_km)
    except (TypeError, ValueError):
        latitude = None
        longitude = None
        radius_km = 75.0

    return WatchArea(
        name=name,
        service=service,
        latitude=latitude,
        longitude=longitude,
        radius_km=max(radius_km, 1.0),
        source=str(raw_entry.get("source") or "configured"),
    )


def parse_watch_areas_text(raw_value: str) -> list[WatchArea]:
    text = str(raw_value or "").strip()
    if not text:
        return []

    if text.startswith("[") or text.startswith("{"):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return []
        if isinstance(parsed, dict):
            parsed = [parsed]
        if not isinstance(parsed, list):
            return []
        return [area for item in parsed if (area := _coerce_area_entry(item))]

    areas: list[WatchArea] = []
    for chunk in [part.strip() for part in text.split(";") if part.strip()]:
        pieces = [piece.strip() for piece in chunk.split("|")]
        if not pieces or not pieces[0]:
            continue
        area = WatchArea(
            name=_normalize_area_name(pieces[0]),
            service=pieces[1] if len(pieces) > 1 else "",
            source="configured",
        )
        if len(pieces) > 3:
            try:
                area.latitude = float(pieces[2]) if pieces[2] else None
                area.longitude = float(pieces[3]) if pieces[3] else None
            except ValueError:
                area.latitude = None
                area.longitude = None
        if len(pieces) > 4:
            try:
                area.radius_km = max(float(pieces[4]), 1.0)
            except ValueError:
                area.radius_km = 75.0
        areas.append(area)
    return areas


def _load_configured_watch_areas() -> list[WatchArea]:
    raw_value = str(
        database.get_setting("external_risk_watch_areas_json", "")
        or os.getenv("EXTERNAL_RISK_WATCH_AREAS_JSON", "")
        or ""
    ).strip()
    return parse_watch_areas_text(raw_value)


def get_configured_watch_areas() -> list[WatchArea]:
    return _load_configured_watch_areas()


def save_configured_watch_areas(areas: list[WatchArea]) -> None:
    payload = [
        {
            "name": area.name,
            "service": area.service,
            "latitude": area.latitude,
            "longitude": area.longitude,
            "radius_km": area.radius_km,
            "source": "configured",
        }
        for area in areas
        if area.name
    ]
    database.save_setting("external_risk_watch_areas_json", json.dumps(payload, ensure_ascii=True))


def add_configured_watch_area(area: WatchArea) -> list[WatchArea]:
    current = get_configured_watch_areas()
    dedupe_key = (area.name.strip().lower(), area.service.strip().lower())
    for existing in current:
        existing_key = (existing.name.strip().lower(), existing.service.strip().lower())
        if existing_key == dedupe_key:
            if area.latitude is not None:
                existing.latitude = area.latitude
            if area.longitude is not None:
                existing.longitude = area.longitude
            if area.radius_km:
                existing.radius_km = area.radius_km
            save_configured_watch_areas(current)
            return current
    current.append(area)
    save_configured_watch_areas(current)
    return current


def clear_configured_watch_areas() -> None:
    database.save_setting("external_risk_watch_areas_json", "")


def _discover_watch_areas_from_data() -> list[WatchArea]:
    discovered: list[WatchArea] = []
    seen: set[str] = set()

    for case in database.get_all_cases():
        location = _normalize_area_name(case.get("location", ""))
        if not location:
            continue
        key = location.lower()
        if key in seen:
            continue
        seen.add(key)
        discovered.append(
            WatchArea(
                name=location,
                service=str(case.get("service", "")).strip(),
                source="case",
            )
        )

    for partner in database.list_partners():
        locations = partner.get("coverage_locations", [])
        if not isinstance(locations, list):
            continue
        services = partner.get("services_supported", [])
        service = services[0] if isinstance(services, list) and services else ""
        for location in locations:
            normalized = _normalize_area_name(location)
            if not normalized:
                continue
            key = normalized.lower()
            if key in seen:
                continue
            seen.add(key)
            discovered.append(
                WatchArea(
                    name=normalized,
                    service=str(service or "").strip(),
                    source="partner_directory",
                )
            )

    return discovered[: _get_max_areas()]


def get_watch_areas() -> list[WatchArea]:
    configured = _load_configured_watch_areas()
    if configured:
        return configured[: _get_max_areas()]
    return _discover_watch_areas_from_data()


def _geocode_area(area: WatchArea) -> WatchArea | None:
    if area.latitude is not None and area.longitude is not None:
        return area
    payload = _safe_get_json(
        GEOCODING_URL,
        {
            "name": area.name,
            "count": 1,
            "language": "en",
            "format": "json",
        },
    )
    results = payload.get("results") if payload else None
    if not isinstance(results, list) or not results:
        return None
    top = results[0]
    try:
        area.latitude = float(top.get("latitude"))
        area.longitude = float(top.get("longitude"))
    except (TypeError, ValueError):
        return None
    return area


def _weather_hazards_from_daily(daily: dict[str, Any], index: int) -> list[str]:
    hazards: list[str] = []
    weather_codes = daily.get("weather_code") or []
    precip_sums = daily.get("precipitation_sum") or []
    precip_probs = daily.get("precipitation_probability_max") or []
    wind_gusts = daily.get("wind_gusts_10m_max") or []

    weather_code = weather_codes[index] if index < len(weather_codes) else None
    precip_sum = precip_sums[index] if index < len(precip_sums) else None
    precip_probability = precip_probs[index] if index < len(precip_probs) else None
    wind_gust = wind_gusts[index] if index < len(wind_gusts) else None

    if weather_code in SEVERE_WEATHER_CODES:
        hazards.append(SEVERE_WEATHER_CODES[weather_code])
    if isinstance(precip_sum, (int, float)) and precip_sum >= _get_threshold("external_risk_watch_precip_mm", DEFAULT_PRECIP_MM):
        hazards.append(f"heavy rainfall ({round(float(precip_sum), 1)} mm)")
    if (
        isinstance(precip_probability, (int, float))
        and precip_probability >= _get_threshold("external_risk_watch_precip_probability", DEFAULT_PRECIP_PROBABILITY)
        and isinstance(precip_sum, (int, float))
        and precip_sum >= 10
    ):
        hazards.append(f"high rain probability ({int(round(float(precip_probability)))}%)")
    if isinstance(wind_gust, (int, float)) and wind_gust >= _get_threshold("external_risk_watch_wind_gust_kph", DEFAULT_WIND_GUST_KPH):
        hazards.append(f"strong wind gusts ({int(round(float(wind_gust)))} km/h)")
    return hazards


def _fetch_area_alerts(area: WatchArea) -> list[dict[str, Any]]:
    resolved = _geocode_area(area)
    if resolved is None or resolved.latitude is None or resolved.longitude is None:
        return []

    payload = _safe_get_json(
        FORECAST_URL,
        {
            "latitude": resolved.latitude,
            "longitude": resolved.longitude,
            "daily": "weather_code,precipitation_sum,precipitation_probability_max,wind_gusts_10m_max",
            "forecast_days": _get_forecast_days(),
            "timezone": "auto",
        },
    )
    daily = payload.get("daily") if payload else None
    if not isinstance(daily, dict):
        return []

    times = daily.get("time") or []
    alerts: list[dict[str, Any]] = []
    for index, date_text in enumerate(times):
        hazards = _weather_hazards_from_daily(daily, index)
        if not hazards:
            continue
        top_hazard = hazards[0]
        service_text = area.service or "services in this area"
        alerts.append(
            {
                "area_name": area.name,
                "service": area.service,
                "date": str(date_text),
                "headline": f"{area.name}: external disruption watch",
                "summary": f"{top_hazard.capitalize()} may affect {service_text}.",
                "action": (
                    f"Check provider readiness, stock movement, transport access, and standby coverage for "
                    f"{service_text}."
                ),
                "hazards": hazards,
                "source": "Open-Meteo",
                "source_type": area.source,
                "latitude": resolved.latitude,
                "longitude": resolved.longitude,
            }
        )
    return alerts


def run_external_risk_watch() -> dict[str, Any]:
    if not is_enabled():
        return {
            "enabled": False,
            "watch_areas": [],
            "alerts": [],
            "error": "",
        }

    watch_areas = get_watch_areas()
    if not watch_areas:
        return {
            "enabled": True,
            "watch_areas": [],
            "alerts": [],
            "error": "No watch areas configured yet.",
        }

    alerts: list[dict[str, Any]] = []
    errors: list[str] = []
    for area in watch_areas:
        try:
            alerts.extend(_fetch_area_alerts(area))
        except Exception as error:
            errors.append(f"{area.name}: {error}")

    alerts = sorted(
        alerts,
        key=lambda item: (
            str(item.get("date", "")),
            str(item.get("area_name", "")),
            str(item.get("service", "")),
        ),
    )

    return {
        "enabled": True,
        "watch_areas": [area.__dict__.copy() for area in watch_areas],
        "alerts": alerts[:10],
        "error": "; ".join(errors[:3]),
    }


def build_external_watch_text(result: dict[str, Any] | None = None) -> str:
    result = result or run_external_risk_watch()
    if not result.get("enabled"):
        return "External risk watch is off. Turn it on with `/continuity config set external-watch on`."

    alerts = result.get("alerts", [])
    if alerts:
        lines: list[str] = []
        for alert in alerts[:4]:
            service = str(alert.get("service", "")).strip()
            service_prefix = f"{service} - " if service else ""
            lines.append(
                "\n".join(
                    [
                        f"• *{alert.get('area_name', 'Area')}* - {service_prefix}{alert.get('date', 'Soon')}",
                        f"    Risk: {alert.get('summary', 'External disruption signal detected.')}",
                        f"    Action: {alert.get('action', 'Review readiness and backup options.')}",
                    ]
                )
            )
        return "\n\n".join(lines)

    if result.get("error"):
        return f"No external risk alerts right now.\n\n_{result.get('error')}_"
    return "No major external disruption signals across configured service areas right now."


def build_external_watch_blocks(result: dict[str, Any] | None = None, *, header: str = "🌦️ External risk watch") -> list[dict[str, Any]]:
    result = result or run_external_risk_watch()
    watch_areas = result.get("watch_areas", [])
    if watch_areas:
        watched_names = []
        for area in watch_areas[:4]:
            area_name = str(area.get("name", "")).strip()
            service = str(area.get("service", "")).strip()
            watched_names.append(f"• {area_name}" + (f" - {service}" if service else ""))
        setup_text = (
            f"Watches severe weather around {len(watch_areas)} saved service area(s) over the next {_get_forecast_days()} day(s).\n\n"
            + "\n".join(watched_names)
        )
    else:
        setup_text = "No service areas are being watched yet. Add places where weather disruption could affect delivery."
    blocks: list[dict[str, Any]] = [
        build_header_block(header),
        build_text_section("Purpose", "Use this to watch weather risks near service areas, not to detect Slack channel risks."),
        build_text_section("Watching", setup_text),
        build_text_section("Current weather risk", build_external_watch_text(result)),
        build_footer_context("external_risk_watch"),
    ]
    return blocks


def summarize_watch_areas() -> str:
    watch_areas = get_watch_areas()
    if not watch_areas:
        return "None configured"
    names = [area.name for area in watch_areas[:3]]
    if len(watch_areas) > 3:
        names.append(f"+{len(watch_areas) - 3} more")
    return ", ".join(names)


MODAL_CALLBACK_ID = "external_risk_watch_setup"
CITY_SELECT_ACTION_ID = "external_watch_city"


def encode_city_option(area: WatchArea) -> str:
    return json.dumps(
        {
            "name": area.name,
            "service": area.service,
            "latitude": area.latitude,
            "longitude": area.longitude,
            "radius_km": area.radius_km,
        },
        ensure_ascii=True,
    )


def decode_city_option(value: str | None) -> WatchArea | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None
    return _coerce_area_entry(parsed)


def _city_label(result: dict[str, Any]) -> str:
    pieces = [
        str(result.get("name", "")).strip(),
        str(result.get("admin1", "")).strip(),
        str(result.get("country", "")).strip(),
    ]
    return ", ".join(piece for piece in pieces if piece)


def search_city_options(query: str, limit: int = 20) -> list[dict[str, Any]]:
    payload = _safe_get_json(
        GEOCODING_URL,
        {
            "name": str(query or "").strip(),
            "count": max(1, min(limit, 20)),
            "language": "en",
            "format": "json",
        },
    )
    results = payload.get("results") if payload else None
    if not isinstance(results, list):
        return []
    options: list[dict[str, Any]] = []
    for result in results[:limit]:
        area = WatchArea(
            name=_normalize_area_name(result.get("name") or ""),
            latitude=float(result.get("latitude")) if result.get("latitude") is not None else None,
            longitude=float(result.get("longitude")) if result.get("longitude") is not None else None,
            source="configured",
        )
        if not area.name:
            continue
        option_label = _city_label(result) or area.name
        options.append(
            {
                "text": {"type": "plain_text", "text": option_label[:75]},
                "value": encode_city_option(area),
            }
        )
    return options


def build_watch_setup_modal() -> dict[str, Any]:
    configured = get_configured_watch_areas()
    existing_lines = [
        f"• {area.name}" + (f" - {area.service}" if area.service else "")
        for area in configured[:8]
    ]
    existing_text = "\n".join(existing_lines) if existing_lines else "_No watch areas yet._"
    return {
        "type": "modal",
        "callback_id": MODAL_CALLBACK_ID,
        "title": {"type": "plain_text", "text": "External Watch"},
        "submit": {"type": "plain_text", "text": "Save"},
        "close": {"type": "plain_text", "text": "Cancel"},
        "blocks": [
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": "*Add a service area to weather watch*\nChoose a city or place where bad weather could disrupt delivery, transport, stock movement, or field access.",
                },
            },
            {
                "type": "input",
                "block_id": "city_search_input",
                "label": {"type": "plain_text", "text": "City or place"},
                "element": {
                    "type": "external_select",
                    "action_id": CITY_SELECT_ACTION_ID,
                    "min_query_length": 2,
                    "placeholder": {"type": "plain_text", "text": "Search cities"},
                },
            },
            {
                "type": "input",
                "optional": True,
                "block_id": "service_input",
                "label": {"type": "plain_text", "text": "Service"},
                "element": {
                    "type": "plain_text_input",
                    "action_id": "value",
                    "placeholder": {"type": "plain_text", "text": "School Feeding Program"},
                },
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Current watch areas*\n{existing_text}"},
            },
            {
                "type": "context",
                "elements": [
                    {"type": "mrkdwn", "text": "Tip: add one place at a time. Use a service name only if that place matters for a specific program."}
                ],
            },
        ],
    }


def haversine_km(latitude_a: float, longitude_a: float, latitude_b: float, longitude_b: float) -> float:
    earth_radius_km = 6371.0
    lat1 = radians(latitude_a)
    lon1 = radians(longitude_a)
    lat2 = radians(latitude_b)
    lon2 = radians(longitude_b)
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    hav = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    return 2 * earth_radius_km * atan2(sqrt(hav), sqrt(1 - hav))
