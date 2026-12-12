"""Archive the rendered HTML used by the formulation parser."""

import hashlib
from pathlib import Path


def archive_rendered_html(
    html_content: str,
    source_url: str,
    output_dir: Path,
    run_id: str,
) -> str:
    """Write unmodified rendered HTML and return an output-relative path."""
    url_hash = hashlib.sha256(source_url.encode("utf-8")).hexdigest()[:20]
    relative_path = Path("raw_html") / run_id / f"{url_hash}.html"
    absolute_path = output_dir / relative_path
    absolute_path.parent.mkdir(parents=True, exist_ok=True)
    absolute_path.write_text(html_content, encoding="utf-8")
    return relative_path.as_posix()
