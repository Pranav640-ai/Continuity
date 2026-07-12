from __future__ import annotations

import os
import re
from typing import Any

from modules import evidence_explainer
from modules import remote_ai


def _placeholder_provider_summary(risk_data: dict[str, Any], provider_name: str) -> str:
    return _rule_based_summary(risk_data)


def _natural_value(value: str | None, fallback: str) -> str:
    clean_value = str(value or "").strip()
    if not clean_value or clean_value.lower() == "not confirmed":
        return fallback
    return clean_value


def _rule_based_summary(risk_data: dict[str, Any]) -> str:
    explainability = evidence_explainer.build_explainability_summary(risk_data, risk_data.get("evidence", []))
    service = _natural_value(explainability.get("extracted_service", "This service"), "this service")
    location = _natural_value(explainability.get("extracted_location", "the affected location"), "the affected location")
    affected_group = _natural_value(explainability.get("affected_group", "people in need"), "people in need")
    deadline = _natural_value(explainability.get("extracted_deadline", "soon"), "soon")
    confidence = int(risk_data.get("confidence_score", 0) or 0)
    crisis_type = _natural_value(risk_data.get("crisis_type", "None"), "None")
    problem = _natural_value(explainability.get("risk_reason", "service continuity risks are increasing"), "service continuity risks are increasing").rstrip(".")
    partner = _natural_value(risk_data.get("replacement_partner") or "a replacement partner", "a replacement partner")

    sentence_one = f"{affected_group} in {location} may lose the {service} by {deadline}."

    urgency_parts = [problem]
    if crisis_type and crisis_type.lower() != "none":
        urgency_parts.append(f"the situation is made more urgent by {crisis_type.lower()}")
    urgency_parts.append(f"confidence is {confidence}%")
    urgency_detail = ", ".join(part for part in urgency_parts if part)

    sentence_two = f"{urgency_detail}, and {partner} should be engaged immediately to prevent service interruption."
    return f"{sentence_one} {sentence_two}"


def _build_risk_summary_prompt(risk_data: dict[str, Any]) -> str:
    explainability = evidence_explainer.build_explainability_summary(risk_data, risk_data.get("evidence", []))
    evidence_lines = explainability.get("evidence_bullets", []) or ["Not confirmed"]

    return (
        "Return exactly 2 plain sentences and nothing else. "
        "Do not use labels like Service:, Location:, Deadline:, Problem:, Confidence:, Summary:. "
        "Do not use semicolon-separated field dumps. "
        "Do not use bullets, markdown, headings, JSON, or key-value formatting. "
        "Write natural prose only. "
        "Sentence 1 must say what service is at risk, where, who is affected if known, and by when. "
        "Sentence 2 must say why this is urgent and the immediate next action. "
        "If a fact is unknown, omit it unless it is essential. Do not write 'Not confirmed' more than once. "
        "Keep the full answer under 45 words. "
        f"Service={explainability.get('extracted_service', 'Not confirmed')}; "
        f"Location={explainability.get('extracted_location', 'Not confirmed')}; "
        f"Affected group={explainability.get('affected_group', 'Not confirmed')}; "
        f"Deadline={explainability.get('extracted_deadline', 'Not confirmed')}; "
        f"Problem={explainability.get('risk_reason', 'Not confirmed')}; "
        f"Crisis type={risk_data.get('crisis_type', 'None')}; "
        f"Confidence={risk_data.get('confidence_score', 0)}%. "
        "Evidence:\n" + "\n".join(f"- {line}" for line in evidence_lines[:2])
    )


