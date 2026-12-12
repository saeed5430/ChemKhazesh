"""HTML parser for formulation detail pages.

The parser is deliberately independent of Scrapy and Playwright so archived
HTML can be reprocessed and the extraction logic can be unit-tested directly.
"""

from lxml import html as lxml_html
from lxml.etree import ParserError
from urllib.parse import urljoin

from khazesh_chem.normalization.text import normalize_block_text, normalize_text
from khazesh_chem.normalization.volume import parse_volume


EXPECTED_COLUMNS = ("product", "inci_name", "supplier", "volume")
HEADER_ALIASES = {
    "product": "product",
    "inci name": "inci_name",
    "inci": "inci_name",
    "supplier": "supplier",
    "volume": "volume",
}
PARSER_VERSION = "1.0.0"


def _has_class(element, class_name: str) -> bool:
    classes = (element.get("class") or "").split()
    return class_name in classes


def _class_xpath(class_name: str) -> str:
    return (
        "contains(concat(' ', normalize-space(@class), ' '), "
        f"' {class_name} ')"
    )


def _first_by_class(root, class_name: str):
    matches = root.xpath(f".//*[{_class_xpath(class_name)}]")
    return matches[0] if matches else None


def _all_by_class(root, class_name: str):
    return root.xpath(f".//*[{_class_xpath(class_name)}]")


def _raw_inline_text(element) -> str | None:
    if element is None:
        return None
    parts = [part for part in element.itertext() if part and part.strip()]
    if not parts:
        return ""
    return " ".join(parts)


def _raw_block_text(element) -> str | None:
    """Extract text while turning explicit <br> elements into line breaks."""
    if element is None:
        return None

    def walk(node, chunks):
        if node.text:
            chunks.append(node.text)
        for child in node:
            tag = child.tag.lower() if isinstance(child.tag, str) else ""
            if tag == "br":
                chunks.append("\n")
            else:
                walk(child, chunks)
            if child.tail:
                chunks.append(child.tail)

    chunks = []
    walk(element, chunks)
    return "".join(chunks)


def _make_text_value(element, preserve_line_breaks: bool = False) -> dict:
    if element is None:
        return {"raw": None, "normalized": None, "present": False}

    raw = _raw_block_text(element) if preserve_line_breaks else _raw_inline_text(element)
    normalizer = normalize_block_text if preserve_line_breaks else normalize_text
    normalized = normalizer(raw)
    return {"raw": raw, "normalized": normalized, "present": True}


def _make_content_value(container, preserve_line_breaks: bool = False) -> dict:
    """Extract paragraph content without including the section heading."""
    if container is None:
        return {"raw": None, "normalized": None, "present": False}

    paragraphs = container.xpath(".//p")
    if paragraphs:
        raw_parts = [_raw_block_text(paragraph) for paragraph in paragraphs]
        raw = "\n\n".join(part or "" for part in raw_parts)
    else:
        # Fallback for an equivalent section represented without <p>.
        cloned = lxml_html.fromstring(lxml_html.tostring(container, encoding="unicode"))
        for heading in cloned.xpath(".//h1 | .//h2 | .//h3 | .//h4 | .//h5 | .//h6"):
            parent = heading.getparent()
            if parent is not None:
                parent.remove(heading)
        raw = _raw_block_text(cloned)

    normalizer = normalize_block_text if preserve_line_breaks else normalize_text
    normalized = normalizer(raw)
    return {"raw": raw, "normalized": normalized, "present": True}


def _cell_value(cell) -> dict:
    if cell is None:
        return {"raw": None, "normalized": None, "present": False, "state": "missing"}

    raw = _raw_inline_text(cell)
    normalized = normalize_text(raw)
    state = "present" if normalized is not None else "empty"
    return {"raw": raw, "normalized": normalized, "present": True, "state": state}


def _volume_value(cell) -> dict:
    if cell is None:
        return {
            "raw": None,
            "normalized": None,
            "decimal_value": None,
            "kind": "empty",
            "state": "missing",
        }

    cell_data = _cell_value(cell)
    parsed = parse_volume(cell_data["raw"])
    parsed["state"] = cell_data["state"]
    return parsed


def _extract_header_labels(method) -> list[str]:
    heading_nodes = method.xpath(f".//*[{_class_xpath('method-heading')}]")
    labels = []
    for node in heading_nodes:
        labels.append(normalize_text(_raw_inline_text(node)) or "")
    return labels


