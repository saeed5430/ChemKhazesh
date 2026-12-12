"""Item definitions for the Khazesh Chem crawler."""

import scrapy


class CategorySummaryItem(scrapy.Item):
    """One summary object containing metadata and grouped depth-1 links."""

    source_url = scrapy.Field()
    source_title = scrapy.Field()
    depth = scrapy.Field()
    total_links = scrapy.Field()
    extracted_at = scrapy.Field()


# Keep the requested human-readable group headings as literal JSON keys.
# Scrapy Items support string field names through their ``fields`` mapping.
CategorySummaryItem.fields = {
    **CategorySummaryItem.fields,
    "Formulations By Category": scrapy.Field(),
    "Formulations By Supplier": scrapy.Field(),
}


class PageContentItem(scrapy.Item):
    """Cleaned HTML snapshot of the starting page."""

    url = scrapy.Field()
    title = scrapy.Field()
    page_type = scrapy.Field()
    depth = scrapy.Field()
    html = scrapy.Field()
    saved_at = scrapy.Field()

class DepthOneSummaryItem(scrapy.Item):
    """Aggregated links extracted from all depth-1 parent pages."""

    source_url = scrapy.Field()
    source_title = scrapy.Field()

    depth = scrapy.Field()

    total_parent_pages = scrapy.Field()
    successful_parent_pages = scrapy.Field()
    failed_parent_pages = scrapy.Field()

    total_links = scrapy.Field()
    extracted_at = scrapy.Field()

    links = scrapy.Field()

class DepthTwoSummaryItem(scrapy.Item):
    """One final JSON object containing run metadata and formulations."""

    metadata = scrapy.Field()
    formulations = scrapy.Field()
    input_issues = scrapy.Field()
