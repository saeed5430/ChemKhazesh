"""Scrapy settings for the Khazesh Chem project."""

import os
import platform
import shutil
from pathlib import Path

from khazesh_chem.items import (
    CategorySummaryItem,
    DepthOneSummaryItem,
    DepthTwoSummaryItem,
    PageContentItem,
)


# ============================================================
# Project paths
# ============================================================

BOT_NAME = "khazesh_chem"

SPIDER_MODULES = ["khazesh_chem.spiders"]
NEWSPIDER_MODULE = "khazesh_chem.spiders"

BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = BASE_DIR / "output"


# ============================================================
# Start URL and selectors
# ============================================================

START_URL = os.getenv(
    "CRAWL_START_URL",
    "https://www.personalcaremagazine.com/formulations",
)

CATEGORY_SELECTOR = os.getenv(
    "CATEGORY_SELECTOR",
    "ul.list-unstyled",
)

DEPTH_ONE_SELECTOR = os.getenv(
    "DEPTH_ONE_SELECTOR",
    "div.col",
)


# ============================================================
# System Chrome detection
# ============================================================

def _existing_file(candidates):
    """Return the first existing executable file."""

    for candidate in candidates:

        if not candidate:
            continue

        path = Path(candidate).expanduser()

        if path.is_file():
            return str(path.resolve())

    return None


def _find_system_chrome():
    """Find Google Chrome without falling back to bundled Chromium."""

    override = os.getenv("CHROME_EXECUTABLE_PATH")

    if override:
        return _existing_file([override])

    system = platform.system()

    if system == "Windows":

        candidates = [
            shutil.which("chrome"),

            Path(
                os.getenv("PROGRAMFILES", r"C:\Program Files")
            ) / "Google/Chrome/Application/chrome.exe",

            Path(
                os.getenv("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
            ) / "Google/Chrome/Application/chrome.exe",

            Path(
                os.getenv("LOCALAPPDATA", "")
            ) / "Google/Chrome/Application/chrome.exe",
        ]

    elif system == "Darwin":

        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",

            str(
                Path.home()
                / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
            ),
        ]

    else:

        candidates = [
            shutil.which("google-chrome"),
            shutil.which("google-chrome-stable"),

            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/opt/google/chrome/chrome",
        ]

    return _existing_file(candidates)


CHROME_EXECUTABLE_PATH = _find_system_chrome()


# ============================================================
# Scrapy core settings
# ============================================================

ROBOTSTXT_OBEY = True

CONCURRENT_REQUESTS = 1
DOWNLOAD_DELAY = 2
DOWNLOAD_TIMEOUT = 60

RETRY_ENABLED = True
RETRY_TIMES = 2

LOG_LEVEL = "INFO"

FEED_EXPORT_ENCODING = "utf-8"
FEED_EXPORT_INDENT = 2


# ============================================================
# Scrapy-Playwright integration
# ============================================================

TWISTED_REACTOR = (
    "twisted.internet.asyncioreactor.AsyncioSelectorReactor"
)

DOWNLOAD_HANDLERS = {
    "http": (
        "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler"
    ),
    "https": (
        "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler"
    ),
}

# Playwright engine type.
# Chrome is Chromium-based, so this remains "chromium".
PLAYWRIGHT_BROWSER_TYPE = "chromium"

PLAYWRIGHT_LAUNCH_OPTIONS = {
    "headless": True,
    "timeout": 60_000,
}

# Explicitly use the operating system's Chrome executable.
if CHROME_EXECUTABLE_PATH:

    PLAYWRIGHT_LAUNCH_OPTIONS["executable_path"] = (
        CHROME_EXECUTABLE_PATH
    )

PLAYWRIGHT_DEFAULT_NAVIGATION_TIMEOUT = 30_000

PLAYWRIGHT_MAX_CONTEXTS = 1
PLAYWRIGHT_MAX_PAGES_PER_CONTEXT = 1


# ============================================================
# Item pipelines
# ============================================================

ITEM_PIPELINES = {
    "khazesh_chem.pipelines.ItemValidationPipeline": 300,
}


# ============================================================
# Feed exporters
# ============================================================

FEED_EXPORTERS = {
    "json_object": (
        "khazesh_chem.exporters.JsonObjectItemExporter"
    ),
}


# ============================================================
# Output feeds
# ============================================================

FEEDS = {

    # --------------------------------------------------------
    # Depth zero: Category and supplier links
    # --------------------------------------------------------

    str(
        OUTPUT_DIR / "%(name)s_categories_%(time)s.json"
    ): {
        "format": "json_object",
        "encoding": "utf-8",
        "indent": 2,
        "store_empty": False,
        "overwrite": True,
        "item_classes": [
            CategorySummaryItem
        ],
    },

    # --------------------------------------------------------
    # Root page: Cleaned HTML snapshot
    # --------------------------------------------------------

    str(
        OUTPUT_DIR / "%(name)s_page_%(time)s.json"
    ): {
        "format": "json",
        "encoding": "utf-8",
        "indent": 2,
        "store_empty": False,
        "overwrite": True,
        "item_classes": [
            PageContentItem
        ],
    },

    # --------------------------------------------------------
    # Depth one: Links extracted from parent pages
    # --------------------------------------------------------

    str(
        OUTPUT_DIR / "%(name)s_depth_1_%(time)s.json"
    ): {
        "format": "json_object",
        "encoding": "utf-8",
        "indent": 2,
        "store_empty": False,
        "overwrite": True,
        "item_classes": [
            DepthOneSummaryItem
        ],
    },

    # --------------------------------------------------------
    # Depth two: Extracted formulation details
    # --------------------------------------------------------

    str(
        OUTPUT_DIR / "%(name)s_depth_2_%(time)s.json"
    ): {
        "format": "json_object",
        "encoding": "utf-8",
        "indent": 2,
        "store_empty": False,
        "overwrite": True,
        "item_classes": [
            DepthTwoSummaryItem
        ],
    },

}
