from __future__ import annotations

import re


def lookup_channel_name(client, channel_id: str | None) -> str:
    normalized_channel_id = str(channel_id or "").strip()
    if not normalized_channel_id:
        return "unknown"
    try:
        response = client.conversations_info(channel=normalized_channel_id)
        channel = response.get("channel", {})
        name = str(channel.get("name") or "").strip()
        if name:
            return name
    except Exception:
        pass
    return normalized_channel_id


def extract_channel_reference_id(channel_reference: str | None) -> tuple[str | None, str | None]:
    reference = str(channel_reference or "").strip()
    if not reference:
        return None, None

    mention_match = re.fullmatch(r"<#([A-Z0-9]+)(?:\|([^>]+))?>", reference)
    if mention_match:
        return mention_match.group(1).strip(), (mention_match.group(2) or "").strip() or None

    if reference.startswith(("C", "G", "D")) and " " not in reference and not reference.startswith("#"):
        return reference, None

    return None, None


def resolve_channel_reference(client, channel_reference: str | None) -> tuple[str | None, str | None]:
    reference = str(channel_reference or "").strip()
    if not reference:
        return None, None

    direct_channel_id, direct_channel_name = extract_channel_reference_id(reference)
    if direct_channel_id:
        looked_up_name = lookup_channel_name(client, direct_channel_id)
        resolved_name = direct_channel_name or (looked_up_name if looked_up_name != direct_channel_id else None)
        return direct_channel_id, resolved_name

    target_name = reference.lstrip("#").strip().lower()
    if not target_name:
        return None, None

    cursor = None
    while True:
        response = client.conversations_list(limit=200, cursor=cursor, types="public_channel,private_channel")
        for channel in response.get("channels", []):
            if str(channel.get("name", "")).strip().lower() == target_name:
                channel_id = str(channel.get("id", "")).strip() or None
                channel_name = str(channel.get("name", "")).strip() or None
                return channel_id, channel_name
        cursor = response.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break
    return None, None


def resolve_named_channel_id(client, channel_reference: str | None) -> str | None:
    channel_id, _ = resolve_channel_reference(client, channel_reference)
    return channel_id


def resolve_channel_display_name(client, channel_reference: str | None) -> str:
    reference = str(channel_reference or "").strip()
    if not reference:
        return "unknown"

    channel_id, channel_name = resolve_channel_reference(client, reference)
    if channel_name:
        return channel_name
    if channel_id:
        looked_up_name = lookup_channel_name(client, channel_id)
        if looked_up_name and looked_up_name != channel_id:
            return looked_up_name
        return channel_id

    direct_channel_name = lookup_channel_name(client, reference)
    if direct_channel_name and direct_channel_name != reference:
        return direct_channel_name

    return reference


def format_channel_reference(client, channel_id: str | None) -> str:
    normalized_channel_id = str(channel_id or "").strip()
    if not normalized_channel_id:
        return "Not configured"
    channel_name = lookup_channel_name(client, normalized_channel_id)
    if channel_name and channel_name != normalized_channel_id:
        return f"#{channel_name} ({normalized_channel_id})"
    return normalized_channel_id