def _build_continuity_guide_prompt(risk_data: dict[str, Any], partner_data: dict[str, Any] | None) -> str:
    explainability = evidence_explainer.build_explainability_summary(risk_data, risk_data.get("evidence", []))
    evidence_lines = explainability.get("evidence_bullets", []) or ["Not confirmed"]
    constraints = (partner_data or {}).get("constraints", [])
    constraints_text = ", ".join(str(item).strip() for item in constraints if str(item).strip()) or "Not confirmed"

    return (
        "Return only this guide with these headings and nothing else:\n"
        "What must continue\n"
        "What the partner should confirm\n"
        "First 48-hour checklist\n"
        "Risks to watch\n\n"
        "Keep each section short. Use only provided facts. No personal data. No invented details. Use 'Not confirmed' if needed.\n"
        f"Partner={(partner_data or {}).get('name', 'Not confirmed')}\n"
        f"Service={explainability.get('extracted_service', 'Not confirmed')}\n"
        f"Location={explainability.get('extracted_location', 'Not confirmed')}\n"
        f"Affected group={explainability.get('affected_group', 'Not confirmed')}\n"
        f"Deadline={explainability.get('extracted_deadline', 'Not confirmed')}\n"
        f"Current team={risk_data.get('current_team', 'Not confirmed')}\n"
        f"Constraints={constraints_text}\n"
        "Evidence:\n" + "\n".join(f"- {line}" for line in evidence_lines[:2])
    )


def _build_handoff_brief_prompt(risk_data: dict[str, Any], partner_data: dict[str, Any] | None) -> str:
    explainability = evidence_explainer.build_explainability_summary(risk_data, risk_data.get("evidence", []))
    evidence_lines = explainability.get("evidence_bullets", []) or []
    partner_name = (partner_data or {}).get("name", "Not confirmed")
    service = explainability.get("extracted_service", "Not confirmed")
    location = explainability.get("extracted_location", "Not confirmed")
    deadline = explainability.get("extracted_deadline", "Not confirmed")
    current_team = risk_data.get("current_team", "Not confirmed")
    reason = explainability.get("risk_reason", "Not confirmed")
    top_evidence = evidence_lines[0] if evidence_lines else "Not confirmed"

    return (
        "Return only these headings and nothing else:\n"
        "Situation\nWhy this handoff now\nWhat the replacement partner must be ready to do\nCritical unknowns\n\n"
        "Rules: no intro, no outro, no bold, no markdown emphasis. "
        "First 3 sections must be 1 short sentence each. "
        "Critical unknowns must be 0 to 3 short bullets. "
        "Use only facts below.\n"
        f"Service: {service}\n"
        f"Location: {location}\n"
        f"Deadline: {deadline}\n"
        f"Current provider: {current_team}\n"
        f"Replacement provider: {partner_name}\n"
        f"Reason: {reason}\n"
        f"Top evidence: {top_evidence}"
    )


def _generate_with_fallback(
    messages: list[dict[str, str]],
    max_completion_tokens: int = 140,
    purpose: str = "AI",
    remote_mode: str = "generic",
) -> str | None:
    prompt_text = "\n\n".join(str(item.get("content", "")).strip() for item in messages if str(item.get("content", "")).strip())
    remote_response = None
    if remote_mode == "risk_summary":
        remote_response = remote_ai.summarize_risk(prompt_text)
    elif remote_mode == "continuity_guide":
        remote_response = remote_ai.generate_continuity_guide(prompt_text)
    elif remote_mode == "handoff_brief":
        remote_response = remote_ai.generate_handoff_brief(prompt_text)

    if remote_response:
        remote_response = re.sub(r"<think>.*?</think>", "", remote_response, flags=re.IGNORECASE | re.DOTALL).strip()
        if remote_response:
            return remote_response

    return None


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _looks_like_two_sentence_summary(text: str) -> bool:
    normalized_text = _normalize_whitespace(text)
    if not normalized_text:
        return False
    if any(
        marker in normalized_text
        for marker in ["Service:", "Location:", "Deadline:", "Problem:", "Confidence:", "Summary:"]
    ):
        return False
    if normalized_text.count(";") >= 2:
        return False
    sentence_chunks = [chunk.strip() for chunk in re.split(r"(?<=[.!?])\s+", normalized_text) if chunk.strip()]
    return 2 <= len(sentence_chunks) <= 3


