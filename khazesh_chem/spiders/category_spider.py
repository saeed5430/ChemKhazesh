"""Step 1 spider: render the start page and collect grouped depth-1 URLs only."""

from datetime import datetime, timezone
from urllib.parse import urldefrag, urlparse

import scrapy
from scrapy_playwright.page import PageMethod

from khazesh_chem.cleaning import clean_html
from khazesh_chem.items import CategorySummaryItem, PageContentItem


CATEGORY_GROUP = "Formulations By Category"
SUPPLIER_GROUP = "Formulations By Supplier"
SUPPLIER_LIST_CLASS = "formulation-company-list"


class CategorySpider(scrapy.Spider):
    name = "category_spider"

    custom_settings = {
        # Keep the first step intentionally serial and predictable.
        "CONCURRENT_REQUESTS": 1,
        "PLAYWRIGHT_MAX_PAGES_PER_CONTEXT": 1,
    }

    def __init__(self, start_url=None, category_selector=None, **kwargs):
        super().__init__(**kwargs)
        # Spider settings are bound by from_crawler(), after __init__ completes.
        self.start_url = start_url
        self.category_selector = category_selector
        self._site_domain = ""

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        spider.start_url = spider.start_url or crawler.settings.get("START_URL")
        spider.category_selector = (
            spider.category_selector
            or crawler.settings.get("CATEGORY_SELECTOR")
        )

        parsed_start_url = urlparse(spider.start_url or "")
        if parsed_start_url.scheme not in {"http", "https"} or not parsed_start_url.hostname:
            raise ValueError(
                "START_URL must be an absolute HTTP or HTTPS URL. "
                "Set CRAWL_START_URL or pass -a start_url=..."
            )
        if not spider.category_selector:
            raise ValueError(
                "CATEGORY_SELECTOR cannot be empty. "
                "Set CATEGORY_SELECTOR or pass -a category_selector=..."
            )

        spider._site_domain = spider._normalise_domain(parsed_start_url.hostname)
        return spider

    @staticmethod
    def _normalise_domain(hostname: str) -> str:
        hostname = hostname.lower().strip(".")
        if hostname.startswith("www."):
            hostname = hostname[4:]
        return hostname

    def _is_internal_url(self, url: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False

        host = self._normalise_domain(parsed.hostname)
        return host == self._site_domain or host.endswith(f".{self._site_domain}")

    async def start(self):
        """Schedule only the start page; depth-1 URLs are saved, not requested."""
        chrome_path = self.settings.get("CHROME_EXECUTABLE_PATH")
        if not chrome_path:
            raise RuntimeError(
                "Google Chrome was not found. Install Google Chrome or set "
                "CHROME_EXECUTABLE_PATH to the full path of chrome.exe. "
                "This spider intentionally does not fall back to Playwright Chromium."
            )

        if not self.start_url:
            raise ValueError("A start_url is required.")

        yield scrapy.Request(
            url=self.start_url,
            callback=self.parse_start_page,
            errback=self.errback_start_page,
            meta={
                "playwright": True,
                "playwright_page_methods": [
                    PageMethod(
                        "wait_for_selector",
                        self.category_selector,
                        state="visible",
                        timeout=15_000,
                    )
                ],
                # We only need the rendered Response; no Page object is retained.
                "playwright_include_page": False,
            },
        )

    def parse_start_page(self, response):
        """Extract links from both matching ULs and group them by their classes."""
        page_title = response.css("title::text").get(default="").strip()
        extracted_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

        # Preserve the existing cleaned HTML snapshot as a separate output.
        yield PageContentItem(
            url=response.url,
            title=page_title,
            page_type="start_page",
            depth=0,
            html=clean_html(response.text),
            saved_at=extracted_at,
        )

        grouped_links = {
            CATEGORY_GROUP: [],
            SUPPLIER_GROUP: [],
        }
        seen_urls = {
            CATEGORY_GROUP: set(),
            SUPPLIER_GROUP: set(),
        }

        # The same configured selector matches both UL elements:
        # ul.list-unstyled and ul.list-unstyled.formulation-company-list.
        list_elements = response.css(self.category_selector)

        for list_element in list_elements:
            class_names = set((list_element.attrib.get("class") or "").split())
            group_name = (
                SUPPLIER_GROUP
                if SUPPLIER_LIST_CLASS in class_names
                else CATEGORY_GROUP
            )

            for link in list_element.css("a[href]"):
                href = (link.attrib.get("href") or "").strip()
                if not href or href.lower().startswith(
                    ("#", "mailto:", "tel:", "javascript:")
                ):
                    continue

                absolute_url = urldefrag(response.urljoin(href)).url
                if not self._is_internal_url(absolute_url):
                    continue

                # Deduplicate within each group. A URL appearing in both ULs
                # remains in both groups because its classification is meaningful.
                if absolute_url in seen_urls[group_name]:
                    continue
                seen_urls[group_name].add(absolute_url)

                link_text = " ".join(
                    " ".join(
                        text.strip()
                        for text in link.css("::text").getall()
                        if text.strip()
                    ).split()
                )

                grouped_links[group_name].append(
                    {
                        "url": absolute_url,
                        "link_text": link_text,
                    }
                )

        total_links = sum(len(links) for links in grouped_links.values())

        yield CategorySummaryItem(
            {
                "source_url": response.url,
                "source_title": page_title,
                # This is the depth of the page from which links were extracted.
                # The discovered URLs themselves are depth 1.
                "depth": 0,
                "total_links": total_links,
                "extracted_at": extracted_at,
                CATEGORY_GROUP: grouped_links[CATEGORY_GROUP],
                SUPPLIER_GROUP: grouped_links[SUPPLIER_GROUP],
            }
        )

        self.logger.info(
            "Step 1 completed: %d unique links found (%d categories, %d suppliers) from %s",
            total_links,
            len(grouped_links[CATEGORY_GROUP]),
            len(grouped_links[SUPPLIER_GROUP]),
            response.url,
        )

    def errback_start_page(self, failure):
        self.logger.error("Failed to process start page: %s", failure.value)
