"""Load the newest depth-one JSON export and prepare unique depth-two targets."""

import json
import re
from pathlib import Path
from urllib.parse import urldefrag, urlparse


FILENAME_PREFIX = "category_spider_depth_1_"
TIMESTAMP_RE = re.compile(
    r"(?P<stamp>\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}[+-]\d{2}-\d{2})"
)
CATEGORY_GROUP = "Formulations By Category"


def _filename_timestamp(path: Path) -> float | None:
    match = TIMESTAMP_RE.search(path.name)
    if not match:
        return None

    stamp = match.group("stamp")
    date_part, time_part = stamp.split("T", 1)
    sign_index = max(time_part.find("+"), time_part.find("-"))
    if sign_index < 0:
        return None

    clock = time_part[:sign_index].replace("-", ":")
    offset = time_part[sign_index:]
    offset_sign = offset[0]
    offset_hours, offset_minutes = offset[1:].split("-", 1)
    normalized = f"{date_part}T{clock}{offset_sign}{offset_hours}:{offset_minutes}"

    from datetime import datetime
    try:
        return datetime.fromisoformat(normalized).timestamp()
    except ValueError:
        return None


def find_latest_depth_one_file(output_dir: Path) -> Path:
    """Choose the newest matching input by its embedded timestamp."""
    candidates = [
        path for path in output_dir.glob(f"{FILENAME_PREFIX}*.json")
        if path.is_file()
    ]
    if not candidates:
        raise FileNotFoundError(
            f"هیچ فایل {FILENAME_PREFIX}*.json در پوشه {output_dir} پیدا نشد."
        )

    timestamped_candidates = [
        (path, _filename_timestamp(path))
        for path in candidates
    ]
    timestamped_candidates = [
        (path, timestamp)
        for path, timestamp in timestamped_candidates
        if timestamp is not None
    ]

    if timestamped_candidates:
        return max(timestamped_candidates, key=lambda item: item[1])[0]

    # Older/custom filenames without an embedded timestamp use filesystem time.
    return max(candidates, key=lambda path: path.stat().st_mtime)


def resolve_input_file(input_file: str | None, output_dir: Path) -> Path:
    if not input_file:
        return find_latest_depth_one_file(output_dir)

    candidate = Path(input_file).expanduser()
    if not candidate.is_absolute() and not candidate.exists():
        candidate = output_dir / candidate

    if not candidate.is_file():
        raise FileNotFoundError(f"فایل ورودی پیدا نشد: {candidate}")
    return candidate.resolve()


def _valid_http_url(value: str) -> bool:
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _optional_string(value) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if value is None:
        return None
    return str(value)


def load_depth_one_input(input_path: Path) -> tuple[dict, list[dict], list[dict]]:
    """Load, validate, and deduplicate URL records while retaining parents."""
    try:
        with input_path.open("r", encoding="utf-8-sig") as file:
            payload = json.load(file)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"JSON ورودی معتبر نیست: {input_path} | خط {exc.lineno}, ستون {exc.colno}: {exc.msg}"
        ) from exc

    if not isinstance(payload, dict):
        raise ValueError("ساختار ریشه فایل depth-one باید یک JSON Object باشد.")

    depth = payload.get("depth")
    if depth is not None and depth != 1:
        raise ValueError(f"فایل ورودی باید depth=1 داشته باشد؛ مقدار فعلی: {depth!r}")

    links = payload.get("links")
    if not isinstance(links, list):
        raise ValueError("فیلد links در فایل ورودی وجود ندارد یا از نوع Array نیست.")

    targets_by_url: dict[str, dict] = {}
    input_issues = []

    for index, link in enumerate(links):
        if not isinstance(link, dict):
            input_issues.append({
                "code": "INVALID_INPUT_LINK_RECORD",
                "record_index": index,
                "message": "رکورد links باید یک JSON Object باشد.",
            })
            continue

        raw_url = link.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            input_issues.append({
                "code": "MISSING_INPUT_URL",
                "record_index": index,
                "message": "فیلد url خالی یا نامعتبر است.",
            })
            continue

        normalized_url = urldefrag(raw_url.strip()).url
        if not _valid_http_url(normalized_url):
            input_issues.append({
                "code": "INVALID_INPUT_URL",
                "record_index": index,
                "value": raw_url,
                "message": "URL باید یک آدرس مطلق HTTP یا HTTPS باشد.",
            })
            continue

        parent_group = _optional_string(link.get("parent_group"))
        parent_link_text = _optional_string(link.get("parent_link_text"))
        link_text = _optional_string(link.get("text_link") or link.get("link_text"))
        target = targets_by_url.setdefault(normalized_url, {
            "url": normalized_url,
            "text_link": link_text,
            "link_texts": [],
            "parent_contexts": [],
        })
        if link_text and link_text not in target["link_texts"]:
            target["link_texts"].append(link_text)

        context = {
            "parent_url": _optional_string(link.get("parent_url")),
            "parent_link_text": parent_link_text,
            "parent_group": parent_group,
            "category_name": (
                parent_link_text
                if parent_group == CATEGORY_GROUP
                else None
            ),
        }

        context_key = (
            context["parent_url"],
            context["parent_link_text"],
            context["parent_group"],
        )
        existing_keys = {
            (item["parent_url"], item["parent_link_text"], item["parent_group"])
            for item in target["parent_contexts"]
        }
        if context_key not in existing_keys:
            target["parent_contexts"].append(context)

        if not target.get("text_link"):
            target["text_link"] = link_text

    metadata = {
        "source_url": payload.get("source_url"),
        "source_title": payload.get("source_title"),
        "input_depth": depth,
        "input_extracted_at": payload.get("extracted_at"),
        "input_reported_total_links": payload.get("total_links"),
        "input_relationship_count": len(links),
        "unique_urls_in_input": len(targets_by_url),
        "duplicate_urls_collapsed": max(0, len(links) - len(targets_by_url) - len(input_issues)),
    }

    return metadata, list(targets_by_url.values()), input_issues
