from __future__ import annotations

from typing import Any

import enterprise_search


def _extract_query(event: dict[str, Any] | None) -> str:
    payload = event or {}

    for key in ("query", "text"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    inputs = payload.get("inputs")
    if isinstance(inputs, dict):
        for key in ("query", "text"):
            value = inputs.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()

    nested_payload = payload.get("payload")
    if isinstance(nested_payload, dict):
        for key in ("query", "text"):
            value = nested_payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()

    return ""


def _to_slack_search_result(result: dict[str, str]) -> dict[str, str]:
    return {
        "id": str(result.get("id") or ""),
        "title": str(result.get("title") or "Continuity result"),
        "description": str(result.get("description") or result.get("content") or ""),
        "text": str(result.get("content") or result.get("description") or ""),
        "url": "",
    }


def handle_search_function(event, complete, fail, logger) -> None:
    try:
        query = _extract_query(event)
        if not query:
            fail("Search query missing.")
            return

        results = enterprise_search.search_all(query)
        complete(outputs={"search_results": [_to_slack_search_result(result) for result in results]})
    except Exception as error:
        if logger:
            logger.exception("Continuity enterprise search failed")
        fail(f"Continuity search failed: {error}")
