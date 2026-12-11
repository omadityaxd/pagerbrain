"""Redaction: secrets and personal data are removed before any tool output reaches a model.

Applied to every tool result (and its arguments) by the toolbox, so no tool can forget it.
Each match becomes `[REDACTED:<kind>]`, which keeps the shape of the text readable ("a token
was here") without the value. False positives are acceptable; leaks are not.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable

type Replacer = Callable[[re.Match[str]], str]


def _label(kind: str) -> str:
    return f"[REDACTED:{kind}]"


def _whole(kind: str) -> Replacer:
    return lambda _match: _label(kind)


def _keep_prefix(kind: str) -> Replacer:
    """Keeps group 1 (e.g. `password=`) and redacts the rest of the match."""
    return lambda match: f"{match.group(1)}{_label(kind)}"


# Order matters: specific token formats before the generic `name=value` rule.
_RULES: tuple[tuple[re.Pattern[str], Replacer], ...] = (
    # Credentials inside URLs: postgres://user:password@host -> postgres://[REDACTED]@host
    (
        re.compile(r"([a-z][a-z0-9+.-]*://)[^/\s:@'\"]+:[^@\s/'\"]+@", re.I),
        _keep_prefix("credentials"),
    ),
    # Reelplane API keys and upload tokens.
    (re.compile(r"\brp_(?:sk|pk|ut)_[A-Za-z0-9]{8,}"), _whole("reelplane_key")),
    # JSON Web Tokens (Supabase sessions, service keys).
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), _whole("jwt")),
    (re.compile(r"\b(bearer\s+)[A-Za-z0-9._~+/-]{8,}=*", re.I), _keep_prefix("token")),
    # Provider keys with well-known prefixes.
    (re.compile(r"\bgsk_[A-Za-z0-9]{20,}"), _whole("api_key")),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"), _whole("api_key")),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"), _whole("api_key")),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), _whole("api_key")),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}"), _whole("github_token")),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"), _whole("github_token")),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), _whole("aws_key")),
    (re.compile(r"\bwhsec_[A-Za-z0-9_-]{8,}"), _whole("webhook_secret")),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), _whole("slack_token")),
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"), _whole("telegram_token")),
    # Webhook signatures: Reelplane-Signature: t=...,v1=<hex>
    (re.compile(r"\b(v1=)[0-9a-f]{32,}", re.I), _keep_prefix("signature")),
    # Private key blocks.
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
        _whole("private_key"),
    ),
    # name=value and "name": "value" for secret-sounding names.
    (
        re.compile(
            r"\b((?:password|passwd|pwd|secret|client_secret|token|access_token|refresh_token|"
            r"api[_-]?key|apikey|access[_-]?key(?:_id)?|secret[_-]?access[_-]?key|"
            r"service[_-]?role[_-]?key|pepper)\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s&,;\"'}]+)",
            re.I,
        ),
        _keep_prefix("secret"),
    ),
    (
        re.compile(
            r"(\"(?:password|secret|token|api_key|apikey|access_key|secret_access_key|"
            r"service_role_key|authorization|cookie)\"\s*:\s*)\"[^\"]*\"",
            re.I,
        ),
        _keep_prefix("secret"),
    ),
    # A key in a query string (publishable keys travel as ?key= for beacons).
    (re.compile(r"([?&]key=)[^\s&#\"']+", re.I), _keep_prefix("secret")),
    # Personal data.
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), _whole("email")),
)

# Candidates only: each is checked with `ipaddress` so timestamps ("21:48:42") and versions
# that merely look similar are rejected unless they really are addresses.
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")


def _redact_ip(match: re.Match[str]) -> str:
    candidate = match.group(0)
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return candidate
    return _label("ip")


def redact(text: str) -> str:
    """Returns `text` with secrets, emails and IP addresses replaced."""
    for pattern, replace in _RULES:
        text = pattern.sub(replace, text)
    text = _IPV4.sub(_redact_ip, text)
    return _IPV6.sub(_redact_ip, text)
