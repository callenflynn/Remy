from __future__ import annotations

import math

import pytest

from src.api.charts import (
    MAX_PAYLOAD_BYTES,
    MAX_POINTS_PER_SERIES,
    MAX_SERIES,
    MAX_TABLE_ROWS,
    ChartValidationError,
    validate_chart_spec,
    validate_table_spec,
)


def _base_chart(**overrides):
    payload = {
        "chart_type": "line",
        "title": "Monthly totals",
        "labels": ["Jan", "Feb", "Mar"],
        "series": [{"name": "Revenue", "values": [10, 20, 30]}],
        "x_axis_label": "Month",
        "y_axis_label": "USD",
        "legend": True,
    }
    payload.update(overrides)
    return payload


def test_valid_chart_types_normalize_and_keep_spec_fields() -> None:
    line = validate_chart_spec(
        {
            **_base_chart(),
            "theme": {"name": "dark", "accent": "remy-orange", "series": ["orange", "gray"]},
            "annotations": [{"label": "Launch", "index": 1, "series_index": 0}],
            "source": "billing export",
        }
    )
    assert line["chart_type"] == "line"
    assert line["title"] == "Monthly totals"
    assert line["series"] == [
        {"name": "Revenue", "labels": ["Jan", "Feb", "Mar"], "values": [10, 20, 30]}
    ]
    assert line["legend"] is True
    assert line["theme"]["name"] == "dark"
    assert line["annotations"] == [{"label": "Launch", "index": 1, "series_index": 0}]
    assert line["source"] == "billing export"

    for chart_type in ("bar", "area"):
        spec = validate_chart_spec(_base_chart(chart_type=chart_type))
        assert spec["chart_type"] == chart_type

    scatter = validate_chart_spec(
        {
            "chart_type": "scatter",
            "series": [{"name": "Samples", "points": [[1, 2], [3.5, 4.5]]}],
        }
    )
    assert scatter["series"] == [{"name": "Samples", "points": [[1, 2], [3.5, 4.5]]}]

    for chart_type in ("pie", "donut"):
        pie = validate_chart_spec(
            _base_chart(
                chart_type=chart_type,
                labels=["A", "B"],
                series=[{"name": "Share", "values": [4, 6]}],
            )
        )
        assert pie["chart_type"] == chart_type


def test_series_and_labels_must_match_in_length() -> None:
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {"chart_type": "bar", "labels": ["a", "b"], "series": [{"values": [1]}]}
        )
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {
                "chart_type": "line",
                "labels": ["a", "b"],
                "series": [{"labels": ["a", "c"], "values": [1, 2]}],
            }
        )
    with pytest.raises(ChartValidationError):
        validate_chart_spec({"chart_type": "bar", "series": [{"values": [1, 2]}]})


def test_values_must_be_finite_numbers_and_not_strings_or_booleans() -> None:
    for bad_value in ("10", True, None, math.nan, math.inf, -math.inf, 10**20):
        with pytest.raises(ChartValidationError):
            validate_chart_spec(
                {
                    "chart_type": "line",
                    "labels": ["a"],
                    "series": [{"values": [bad_value]}],
                }
            )
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {
                "chart_type": "scatter",
                "series": [{"points": [[1, "two"]]}],
            }
        )
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {"chart_type": "scatter", "series": [{"points": [[1, 2, 3]]}]}
        )


def test_pie_donut_require_one_non_negative_positive_series() -> None:
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {
                "chart_type": "pie",
                "labels": ["a"],
                "series": [{"name": "A", "values": [1]}, {"name": "B", "values": [2]}],
            }
        )
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {"chart_type": "donut", "labels": ["a"], "series": [{"values": [-1, 2]}]}
        )
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {"chart_type": "pie", "labels": ["a"], "series": [{"values": [0]}]}
        )


