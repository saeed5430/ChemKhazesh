"""Item pipelines."""

from urllib.parse import urlparse

from itemadapter import ItemAdapter
from scrapy.exceptions import DropItem

from khazesh_chem.items import CategorySummaryItem, PageContentItem


CATEGORY_GROUP = "Formulations By Category"
SUPPLIER_GROUP = "Formulations By Supplier"


class ItemValidationPipeline:
    """Validate the grouped link summary and cleaned page snapshot."""

    def process_item(self, item, spider):
        adapter = ItemAdapter(item)

        if isinstance(item, CategorySummaryItem):
            source_url = adapter.get("source_url", "")
            parsed_source_url = urlparse(source_url)
            if parsed_source_url.scheme not in {"http", "https"} or not parsed_source_url.netloc:
                raise DropItem(f"Invalid source URL: {source_url!r}")

            total_links = 0
            for group_name in (CATEGORY_GROUP, SUPPLIER_GROUP):
                links = adapter.get(group_name, [])
                if not isinstance(links, list):
                    raise DropItem(f"{group_name!r} must contain a list")

                for link in links:
                    if not isinstance(link, dict) or set(link) != {"url", "link_text"}:
                        raise DropItem(
                            f"Every link in {group_name!r} must contain only "
                            "'url' and 'link_text'"
                        )

                    parsed_url = urlparse(link["url"])
                    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
                        raise DropItem(f"Invalid extracted URL: {link['url']!r}")

                    if not isinstance(link["link_text"], str):
                        raise DropItem("Extracted link_text must be a string")

                    total_links += 1

            if adapter.get("total_links") != total_links:
                raise DropItem(
                    "total_links does not match the number of grouped link records"
                )

        elif isinstance(item, PageContentItem):
            if not adapter.get("url") or not adapter.get("html"):
                raise DropItem("Page snapshot is missing its URL or HTML content")

        return item