def _column_mapping(headers: list[str], warnings: list[dict]) -> tuple[list[str | None], int]:
    if not headers:
        warnings.append({
            "code": "HEADER_MISSING_DEFAULT_ORDER_USED",
            "message": "هدر ستون‌ها پیدا نشد؛ ترتیب چهارستونه شناخته‌شده اعمال شد.",
            "severity": "warning",
            "field": "phases",
            "value": None,
        })
        return list(EXPECTED_COLUMNS), len(EXPECTED_COLUMNS)

    mapping = [HEADER_ALIASES.get((header or "").strip().lower()) for header in headers]
    recognized = [key for key in mapping if key is not None]

    if len(mapping) < len(EXPECTED_COLUMNS):
        warnings.append({
            "code": "INCOMPLETE_COLUMN_HEADERS_DEFAULT_ORDER_USED",
            "message": "تعداد عنوان‌های ستون کمتر از چهار مورد است؛ برای جلوگیری از جابه‌جایی، ترتیب چهارستونه شناخته‌شده استفاده شد.",
            "severity": "warning",
            "field": "phases.column_headers",
            "value": " | ".join(headers),
        })
        return list(EXPECTED_COLUMNS), len(EXPECTED_COLUMNS)

    if len(mapping) != len(EXPECTED_COLUMNS) or set(recognized) != set(EXPECTED_COLUMNS):
        warnings.append({
            "code": "UNEXPECTED_COLUMN_HEADERS",
            "message": "هدر ستون‌ها با چهار فیلد شناخته‌شده مطابقت کامل ندارد؛ مقادیر ناشناخته حفظ می‌شوند.",
            "severity": "warning",
            "field": "phases.column_headers",
            "value": " | ".join(headers),
        })

    return mapping, max(1, len(mapping))


def _parse_phase(
    phase_node,
    phase_order: int,
    column_mapping: list[str | None],
    column_labels: list[str],
    column_count: int,
) -> dict:
    phase_code_parts = phase_node.xpath("./div[1]//strong//text()")
    phase_code = normalize_text(" ".join(phase_code_parts))

    ingredient_containers = [
        node for node in phase_node.iterdescendants()
        if _has_class(node, "formulation-ingredients")
    ]
    container = ingredient_containers[0] if ingredient_containers else None
    if container is None:
        return {
            "phase_order": phase_order,
            "phase_code": phase_code,
            "column_headers": [],
            "ingredients": [],
            "unmapped_cells": [],
            "phase_status": "empty",
        }

    cells = [child for child in container if isinstance(child.tag, str)]
    if not cells:
        return {
            "phase_order": phase_order,
            "phase_code": phase_code,
            "column_headers": [],
            "ingredients": [],
            "unmapped_cells": [],
            "phase_status": "empty",
        }

    ingredients = []
    unmapped_cells = []
    complete_group_count = len(cells) // column_count
    remainder = len(cells) % column_count

    for group_index in range(complete_group_count):
        group = cells[group_index * column_count:(group_index + 1) * column_count]
        values = {
            "product": None,
            "inci_name": None,
            "supplier": None,
            "volume": None,
        }
        extra_cells = []

        for column_index, cell in enumerate(group):
            key = column_mapping[column_index] if column_index < len(column_mapping) else None
            header = column_labels[column_index] if column_index < len(column_labels) else None

            if key in EXPECTED_COLUMNS and values[key] is None:
                values[key] = cell
            else:
                raw = _raw_inline_text(cell)
                extra_cells.append({
                    "position": column_index + 1,
                    "header": header,
                    "raw": raw,
                    "normalized": normalize_text(raw),
                })

        ingredient = {
            "ingredient_order": group_index + 1,
            "product": _cell_value(values["product"]),
            "inci_name": _cell_value(values["inci_name"]),
            "supplier": _cell_value(values["supplier"]),
            "volume": _volume_value(values["volume"]),
            "extra_cells": extra_cells,
        }

        field_values = [
            ingredient["product"]["normalized"],
            ingredient["inci_name"]["normalized"],
            ingredient["supplier"]["normalized"],
            ingredient["volume"]["normalized"],
        ]
        if not any(field_values) and not extra_cells:
            ingredient["row_status"] = "empty_placeholder"
        elif all(field_values[index] is not None for index in range(4)):
            ingredient["row_status"] = "complete"
        else:
            ingredient["row_status"] = "partial"

        ingredients.append(ingredient)

    for orphan_index, cell in enumerate(cells[complete_group_count * column_count:], start=1):
        raw = _raw_inline_text(cell)
        unmapped_cells.append({
            "position": orphan_index,
            "header": None,
            "raw": raw,
            "normalized": normalize_text(raw),
        })

    phase_status = "structurally_incomplete" if remainder else ("complete" if ingredients else "empty")

    return {
        "phase_order": phase_order,
        "phase_code": phase_code,
        "column_headers": [],
        "ingredients": ingredients,
        "unmapped_cells": unmapped_cells,
        "phase_status": phase_status,
    }


