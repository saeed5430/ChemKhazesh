"""Typed output models for depth-two formulation records."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TextValue(StrictModel):
    raw: str | None = None
    normalized: str | None = None
    present: bool = False


class IngredientCell(TextValue):
    state: Literal["present", "empty", "missing"] = "empty"


class VolumeValue(StrictModel):
    raw: str | None = None
    normalized: str | None = None
    decimal_value: str | None = None
    kind: Literal["numeric", "expression", "symbolic", "empty", "unparsed"] = "empty"
    state: Literal["present", "empty", "missing"] = "empty"


class SupplierInfo(StrictModel):
    name: TextValue = Field(default_factory=TextValue)
    source_href: str | None = None
    absolute_url: str | None = None


class ParentContext(StrictModel):
    parent_url: str | None = None
    parent_link_text: str | None = None
    parent_group: str | None = None
    category_name: str | None = None


class SourceInfo(StrictModel):
    url: str
    final_url: str | None = None
    depth: int = 2
    http_status: int | None = None
    scraped_at: str
    parser_version: str
    raw_html_path: str | None = None
    html_sha256: str | None = None
    formulation_link_text: str | None = None
    formulation_link_texts: list[str] = Field(default_factory=list)
    parent_url: str | None = None
    parent_category: str | None = None
    parent_group: str | None = None
    parent_urls: list[str] = Field(default_factory=list)
    categories: list[str] = Field(default_factory=list)
    parent_contexts: list[ParentContext] = Field(default_factory=list)


class UnmappedCell(StrictModel):
    position: int
    header: str | None = None
    raw: str | None = None
    normalized: str | None = None


class Ingredient(StrictModel):
    ingredient_order: int = Field(ge=1)
    product: IngredientCell = Field(default_factory=IngredientCell)
    inci_name: IngredientCell = Field(default_factory=IngredientCell)
    supplier: IngredientCell = Field(default_factory=IngredientCell)
    volume: VolumeValue = Field(default_factory=VolumeValue)
    extra_cells: list[UnmappedCell] = Field(default_factory=list)
    row_status: Literal["complete", "partial", "empty_placeholder"] = "partial"


class Phase(StrictModel):
    phase_order: int = Field(ge=1)
    phase_code: str | None = None
    column_headers: list[str] = Field(default_factory=list)
    ingredients: list[Ingredient] = Field(default_factory=list)
    unmapped_cells: list[UnmappedCell] = Field(default_factory=list)
    phase_status: Literal["complete", "empty", "structurally_incomplete"] = "complete"


class QualityIssue(StrictModel):
    code: str
    message: str
    severity: Literal["info", "warning", "error"] = "warning"
    field: str | None = None
    value: str | None = None


class QualityReport(StrictModel):
    warnings: list[QualityIssue] = Field(default_factory=list)
    errors: list[QualityIssue] = Field(default_factory=list)


class FormulationRecord(StrictModel):
    source: SourceInfo
    title: TextValue = Field(default_factory=TextValue)
    supplier: SupplierInfo = Field(default_factory=SupplierInfo)
    introduction: TextValue = Field(default_factory=TextValue)
    phases: list[Phase] = Field(default_factory=list)
    preparation: TextValue = Field(default_factory=TextValue)
    notes: TextValue = Field(default_factory=TextValue)
    disclaimer: TextValue = Field(default_factory=TextValue)
    extraction_status: Literal["success", "partial", "failed"]
    quality: QualityReport = Field(default_factory=QualityReport)
