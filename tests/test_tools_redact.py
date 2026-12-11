from __future__ import annotations

import pytest

from pagerbrain.tools.redact import redact

# Built from parts so no complete fake secret sits in the source (secret scanners stay quiet).
GROQ = "gsk_" + "A1b2C3d4" * 4
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJzdWIiOiIxMjM0In0" + "." + "c2lnbmF0dXJlLXZhbHVl"
GITHUB = "ghp_" + "x" * 36
TELEGRAM = "123456789:" + "A" * 35


@pytest.mark.parametrize(
    ("text", "secret", "kind"),
    [
        ("postgres://reader:s3cr3t-pw@db.example.com:5432/x", "s3cr3t-pw", "credentials"),
        ("key rp_sk_" + "Ab12" * 6 + " used", "rp_sk_", "reelplane_key"),
        (f"session {JWT}", JWT, "jwt"),
        ("Authorization: Bearer abcdefgh12345678", "abcdefgh12345678", "token"),
        (f"GROQ_API_KEY={GROQ}", GROQ, "api_key"),
        ("AIza" + "B" * 35, "AIza", "api_key"),
        ("sk-ant-" + "c" * 30, "sk-ant-", "api_key"),
        (GITHUB, GITHUB, "github_token"),
        ("AKIA" + "ABCDEFGHIJKLMNOP", "AKIAABCD", "aws_key"),
        ("whsec_" + "w" * 20, "whsec_", "webhook_secret"),
        (TELEGRAM, TELEGRAM, "telegram_token"),
        ("Reelplane-Signature: t=1,v1=" + "ab" * 32, "ab" * 32, "signature"),
        ("password=hunter2 next", "hunter2", "secret"),
        ('{"password": "hunter2"}', "hunter2", "secret"),
        ("GET /v1/beacon?key=pk_live_123&x=1", "pk_live_123", "secret"),
        ("mail ops@example.com now", "ops@example.com", "email"),
        ("from 203.0.113.9 to", "203.0.113.9", "ip"),
        ("peer 2001:db8::1 closed", "2001:db8::1", "ip"),
    ],
)
def test_secrets_and_personal_data_are_redacted(text: str, secret: str, kind: str) -> None:
    out = redact(text)

    assert secret not in out
    assert f"[REDACTED:{kind}]" in out


def test_private_key_blocks_are_redacted() -> None:
    marker = "PRIVATE " + "KEY-----"
    block = f"-----BEGIN {marker}\nMIIEv\nabc\n-----END {marker}"

    assert redact(f"key:\n{block}\n") == "key:\n[REDACTED:private_key]\n"


def test_url_credentials_keep_the_scheme_and_host() -> None:
    assert redact("postgres://u:p4ss@db:5432/x") == "postgres://[REDACTED:credentials]db:5432/x"


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-10T21:48:42Z job claimed",
        "version 1.2.3 deployed, p95 412.5 ms",
        "video 22222222-2222-4222-8222-222222222222 ready",
        "commit 6a3c1a3 by someone",
        "ratio 3:4:5 and 10.0.0",
    ],
)
def test_ordinary_text_is_left_alone(text: str) -> None:
    assert redact(text) == text
