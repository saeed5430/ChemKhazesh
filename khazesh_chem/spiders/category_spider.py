
"""Scrapy spider for depth-zero and depth-one crawling."""

import asyncio
from datetime import datetime, timezone
from urllib.parse import urldefrag, urlparse

import scrapy

from khazesh_chem.cleaning import clean_html
from khazesh_chem.items import (
    CategorySummaryItem,
    DepthOneSummaryItem,
    PageContentItem,
)


CATEGORY_GROUP = "Formulations By Category"
SUPPLIER_GROUP = "Formulations By Supplier"

SUPPLIER_LIST_CLASS = "formulation-company-list"
PAGINATION_SELECTOR = "ul.pagination"

# Selectors are intentionally defined here, not loaded from settings.py.
CATEGORY_SELECTOR = "ul.list-unstyled"
DEPTH_ONE_SELECTORS = ("div.col", "section.col")
SELECTOR_WAIT_TIMEOUT_MS = 40_000


class CategorySpider(scrapy.Spider):
    name = "category_spider"

    custom_settings = {
        "CONCURRENT_REQUESTS": 1,
        "PLAYWRIGHT_MAX_PAGES_PER_CONTEXT": 1,
    }

    def __init__(
        self,
        start_url=None,
        max_parent_pages=None,
        **kwargs,
    ):
        super().__init__(**kwargs)

        self.start_url = start_url
        self.category_selector = CATEGORY_SELECTOR
        self.depth_one_selectors = DEPTH_ONE_SELECTORS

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

        # Prevent duplicate parent-child relationships.
        self._depth_one_seen_relationships = set()

        # Number of unique parent URLs scheduled.
        self._depth_one_expected_parent_pages = 0

        # Parent URLs whose complete crawling has finished.
        self._depth_one_completed_parent_urls = set()

        self._depth_one_successful_parent_pages = 0
        self._depth_one_failed_parent_pages = 0

        self._depth_one_summary_emitted = False

        # Track the main page and pagination pages of each parent.
        self._depth_one_parent_states = {}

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

    def _build_playwright_meta(self):
        """Build Playwright metadata without page methods.

        scrapy-playwright waits for the page's default ``load`` state after
        every PageMethod. This website may never reach that state, even when
        DOMContentLoaded and the required content are already available.
        Selector waiting is therefore performed in the async callbacks.
        """

        return {
            "playwright": True,
            "playwright_page_goto_kwargs": {
                # Navigate as soon as response headers arrive. The callback
                # waits for the real content selector explicitly.
                "wait_until": "commit",
                # The site's occasional slow responses exceeded Playwright's
                # default 30-second navigation timeout.
                "timeout": 60_000,
            },
            "playwright_include_page": True,
            # Keep Scrapy's download timeout above Playwright's navigation
            # timeout. Download failures are retried explicitly in errbacks.
            "download_timeout": 90,
            "max_retry_times": 0,
        }

    async def _run_on_playwright_loop(self, page, coroutine):
        """Run a Page coroutine on the event loop that owns the Page.

        On Windows, scrapy-playwright runs Playwright in a dedicated
        ProactorEventLoop thread, while Scrapy callbacks run on Twisted's
        SelectorEventLoop. Awaiting Page methods directly in a callback
        therefore causes the "Future attached to a different loop" error.
        """

        page_loop = getattr(page, "_loop", None)

        if page_loop is None:
            page_loop = getattr(
                getattr(page, "_impl_obj", None),
                "_loop",
                None,
            )

        if page_loop is None:
            coroutine.close()
            raise RuntimeError(
                "Could not identify the event loop that owns the Playwright page."
            )

        current_loop = asyncio.get_running_loop()

        if page_loop is current_loop:
            return await coroutine

        concurrent_future = asyncio.run_coroutine_threadsafe(
            coroutine,
            page_loop,
        )

        return await asyncio.wrap_future(concurrent_future)

    async def _prepare_rendered_response(
        self,
        response,
        selector,
        page_label,
    ):
        """Wait for the requested content and capture rendered HTML.

        All Playwright operations, including page.close(), execute on the
        Playwright-owned event loop. If selector is None, try div.col first
        and then section.col; timeout only if neither appears.
        """

        page = response.meta.get("playwright_page")

        if page is None:
            raise RuntimeError(
                f"Playwright page is unavailable for {page_label}: {response.url}"
            )

        async def capture_page():
            try:
                selected_selector = selector

                if selector is None:
                    combined_selector = ", ".join(
                        self.depth_one_selectors
                    )

                    await page.wait_for_selector(
                        combined_selector,
                        state="attached",
                        timeout=SELECTOR_WAIT_TIMEOUT_MS,
                    )

                    # Respect the required preference: div.col first, then
                    # section.col. Both are checked after either has appeared.
                    for candidate in self.depth_one_selectors:
                        if await page.locator(candidate).count() > 0:
                            selected_selector = candidate
                            break

                    if selected_selector is None:
                        raise TimeoutError(
                            "Neither div.col nor section.col was found."
                        )

                else:
                    await page.wait_for_selector(
                        selected_selector,
                        state="attached",
                        timeout=SELECTOR_WAIT_TIMEOUT_MS,
                    )

                rendered_html = await page.content()
                return rendered_html, selected_selector

            finally:
                if not page.is_closed():
                    await page.close()

        rendered_html, selected_selector = await self._run_on_playwright_loop(
            page,
            capture_page(),
        )

        self.logger.info(
            "Required selector is ready: %s | selector=%s | %s",
            page_label,
            selected_selector,
            response.url,
        )

        rendered_response = response.replace(
            body=rendered_html.encode("utf-8"),
            encoding="utf-8",
        )

        return rendered_response, selected_selector

    async def _close_request_page(self, request):
        """Close an included Playwright page after a failed download."""

        page = request.meta.get("playwright_page")

        if page is None:
            return

        async def close_page():
            if not page.is_closed():
                await page.close()

        try:
            await self._run_on_playwright_loop(
                page,
                close_page(),
            )
        except Exception as exc:
            self.logger.debug(
                "Could not close failed Playwright page for %s: %s",
                request.url,
                exc,
            )

    def _retry_request_after_callback_error(
        self,
        response,
        error,
        page_label,
    ):
        """Retry selector/rendering failures with clean Playwright metadata."""

        retry_times = response.meta.get("render_retry_times", 0)

        if retry_times >= 2:
            return None

        retry_meta = self._build_playwright_meta()
        retry_meta["render_retry_times"] = retry_times + 1

        retry_request = response.request.replace(
            meta=retry_meta,
            dont_filter=True,
        )

        self.logger.warning(
            "Retrying %s after render/selector failure (%d/2): %s | %s",
            page_label,
            retry_times + 1,
            response.url,
            error,
        )

        return retry_request

    def _retry_failed_download(
        self,
        request,
        error,
        page_label,
    ):
        """Retry navigation/download failures before marking a page failed.

        scrapy-playwright navigation timeouts are not consistently handled by
        Scrapy's RetryMiddleware. Retrying here keeps the parent's pending-page
        counter unchanged until the request finally succeeds or exhausts the
        explicit retry limit.
        """

        retry_times = request.meta.get("download_retry_times", 0)
        retry_limit = 2

        if retry_times >= retry_limit:
            return None

        retry_meta = self._build_playwright_meta()
        retry_meta["download_retry_times"] = retry_times + 1

        retry_request = request.replace(
            meta=retry_meta,
            dont_filter=True,
        )

        self.logger.warning(
            "Retrying %s after navigation/download failure (%d/%d): %s | %s",
            page_label,
            retry_times + 1,
            retry_limit,
            request.url,
            error,
        )

        return retry_request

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
            meta=self._build_playwright_meta(),
        )

    async def parse_start_page(self, response):
        """Wait for the root selector and parse the rendered page."""

        try:
            rendered_response, _ = await self._prepare_rendered_response(
                response,
                self.category_selector,
                "start page",
            )
        except Exception as exc:
            retry_request = self._retry_request_after_callback_error(
                response,
                exc,
                "start page",
            )

            if retry_request is not None:
                yield retry_request
            else:
                self.logger.error(
                    "Failed to render start page after retries: %s | %s",
                    response.url,
                    exc,
                )
            return

        for result in self._parse_start_page_content(rendered_response):
            yield result

    def _parse_start_page_content(self, response):
        """Extract depth-zero links from an already-rendered response."""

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

        self._depth_one_root_source_url = response.url
        self._depth_one_root_source_title = page_title

        # Build unique parent URLs and preserve their contexts.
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
        self.logger.info(
            "Selected depth-one parent URLs: %s",
            list(parent_contexts.keys()),
        )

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
                meta=self._build_playwright_meta(),
            )

    def _extract_pagination_urls(self, response):
        """Extract page URLs from every pagination list on the page.

        For each ``ul.pagination``, the first and last direct ``li``
        elements are navigation controls and are ignored. Every remaining
        ``li`` is considered a page item; items without an anchor (for
        example, the currently active page) are naturally skipped.
        """

        pagination_urls = []
        seen_urls = set()
        current_url = urldefrag(response.url).url

        pagination_lists = response.css(PAGINATION_SELECTOR)

        self.logger.debug(
            "Pagination containers found on %s: %d",
            response.url,
            len(pagination_lists),
        )

        for pagination_list in pagination_lists:
            # Use direct children so nested lists do not affect first/last.
            items = pagination_list.xpath("./li")

            if len(items) <= 2:
                continue

            # Ignore the first and last li of THIS pagination list.
            for item in items[1:-1]:
                href = (
                    item.xpath(".//a[@href]/@href").get() or ""
                ).strip()

                if not self._is_valid_href(href):
                    continue

                # The site's pagination uses relative query URLs such as
                # ?pageNumber=2. urljoin preserves the path and adds the query.
                absolute_url = urldefrag(
                    response.urljoin(href)
                ).url

                if not self._is_internal_url(absolute_url):
                    continue

                if absolute_url == current_url:
                    continue

                if absolute_url in seen_urls:
                    continue

                seen_urls.add(absolute_url)
                pagination_urls.append(absolute_url)

        self.logger.debug(
            "Pagination URLs extracted from %s: %s",
            response.url,
            pagination_urls,
        )

        return pagination_urls

    def _extract_child_links(
        self,
        response,
        parent_url,
        parent_contexts,
        sections,
    ):
        """Extract child links and preserve parent relationships."""

        page_relationships = 0

        for section in sections:

            # Pagination anchors are navigation controls, not formulation
            # links. Exclude anchors located inside any ul.pagination.
            useful_links = section.xpath(
                './/a[@href and not(ancestor::ul['
                'contains(concat(" ", normalize-space(@class), " "), '
                '" pagination ")])]'
            )

            for link in useful_links:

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

                if absolute_url == urldefrag(response.url).url:
                    continue

                link_text = self._extract_link_text(
                    link
                )

                for context in parent_contexts:

                    relationship_key = (
                        absolute_url,
                        parent_url,
                        context["parent_link_text"],
                        context["parent_group"],
                    )

                    # Avoid duplicate relationships across pagination pages.
                    if relationship_key in self._depth_one_seen_relationships:
                        continue

                    self._depth_one_seen_relationships.add(
                        relationship_key
                    )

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

        return page_relationships

    async def parse_parent_page(
        self,
        response,
        parent_url,
        parent_contexts,
    ):
        """Wait for the parent content and pass it to the sync parser."""

        try:
            rendered_response, selected_selector = await self._prepare_rendered_response(
                response,
                None,
                "parent page",
            )
        except Exception as exc:
            retry_request = self._retry_request_after_callback_error(
                response,
                exc,
                "parent page",
            )

            if retry_request is not None:
                yield retry_request
            else:
                self.logger.error(
                    "Parent page did not become ready after retries: %s | %s",
                    parent_url,
                    exc,
                )
                summary = self._mark_parent_complete(
                    parent_url,
                    successful=False,
                )
                if summary is not None:
                    yield summary
            return

        for result in self._parse_parent_page_content(
            rendered_response,
            parent_url,
            parent_contexts,
            selected_selector,
        ):
            yield result

    def _parse_parent_page_content(
        self,
        response,
        parent_url,
        parent_contexts,
        selected_selector,
    ):
        """Process a rendered parent page and schedule pagination pages."""

        sections = response.css(
            selected_selector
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

        # Initialize parent page tracking.
        self._depth_one_parent_states[parent_url] = {
            "pending_pages": 1,
            "successful_pages": 0,
            "failed_pages": 0,
        }

        # Extract links from the main parent page.
        main_relationships = self._extract_child_links(
            response,
            parent_url,
            parent_contexts,
            sections,
        )

        self.logger.info(
            "Main parent page completed: %s | %d link relationships",
            parent_url,
            main_relationships,
        )

        # Discover pagination URLs.
        pagination_urls = self._extract_pagination_urls(
            response
        )

        self.logger.info(
            "Pagination discovered: %s | %d pages | URLs: %s",
            parent_url,
            len(pagination_urls),
            pagination_urls,
        )

        pagination_requests = []

        for pagination_url in pagination_urls:

            pagination_requests.append(
                scrapy.Request(
                    url=pagination_url,
                    callback=self.parse_pagination_page,
                    errback=self.errback_pagination_page,
                    cb_kwargs={
                        "parent_url": parent_url,
                        "parent_contexts": parent_contexts,
                        "pagination_url": pagination_url,
                    },
                    meta=self._build_playwright_meta(),
                    # Pagination URLs are deduplicated explicitly above.
                    # Do not let Scrapy silently filter one and leave the
                    # parent's pending_pages counter waiting forever.
                    dont_filter=True,
                )
            )

        # Register all pagination requests before marking
        # the main page as completed.
        self._depth_one_parent_states[parent_url][
            "pending_pages"
        ] += len(pagination_requests)

        # Mark the main parent page as successfully processed.
        summary = self._mark_parent_page_finished(
            parent_url,
            successful=True,
        )

        if summary is not None:
            yield summary

        # Schedule pagination pages.
        for request in pagination_requests:
            yield request

    async def parse_pagination_page(
        self,
        response,
        parent_url,
        parent_contexts,
        pagination_url,
    ):
        """Wait for pagination content and pass it to the sync parser."""

        try:
            rendered_response, selected_selector = await self._prepare_rendered_response(
                response,
                None,
                "pagination page",
            )
        except Exception as exc:
            retry_request = self._retry_request_after_callback_error(
                response,
                exc,
                "pagination page",
            )

            if retry_request is not None:
                yield retry_request
            else:
                self.logger.error(
                    "Pagination page did not become ready after retries: %s | %s",
                    pagination_url,
                    exc,
                )
                summary = self._mark_parent_page_finished(
                    parent_url,
                    successful=False,
                )
                if summary is not None:
                    yield summary
            return

        for result in self._parse_pagination_page_content(
            rendered_response,
            parent_url,
            parent_contexts,
            pagination_url,
            selected_selector,
        ):
            yield result

    def _parse_pagination_page_content(
        self,
        response,
        parent_url,
        parent_contexts,
        pagination_url,
        selected_selector,
    ):
        """Extract child links from an already-rendered pagination page."""

        sections = response.css(
            selected_selector
        )

        if not sections:

            self.logger.warning(
                "No matching section found on pagination page: %s",
                pagination_url,
            )

            summary = self._mark_parent_page_finished(
                parent_url,
                successful=False,
            )

            if summary is not None:
                yield summary

            return

        relationships = self._extract_child_links(
            response,
            parent_url,
            parent_contexts,
            sections,
        )

        self.logger.info(
            "Pagination page opened and processed: %s | "
            "Response URL: %s | Parent: %s | %d new relationships",
            pagination_url,
            response.url,
            parent_url,
            relationships,
        )

        summary = self._mark_parent_page_finished(
            parent_url,
            successful=True,
        )

        if summary is not None:
            yield summary

    def _mark_parent_page_finished(
        self,
        parent_url,
        successful,
    ):
        """
        Mark one page of a parent as completed.

        A parent is completed only when its main page
        and all discovered pagination pages have finished.
        """

        state = self._depth_one_parent_states.get(
            parent_url
        )

        if state is None:
            return None

        if successful:
            state["successful_pages"] += 1
        else:
            state["failed_pages"] += 1

        state["pending_pages"] -= 1

        if state["pending_pages"] > 0:
            return None

        parent_successful = (
            state["successful_pages"] > 0
        )

        self.logger.info(
            "All parent pages processed: %s | "
            "%d successful pages | %d failed pages",
            parent_url,
            state["successful_pages"],
            state["failed_pages"],
        )

        del self._depth_one_parent_states[parent_url]

        return self._mark_parent_complete(
            parent_url,
            successful=parent_successful,
        )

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
                "links": self._depth_one_records,
            }
        )

    async def errback_pagination_page(self, failure):
        """Retry a failed pagination navigation before marking it failed."""

        request = failure.request
        await self._close_request_page(request)

        retry_request = self._retry_failed_download(
            request,
            failure.value,
            "pagination page",
        )

        if retry_request is not None:
            yield retry_request
            return

        parent_url = request.cb_kwargs["parent_url"]
        pagination_url = request.cb_kwargs["pagination_url"]

        self.logger.error(
            "Pagination page failed after retries: %s | "
            "Parent: %s | Error: %s",
            pagination_url,
            parent_url,
            failure.value,
        )

        summary = self._mark_parent_page_finished(
            parent_url,
            successful=False,
        )

        if summary is not None:
            yield summary

    async def errback_parent_page(self, failure):
        """Retry a failed parent navigation before marking it failed."""

        request = failure.request
        await self._close_request_page(request)

        retry_request = self._retry_failed_download(
            request,
            failure.value,
            "parent page",
        )

        if retry_request is not None:
            yield retry_request
            return

        parent_url = request.cb_kwargs["parent_url"]

        self.logger.error(
            "Parent page failed after retries: %s | Error: %s",
            parent_url,
            failure.value,
        )

        summary = self._mark_parent_complete(
            parent_url,
            successful=False,
        )

        if summary is not None:
            yield summary

    async def errback_start_page(self, failure):
        """Retry a failed root-page navigation before giving up."""

        request = failure.request
        await self._close_request_page(request)

        retry_request = self._retry_failed_download(
            request,
            failure.value,
            "start page",
        )

        if retry_request is not None:
            yield retry_request
            return

        self.logger.error(
            "Start page failed after retries: %s | Error: %s",
            request.url,
            failure.value,
        )
