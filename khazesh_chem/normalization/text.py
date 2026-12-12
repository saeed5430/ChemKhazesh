"""Text normalization helpers for formulation extraction."""

import re


_WHITESPACE_RE = re.compile(r"\s+")


def normalize_text(value: str | None) -> str | None:
    """Collapse whitespace without changing meaningful text content."""
    if value is None:
        return None

    normalized = _WHITESPACE_RE.sub(" ", value.replace("\xa0", " ")).strip()
    return normalized or None


def normalize_block_text(value: str | None) -> str | None:
    """Normalize each line while preserving intentional line boundaries."""
    if value is None:
        return None

    value = value.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    lines = [_WHITESPACE_RE.sub(" ", line).strip() for line in value.split("\n")]

    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()

    normalized = "\n".join(lines)
    return normalized or None