def test_limits_are_enforced() -> None:
    too_many_series = [
        {"name": f"S{index}", "values": [1]} for index in range(MAX_SERIES + 1)
    ]
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {"chart_type": "bar", "labels": ["a"], "series": too_many_series}
        )
    too_many_points = [1] * (MAX_POINTS_PER_SERIES + 1)
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {
                "chart_type": "line",
                "labels": [str(index) for index in range(len(too_many_points))],
                "series": [{"values": too_many_points}],
            }
        )
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {
                "chart_type": "table",
                "columns": ["a"],
                "rows": [["x"] for _ in range(MAX_TABLE_ROWS + 1)],
            }
        )
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {
                "chart_type": "line",
                "title": "x" * 5000,
                "labels": ["a"],
                "series": [{"values": [1]}],
            }
        )
    long_label = ["l" * 121]
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {
                "chart_type": "line",
                "labels": long_label,
                "series": [{"values": [1]}],
            }
        )
    huge_labels = ["l" * 119 for _ in range(MAX_POINTS_PER_SERIES)]
    with pytest.raises(ChartValidationError):
        validate_chart_spec(
            {
                "chart_type": "line",
                "labels": huge_labels,
                "series": [
                    {"name": f"Series {index}", "values": [1] * MAX_POINTS_PER_SERIES}
                    for index in range(5)
                ],
            }
        )
    assert MAX_PAYLOAD_BYTES > 0


def test_strings_reject_markup_script_css_and_dangerous_urls() -> None:
    dangerous_values = [
        "<script>alert(1)</script>",
        "<img src=x onerror=alert(1)>",
        "javascript:alert(1)",
        "https://evil.example/pixel",
        "data:text/html,<script>",
        "red; background:url(evil)",
        "line\nbreak",
    ]
    for dangerous in dangerous_values:
        with pytest.raises(ChartValidationError):
            validate_chart_spec(_base_chart(title=dangerous))
        with pytest.raises(ChartValidationError):
            validate_chart_spec(_base_chart(labels=[dangerous], series=[{"values": [1]}]))
        with pytest.raises(ChartValidationError):
            validate_chart_spec(_base_chart(source=dangerous))
    with pytest.raises(ChartValidationError):
        validate_chart_spec(_base_chart(theme={"name": "dark", "accent": "red;evil"}))
    with pytest.raises(ChartValidationError):
        validate_chart_spec(_base_chart(theme={"background": "url(x)"}))
    with pytest.raises(ChartValidationError):
        validate_chart_spec(_base_chart(theme={"unexpected": "x"}))
    with pytest.raises(ChartValidationError):
        validate_chart_spec(_base_chart(annotations=[{"label": "<b>bold</b>"}]))
    with pytest.raises(ChartValidationError):
        validate_chart_spec(_base_chart(legend="yes"))


def test_unknown_fields_and_types_are_rejected() -> None:
    with pytest.raises(ChartValidationError):
        validate_chart_spec(_base_chart(chart_type="radar"))
    with pytest.raises(ChartValidationError):
        validate_chart_spec(_base_chart(html="<div>"))
    with pytest.raises(ChartValidationError):
        validate_chart_spec(_base_chart(series=[{"values": [1], "extra": "x"}]))
    with pytest.raises(ChartValidationError):
        validate_chart_spec(_base_chart(css="body{}"))
    with pytest.raises(ChartValidationError):
        validate_chart_spec("not-an-object")  # type: ignore[arg-type]


def test_table_spec_validation() -> None:
    table = validate_table_spec(
        {
            "columns": ["Name", "Count", "Active"],
            "rows": [["Ada", 3, True], ["Grace", 2.5, None]],
        }
    )
    assert table["columns"] == ["Name", "Count", "Active"]
    assert table["rows"] == [["Ada", 3, True], ["Grace", 2.5, None]]
    with pytest.raises(ChartValidationError):
        validate_table_spec({"columns": ["a", "a"], "rows": []})
    with pytest.raises(ChartValidationError):
        validate_table_spec({"columns": ["a"], "rows": [["x", "y"]]})
    with pytest.raises(ChartValidationError):
        validate_table_spec({"columns": ["a"], "rows": [[{"nested": 1}]]})
    with pytest.raises(ChartValidationError):
        validate_table_spec({"columns": ["a"], "rows": [["<script>alert(1)</script>"]]})
    with pytest.raises(ChartValidationError):
        validate_table_spec({"columns": ["a"], "rows": [], "style": "color:red"})