def parse_formulation_html(markup: str, source_url: str) -> dict:
    """Parse one rendered formulation page into the agreed nested structure."""
    if not markup or not markup.strip():
        raise ValueError("Rendered HTML is empty.")

    try:
        document = lxml_html.document_fromstring(markup)
    except (ParserError, ValueError) as exc:
        raise ValueError(f"Could not parse rendered HTML: {exc}") from exc

    warnings = []
    errors = []

    title_node = document.xpath(f".//h1[{_class_xpath('sans')}]")
    title = _make_text_value(title_node[0] if title_node else None)
    if not title["normalized"]:
        warnings.append({
            "code": "MISSING_TITLE",
            "message": "عنوان فرمولاسیون از h1.sans استخراج نشد.",
            "severity": "warning",
            "field": "title",
            "value": None,
        })

    supplier_nodes = document.xpath(f".//a[{_class_xpath('formulation-company-name')}]")
    supplier_node = supplier_nodes[0] if supplier_nodes else None
    supplier_name = _make_text_value(supplier_node)
    supplier_href_raw = supplier_node.get("href") if supplier_node is not None else None
    supplier_absolute_url = urljoin(source_url, supplier_href_raw) if supplier_href_raw else None

    intro_node = _first_by_class(document, "formulation-intro")
    intro = _make_content_value(intro_node, preserve_line_breaks=True)

    method_nodes = _all_by_class(document, "formulation-method")
    phases = []
    column_headers = []

    if not method_nodes:
        warnings.append({
            "code": "MISSING_FORMULATION_METHOD",
            "message": "بخش formulation-method پیدا نشد.",
            "severity": "warning",
            "field": "phases",
            "value": None,
        })
    else:
        method = method_nodes[0]
        column_headers = _extract_header_labels(method)
        column_mapping, column_count = _column_mapping(column_headers, warnings)

        phase_candidates = [
            child for child in method
            if isinstance(child.tag, str) and _has_class(child, "phase")
        ]
        if not phase_candidates:
            phase_candidates = [node for node in method.iterdescendants() if _has_class(node, "phase")]

        real_phase_nodes = []
        for candidate in phase_candidates:
            if any(_has_class(descendant, "formulation-ingredients") for descendant in candidate.iterdescendants()):
                real_phase_nodes.append(candidate)

        if not real_phase_nodes:
            warnings.append({
                "code": "NO_PHASES_FOUND",
                "message": "هیچ Phase دارای formulation-ingredients پیدا نشد.",
                "severity": "warning",
                "field": "phases",
                "value": None,
            })

        for phase_index, phase_node in enumerate(real_phase_nodes, start=1):
            phase_data = _parse_phase(
                phase_node, phase_index, column_mapping, column_headers, column_count
            )
            phase_data["column_headers"] = column_headers

            if phase_data["phase_status"] == "empty":
                warnings.append({
                    "code": "PHASE_WITHOUT_INGREDIENTS",
                    "message": f"Phase شماره {phase_index} فاقد مواد اولیه قابل استخراج است.",
                    "severity": "warning",
                    "field": f"phases[{phase_index - 1}].ingredients",
                    "value": phase_data["phase_code"],
                })
            for ingredient_index, ingredient in enumerate(phase_data["ingredients"], start=1):
                if ingredient["row_status"] == "empty_placeholder":
                    warnings.append({
                        "code": "EMPTY_INGREDIENT_PLACEHOLDER",
                        "message": f"ردیف کاملاً خالی در Phase شماره {phase_index} حفظ شد.",
                        "severity": "warning",
                        "field": f"phases[{phase_index - 1}].ingredients[{ingredient_index - 1}]",
                        "value": None,
                    })
            if phase_data["phase_status"] == "structurally_incomplete":
                errors.append({
                    "code": "INCOMPLETE_INGREDIENT_CELL_GROUP",
                    "message": f"تعداد Cellهای Phase شماره {phase_index} مضرب تعداد ستون‌ها نیست.",
                    "severity": "error",
                    "field": f"phases[{phase_index - 1}].ingredients",
                    "value": str(len(phase_data["unmapped_cells"])),
                })
            phases.append(phase_data)

    preparation = _make_content_value(_first_by_class(document, "formulation-prep"), preserve_line_breaks=True)
    notes = _make_content_value(_first_by_class(document, "formulation-notes"), preserve_line_breaks=True)
    disclaimer = _make_content_value(_first_by_class(document, "disclaimer"), preserve_line_breaks=True)

    if not phases:
        status = "partial"
    elif not title["normalized"]:
        status = "partial"
    elif any(issue["severity"] == "error" for issue in warnings + errors):
        status = "partial"
    elif any(issue["code"] in {"MISSING_FORMULATION_METHOD", "NO_PHASES_FOUND", "PHASE_WITHOUT_INGREDIENTS", "EMPTY_INGREDIENT_PLACEHOLDER", "INCOMPLETE_COLUMN_HEADERS_DEFAULT_ORDER_USED"} for issue in warnings):
        status = "partial"
    else:
        status = "success"

    return {
        "title": title,
        "supplier": {
            "name": supplier_name,
            "source_href": supplier_href_raw,
            "absolute_url": supplier_absolute_url,
        },
        "introduction": intro,
        "phases": phases,
        "preparation": preparation,
        "notes": notes,
        "disclaimer": disclaimer,
        "extraction_status": status,
        "quality": {"warnings": warnings, "errors": errors},
    }
