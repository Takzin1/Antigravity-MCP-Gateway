"""Secret redaction and output sanitization."""

from __future__ import annotations

import os
import re

_PATTERNS = [
    re.compile(r"agmcp_[A-Za-z0-9_\-]{16,}"),                 # gateway tokens
    re.compile(r"AIza[0-9A-Za-z_\-]{35}"),                    # Google API keys
    re.compile(r"ya29\.[0-9A-Za-z_\-]{20,}"),                 # Google OAuth access tokens
    re.compile(r"1//[0-9A-Za-z_\-]{30,}"),                    # Google OAuth refresh tokens
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),                # GitHub tokens
    re.compile(r"github_pat_[A-Za-z0-9_]{40,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{20,}"),                    # OpenAI-style keys
    re.compile(r"xox[abprs]-[A-Za-z0-9\-]{10,}"),             # Slack
    re.compile(r"AKIA[0-9A-Z]{16}"),                          # AWS access key id
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)(authorization:\s*bearer\s+)[^\s\"']+"),
    re.compile(r"(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token)\s*[=:]\s*[^\s\"']{6,}"),
]

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

SECRET_ENV_HINTS = ("TOKEN", "SECRET", "KEY", "PASSWORD", "CREDENTIAL")


def _env_secret_values() -> list[str]:
    vals = []
    for k, v in os.environ.items():
        if any(h in k.upper() for h in SECRET_ENV_HINTS) and v and len(v) >= 8:
            vals.append(v)
    return vals


def redact(text: str) -> str:
    if not text:
        return text
    for v in _env_secret_values():
        text = text.replace(v, "[REDACTED]")
    for p in _PATTERNS:
        if p.groups:
            text = p.sub(lambda m: m.group(1) + "[REDACTED]", text)
        else:
            text = p.sub("[REDACTED]", text)
    return text


def sanitize(text: str | None, max_chars: int = 100_000) -> str:
    """Strip terminal escapes/control chars, redact secrets, truncate."""
    if not text:
        return ""
    text = _ANSI.sub("", text)
    text = _CTRL.sub("", text)
    text = redact(text)
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n[... truncated {len(text) - max_chars} chars]"
    return text