def normalize_risk_summary_candidate(text: str, risk_data: dict[str, Any]) -> str:
    normalized_text = _normalize_whitespace(text)
    if not normalized_text:
        return ""

    if _looks_like_two_sentence_summary(normalized_text):
        return normalized_text

    label_style = any(
        marker in normalized_text
        for marker in ["Service:", "Location:", "Affected group:", "Deadline:", "Problem:", "Confidence:"]
    )
    if not label_style:
        return normalized_text

    explainability = evidence_explainer.build_explainability_summary(risk_data, risk_data.get("evidence", []))
    service = _natural_value(explainability.get("extracted_service", "Not confirmed"), "The service")
    location = _natural_value(explainability.get("extracted_location", "Not confirmed"), "the affected area")
    deadline = _natural_value(explainability.get("extracted_deadline", "Not confirmed"), "soon")
    affected_group = _natural_value(explainability.get("affected_group", "Not confirmed"), "")
    problem = _natural_value(explainability.get("risk_reason", "Not confirmed"), "").rstrip(".")

    sentence_one = f"{service} may stop in {location} by {deadline}."
    if affected_group:
        sentence_one = f"{affected_group} in {location} may lose {service} by {deadline}."

    sentence_two = "Immediate review and replacement-provider planning are needed."
    if problem:
        sentence_two = f"{problem}, so immediate review and replacement-provider planning are needed."

    return f"{sentence_one} {sentence_two}".strip()


def _normalize_continuity_guide(text: str) -> str:
    normalized_text = str(text or "").strip()
    if not normalized_text:
        return ""

    replacements = {
        r"what must continue\s*[:\-]?\s*": "What must continue\n",
        r"what the partner should confirm\s*[:\-]?\s*": "What the partner should confirm\n",
        r"first 48-hour checklist\s*[:\-]?\s*": "First 48-hour checklist\n",
        r"risks to watch\s*[:\-]?\s*": "Risks to watch\n",
    }
    for pattern, replacement in replacements.items():
        normalized_text = re.sub(pattern, replacement, normalized_text, flags=re.IGNORECASE | re.MULTILINE)

    if "What must continue" not in normalized_text:
        normalized_text = "What must continue\n" + normalized_text

    return normalized_text.strip()


def _is_usable_continuity_guide(text: str) -> bool:
    normalized_text = _normalize_continuity_guide(text).lower()
    required_markers = [
        "what must continue",
        "what the partner should confirm",
        "first 48-hour checklist",
        "risks to watch",
    ]
    return all(marker in normalized_text for marker in required_markers)


def _normalize_handoff_brief(text: str) -> str:
    normalized_text = str(text or "").strip()
    if not normalized_text:
        return ""
    normalized_text = normalized_text.replace("**", "")
    normalized_text = re.sub(
        r"^here is (?:the )?(?:compact )?humanitarian handoff brief:\s*",
        "",
        normalized_text,
        flags=re.IGNORECASE,
    )
    replacements = {
        r"situation\s*[:\-]?\s*": "Situation\n",
        r"why this handoff now\s*[:\-]?\s*": "Why this handoff now\n",
        r"what the replacement partner must be ready to do\s*[:\-]?\s*": "What the replacement partner must be ready to do\n",
        r"critical unknowns\s*[:\-]?\s*": "Critical unknowns\n",
    }
    for pattern, replacement in replacements.items():
        normalized_text = re.sub(pattern, replacement, normalized_text, flags=re.IGNORECASE | re.MULTILINE)
    if "Situation" not in normalized_text:
        normalized_text = "Situation\n" + normalized_text
    normalized_text = re.sub(r"\n{3,}", "\n\n", normalized_text)

    heading_order = [
        "Situation",
        "Why this handoff now",
        "What the replacement partner must be ready to do",
        "Critical unknowns",
    ]
    pattern = re.compile(
        r"(?ms)^(Situation|Why this handoff now|What the replacement partner must be ready to do|Critical unknowns)\s*\n(.*?)(?=^(?:Situation|Why this handoff now|What the replacement partner must be ready to do|Critical unknowns)\s*\n|\Z)"
    )
    extracted_sections: dict[str, str] = {}
    for heading, body in pattern.findall(normalized_text):
        cleaned_body = str(body or "").strip()
        if not cleaned_body:
            cleaned_body = "Not confirmed"
        if heading == "Critical unknowns":
            bullet_lines = []
            for line in cleaned_body.splitlines():
                clean_line = str(line).strip()
                if not clean_line:
                    continue
                clean_line = re.sub(r"^[\-\*\d\.\)\s]+", "", clean_line).strip()
                if clean_line:
                    bullet_lines.append(f"- {clean_line}")
                if len(bullet_lines) == 3:
                    break
            cleaned_body = "\n".join(bullet_lines) if bullet_lines else "- Not confirmed"
        else:
            cleaned_body = _normalize_whitespace(cleaned_body)
        extracted_sections[heading] = cleaned_body

    rebuilt_sections = []
    for heading in heading_order:
        rebuilt_sections.append(f"{heading}\n{extracted_sections.get(heading, 'Not confirmed')}")
    return "\n\n".join(rebuilt_sections).strip()


