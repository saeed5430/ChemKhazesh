"""Scrapy spider for depth-zero and depth-one crawling."""

from datetime import datetime, timezone
from urllib.parse import urldefrag, urlparse

import scrapy
from scrapy_playwright.page import PageMethod

from khazesh_chem.cleaning import clean_html
from khazesh_chem.items import (
    CategorySummaryItem,
    DepthOneSummaryItem,
    PageContentItem,
)


CATEGORY_GROUP = "Formulations By Category"
SUPPLIER_GROUP = "Formulations By Supplier"

SUPPLIER_LIST_CLASS = "formulation-company-list"


class CategorySpider(scrapy.Spider):
    name = "category_spider"

    custom_settings = {
        "CONCURRENT_REQUESTS": 1,
        "PLAYWRIGHT_MAX_PAGES_PER_CONTEXT": 1,
    }

    def __init__(
        self,
        start_url=None,
        category_selector=None,
        depth_one_selector=None,
        max_parent_pages=None,
        **kwargs,
    ):
        super().__init__(**kwargs)

        self.start_url = start_url
        self.category_selector = category_selector
        self.depth_one_selector = depth_one_selector

        self._site_domain = ""

        try:
            self.max_parent_pages = int(max_parent_pages or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "max_parent_pages must be an integer"
            ) from exc

        if self.max_parent_pages < 0:
            raise ValueError(
                "max_parent_pages cannot be negative"
            )

        # Depth-one aggregation.
        self._depth_one_records = []

        # Unique parent URLs that have been scheduled.
        self._depth_one_expected_parent_pages = 0

        # Parent URLs whose callback or errback has completed.
        self._depth_one_completed_parent_urls = set()

        self._depth_one_successful_parent_pages = 0
        self._depth_one_failed_parent_pages = 0

        self._depth_one_summary_emitted = False

        # Root page metadata.
        self._depth_one_root_source_url = None
        self._depth_one_root_source_title = None

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        """Initialize spider values from Scrapy settings."""

        spider = super().from_crawler(
            crawler,
            *args,
            **kwargs,
        )

        spider.start_url = (
            spider.start_url
            or crawler.settings.get("START_URL")
        )

        spider.category_selector = (
            spider.category_selector
            or crawler.settings.get("CATEGORY_SELECTOR")
        )

        spider.depth_one_selector = (
            spider.depth_one_selector
            or crawler.settings.get("DEPTH_ONE_SELECTOR")
        )

        parsed_start_url = urlparse(
            spider.start_url or ""
        )

        if (
            parsed_start_url.scheme not in {"http", "https"}
            or not parsed_start_url.hostname
        ):
            raise ValueError(
                "START_URL must be an absolute HTTP or HTTPS URL."
            )

        if not spider.category_selector:
            raise ValueError(
                "CATEGORY_SELECTOR cannot be empty."
            )

        if not spider.depth_one_selector:
            raise ValueError(
                "DEPTH_ONE_SELECTOR cannot be empty."
            )

        spider._site_domain = spider._normalise_domain(
            parsed_start_url.hostname
        )

        return spider

    @staticmethod
    def _normalise_domain(hostname):
        """Normalize hostname for internal-domain comparisons."""

        hostname = hostname.lower().strip(".")

        if hostname.startswith("www."):
            hostname = hostname[4:]

        return hostname

    def _is_internal_url(self, url):
        """Check whether a URL belongs to the target website."""

        parsed = urlparse(url)

        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
        ):
            return False

        host = self._normalise_domain(
            parsed.hostname
        )

        return (
            host == self._site_domain
            or host.endswith(f".{self._site_domain}")
        )

    @staticmethod
    def _extract_link_text(link):
        """Extract normalized visible text from an anchor."""

        text_parts = link.xpath(
            ".//text()"
        ).getall()

        return " ".join(
            " ".join(
                part.strip()
                for part in text_parts
                if part.strip()
            ).split()
        )

    @staticmethod
    def _is_valid_href(href):
        """Reject empty and non-navigation href values."""

        if not href:
            return False

        return not href.lower().startswith(
            (
                "#",
                "mailto:",
                "tel:",
                "javascript:",
            )
        )

    async def start(self):
        """Schedule the root page."""

        chrome_path = self.settings.get(
            "CHROME_EXECUTABLE_PATH"
        )

        if not chrome_path:
            raise RuntimeError(
                "Google Chrome was not found. Set "
                "CHROME_EXECUTABLE_PATH to the Chrome executable. "
                "This spider does not fall back to Playwright Chromium."
            )

        if not self.start_url:
            raise ValueError(
                "A start_url is required."
            )

        yield scrapy.Request(
            url=self.start_url,
            callback=self.parse_start_page,
            errback=self.errback_start_page,
            meta={
                "playwright": True,
                "playwright_page_goto_kwargs": {
                "wait_until": "commit",
                },
                "playwright_page_methods": [
                    PageMethod(
                        "wait_for_selector",
                        self.category_selector,
                        state="attached",
                        timeout=30_000,
                    )
                ],
                "playwright_include_page": False,
            },
        )

    def parse_start_page(self, response):
        """
        Extract depth-zero links, preserve their groups,
        and schedule all unique parent pages.
        """

        page_title = response.css(
            "title::text"
        ).get(default="").strip()

        extracted_at = datetime.now(
            timezone.utc
        ).isoformat(timespec="seconds")

        # Save cleaned HTML of the root page.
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

        # Find both matching UL elements.
        list_elements = response.css(
            self.category_selector
        )

        for list_element in list_elements:

            class_names = set(
                (
                    list_element.attrib.get("class")
                    or ""
                ).split()
            )

            group_name = (
                SUPPLIER_GROUP
                if SUPPLIER_LIST_CLASS in class_names
                else CATEGORY_GROUP
            )

            for link in list_element.css("a[href]"):

                href = (
                    link.attrib.get("href") or ""
                ).strip()

                if not self._is_valid_href(href):
                    continue

                absolute_url = urldefrag(
                    response.urljoin(href)
                ).url

                if not self._is_internal_url(
                    absolute_url
                ):
                    continue

                # Deduplicate separately in each group.
                if absolute_url in seen_urls[group_name]:
                    continue

                seen_urls[group_name].add(
                    absolute_url
                )

                link_text = self._extract_link_text(
                    link
                )

                grouped_links[group_name].append(
                    {
                        "url": absolute_url,
                        "link_text": link_text,
                    }
                )

        total_links = sum(
            len(links)
            for links in grouped_links.values()
        )

        # Preserve the original depth-zero JSON.
        yield CategorySummaryItem(
            {
                "source_url": response.url,
                "source_title": page_title,
                "depth": 0,
                "total_links": total_links,
                "extracted_at": extracted_at,
                CATEGORY_GROUP: grouped_links[CATEGORY_GROUP],
                SUPPLIER_GROUP: grouped_links[SUPPLIER_GROUP],
            }
        )

        self.logger.info(
            "Depth zero completed: %d links found "
            "(%d categories, %d suppliers)",
            total_links,
            len(grouped_links[CATEGORY_GROUP]),
            len(grouped_links[SUPPLIER_GROUP]),
        )

        # Preserve root metadata for depth-one JSON.
        self._depth_one_root_source_url = response.url
        self._depth_one_root_source_title = page_title

        # Build unique parent URLs and preserve all their contexts.
        parent_contexts = {}

        for group_name, parent_links in grouped_links.items():

            for parent_link in parent_links:

                parent_url = parent_link["url"]

                context = {
                    "parent_link_text": parent_link["link_text"],
                    "parent_group": group_name,
                }

                contexts = parent_contexts.setdefault(
                    parent_url,
                    [],
                )

                # Preserve different parent relationships.
                if context not in contexts:
                    contexts.append(context)

        # Optional test limit. Zero means all parent URLs.
        if self.max_parent_pages:
            parent_contexts = dict(
                list(parent_contexts.items())[
                    :self.max_parent_pages
                ]
            )

        self._depth_one_expected_parent_pages = len(
            parent_contexts
        )

        self.logger.info(
            "Starting depth-one crawl: %d unique parent pages",
            self._depth_one_expected_parent_pages,
        )

        # If there are no parent URLs, generate an empty summary.
        if not parent_contexts:
            summary = self._build_depth_one_summary()

            if summary is not None:
                yield summary

            return

        # Schedule each unique parent URL only once.
        for parent_url, contexts in parent_contexts.items():

            yield scrapy.Request(
                url=parent_url,
                callback=self.parse_parent_page,
                errback=self.errback_parent_page,
                cb_kwargs={
                    "parent_url": parent_url,
                    "parent_contexts": contexts,
                },
                meta={
                    "playwright": True,
                    "playwright_page_goto_kwargs": {
                    "wait_until": "domcontentloaded",
                    },
                    "playwright_page_methods": [
                        PageMethod(
                            "wait_for_selector",
                            self.depth_one_selector,
                            state="attached",
                            timeout=40_000,
                        )
                    ],
                    "playwright_include_page": False,
                    "download_timeout": 60,
                    "max_retry_times": 2,
                },
            )

    def parse_parent_page(
        self,
        response,
        parent_url,
        parent_contexts,
    ):
        """
        Extract child links from section.col
        and associate every child with its parent context.
        """

        sections = response.css(
            self.depth_one_selector
        )

        if not sections:

            self.logger.warning(
                "No matching section found: %s",
                parent_url,
            )

            summary = self._mark_parent_complete(
                parent_url,
                successful=False,
            )

            if summary is not None:
                yield summary

            return

        seen_child_urls = set()
        page_relationships = 0

        for section in sections:

            for link in section.css("a[href]"):

                href = (
                    link.attrib.get("href") or ""
                ).strip()

                if not self._is_valid_href(href):
                    continue

                absolute_url = urldefrag(
                    response.urljoin(href)
                ).url

                if not self._is_internal_url(
                    absolute_url
                ):
                    continue

                # Ignore links pointing back to the parent itself.
                if absolute_url == urldefrag(response.url).url:
                    continue

                # Avoid duplicate child URLs within one parent page.
                if absolute_url in seen_child_urls:
                    continue

                seen_child_urls.add(
                    absolute_url
                )

                link_text = self._extract_link_text(
                    link
                )

                # Create one relationship record for every parent context.
                for context in parent_contexts:

                    self._depth_one_records.append(
                        {
                            "url": absolute_url,
                            "text_link": link_text,

                            "parent_url": parent_url,
                            "parent_link_text": (
                                context["parent_link_text"]
                            ),
                            "parent_group": (
                                context["parent_group"]
                            ),
                        }
                    )

                    page_relationships += 1

        self.logger.info(
            "Parent page completed: %s | %d link relationships",
            parent_url,
            page_relationships,
        )

        summary = self._mark_parent_complete(
            parent_url,
            successful=True,
        )

        if summary is not None:
            yield summary

    def _mark_parent_complete(
        self,
        parent_url,
        successful,
    ):
        """Track parent completion and emit the summary once."""

        if (
            parent_url
            in self._depth_one_completed_parent_urls
        ):
            return None

        self._depth_one_completed_parent_urls.add(
            parent_url
        )

        if successful:
            self._depth_one_successful_parent_pages += 1
        else:
            self._depth_one_failed_parent_pages += 1

        completed = len(
            self._depth_one_completed_parent_urls
        )

        expected = (
            self._depth_one_expected_parent_pages
        )

        self.logger.info(
            "Parent progress: %d/%d",
            completed,
            expected,
        )

        if completed >= expected:
            return self._build_depth_one_summary()

        return None

    def _build_depth_one_summary(self):
        """Build one aggregated depth-one JSON object."""

        if self._depth_one_summary_emitted:
            return None

        self._depth_one_summary_emitted = True

        # Count unique child URLs, regardless of their parent.
        unique_child_urls = {
            record["url"]
            for record in self._depth_one_records
        }

        total_links = len(unique_child_urls)

        extracted_at = datetime.now(
            timezone.utc
        ).isoformat(timespec="seconds")

        self.logger.info(
            "Depth-one crawl finished: "
            "%d parent pages | "
            "%d successful | "
            "%d failed | "
            "%d unique child URLs | "
            "%d parent-child relationships",
            self._depth_one_expected_parent_pages,
            self._depth_one_successful_parent_pages,
            self._depth_one_failed_parent_pages,
            total_links,
            len(self._depth_one_records),
        )

        return DepthOneSummaryItem(
            {
                "source_url": self._depth_one_root_source_url,
                "source_title": self._depth_one_root_source_title,

                "depth": 1,

                "total_parent_pages": (
                    self._depth_one_expected_parent_pages
                ),

                "successful_parent_pages": (
                    self._depth_one_successful_parent_pages
                ),

                "failed_parent_pages": (
                    self._depth_one_failed_parent_pages
                ),

                "total_links": total_links,

                "extracted_at": extracted_at,

                # Relationship records retain their parent information.
                "links": self._depth_one_records,
            }
        )

    def errback_parent_page(self, failure):
        """Handle a parent page that failed after retries."""

        request = failure.request

        parent_url = request.cb_kwargs["parent_url"]

        self.logger.error(
            "Parent page failed: %s | Error: %s",
            parent_url,
            failure.value,
        )

        summary = self._mark_parent_complete(
            parent_url,
            successful=False,
        )

        if summary is not None:
            yield summary

    def errback_start_page(self, failure):
        """Handle a failure while loading the root page."""

        self.logger.error(
            "Failed to process start page: %s",
            failure.value,
        )