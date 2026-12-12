"""Item validation pipelines."""

from urllib.parse import urlparse

from itemadapter import ItemAdapter
from scrapy.exceptions import DropItem

from khazesh_chem.items import (
    CategorySummaryItem,
    DepthOneSummaryItem,
    PageContentItem,
)


CATEGORY_GROUP = "Formulations By Category"
SUPPLIER_GROUP = "Formulations By Supplier"

VALID_PARENT_GROUPS = {
    CATEGORY_GROUP,
    SUPPLIER_GROUP,
}


def is_valid_http_url(value):
    """Check whether a value is an absolute HTTP/HTTPS URL."""

    if not isinstance(value, str) or not value.strip():
        return False

    parsed = urlparse(value)

    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.netloc)
    )


class ItemValidationPipeline:
    """Validate all extracted Scrapy Items."""

    def process_item(self, item, spider):

        adapter = ItemAdapter(item)

        if isinstance(item, CategorySummaryItem):

            self._validate_category_summary(adapter)

        elif isinstance(item, DepthOneSummaryItem):

            self._validate_depth_one_summary(adapter)

        elif isinstance(item, PageContentItem):

            self._validate_page_content(adapter)

        return item

    def _validate_category_summary(self, adapter):
        """Validate the depth-zero grouped links."""

        source_url = adapter.get("source_url", "")

        if not is_valid_http_url(source_url):
            raise DropItem(
                f"Invalid source URL: {source_url!r}"
            )

        total_links = 0

        for group_name in (
            CATEGORY_GROUP,
            SUPPLIER_GROUP,
        ):

            links = adapter.get(group_name, [])

            if not isinstance(links, list):
                raise DropItem(
                    f"{group_name!r} must contain a list"
                )

            for link in links:

                if (
                    not isinstance(link, dict)
                    or set(link) != {"url", "link_text"}
                ):
                    raise DropItem(
                        f"Invalid link structure in {group_name!r}"
                    )

                if not is_valid_http_url(link["url"]):
                    raise DropItem(
                        f"Invalid extracted URL: {link['url']!r}"
                    )

                if not isinstance(link["link_text"], str):
                    raise DropItem(
                        "link_text must be a string"
                    )

                total_links += 1

        if adapter.get("total_links") != total_links:
            raise DropItem(
                "Depth-zero total_links does not match "
                "the number of grouped link records"
            )

    def _validate_depth_one_summary(self, adapter):
        """Validate depth-one links and parent relationships."""

        source_url = adapter.get("source_url", "")

        if not is_valid_http_url(source_url):
            raise DropItem(
                f"Invalid depth-one source URL: {source_url!r}"
            )

        if adapter.get("depth") != 1:
            raise DropItem(
                "Depth-one summary must have depth=1"
            )

        links = adapter.get("links", [])

        if not isinstance(links, list):
            raise DropItem(
                "Depth-one links must be a list"
            )

        expected_fields = {
            "url",
            "text_link",
            "parent_url",
            "parent_link_text",
            "parent_group",
        }

        # Store unique child URLs, independently of their parents.
        unique_child_urls = set()

        for link in links:

            if not isinstance(link, dict):
                raise DropItem(
                    "Every depth-one link must be a dictionary"
                )

            if set(link) != expected_fields:
                raise DropItem(
                    f"Invalid depth-one link fields: {set(link)}"
                )

            if not is_valid_http_url(link["url"]):
                raise DropItem(
                    f"Invalid child URL: {link['url']!r}"
                )

            if not is_valid_http_url(link["parent_url"]):
                raise DropItem(
                    f"Invalid parent URL: {link['parent_url']!r}"
                )

            if not isinstance(link["text_link"], str):
                raise DropItem(
                    "text_link must be a string"
                )

            if not isinstance(link["parent_link_text"], str):
                raise DropItem(
                    "parent_link_text must be a string"
                )

            if link["parent_group"] not in VALID_PARENT_GROUPS:
                raise DropItem(
                    f"Invalid parent_group: {link['parent_group']!r}"
                )

            # Duplicates across different parents are allowed.
            unique_child_urls.add(link["url"])

        # total_links means unique URLs, not relationship records.
        total_unique_urls = len(unique_child_urls)

        if adapter.get("total_links") != total_unique_urls:
            raise DropItem(
                "Depth-one total_links does not match "
                "the number of unique child URLs"
            )

        # Validate parent-page counters.
        total_parent_pages = adapter.get(
            "total_parent_pages"
        )

        successful_pages = adapter.get(
            "successful_parent_pages"
        )

        failed_pages = adapter.get(
            "failed_parent_pages"
        )

        counters = (
            total_parent_pages,
            successful_pages,
            failed_pages,
        )

        if any(
            type(value) is not int or value < 0
            for value in counters
        ):
            raise DropItem(
                "Parent-page counters must be "
                "non-negative integers"
            )

        if successful_pages + failed_pages != total_parent_pages:
            raise DropItem(
                "Parent-page counters do not match "
                "total_parent_pages"
            )

    def _validate_page_content(self, adapter):
        """Validate cleaned HTML snapshots."""

        if not is_valid_http_url(
            adapter.get("url", "")
        ):
            raise DropItem(
                "Page snapshot has an invalid URL"
            )

        if not adapter.get("html"):
            raise DropItem(
                "Page snapshot is missing HTML content"
            )