# Khazesh Chem — Scrapy + scrapy-playwright

A standard Scrapy project scaffold. Step 1 renders one starting page with the
**Google Chrome browser installed on the operating system**, waits for the
category-list selector, saves a cleaned HTML snapshot, and exports unique
internal links found inside that selector.

> Important: the spider does not follow the extracted links. The second and
> third crawl stages will be added to this same spider in later steps.

## Project layout

```text
khazesh_chem_project/
├── scrapy.cfg
├── requirements.txt
├── README.md
├── output/
└── khazesh_chem/
    ├── __init__.py
    ├── cleaning.py
    ├── items.py
    ├── middlewares.py
    ├── pipelines.py
    ├── settings.py
    └── spiders/
        ├── __init__.py
        └── category_spider.py
```

## 1. Create the environment (Windows PowerShell)

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

The project deliberately does **not** run `playwright install chromium`.
`playwright` is installed as a Python dependency, but its downloaded Chromium
browser is not used.

## 2. Configure Google Chrome

The settings module searches common Google Chrome installation locations on
Windows, Linux, and macOS. Because a previous environment check did not find a
Chrome command on PATH, verify the executable path explicitly if auto-detection
returns no result.

PowerShell example:

```powershell
$env:CHROME_EXECUTABLE_PATH = "C:\Program Files\Google\Chrome\Application\chrome.exe"
```

Common Windows alternatives:

```text
C:\Program Files (x86)\Google\Chrome\Application\chrome.exe
%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe
```

To verify the path:

```powershell
Test-Path $env:CHROME_EXECUTABLE_PATH
```

The spider stops with an explicit error when Chrome cannot be found. It will
never silently fall back to Playwright's bundled Chromium.

## 3. Configure the start URL and category selector

Defaults are configured in `khazesh_chem/settings.py`:

- Start URL: `https://www.personalcaremagazine.com/formulations`
- Category selector: `ul.list-unstyled`

Override them without editing source code:

```powershell
$env:CRAWL_START_URL = "https://www.personalcaremagazine.com/formulations"
$env:CATEGORY_SELECTOR = "ul.list-unstyled"
```

Or pass arguments directly to the spider:

```powershell
scrapy crawl category_spider `
  -a start_url="https://www.personalcaremagazine.com/formulations" `
  -a category_selector="ul.list-unstyled"
```

The selector must match the list containing the links to collect. For example,
`ul.list-unstyled` means a `ul` element whose class includes `list-unstyled`.

## 4. Run the spider

Run commands from the directory containing `scrapy.cfg`:

```powershell
scrapy list
scrapy crawl category_spider
```

## 5. Output files

Scrapy's built-in `FEEDS` exporter writes two separate timestamped JSON files
inside `output/`:

```text
output/category_spider_categories_<timestamp>.json
output/category_spider_page_<timestamp>.json
```

The category feed contains one record per unique internal URL, including the
link text, source page, and depth metadata. The page feed contains the cleaned
HTML snapshot of the starting page.

- `depth: 0` — the starting page.
- `depth: 1` — links discovered on that starting page.
- No depth-1 request is scheduled in this step.

## Design notes

- `items.py`: typed Scrapy item definitions.
- `pipelines.py`: minimal validation before export.
- `middlewares.py`: extension point; no custom middleware is registered yet.
- `cleaning.py`: conservative cleanup of the saved HTML only. Link extraction
  runs against the original rendered response so removing headers/footers does
  not accidentally remove category links.
- `settings.py`: Scrapy settings, Chrome detection, Playwright integration, and
  feed exports.
- `spiders/category_spider.py`: Step 1 crawl logic.

Scrapy-Playwright integration follows its documented download-handler and
asyncio-reactor configuration. On Windows, scrapy-playwright manages the
Playwright event loop in a separate thread. See the official
[scrapy-playwright setup guide](https://scrapy-playwright.readthedocs.io/en/latest/setup.html)
and [Scrapy feed exports documentation](https://docs.scrapy.org/en/2.19/topics/feed-exports.html).
