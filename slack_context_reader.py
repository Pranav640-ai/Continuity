from __future__ import annotations

import time
from typing import Any


_CASUAL_MESSAGES = {
    "ok",
    "okay",
    "thanks",
    "thank you",
    "good morning",
    "good afternoon",
    "good evening",
    "noted",
    "got it",
    "sure",
    "yes",
    "no",
    "done",
}


def _normalize_message(message: dict[str, Any], channel_id: str = "") -> dict[str, Any]:
    return {
        "text": str(message.get("text") or "").strip(),
        "ts": str(message.get("ts") or ""),
        "thread_ts": str(message.get("thread_ts") or message.get("ts") or ""),
        "user": str(message.get("user") or message.get("bot_id") or ""),
        "channel_id": channel_id or str(message.get("channel") or ""),
        "subtype": str(message.get("subtype") or "").strip(),
    }


def _is_meaningful_text(text: str) -> bool:
    normalized = " ".join(str(text or "").strip().lower().split())
    if not normalized:
        return False
    if normalized in _CASUAL_MESSAGES:
        return False
    if len(normalized) <= 2:
        return False
    return True


def clean_messages(messages) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        normalized = _normalize_message(message, channel_id=str(message.get("channel_id") or ""))
        subtype = normalized.get("subtype", "")
        if subtype and subtype not in {"thread_broadcast"}:
            continue
        if not _is_meaningful_text(normalized.get("text", "")):
            continue
        cleaned.append(normalized)
    return cleaned


def read_channel_recent(client, channel_id: str, hours: int = 24, limit: int = 100) -> list[dict[str, Any]]:
    if not client or not channel_id or not hasattr(client, "conversations_history"):
        return []

    oldest = str(max(time.time() - (max(int(hours), 1) * 3600), 0))
    try:
        response = client.conversations_history(
            channel=channel_id,
            oldest=oldest,
            limit=max(1, min(int(limit), 200)),
            inclusive=True,
        )
    except Exception:
        return []

    messages = response.get("messages", []) if isinstance(response, dict) else []
    normalized = [
        _normalize_message(message, channel_id=channel_id)
        for message in messages
        if isinstance(message, dict)
    ]
    return clean_messages(normalized)


def read_thread(client, channel_id: str, thread_ts: str, limit: int = 100) -> list[dict[str, Any]]:
    if not client or not channel_id or not thread_ts or not hasattr(client, "conversations_replies"):
        return []

    try:
        response = client.conversations_replies(
            channel=channel_id,
            ts=thread_ts,
            limit=max(1, min(int(limit), 200)),
            inclusive=True,
        )
    except Exception:
        return []

    messages = response.get("messages", []) if isinstance(response, dict) else []
    normalized = [
        _normalize_message(message, channel_id=channel_id)
        for message in messages
        if isinstance(message, dict)
    ]
    return clean_messages(normalized)
