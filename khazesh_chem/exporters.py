"""Custom Scrapy feed exporters."""

from typing import Any

from scrapy.exporters import JsonItemExporter


class JsonObjectItemExporter(JsonItemExporter):
    """Export exactly one Scrapy item as a JSON object, without array brackets.

    Scrapy's built-in ``json`` exporter writes a JSON array. The depth-0
    category spider produces one summary item, so this exporter writes that
    item directly as the root JSON object while retaining FEEDS integration.
    """

    def __init__(self, file, **kwargs: Any):
        super().__init__(file, **kwargs)
        self._has_exported_item = False

    def start_exporting(self) -> None:
        """Do not write the opening array bracket used by JsonItemExporter."""

    def export_item(self, item: Any) -> None:
        if self._has_exported_item:
            raise ValueError(
                "JsonObjectItemExporter accepts exactly one item per feed."
            )

        item_data = dict(self.get_serialized_fields(item))
        encoded_data = self.encoder.encode(item_data).encode(self.encoding or "utf-8")
        self.file.write(encoded_data)
        self._has_exported_item = True

    def finish_exporting(self) -> None:
        """Finish the root JSON object with a newline, not a closing bracket."""
        if self._has_exported_item:
            self.file.write(b"\n")
