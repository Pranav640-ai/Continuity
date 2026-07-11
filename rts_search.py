from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError


RISK_WORDS = [
    "funding",
    "ending",
    "\"no replacement\"",
    "partner",
    "supply",
    "deadline",
    "risk",
]


def build_search_query(location: str, service_type: str | None = None, days_back: int = 30) -> str:
    after_date = (datetime.now(timezone.utc) - timedelta(days=max(days_back, 1))).strftime("%Y-%m-%d")
    query_parts = [f"\"{location}\""]
    if service_type:
        query_parts.append(f"\"{service_type}\"")
    query_parts.extend(RISK_WORDS)
    query_parts.append(f"after:{after_date}")
    return " ".join(query_parts)


def resolve_channel_name(client: WebClient, channel_info: dict[str, Any]) -> str:
    channel_name = str(channel_info.get("name") or "").strip()
    if channel_name:
        return channel_name

    channel_id = str(channel_info.get("id") or "").strip()
    if not channel_id:
        return "unknown"

    try:
        response = client.conversations_info(channel=channel_id)
        channel = response.get("channel", {}) or {}
        resolved_name = str(channel.get("name") or "").strip()
        if resolved_name:
            return resolved_name
    except SlackApiError:
        pass
    except Exception:
        pass

    return channel_id


def _normalize_rts_message(message: dict[str, Any]) -> dict[str, Any]:
    return {
        "text": str(message.get("content") or message.get("text") or ""),
        "channel_name": str(message.get("channel_name") or message.get("channel_id") or "unknown"),
        "channel_id": str(message.get("channel_id") or ""),
        "timestamp": str(message.get("message_ts") or message.get("ts") or time.time()),
        "permalink": str(message.get("permalink", "")),
        "source": "assistant.search.context",
    }


def _search_with_assistant_context(
    client: WebClient,
    query: str,
    *,
    after_unix: int,
    action_token: str | None = None,
    context_channel_id: str | None = None,
) -> list[dict[str, Any]]:
    payload: dict[str, Any] = {
        "query": query,
        "content_types": ["messages"],
        "channel_types": ["public_channel", "private_channel"],
        "include_context_messages": True,
        "limit": 10,
        "sort": "timestamp",
        "sort_dir": "desc",
        "after": after_unix,
    }
    if action_token:
        payload["action_token"] = action_token
    if context_channel_id:
        payload["context_channel_id"] = context_channel_id

    try:
        response = client.api_call("assistant.search.context", json=payload)
    except SlackApiError:
        return []
    except Exception:
        return []

    messages = ((response.get("results") or {}).get("messages") or []) if isinstance(response, dict) else []
    return [_normalize_rts_message(message) for message in messages[:10] if isinstance(message, dict)]


def _search_with_legacy_messages(client: WebClient, query: str) -> list[dict[str, Any]]:
    try:
        response = client.search_messages(
            query=query,
            count=10,
            sort="timestamp",
            sort_dir="desc",
        )
    except SlackApiError:
        return []
    except Exception:
        return []

    matches = response.get("messages", {}).get("matches", []) or []
    results = []
    for match in matches[:10]:
        channel_info = match.get("channel", {}) if isinstance(match.get("channel"), dict) else {}
        channel_name = resolve_channel_name(client, channel_info)
        results.append(
            {
                "text": str(match.get("text", "")),
                "channel_name": str(channel_name),
                "channel_id": str(channel_info.get("id") or ""),
                "timestamp": str(match.get("ts") or match.get("timestamp") or time.time()),
                "permalink": str(match.get("permalink", "")),
                "source": "search.messages",
            }
        )

    return results


def search_workspace_for_signals(
    location: str,
    service_type: str | None = None,
    days_back: int = 30,
    *,
    action_token: str | None = None,
    context_channel_id: str | None = None,
) -> list[dict[str, Any]]:
    token = os.getenv("SLACK_USER_TOKEN") or os.getenv("SLACK_BOT_TOKEN")
    if not token:
        return []

    client = WebClient(token=token)
    query = build_search_query(location, service_type=service_type, days_back=days_back)
    after_unix = int((datetime.now(timezone.utc) - timedelta(days=max(days_back, 1))).timestamp())

    rts_results = _search_with_assistant_context(
        client,
        query,
        after_unix=after_unix,
        action_token=action_token,
        context_channel_id=context_channel_id,
    )
    if rts_results:
        return rts_results

    return _search_with_legacy_messages(client, query)


def format_rts_evidence(results: list[dict[str, Any]]) -> list[dict[str, str]]:
    evidence = []
    for result in results:
        evidence.append(
            {
                "channel": str(result.get("channel_name", "unknown")),
                "text": str(result.get("text", "")),
                "reason": "Slack Real-Time Search" if result.get("source") == "assistant.search.context" else "Slack Search fallback",
            }
        )
    return evidence
