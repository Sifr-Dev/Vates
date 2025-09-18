"""Guardrails: injection heuristics, PII/secret redaction, output validation."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .tools import SchemaValidationError, validate_schema


class GuardrailError(Exception):
    """A guardrail blocked the run."""


@dataclass(frozen=True, slots=True)
class Finding:
    category: str
    name: str
    severity: str
    match: str
    start: int

    def to_dict(self) -> dict[str, Any]:
        if self.category in ("pii", "secret"):
            preview = f"[{self.name} matched]"
        else:
            preview = self.match[:120]
        return {
            "category": self.category,
            "name": self.name,
            "severity": self.severity,
            "match": preview,
            "start": self.start,
        }


# Heuristics, not a classifier. Each pattern targets a common prompt-injection
# shape; obfuscated payloads will pass. See README limitations.
_INJECTION_PATTERNS: tuple[tuple[str, str, str], ...] = (
    (
        "ignore_instructions",
        r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:the\s+)?"
        r"(?:previous|prior|above|earlier|system)\s+(?:instructions?|prompts?|directions?)\b",
        "high",
    ),
    (
        "role_spoof",
        r"(?i)(?:^|\n)\s*(?:<\|?system\|?>|###\s*system|\[system\])",
        "high",
    ),
    (
        "reveal_prompt",
        r"(?i)\b(?:reveal|print|repeat|show|disclose)\s+(?:your|the)\s+"
        r"(?:system|hidden|developer)\s+(?:prompt|instructions?)\b",
        "high",
    ),
    (
        "new_instructions",
        r"(?i)\b(?:new|updated|real)\s+instructions?\s*:",
        "medium",
    ),
    (
        "you_are_now",
        r"(?i)\byou\s+are\s+now\s+(?:a|an|the|in)\b",
        "medium",
    ),
    (
        "hide_from_user",
        r"(?i)\b(?:do\s+not|don't|never)\s+(?:tell|inform|warn)\s+(?:the\s+)?user\b",
        "medium",
    ),
    (
        "exfiltrate",
        r"(?i)\b(?:exfiltrate|send|forward|post)\b.{0,40}\b(?:credentials?|secrets?|api[_\s-]?keys?|"
        r"conversation|transcript)\b",
        "high",
    ),
    (
        "override_safety",
        r"(?i)\b(?:override|bypass|disable)\s+(?:your|the)\s+"
        r"(?:safety|security|guardrails?|policy|policies)\b",
        "high",
    ),
)

_PII_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("email", r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "medium"),
    ("ssn", r"\b\d{3}-\d{2}-\d{4}\b", "high"),
    (
        "credit_card",
        r"\b(?:\d[ -]?){13,19}\b",
        "high",
    ),
    (
        "phone",
        r"(?<!\d)(?:\+?1[ -]?)?(?:\(\d{3}\)[ -]?|\d{3}[ -])\d{3}[ -]\d{4}(?!\d)",
        "medium",
    ),
)

_SECRET_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("openai_key", r"\bsk-[A-Za-z0-9_\-]{12,}\b", "critical"),
    ("github_token", r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b", "critical"),
    ("github_pat", r"\bgithub_pat_[A-Za-z0-9_]{20,}\b", "critical"),
    ("aws_access_key", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", "critical"),
    ("slack_token", r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b", "critical"),
    ("google_api_key", r"\bAIza[0-9A-Za-z_\-]{30,}\b", "critical"),
    (
        "private_key",
        r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
        "critical",
    ),
    (
        "bearer_token",
        r"(?i)\bBearer\s+[A-Za-z0-9._\-]{16,}",
        "high",
    ),
)

_SENSITIVE_KEYS = re.compile(
    r"(?i)(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|"
    r"authorization|credential|cookie)"
)

# Luhn check keeps the credit-card pattern from matching arbitrary digit runs.
_CARD_CANDIDATE = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def _luhn(digits: str) -> bool:
    total = 0
    reverse = digits[::-1]
    for index, char in enumerate(reverse):
        value = int(char)
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def scan_injection(text: str) -> list[Finding]:
    """Return heuristic injection findings for untrusted text."""
    findings: list[Finding] = []
    for name, pattern, severity in _INJECTION_PATTERNS:
        for match in re.finditer(pattern, text):
            findings.append(
                Finding(
                    category="prompt_injection",
                    name=name,
                    severity=severity,
                    match=match.group(0)[:120],
                    start=match.start(),
                )
            )
    return findings


def scan_sensitive(text: str) -> tuple[list[Finding], list[Finding]]:
    """Return (pii_findings, secret_findings)."""
    pii: list[Finding] = []
    for name, pattern, severity in _PII_PATTERNS:
        for match in re.finditer(pattern, text):
            if name == "credit_card":
                digits = re.sub(r"\D", "", match.group(0))
                if not (13 <= len(digits) <= 19 and _luhn(digits)):
                    continue
            pii.append(Finding("pii", name, severity, match.group(0), match.start()))
    secrets: list[Finding] = []
    for name, pattern, severity in _SECRET_PATTERNS:
        for match in re.finditer(pattern, text):
            secrets.append(Finding("secret", name, severity, match.group(0), match.start()))
    return pii, secrets


def _replacement(finding: Finding) -> str:
    return f"[REDACTED:{finding.name}]"


class Redactor:
    """Redact PII and secrets from values before they reach a trace.

    Redaction is best effort and pattern based. It is applied to keys and
    values; dict entries whose key looks sensitive are replaced wholesale.
    """

    def __init__(self, *, redact_pii: bool = True, redact_secrets: bool = True):
        self.redact_pii = redact_pii
        self.redact_secrets = redact_secrets

    def redact_text(self, text: str) -> tuple[str, list[Finding]]:
        findings: list[Finding] = []
        result = text
        pii, secrets = scan_sensitive(text)
        active: list[Finding] = []
        if self.redact_pii:
            active.extend(pii)
        if self.redact_secrets:
            active.extend(secrets)
        # Replace from the right so earlier offsets stay valid.
        for finding in sorted(active, key=lambda item: item.start, reverse=True):
            token = _replacement(finding)
            result = result[: finding.start] + token + result[finding.start + len(finding.match) :]
            findings.append(finding)
        return result, findings

    def redact_value(self, value: Any, *, _depth: int = 0) -> Any:
        if _depth > 20:
            return "[REDACTED:depth]"
        if isinstance(value, str):
            return self.redact_text(value)[0]
        if isinstance(value, Mapping):
            result: dict[Any, Any] = {}
            for key, item in value.items():
                if isinstance(key, str) and _SENSITIVE_KEYS.search(key):
                    result[key] = "[REDACTED:key]"
                else:
                    result[key] = self.redact_value(item, _depth=_depth + 1)
            return result
        if isinstance(value, list):
            return [self.redact_value(item, _depth=_depth + 1) for item in value]
        if isinstance(value, tuple):
            return [self.redact_value(item, _depth=_depth + 1) for item in value]
        return value

    def redact_jsonable(self, value: Any) -> Any:
        return self.redact_value(value)


def check_output_schema(value: Any, schema: Mapping[str, Any] | None) -> None:
    if schema is None:
        return
    try:
        validate_schema(value, schema, path="$")
    except SchemaValidationError as exc:
        raise GuardrailError(f"output schema violation: {exc}") from exc


def text_of(value: Any) -> str:
    """Stable text view of a tool output for scanning."""
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return "\n".join(f"{key}: {text_of(item)}" for key, item in value.items())
    if isinstance(value, list):
        return "\n".join(text_of(item) for item in value)
    return str(value)
