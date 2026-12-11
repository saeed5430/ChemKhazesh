"""Conservative HTML cleanup helpers.

The spider extracts links from the original rendered response first. This
function is only used for the saved HTML snapshot, so removing header/footer
containers cannot accidentally remove links before they are collected.
"""

from lxml import html as lxml_html
from lxml.etree import ParserError


_REMOVE_XPATHS = (
    "//script",
    "//style",
    "//noscript",
    "//svg",
    "//iframe",
    "//header",
    "//footer",
)


def clean_html(markup: str) -> str:
    """Remove non-content and common layout elements from an HTML document.

    This first version is intentionally conservative. Site-specific removal
    rules can be added after inspecting the saved page snapshot.
    """
    if not markup or not markup.strip():
        return ""

    try:
        document = lxml_html.document_fromstring(markup)
    except (ParserError, ValueError):
        return markup

    for xpath in _REMOVE_XPATHS:
        for element in document.xpath(xpath):
            parent = element.getparent()
            if parent is not None:
                parent.remove(element)

    # Remove HTML comments without changing the remaining document structure.
    for comment in document.xpath("//comment()"):
        parent = comment.getparent()
        if parent is not None:
            parent.remove(comment)

    return lxml_html.tostring(
        document,
        encoding="unicode",
        method="html",
        doctype="<!DOCTYPE html>",
    )
