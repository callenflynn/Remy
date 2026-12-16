"""Validated chart and table specifications for conversation artifacts.

The backend validates every chart payload before storage. Specifications are
bounded, numeric values must be finite, labels must match value arrays, and
strings cannot contain HTML, script, CSS, or URL payloads.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import Any

CHART_TYPES = frozenset({"line", "bar", "area", "scatter", "pie", "donut", "table"})
MAX_SERIES = 8
MAX_POINTS_PER_SERIES = 400
MAX_TOTAL_POINTS = 2000
MAX_TABLE_ROWS = 100
MAX_TABLE_COLUMNS = 12
MAX_TITLE_LENGTH = 160
MAX_LABEL_LENGTH = 120
MAX_ANNOTATIONS = 10
MAX_PAYLOAD_BYTES = 200_000

_THEME_KEYS = frozenset({"name", "accent", "grid", "text", "background", "series"})
_THEME_NAMES = frozenset({"default", "light", "dark"})
_THEME_TOKEN = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_TOP_KEYS = frozenset(
    {
        "chart_type",
        "title",
        "series",
        "labels",
        "x_axis_label",
        "y_axis_label",
        "legend",
        "theme",
        "annotations",
        "source",
    }
)
_TABLE_TOP_KEYS = frozenset({"chart_type", "title", "columns", "rows", "source"})


class ChartValidationError(ValueError):
    """Raised when a chart or table specification is unsafe or malformed."""


def _invalid(message: str) -> None:
    raise ChartValidationError(message)


def _safe_text(
    value: Any,
    field: str,
    *,
    max_length: int = MAX_LABEL_LENGTH,
    allow_empty: bool = False,
) -> str:
    if not isinstance(value, str):
        _invalid(f"Chart {field} must be a string.")
    cleaned = value.strip()
    if not cleaned and not allow_empty:
        _invalid(f"Chart {field} must not be empty.")
    if len(cleaned) > max_length:
        _invalid(f"Chart {field} exceeds {max_length} characters.")
    for character in cleaned:
        code = ord(character)
        if code < 32 and character != "\t":
            _invalid(f"Chart {field} contains control characters.")
        if character in "<>":
            _invalid(f"Chart {field} contains unsupported markup characters.")
    lowered = cleaned.lower()
    for token in ("javascript:", "vbscript:", "data:", "expression(", "url(", "://"):
        if token in lowered:
            _invalid(f"Chart {field} contains a dangerous value.")
    return cleaned


def _safe_number(value: Any, field: str) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _invalid(f"Chart {field} must contain only finite numbers.")
    numeric = float(value)
    if not math.isfinite(numeric) or abs(numeric) > 1e15:
        _invalid(f"Chart {field} must contain only finite numbers.")
    return value


def _validate_labels(value: Any, field: str) -> list[str]:
    if not isinstance(value, list):
        _invalid(f"Chart {field} must be a list.")
    if not 1 <= len(value) <= MAX_POINTS_PER_SERIES:
        _invalid(f"Chart {field} must contain 1 to {MAX_POINTS_PER_SERIES} labels.")
    return [
        _safe_text(item, field, max_length=MAX_LABEL_LENGTH) for item in value
    ]


def _validate_values(value: Any, field: str) -> list[float | int]:
    if not isinstance(value, list):
        _invalid(f"Chart {field} must be a list.")
    if not 1 <= len(value) <= MAX_POINTS_PER_SERIES:
        _invalid(f"Chart {field} must contain 1 to {MAX_POINTS_PER_SERIES} values.")
    return [_safe_number(item, field) for item in value]


def _validate_theme(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        _invalid("Chart theme must be an object.")
    unknown = set(value) - _THEME_KEYS
    if unknown:
        _invalid("Chart theme contains unsupported tokens.")
    normalized: dict[str, Any] = {}
    if "name" in value:
        name = value["name"]
        if not isinstance(name, str) or name not in _THEME_NAMES:
            _invalid("Chart theme name must be default, light, or dark.")
        normalized["name"] = name
    for key in ("accent", "grid", "text", "background"):
        if key in value:
            token = value[key]
            if not isinstance(token, str) or not _THEME_TOKEN.match(token):
                _invalid("Chart theme tokens must be simple token names.")
            normalized[key] = token
    if "series" in value:
        series_tokens = value["series"]
        if not isinstance(series_tokens, list) or len(series_tokens) > MAX_SERIES:
            _invalid("Chart theme series must be a short list of token names.")
        normalized_series: list[str] = []
        for token in series_tokens:
            if not isinstance(token, str) or not _THEME_TOKEN.match(token):
                _invalid("Chart theme tokens must be simple token names.")
            normalized_series.append(token)
        normalized["series"] = normalized_series
    return normalized


def _validate_annotations(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        _invalid("Chart annotations must be a list.")
    if len(value) > MAX_ANNOTATIONS:
        _invalid(f"Chart annotations cannot exceed {MAX_ANNOTATIONS} items.")
    normalized: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping):
            _invalid("Each chart annotation must be an object.")
        unknown = set(item) - {"label", "index", "series_index"}
        if unknown:
            _invalid("Chart annotation contains unsupported fields.")
        entry: dict[str, Any] = {"label": _safe_text(item.get("label"), "annotation label")}
        for key, maximum in (("index", MAX_POINTS_PER_SERIES), ("series_index", MAX_SERIES)):
            if key in item and item[key] is not None:
                bound = item[key]
                if isinstance(bound, bool) or not isinstance(bound, int):
                    _invalid("Chart annotation positions must be integers.")
                if not 0 <= bound < maximum:
                    _invalid("Chart annotation position is out of range.")
                entry[key] = bound
        normalized.append(entry)
    return normalized


def _validate_table_columns(value: Any) -> list[str]:
    if not isinstance(value, list):
        _invalid("Table columns must be a list.")
    if not 1 <= len(value) <= MAX_TABLE_COLUMNS:
        _invalid(f"Table must contain 1 to {MAX_TABLE_COLUMNS} columns.")
    columns = [_safe_text(item, "table column", max_length=80) for item in value]
    if len(set(columns)) != len(columns):
        _invalid("Table column names must be unique.")
    return columns


def _validate_table_cell(value: Any, field: str) -> str | float | int | bool | None:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return _safe_number(value, field)
    if isinstance(value, str):
        return _safe_text(value, field, max_length=160, allow_empty=True)
    _invalid("Table cells must be strings, finite numbers, booleans, or null.")


def validate_table_spec(payload: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        _invalid("Table payload must be an object.")
    unknown = set(payload) - {"columns", "rows"}
    if unknown:
        _invalid("Table payload contains unsupported fields.")
    columns = _validate_table_columns(payload.get("columns"))
    rows_raw = payload.get("rows", [])
    if not isinstance(rows_raw, list):
        _invalid("Table rows must be a list.")
    if len(rows_raw) > MAX_TABLE_ROWS:
        _invalid(f"Table cannot exceed {MAX_TABLE_ROWS} rows.")
    rows: list[list[str | float | int | bool | None]] = []
    for row in rows_raw:
        if not isinstance(row, list) or len(row) != len(columns):
            _invalid("Every table row must match the column count.")
        rows.append([_validate_table_cell(cell, "table cell") for cell in row])
    normalized = {"columns": columns, "rows": rows}
    _enforce_size(normalized)
    return normalized


def _enforce_size(payload: Mapping[str, Any]) -> None:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_PAYLOAD_BYTES:
        _invalid("Chart payload is too large.")


def validate_chart_spec(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        _invalid("Chart payload must be an object.")
    chart_type = payload.get("chart_type")
    if not isinstance(chart_type, str) or chart_type not in CHART_TYPES:
        _invalid("Chart type must be line, bar, area, scatter, pie, donut, or table.")

    if chart_type == "table":
        unknown = set(payload) - _TABLE_TOP_KEYS
        if unknown:
            _invalid("Chart payload contains unsupported fields.")
        table = validate_table_spec({"columns": payload.get("columns"), "rows": payload.get("rows")})
        normalized: dict[str, Any] = {
            "chart_type": "table",
            "title": (
                _safe_text(payload["title"], "title", max_length=MAX_TITLE_LENGTH)
                if "title" in payload
                else ""
            ),
            "columns": table["columns"],
            "rows": table["rows"],
        }
        if "source" in payload and payload["source"] is not None:
            normalized["source"] = _safe_text(payload["source"], "source", max_length=120)
        _enforce_size(normalized)
        return normalized

    unknown = set(payload) - _TOP_KEYS
    if unknown:
        _invalid("Chart payload contains unsupported fields.")

    top_labels: list[str] | None = None
    if "labels" in payload and payload["labels"] is not None:
        top_labels = _validate_labels(payload["labels"], "labels")

    normalized = {
        "chart_type": chart_type,
        "title": (
            _safe_text(payload["title"], "title", max_length=MAX_TITLE_LENGTH)
            if "title" in payload
            else ""
        ),
        "series": [],
        "legend": True,
    }
    if "legend" in payload:
        if not isinstance(payload["legend"], bool):
            _invalid("Chart legend must be true or false.")
        normalized["legend"] = payload["legend"]
    if "x_axis_label" in payload and payload["x_axis_label"] is not None:
        normalized["x_axis_label"] = _safe_text(
            payload["x_axis_label"], "x axis label", max_length=80
        )
    if "y_axis_label" in payload and payload["y_axis_label"] is not None:
        normalized["y_axis_label"] = _safe_text(
            payload["y_axis_label"], "y axis label", max_length=80
        )
    if "theme" in payload and payload["theme"] is not None:
        normalized["theme"] = _validate_theme(payload["theme"])
    if "annotations" in payload and payload["annotations"] is not None:
        normalized["annotations"] = _validate_annotations(payload["annotations"])
    if "source" in payload and payload["source"] is not None:
        normalized["source"] = _safe_text(payload["source"], "source", max_length=120)
    if top_labels is not None:
        normalized["labels"] = top_labels

    series_raw = payload.get("series")
    if not isinstance(series_raw, list) or not 1 <= len(series_raw) <= MAX_SERIES:
        _invalid(f"Chart series must contain 1 to {MAX_SERIES} series.")

    total_points = 0
    normalized_series: list[dict[str, Any]] = []
    for index, item in enumerate(series_raw, start=1):
        if not isinstance(item, Mapping):
            _invalid("Each chart series must be an object.")
        name = (
            _safe_text(item["name"], "series name", max_length=64)
            if "name" in item
            else f"Series {index}"
        )
        if chart_type == "scatter":
            unknown_series = set(item) - {"name", "points"}
            if unknown_series:
                _invalid("Scatter series contains unsupported fields.")
            points_raw = item.get("points")
            if not isinstance(points_raw, list) or not 1 <= len(points_raw) <= MAX_POINTS_PER_SERIES:
                _invalid("Scatter series points must be a bounded list.")
            points: list[list[float | int]] = []
            for point in points_raw:
                if not isinstance(point, (list, tuple)) or len(point) != 2:
                    _invalid("Scatter points must be [x, y] numeric pairs.")
                points.append(
                    [_safe_number(point[0], "scatter x"), _safe_number(point[1], "scatter y")]
                )
            total_points += len(points)
            normalized_series.append({"name": name, "points": points})
            continue

        unknown_series = set(item) - {"name", "labels", "values"}
        if unknown_series:
            _invalid("Chart series contains unsupported fields.")
        values = _validate_values(item.get("values"), "series values")
        item_labels: list[str] | None = None
        if "labels" in item and item["labels"] is not None:
            item_labels = _validate_labels(item["labels"], "series labels")
        if item_labels is not None and top_labels is not None and item_labels != top_labels:
            _invalid("Chart series labels must match the shared labels.")
        labels = item_labels if item_labels is not None else top_labels
        if labels is None:
            _invalid("Chart series requires labels.")
        if len(labels) != len(values):
            _invalid("Chart labels and values must have the same length.")
        if chart_type in {"pie", "donut"}:
            if len(series_raw) != 1:
                _invalid("Pie and donut charts support exactly one series.")
            if any(value < 0 for value in values):
                _invalid("Pie and donut chart values cannot be negative.")
            if sum(values) <= 0:
                _invalid("Pie and donut charts require a positive total.")
        total_points += len(values)
        normalized_series.append({"name": name, "labels": labels, "values": values})

    if total_points > MAX_TOTAL_POINTS:
        _invalid(f"Chart cannot exceed {MAX_TOTAL_POINTS} total points.")
    normalized["series"] = normalized_series
    _enforce_size(normalized)
    return normalized