def _is_usable_handoff_brief(text: str) -> bool:
    normalized_text = _normalize_handoff_brief(text).lower()
    required_markers = [
        "situation",
        "why this handoff now",
        "what the replacement partner must be ready to do",
        "critical unknowns",
    ]
    return all(marker in normalized_text for marker in required_markers)


def generate_risk_summary(risk_data: dict[str, Any], use_ai: bool = True) -> str:
    if not use_ai:
        return _rule_based_summary(risk_data)

    ai_summary = _generate_with_fallback(
        [
            {
                "role": "system",
                "content": "You write concise humanitarian risk summaries. Return exactly 2 sentences only.",
            },
            {
                "role": "user",
                "content": _build_risk_summary_prompt(risk_data),
            },
        ],
        max_completion_tokens=140,
        purpose="AI risk summary",
        remote_mode="risk_summary",
    )
    if ai_summary:
        ai_summary = normalize_risk_summary_candidate(ai_summary, risk_data)
    if ai_summary and _looks_like_two_sentence_summary(ai_summary):
        print("Using AI risk summary output.")
        return _normalize_whitespace(ai_summary)
    if ai_summary:
        print(f"AI risk summary rejected by validator: {ai_summary[:200]}")
    if os.getenv("SLACK_AI_API_KEY"):
        return _placeholder_provider_summary(risk_data, "slack_ai")
    if os.getenv("CLAUDE_API_KEY"):
        return _placeholder_provider_summary(risk_data, "claude")
    if os.getenv("GEMINI_API_KEY"):
        return _placeholder_provider_summary(risk_data, "gemini")
    print("AI summarizer unavailable. Using rule-based summary.")
    return _rule_based_summary(risk_data)


def _rule_based_continuity_guide(risk_data: dict[str, Any], partner_data: dict[str, Any] | None) -> str:
    explainability = evidence_explainer.build_explainability_summary(risk_data, risk_data.get("evidence", []))
    service = _natural_value(explainability.get("extracted_service", "Not confirmed"), "the service")
    affected_group = _natural_value(explainability.get("affected_group", "Not confirmed"), "the affected group")
    current_team = _natural_value(risk_data.get("current_team", "Not confirmed"), "the current provider")
    problem = _natural_value(explainability.get("risk_reason", "Not confirmed"), "the continuity risk needs review").rstrip(".")
    crisis_type = _natural_value(risk_data.get("crisis_type", "None"), "None")
    partner_name = _natural_value((partner_data or {}).get("name") or risk_data.get("replacement_partner") or "Selected replacement partner", "the selected replacement partner")
    deadline = _natural_value(explainability.get("extracted_deadline", "Not confirmed"), "the expected deadline")

    known_risks = [problem or "the continuity risk needs review"]
    if crisis_type and crisis_type.lower() != "none":
        known_risks.append(crisis_type)

    return (
        "What must continue\n"
        f"{service} for {affected_group} must continue through {deadline}. Current team: {current_team or 'Not confirmed'}.\n\n"
        "What the partner should confirm\n"
        f"Confirm capacity, route or access, and start timing with {partner_name or 'Not confirmed'}.\n\n"
        "First 48-hour checklist\n"
        f"1. Confirm {partner_name} capacity.\n"
        "2. Share service summary securely.\n"
        "3. Confirm delivery or field visit schedule.\n"
        "4. Notify field coordinator.\n"
        "5. Track partner response.\n\n"
        "Risks to watch\n"
        f"{', '.join(item for item in known_risks if item) or 'Not confirmed'}."
    )


