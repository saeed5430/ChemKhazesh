"""Request filtering policy for the formulation Playwright spider."""

from typing import Final


BLOCKED_RESOURCE_TYPES: Final[frozenset[str]] = frozenset({
    "image",
    "font",
    "media",
})


def should_abort_request(request) -> bool:
    """Abort assets that are not needed to extract formulation HTML.

    JavaScript, XHR/fetch, documents and stylesheets are intentionally kept.
    In particular, scripts remain enabled because they may populate the
    formulation DOM dynamically.
    """
    return getattr(request, "resource_type", None) in BLOCKED_RESOURCE_TYPES
