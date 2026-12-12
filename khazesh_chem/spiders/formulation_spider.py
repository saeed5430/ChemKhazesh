"""Depth-two spider: read the latest depth-one JSON and extract formulations."""

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import time

import scrapy

from khazesh_chem.input_loader import load_depth_one_input, resolve_input_file
from khazesh_chem.items import DepthTwoSummaryItem
from khazesh_chem.models.formulation import (
    FormulationRecord,
    ParentContext,
    SourceInfo,
)
from khazesh_chem.parsers.formulation_parser import PARSER_VERSION, parse_formulation_html
from khazesh_chem.storage.raw_html import archive_rendered_html


class FormulationSpider(scrapy.Spider):
    """Crawl unique formulation URLs while preserving every parent context."""

    name = "formulation_spider"

    # This profile applies only to formulation_spider. The category spider
    # keeps the project's original conservative settings.
    # Four tabs share one Chrome process/context to keep memory bounded.
    custom_settings = {
        "CONCURRENT_REQUESTS": 4,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 4,
        "DOWNLOAD_DELAY": 1.0,
        "DOWNLOAD_TIMEOUT": 90,
        "PLAYWRIGHT_MAX_CONTEXTS": 1,
        "PLAYWRIGHT_MAX_PAGES_PER_CONTEXT": 4,
        "PLAYWRIGHT_ABORT_REQUEST": (
            "khazesh_chem.playwright_policy.should_abort_request"
        ),
    }

    def __init__(
        self,
        input_file: str | None = None,
        max_pages: str | int | None = None,
        max_retries: str | int = 2,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.input_file = input_file
        self.max_pages = self._parse_non_negative_int(max_pages, "max_pages", default=0)
        self.max_retries = self._parse_non_negative_int(max_retries, "max_retries", default=2)

        self.output_dir: Path | None = None
        self.input_metadata: dict = {}
        self.input_issues: list[dict] = []
        self.targets: list[dict] = []
        self.results: list[dict] = []
        self.completed_urls: set[str] = set()
        self.expected_pages = 0
        self.summary_emitted = False
        self.started_at: datetime | None = None
        self.started_monotonic: float | None = None
        self.run_id = ""
        self.resolved_input_path: Path | None = None
        self.run_limited = False

    @staticmethod
    def _parse_non_negative_int(value, name: str, default: int) -> int:
        if value in (None, ""):
            return default
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} باید عدد صحیح باشد.") from exc
        if parsed < 0:
            raise ValueError(f"{name} نمی‌تواند منفی باشد.")
        return parsed

    @classmethod
    def from_crawler(cls, crawler, *args, **kwargs):
        spider = super().from_crawler(crawler, *args, **kwargs)
        spider.output_dir = Path(crawler.settings.get("OUTPUT_DIR")).resolve()
        return spider

    def _build_playwright_meta(self) -> dict:
        """Use system Chrome and let the callback wait for page content.

        Do not use ``playwright_page_methods`` here: scrapy-playwright 0.0.48
        waits for the default ``load`` state after running each PageMethod.
        This site can keep external resources pending after the formulation
        content is already available. The callback therefore waits directly
        for a meaningful DOM selector on the Playwright-owned event loop.
        """
        return {
            "playwright": True,
            "playwright_page_goto_kwargs": {
                "wait_until": "commit",
                "timeout": 60_000,
            },
            "playwright_include_page": True,
            "download_timeout": 90,
            "max_retry_times": 0,
            "handle_httpstatus_all": True,
        }

    async def _run_on_playwright_loop(self, page, coroutine):
        """Run Playwright operations on the event loop that owns the page.

        On Windows, scrapy-playwright uses a separate ProactorEventLoop while
        Scrapy callbacks run on Twisted's SelectorEventLoop.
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

    async def _prepare_rendered_response(self, response):
        """Wait for formulation content, capture rendered HTML, and close page."""
        page = response.meta.get("playwright_page")
        if page is None:
            raise RuntimeError(
                f"Playwright page is unavailable for {response.url}"
            )

        async def capture_page():
            try:
                await page.wait_for_selector(
                    "h1.sans, .formulation-method",
                    state="attached",
                    timeout=45_000,
                )
                return await page.content()
            finally:
                if not page.is_closed():
                    await page.close()

        rendered_html = await self._run_on_playwright_loop(
            page,
            capture_page(),
        )
        return response.replace(
            body=rendered_html.encode("utf-8"),
            encoding="utf-8",
        )

    async def _close_request_page(self, request):
        """Close an included page after an HTTP or download failure."""
        page = request.meta.get("playwright_page")
        if page is None:
            return

        async def close_page():
            if not page.is_closed():
                await page.close()

        try:
            await self._run_on_playwright_loop(page, close_page())
        except Exception as exc:
            self.logger.debug(
                "Could not close Playwright page for %s: %s",
                request.url,
                exc,
            )

    async def start(self):
        chrome_path = self.settings.get("CHROME_EXECUTABLE_PATH")
        if not chrome_path or not Path(chrome_path).is_file():
            raise RuntimeError(
                "Google Chrome پیدا نشد. مقدار CHROME_EXECUTABLE_PATH را در settings یا Environment مشخص کنید. "
                "این پروژه به‌صورت خودکار از Playwright Chromium استفاده نمی‌کند."
            )
        self.logger.info("Using system Google Chrome: %s", chrome_path)

        concurrency = self.settings.getint("CONCURRENT_REQUESTS")
        per_domain = self.settings.getint("CONCURRENT_REQUESTS_PER_DOMAIN")
        playwright_pages = self.settings.getint(
            "PLAYWRIGHT_MAX_PAGES_PER_CONTEXT"
        )
        download_delay = self.settings.getfloat("DOWNLOAD_DELAY")

        self.logger.info(
            "Parallel profile | concurrency=%d | per_domain=%d | "
            "playwright_pages_per_context=%d | contexts=%d | "
            "download_delay=%.2fs | blocked_resources=image,font,media",
            concurrency,
            per_domain,
            playwright_pages,
            self.settings.getint("PLAYWRIGHT_MAX_CONTEXTS"),
            download_delay,
        )
        if playwright_pages < concurrency:
            self.logger.warning(
                "PLAYWRIGHT_MAX_PAGES_PER_CONTEXT (%d) is lower than "
                "CONCURRENT_REQUESTS (%d); Playwright page capacity may throttle the crawl.",
                playwright_pages,
                concurrency,
            )

        if self.output_dir is None:
            raise RuntimeError("OUTPUT_DIR در تنظیمات Scrapy پیکربندی نشده است.")

        self.started_at = datetime.now(timezone.utc)
        self.started_monotonic = time.monotonic()
        self.run_id = self.started_at.strftime("%Y-%m-%dT%H-%M-%S+00-00")

        self.resolved_input_path = resolve_input_file(self.input_file, self.output_dir)
        self.input_metadata, loaded_targets, self.input_issues = load_depth_one_input(
            self.resolved_input_path
        )

        self.targets = loaded_targets
        self.run_limited = bool(self.max_pages and len(self.targets) > self.max_pages)
        if self.run_limited:
            self.input_issues.append({
                "code": "TEST_PAGE_LIMIT_APPLIED",
                "message": f"اجرای آزمایشی محدود به {self.max_pages} URL شد.",
                "selected_pages": self.max_pages,
                "available_unique_urls": len(self.targets),
            })
            self.targets = self.targets[:self.max_pages]

        self.expected_pages = len(self.targets)

        self.logger.info(
            "Depth-two crawl initialized | input=%s | relationships=%d | unique_urls=%d | scheduled=%d",
            self.resolved_input_path.name,
            self.input_metadata.get("input_relationship_count", 0),
            self.input_metadata.get("unique_urls_in_input", 0),
            self.expected_pages,
        )

        if not self.targets:
            yield self._build_summary_item()
            return

        for target in self.targets:
            yield scrapy.Request(
                url=target["url"],
                callback=self.parse_formulation,
                errback=self.errback_formulation,
                cb_kwargs={"target": target},
                meta=self._build_playwright_meta(),
            )

    async def parse_formulation(self, response, target):
        requested_url = target["url"]

        # HTTP error pages do not need a formulation selector; release their
        # Playwright page immediately. Successful pages wait only for the
        # meaningful content selector, not for the browser's full-load event.
        if 200 <= response.status < 300:
            try:
                response = await self._prepare_rendered_response(response)
            except Exception as exc:
                retry_times = response.meta.get("formulation_retry_times", 0)
                if retry_times < self.max_retries:
                    retry_meta = self._build_playwright_meta()
                    retry_meta["formulation_retry_times"] = retry_times + 1
                    self.logger.warning(
                        "Retrying formulation after content-selector/render wait "
                        "failure (%d/%d): %s | %s",
                        retry_times + 1,
                        self.max_retries,
                        requested_url,
                        exc,
                    )
                    yield response.request.replace(
                        meta=retry_meta,
                        dont_filter=True,
                    )
                    return

                scraped_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                self.logger.error(
                    "Formulation content was not ready after retries: %s | %s",
                    requested_url,
                    exc,
                )
                record = self._build_failed_record(
                    target=target,
                    scraped_at=scraped_at,
                    http_status=response.status,
                    error_code="CONTENT_SELECTOR_WAIT_FAILED",
                    error_message=f"{type(exc).__name__}: {exc}",
                    final_url=response.url,
                )
                for item in self._complete_target(requested_url, record):
                    yield item
                return
        else:
            await self._close_request_page(response.request)

        scraped_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        raw_html_path = None
        archive_warning = None

        if response.status in {408, 425, 429} or response.status >= 500:
            retry_times = response.meta.get("formulation_retry_times", 0)
            if retry_times < self.max_retries:
                retry_meta = self._build_playwright_meta()
                retry_meta["formulation_retry_times"] = retry_times + 1
                retry_request = response.request.replace(
                    meta=retry_meta,
                    dont_filter=True,
                )
                self.logger.warning(
                    "Retrying formulation page after HTTP %d (%d/%d): %s",
                    response.status,
                    retry_times + 1,
                    self.max_retries,
                    requested_url,
                )
                yield retry_request
                return

        if response.status < 200 or response.status >= 300:
            failed_html_path = None
            failed_html_hash = None
            if response.text:
                failed_html_hash = hashlib.sha256(response.text.encode("utf-8")).hexdigest()
                try:
                    failed_html_path = archive_rendered_html(
                        html_content=response.text,
                        source_url=requested_url,
                        output_dir=self.output_dir,
                        run_id=self.run_id,
                    )
                except OSError:
                    self.logger.exception("Could not archive HTTP error HTML for %s", requested_url)

            record = self._build_failed_record(
                target=target,
                scraped_at=scraped_at,
                http_status=response.status,
                error_code="HTTP_STATUS_ERROR",
                error_message=f"سرور با HTTP {response.status} پاسخ داد.",
                final_url=response.url,
                raw_html_path=failed_html_path,
                html_sha256=failed_html_hash,
            )
            for item in self._complete_target(requested_url, record):
                yield item
            return

        html_sha256 = None
        try:
            html_sha256 = hashlib.sha256(response.text.encode("utf-8")).hexdigest()
            try:
                raw_html_path = archive_rendered_html(
                    html_content=response.text,
                    source_url=requested_url,
                    output_dir=self.output_dir,
                    run_id=self.run_id,
                )
            except OSError as exc:
                archive_warning = {
                    "code": "RAW_HTML_ARCHIVE_FAILED",
                    "message": f"ذخیره HTML خام ناموفق بود: {exc}",
                    "severity": "warning",
                    "field": "source.raw_html_path",
                    "value": None,
                }
                self.logger.exception("Could not archive rendered HTML for %s", requested_url)

            parsed_data = parse_formulation_html(response.text, requested_url)
            if archive_warning:
                parsed_data["quality"]["warnings"].append(archive_warning)

            source_data = self._build_source_info(
                target=target,
                requested_url=requested_url,
                final_url=response.url,
                http_status=response.status,
                scraped_at=scraped_at,
                raw_html_path=raw_html_path,
                html_sha256=html_sha256,
            )
            record = FormulationRecord(
                source=source_data,
                **parsed_data,
            ).model_dump(mode="json")

        except (ValueError, TypeError) as exc:
            self.logger.exception("Parser could not process %s", requested_url)
            record = self._build_failed_record(
                target=target,
                scraped_at=scraped_at,
                http_status=response.status,
                error_code="PARSER_INPUT_ERROR",
                error_message=f"{type(exc).__name__}: {exc}",
                final_url=response.url,
                raw_html_path=raw_html_path,
                html_sha256=html_sha256,
            )
        except Exception as exc:
            # Keep failures observable while allowing the remaining 2,100 URLs to continue.
            self.logger.exception("Unexpected extraction error for %s", requested_url)
            record = self._build_failed_record(
                target=target,
                scraped_at=scraped_at,
                http_status=response.status,
                error_code="UNEXPECTED_PARSER_ERROR",
                error_message=f"{type(exc).__name__}: {exc}",
                final_url=response.url,
                raw_html_path=raw_html_path,
                html_sha256=html_sha256,
            )

        for item in self._complete_target(requested_url, record):
            yield item

    async def errback_formulation(self, failure):
        request = failure.request
        await self._close_request_page(request)
        retry_times = request.meta.get("formulation_retry_times", 0)

        if retry_times < self.max_retries:
            retry_meta = self._build_playwright_meta()
            retry_meta["formulation_retry_times"] = retry_times + 1
            retry_request = request.replace(meta=retry_meta, dont_filter=True)
            self.logger.warning(
                "Retrying formulation page (%d/%d): %s | %s",
                retry_times + 1,
                self.max_retries,
                request.url,
                failure.value,
            )
            yield retry_request
            return

        target = request.cb_kwargs["target"]
        scraped_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.logger.error(
            "Formulation page failed after retries: %s | %s",
            request.url,
            failure.value,
        )

        record = self._build_failed_record(
            target=target,
            scraped_at=scraped_at,
            http_status=None,
            error_code="REQUEST_FAILED",
            error_message=f"{type(failure.value).__name__}: {failure.value}",
            final_url=None,
        )
        for item in self._complete_target(request.url, record):
            yield item

    def _build_source_info(
        self,
        target: dict,
        requested_url: str,
        final_url: str | None,
        http_status: int | None,
        scraped_at: str,
        raw_html_path: str | None,
        html_sha256: str | None,
    ) -> dict:
        parents = target.get("parent_contexts") or []
        parent_contexts = [ParentContext.model_validate(item) for item in parents]
        # Prefer a category parent for the scalar parent fields when the URL
        # was discovered from both category and supplier listings.
        primary_parent = next(
            (item for item in parents if item.get("category_name")),
            parents[0] if parents else {},
        )
        parent_urls = list(dict.fromkeys(
            item.get("parent_url") for item in parents if item.get("parent_url")
        ))
        categories = list(dict.fromkeys(
            item.get("category_name") for item in parents if item.get("category_name")
        ))

        return SourceInfo(
            url=requested_url,
            final_url=final_url,
            depth=2,
            http_status=http_status,
            scraped_at=scraped_at,
            parser_version=PARSER_VERSION,
            raw_html_path=raw_html_path,
            html_sha256=html_sha256,
            formulation_link_text=target.get("text_link"),
            formulation_link_texts=target.get("link_texts", []),
            parent_url=primary_parent.get("parent_url"),
            parent_category=primary_parent.get("category_name"),
            parent_group=primary_parent.get("parent_group"),
            parent_urls=parent_urls,
            categories=categories,
            parent_contexts=parent_contexts,
        )

    def _build_failed_record(
        self,
        target: dict,
        scraped_at: str,
        http_status: int | None,
        error_code: str,
        error_message: str,
        final_url: str | None,
        raw_html_path: str | None = None,
        html_sha256: str | None = None,
    ) -> dict:
        source = self._build_source_info(
            target=target,
            requested_url=target["url"],
            final_url=final_url,
            http_status=http_status,
            scraped_at=scraped_at,
            raw_html_path=raw_html_path,
            html_sha256=html_sha256,
        )
        record = FormulationRecord(
            source=source,
            extraction_status="failed",
            quality={
                "warnings": [],
                "errors": [{
                    "code": error_code,
                    "message": error_message,
                    "severity": "error",
                    "field": None,
                    "value": None,
                }],
            },
        )
        return record.model_dump(mode="json")

    def _complete_target(self, requested_url: str, record: dict):
        if requested_url in self.completed_urls:
            self.logger.warning("Ignoring duplicate completion for %s", requested_url)
            return

        self.completed_urls.add(requested_url)
        self.results.append(record)
        status = record["extraction_status"]

        self.logger.info(
            "Formulation processed [%s] %d/%d | %s | phases=%d",
            status,
            len(self.completed_urls),
            self.expected_pages,
            requested_url,
            len(record.get("phases", [])),
        )

        if len(self.completed_urls) >= self.expected_pages and not self.summary_emitted:
            yield self._build_summary_item()

    def _build_performance_metadata(self) -> dict:
        """Record effective concurrency and Playwright resource statistics."""
        stats = self.crawler.stats.get_stats()
        return {
            "scrapy_concurrency": self.settings.getint("CONCURRENT_REQUESTS"),
            "scrapy_concurrency_per_domain": self.settings.getint(
                "CONCURRENT_REQUESTS_PER_DOMAIN"
            ),
            "download_delay_seconds": self.settings.getfloat("DOWNLOAD_DELAY"),
            "playwright_max_contexts": self.settings.getint(
                "PLAYWRIGHT_MAX_CONTEXTS"
            ),
            "playwright_max_pages_per_context": self.settings.getint(
                "PLAYWRIGHT_MAX_PAGES_PER_CONTEXT"
            ),
            "blocked_resource_types": ["image", "font", "media"],
            "max_observed_playwright_pages": int(
                stats.get("playwright/page_count/max_concurrent", 0)
            ),
            "aborted_asset_requests": int(
                stats.get("playwright/request_count/aborted", 0)
            ),
            "playwright_browser_requests": int(
                stats.get("playwright/request_count", 0)
            ),
        }

    def _build_summary_item(self) -> DepthTwoSummaryItem:
        if self.summary_emitted:
            raise RuntimeError("Depth-two summary has already been emitted.")
        self.summary_emitted = True

        completed_at = datetime.now(timezone.utc)
        started_at = self.started_at or completed_at
        duration = (
            max(0.0, time.monotonic() - self.started_monotonic)
            if self.started_monotonic is not None
            else 0.0
        )

        successful = sum(item["extraction_status"] == "success" for item in self.results)
        partial = sum(item["extraction_status"] == "partial" for item in self.results)
        failed = sum(item["extraction_status"] == "failed" for item in self.results)
        http_success = sum(
            200 <= (item["source"].get("http_status") or 0) < 300
            for item in self.results
        )
        http_errors = sum(
            item["source"].get("http_status") is not None
            and not 200 <= item["source"]["http_status"] < 300
            for item in self.results
        )
        request_failures = sum(
            any(issue.get("code") == "REQUEST_FAILED" for issue in item.get("quality", {}).get("errors", []))
            for item in self.results
        )
        parser_failures = sum(
            any(issue.get("code") in {"PARSER_INPUT_ERROR", "UNEXPECTED_PARSER_ERROR"}
                for issue in item.get("quality", {}).get("errors", []))
            for item in self.results
        )
        pages_with_warnings = sum(
            bool(item.get("quality", {}).get("warnings")) for item in self.results
        )
        pages_with_errors = sum(
            bool(item.get("quality", {}).get("errors")) for item in self.results
        )
        total_phases = sum(len(item.get("phases", [])) for item in self.results)
        total_ingredients = sum(
            len(phase.get("ingredients", []))
            for item in self.results
            for phase in item.get("phases", [])
        )
        pages_without_phases = sum(not item.get("phases") for item in self.results)
        partial_ingredient_rows = sum(
            ingredient.get("row_status") == "partial"
            for item in self.results
            for phase in item.get("phases", [])
            for ingredient in phase.get("ingredients", [])
        )
        empty_ingredient_placeholders = sum(
            ingredient.get("row_status") == "empty_placeholder"
            for item in self.results
            for phase in item.get("phases", [])
            for ingredient in phase.get("ingredients", [])
        )
        structurally_incomplete_phases = sum(
            phase.get("phase_status") == "structurally_incomplete"
            for item in self.results
            for phase in item.get("phases", [])
        )
        total = self.expected_pages

        metadata = {
            "run_id": self.run_id,
            "depth": 2,
            "input_depth": self.input_metadata.get("input_depth"),
            "input_file": self.resolved_input_path.name if self.resolved_input_path else None,
            "source_url": self.input_metadata.get("source_url"),
            "source_title": self.input_metadata.get("source_title"),
            "input_extracted_at": self.input_metadata.get("input_extracted_at"),
            "started_at": started_at.isoformat(timespec="seconds"),
            "completed_at": completed_at.isoformat(timespec="seconds"),
            "duration_seconds": round(duration, 3),
            "input_relationship_count": self.input_metadata.get("input_relationship_count", 0),
            "input_reported_total_links": self.input_metadata.get("input_reported_total_links"),
            "unique_urls_in_input": self.input_metadata.get("unique_urls_in_input", 0),
            "duplicate_urls_collapsed": self.input_metadata.get("duplicate_urls_collapsed", 0),
            "scheduled_pages": total,
            "total_pages": total,
            "completed_pages": len(self.results),
            "successful_pages": successful,
            "partial_pages": partial,
            "failed_pages": failed,
            "http_success_pages": http_success,
            "http_error_pages": http_errors,
            "request_failed_pages": request_failures,
            "parser_failed_pages": parser_failures,
            "pages_with_warnings": pages_with_warnings,
            "pages_with_errors": pages_with_errors,
            "total_phases": total_phases,
            "total_ingredients": total_ingredients,
            "pages_without_phases": pages_without_phases,
            "partial_ingredient_rows": partial_ingredient_rows,
            "empty_ingredient_placeholders": empty_ingredient_placeholders,
            "structurally_incomplete_phases": structurally_incomplete_phases,
            "complete_extraction_rate_percent": round((successful / total) * 100, 2) if total else 0.0,
            "http_success_rate_percent": round((http_success / total) * 100, 2) if total else 0.0,
            "test_limit_applied": self.run_limited,
            "parser_version": PARSER_VERSION,
            "performance": self._build_performance_metadata(),
        }

        performance = metadata["performance"]
        self.logger.info(
            "Depth-two crawl finished | total=%d | success=%d | partial=%d | "
            "failed=%d | duration=%.2fs | max_parallel_pages=%d | "
            "aborted_asset_requests=%d",
            total,
            successful,
            partial,
            failed,
            duration,
            performance["max_observed_playwright_pages"],
            performance["aborted_asset_requests"],
        )

        return DepthTwoSummaryItem(
            metadata=metadata,
            formulations=self.results,
            input_issues=self.input_issues,
        )