def _rule_based_handoff_brief(risk_data: dict[str, Any], partner_data: dict[str, Any] | None) -> str:
    explainability = evidence_explainer.build_explainability_summary(risk_data, risk_data.get("evidence", []))
    service = _natural_value(explainability.get("extracted_service", "Not confirmed"), "the service")
    location = _natural_value(explainability.get("extracted_location", "Not confirmed"), "the affected location")
    affected_group = _natural_value(explainability.get("affected_group", "Not confirmed"), "the affected group")
    deadline = _natural_value(explainability.get("extracted_deadline", "Not confirmed"), "the expected deadline")
    partner_name = _natural_value((partner_data or {}).get("name") or risk_data.get("replacement_partner") or "Not confirmed", "the selected replacement provider")
    evidence_bullets = explainability.get("evidence_bullets", [])
    top_evidence = evidence_bullets[0] if evidence_bullets else "Recent evidence is limited."
    missing = explainability.get("missing_information", []) or ["Some operating details are still missing."]

    return (
        "Situation\n"
        f"{service} in {location} is at risk for {affected_group} with a deadline of {deadline}.\n\n"
        "Why this handoff now\n"
        f"{explainability.get('why_flagged', 'Recent evidence suggests the service may stop.')} Key evidence: {top_evidence}.\n\n"
        "What the replacement partner must be ready to do\n"
        f"{partner_name} should be ready to confirm capacity, delivery timing, and first operational steps before service interruption.\n\n"
        "Critical unknowns\n"
        + "\n".join(f"- {item}" for item in missing[:3])
    )


def generate_continuity_guide(risk_data: dict[str, Any], partner_data: dict[str, Any] | None) -> str:
    ai_guide = _generate_with_fallback(
        [
            {
                "role": "system",
                "content": "You write compact humanitarian handoff guides. Follow the requested headings exactly.",
            },
            {
                "role": "user",
                "content": _build_continuity_guide_prompt(risk_data, partner_data),
            },
        ],
        max_completion_tokens=260,
        purpose="AI continuity guide",
        remote_mode="continuity_guide",
    )
    if ai_guide and _is_usable_continuity_guide(ai_guide):
        print("Using AI continuity guide generator.")
        return _normalize_continuity_guide(ai_guide)
    if ai_guide:
        print(f"AI continuity guide rejected by validator: {ai_guide[:300]}")
    print("AI continuity guide unavailable. Using rule-based guide.")
    return _rule_based_continuity_guide(risk_data, partner_data)


def generate_handoff_brief(risk_data: dict[str, Any], partner_data: dict[str, Any] | None) -> str:

    ai_brief = _generate_with_fallback(
        [
            {
                "role": "system",
                "content": (
                    "You write compact humanitarian handoff briefs for Slack approval cards. "
                    "Return only the requested four headings. "
                    "No intro text. No outro text. No markdown emphasis. "
                    "Keep the first three sections to one short sentence each. "
                    "Keep Critical unknowns to at most 3 short bullets."
                ),
            },
            {
                "role": "user",
                "content": _build_handoff_brief_prompt(risk_data, partner_data),
            },
        ],
        max_completion_tokens=120,
        purpose="AI handoff brief",
        remote_mode="handoff_brief",
    )
    if ai_brief and _is_usable_handoff_brief(ai_brief):
        print("Using AI handoff brief generator.")
        return _normalize_handoff_brief(ai_brief)
    if ai_brief:
        print(f"AI handoff brief rejected by validator: {ai_brief[:300]}")
    print("AI handoff brief unavailable. Using rule-based handoff brief.")
    return _rule_based_handoff_brief(risk_data, partner_data)
