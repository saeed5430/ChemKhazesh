"""Non-destructive parsing helpers for formulation Volume values."""

import re
from decimal import Decimal, InvalidOperation

from khazesh_chem.normalization.text import normalize_text


_NUMERIC_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$")
_EXPRESSION_RE = re.compile(r"^(?:to\s+.+|up\s+to\s+.+)$", re.IGNORECASE)


def parse_volume(raw_value: str | None) -> dict:
    """Return raw, normalized and optionally numeric Volume representations.

    The original text is never discarded. Locale-dependent comma parsing is
    intentionally avoided because the source samples do not establish whether
    commas are decimal or thousands separators.
    """
    normalized = normalize_text(raw_value)

    if normalized is None:
        return {
            "raw": raw_value,
            "normalized": None,
            "decimal_value": None,
            "kind": "empty",
        }

    if _NUMERIC_RE.fullmatch(normalized):
        try:
            decimal_value = Decimal(normalized)
        except InvalidOperation:
            return {
                "raw": raw_value,
                "normalized": normalized,
                "decimal_value": None,
                "kind": "unparsed",
            }

        return {
            "raw": raw_value,
            "normalized": normalized,
            "decimal_value": format(decimal_value, "f"),
            "kind": "numeric",
        }

    if _EXPRESSION_RE.fullmatch(normalized):
        kind = "expression"
    elif re.fullmatch(r"[A-Za-z][A-Za-z0-9._/-]*", normalized):
        # Tokens such as "a.n." are retained without assigning them a meaning.
        kind = "symbolic"
    else:
        kind = "unparsed"

    return {
        "raw": raw_value,
        "normalized": normalized,
        "decimal_value": None,
        "kind": kind,
    }
