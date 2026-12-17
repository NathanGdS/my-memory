"""Secret redaction and prompt boilerplate cleanup for imported agent sessions."""

from __future__ import annotations

import re

# Private key PEM blocks
_PEM_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)

# Common token / API key patterns
_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{16,}\b"), "[REDACTED_ANTHROPIC_KEY]"),
    (re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b"), "[REDACTED_OPENAI_KEY]"),
    (re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"(?i)\b(Bearer)\s+[A-Za-z0-9._~+/=-]{20,}"), r"\1 [REDACTED_TOKEN]"),
    (re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@"), r"\1[REDACTED_AUTH]@"),
    (
        re.compile(
            r"(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|PRIVATE_KEY|CLIENT_SECRET))\s*([:=])\s*(['\"]?)[^\s'\"]{8,}\3"
        ),
        r"\1\2[REDACTED]",
    ),
]

# Harness-injected XML blocks that are not user-authored intent
_HARNESS_BLOCK_RE = re.compile(
    r"<(?:system-reminder|ide_opened_file|ide_selection|local-command-stdout|local-command-caveat|"
    r"command-message|command-name|command-args|ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?"
    r"</(?:system-reminder|ide_opened_file|ide_selection|local-command-stdout|local-command-caveat|"
    r"command-message|command-name|command-args|ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>",
    re.DOTALL | re.IGNORECASE,
)
_USER_REQ_RE = re.compile(r"</?USER_REQUEST>", re.IGNORECASE)


def sanitize_secrets(text: str) -> str:
    """Redact API keys, tokens, credentials in URLs, and private keys from text."""
    if not text:
        return ""
    out = _PEM_RE.sub("[REDACTED_PRIVATE_KEY]", text)
    for pattern, replacement in _SECRET_PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def clean_prompt_text(text: str, *, max_chars: int = 240) -> str:
    """Strip harness XML boilerplate, redact secrets, collapse whitespace, and truncate."""
    if not text:
        return ""
    cleaned = _HARNESS_BLOCK_RE.sub(" ", text)
    cleaned = _USER_REQ_RE.sub(" ", cleaned)
    cleaned = sanitize_secrets(cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    if not cleaned:
        return ""
    if len(cleaned) > max_chars:
        return cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned
