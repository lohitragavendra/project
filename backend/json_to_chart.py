"""
JSON-to-Interactive-Chart Generator
====================================
Reads a JSON file describing a data visualization (produced by svg_chart_analyzer.py)
and recreates it as a standalone, interactive HTML file using Plotly.

Approach & Assumptions
----------------------
The input JSON follows this schema (all fields shown; some may be null/empty):

{
  "chart_title": str,           # Main title of the chart
  "chart_type": str,            # "line" | "bar" | "bar_horizontal" | "area" | "scatter" | "pie"
  "subtitle": str | null,       # Secondary title / unit description
  "source": str | null,         # Data-source attribution
  "x_axis": {
    "label": str | null,        # Axis label
    "type": "numeric" | "temporal" | "categorical",
    "scale": "linear" | "logarithmic",
    "tick_values": [str | float]
  },
  "y_axis": {                   # Same structure as x_axis
    "label": str | null,
    "type": str,
    "scale": "linear" | "logarithmic",
    "tick_values": [float]
  },
  "series": [
    {
      "name": str,
      "color": str | null,      # Hex colour e.g. "#FF9900"
      "data_points": [{"x": float, "y": float}, ...]
    }
  ]
}

Key design decisions
--------------------
* **Plotly** is used for interactivity — it produces self-contained HTML files with
  hover tooltips, zoom, pan, and legend toggling out of the box.
* For **line charts**, tooltips display x-value, y-value, and the percentage change
  from the previous data point in the series.
* The script validates the input JSON against the expected schema before rendering
  and prints clear error messages on failure.
* Temporal x-axes (type == "temporal") are interpreted as fractional years and
  converted to proper dates for display.

Usage
-----
  python json_to_chart.py <input.json> [--output output.html]
  python json_to_chart.py                           # batch: all JSONs in output/
  python json_to_chart.py output/timeseries.json    # single file

Requirements
------------
  pip install plotly
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

try:
    import plotly.graph_objects as go
except ImportError:
    sys.exit(
        "ERROR: Plotly is required.  Install it with:\n"
        "  pip install plotly\n"
    )


# ─── Constants ────────────────────────────────────────────────────────────────

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_INPUT_DIR = PROJECT_ROOT.parent / "output"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "charts"

REQUIRED_TOP_KEYS = {"chart_title", "chart_type", "series"}
REQUIRED_AXIS_KEYS = {"type", "scale", "tick_values"}
VALID_CHART_TYPES = {"line", "bar", "bar_horizontal", "area", "stacked_area", "scatter", "pie"}
VALID_AXIS_TYPES = {"numeric", "temporal", "categorical"}
VALID_SCALES = {"linear", "logarithmic"}


# ─── Schema Validation ───────────────────────────────────────────────────────

class ValidationError(Exception):
    """Raised when the input JSON does not match the expected schema."""


def validate_json(data: dict[str, Any]) -> None:
    """Validate that *data* conforms to the expected chart JSON schema.

    Raises ``ValidationError`` with a descriptive message on failure.
    """
    if not isinstance(data, dict):
        raise ValidationError("Root element must be a JSON object (dict).")

    # Top-level keys
    for key in REQUIRED_TOP_KEYS:
        if key not in data:
            raise ValidationError(f"Missing required top-level key: '{key}'.")

    # chart_type
    chart_type = data["chart_type"]
    if chart_type not in VALID_CHART_TYPES:
        raise ValidationError(
            f"Unsupported chart_type '{chart_type}'. "
            f"Expected one of: {', '.join(sorted(VALID_CHART_TYPES))}."
        )

    # Axes (optional for pie charts)
    if chart_type != "pie":
        for axis_name in ("x_axis", "y_axis"):
            axis = data.get(axis_name)
            if axis is None:
                continue
            if not isinstance(axis, dict):
                raise ValidationError(f"'{axis_name}' must be an object.")
            for key in REQUIRED_AXIS_KEYS:
                if key not in axis:
                    raise ValidationError(
                        f"'{axis_name}' is missing required key '{key}'."
                    )
            if axis["type"] not in VALID_AXIS_TYPES:
                raise ValidationError(
                    f"'{axis_name}.type' value '{axis['type']}' is invalid. "
                    f"Expected one of: {', '.join(sorted(VALID_AXIS_TYPES))}."
                )
            if axis["scale"] not in VALID_SCALES:
                raise ValidationError(
                    f"'{axis_name}.scale' value '{axis['scale']}' is invalid."
                )

    # Series
    series = data["series"]
    if not isinstance(series, list):
        raise ValidationError("'series' must be a list.")
    for i, s in enumerate(series):
        if not isinstance(s, dict):
            raise ValidationError(f"series[{i}] must be an object.")
        if "data_points" not in s:
            raise ValidationError(f"series[{i}] is missing 'data_points'.")
        for j, dp in enumerate(s["data_points"]):
            if not isinstance(dp, dict):
                raise ValidationError(
                    f"series[{i}].data_points[{j}] must be an object."
                )
            if "x" not in dp or "y" not in dp:
                raise ValidationError(
                    f"series[{i}].data_points[{j}] must contain 'x' and 'y'."
                )


# ─── Helpers ──────────────────────────────────────────────────────────────────

def fractional_year_to_date(fy: float) -> datetime:
    """Convert a fractional year (e.g. 2021.45) to a ``datetime``."""
    year = int(fy)
    remainder = fy - year
    base = datetime(year, 1, 1)
    result = base + timedelta(days=remainder * 365.25)
    return result


def format_x_value(val: Any, axis_type: str) -> str:
    """Return a human-readable string for an x-axis value."""
    if isinstance(val, str):
        return val
    if axis_type == "temporal":
        dt = fractional_year_to_date(val)
        return dt.strftime("%b %Y")
    if val == int(val):
        return str(int(val))
    return f"{val:.2f}"


def pct_change(prev: float, curr: float) -> str:
    """Return a formatted percentage-change string."""
    if prev == 0:
        return "N/A (prev=0)"
    change = ((curr - prev) / abs(prev)) * 100
    sign = "+" if change >= 0 else ""
    return f"{sign}{change:.1f}%"


# ─── Chart Builders ──────────────────────────────────────────────────────────

def _build_line_chart(data: dict[str, Any]) -> go.Figure:
    """Build an interactive line chart with % change tooltips."""
    fig = go.Figure()
    x_type = (data.get("x_axis") or {}).get("type", "numeric")

    for series in data["series"]:
        pts = series["data_points"]
        if not pts:
            continue

        xs_raw = [p["x"] for p in pts]
        ys = [p["y"] for p in pts]

        # Build display-x and hover text
        if x_type == "temporal":
            xs_display = [fractional_year_to_date(x) for x in xs_raw]
        else:
            xs_display = xs_raw

        hover_texts = []
        for i, (x_raw, y) in enumerate(zip(xs_raw, ys)):
            x_str = format_x_value(x_raw, x_type)
            if i == 0:
                change_str = "—"
            else:
                change_str = pct_change(ys[i - 1], y)
            hover_texts.append(
                f"<b>{series.get('name', '')}</b><br>"
                f"X: {x_str}<br>"
                f"Y: {y:.2f}<br>"
                f"Change: {change_str}"
            )

        fig.add_trace(go.Scatter(
            x=xs_display,
            y=ys,
            mode="lines+markers",
            name=series.get("name", "Series"),
            line=dict(color=series.get("color")),
            marker=dict(size=5),
            hovertext=hover_texts,
            hoverinfo="text",
        ))

    return fig


def _build_bar_chart(data: dict[str, Any], horizontal: bool = False) -> go.Figure:
    """Build an interactive bar chart (vertical or horizontal)."""
    fig = go.Figure()
    x_type = (data.get("x_axis") or {}).get("type", "numeric")

    for series in data["series"]:
        pts = series["data_points"]
        if not pts:
            continue

        xs_raw = [p["x"] for p in pts]
        ys = [p["y"] for p in pts]

        if x_type == "temporal":
            xs_display = [fractional_year_to_date(x) for x in xs_raw]
        else:
            xs_display = xs_raw

        hover_texts = []
        for x_raw, y in zip(xs_raw, ys):
            x_str = format_x_value(x_raw, x_type)
            hover_texts.append(
                f"<b>{series.get('name', '')}</b><br>"
                f"X: {x_str}<br>"
                f"Y: {y:.2f}"
            )

        bar_kwargs = dict(
            name=series.get("name", "Series"),
            marker_color=series.get("color"),
            hovertext=hover_texts,
            hoverinfo="text",
        )
        if horizontal:
            bar_kwargs.update(x=ys, y=xs_display, orientation="h")
        else:
            bar_kwargs.update(x=xs_display, y=ys)

        fig.add_trace(go.Bar(**bar_kwargs))

    return fig


def _build_area_chart(data: dict[str, Any], stacked: bool = False) -> go.Figure:
    """Build an interactive area chart (optionally stacked)."""
    fig = go.Figure()
    x_type = (data.get("x_axis") or {}).get("type", "numeric")

    for idx, series in enumerate(data["series"]):
        pts = series["data_points"]
        if not pts:
            continue

        xs_raw = [p["x"] for p in pts]
        ys = [p["y"] for p in pts]

        if x_type == "temporal":
            xs_display = [fractional_year_to_date(x) for x in xs_raw]
        else:
            xs_display = xs_raw

        hover_texts = []
        for i, (x_raw, y) in enumerate(zip(xs_raw, ys)):
            x_str = format_x_value(x_raw, x_type)
            if i == 0:
                change_str = "—"
            else:
                change_str = pct_change(ys[i - 1], y)
            hover_texts.append(
                f"<b>{series.get('name', '')}</b><br>"
                f"X: {x_str}<br>"
                f"Y: {y:.2f}<br>"
                f"Change: {change_str}"
            )

        trace_kwargs: dict[str, Any] = dict(
            x=xs_display,
            y=ys,
            mode="lines",
            name=series.get("name", "Series"),
            line=dict(color=series.get("color")),
            hovertext=hover_texts,
            hoverinfo="text",
        )
        if stacked:
            trace_kwargs["stackgroup"] = "one"
        else:
            trace_kwargs["fill"] = "tozeroy"

        fig.add_trace(go.Scatter(**trace_kwargs))

    return fig


def _build_scatter_chart(data: dict[str, Any]) -> go.Figure:
    """Build an interactive scatter plot."""
    fig = go.Figure()
    x_type = (data.get("x_axis") or {}).get("type", "numeric")

    for series in data["series"]:
        pts = series["data_points"]
        if not pts:
            continue

        xs_raw = [p["x"] for p in pts]
        ys = [p["y"] for p in pts]

        if x_type == "temporal":
            xs_display = [fractional_year_to_date(x) for x in xs_raw]
        else:
            xs_display = xs_raw

        hover_texts = [
            f"<b>{series.get('name', '')}</b><br>"
            f"X: {format_x_value(x, x_type)}<br>"
            f"Y: {y:.2f}"
            for x, y in zip(xs_raw, ys)
        ]

        fig.add_trace(go.Scatter(
            x=xs_display,
            y=ys,
            mode="markers",
            name=series.get("name", "Series"),
            marker=dict(color=series.get("color"), size=8),
            hovertext=hover_texts,
            hoverinfo="text",
        ))

    return fig


def _build_pie_chart(data: dict[str, Any]) -> go.Figure:
    """Build an interactive pie chart."""
    labels: list[str] = []
    values: list[float] = []
    colors: list[str | None] = []

    for series in data["series"]:
        labels.append(series.get("name", "Unknown"))
        total = sum(p["y"] for p in series["data_points"]) if series["data_points"] else 0
        values.append(total)
        colors.append(series.get("color"))

    marker_kwargs: dict[str, Any] = {}
    if any(c is not None for c in colors):
        marker_kwargs["colors"] = [c or "#888" for c in colors]

    fig = go.Figure(data=[go.Pie(
        labels=labels,
        values=values,
        hoverinfo="label+percent+value",
        textinfo="label+percent",
        marker=marker_kwargs if marker_kwargs else None,
    )])

    return fig


# ─── Main Orchestrator ───────────────────────────────────────────────────────

CHART_BUILDERS = {
    "line": _build_line_chart,
    "bar": _build_bar_chart,
    "bar_horizontal": lambda d: _build_bar_chart(d, horizontal=True),
    "area": _build_area_chart,
    "stacked_area": lambda d: _build_area_chart(d, stacked=True),
    "scatter": _build_scatter_chart,
    "pie": _build_pie_chart,
}


def apply_layout(fig: go.Figure, data: dict[str, Any]) -> None:
    """Apply titles, axis labels, scale, and source annotation to *fig*."""
    chart_type = data["chart_type"]
    title_text = data.get("chart_title") or ""
    subtitle = data.get("subtitle")
    if subtitle:
        title_text += f"<br><sup>{subtitle}</sup>"

    layout_kwargs: dict[str, Any] = dict(
        title=dict(text=title_text, x=0.5),
        template="plotly_white",
        hovermode="closest",
        legend=dict(orientation="h", yanchor="bottom", y=-0.25, xanchor="center", x=0.5),
    )

    # Axes (skip for pie)
    if chart_type != "pie":
        x_axis = data.get("x_axis") or {}
        y_axis = data.get("y_axis") or {}

        xaxis_kwargs: dict[str, Any] = {}
        if x_axis.get("label"):
            xaxis_kwargs["title"] = x_axis["label"]
        if x_axis.get("scale") == "logarithmic":
            xaxis_kwargs["type"] = "log"

        yaxis_kwargs: dict[str, Any] = {}
        if y_axis.get("label"):
            yaxis_kwargs["title"] = y_axis["label"]
        if y_axis.get("scale") == "logarithmic":
            yaxis_kwargs["type"] = "log"

        layout_kwargs["xaxis"] = xaxis_kwargs
        layout_kwargs["yaxis"] = yaxis_kwargs

    # Source annotation
    source = data.get("source")
    if source:
        layout_kwargs["annotations"] = [dict(
            text=source,
            xref="paper", yref="paper",
            x=0, y=-0.15,
            showarrow=False,
            font=dict(size=10, color="gray"),
        )]

    fig.update_layout(**layout_kwargs)


def generate_chart(data: dict[str, Any]) -> go.Figure:
    """Validate *data*, build, and return a fully-configured Plotly figure."""
    validate_json(data)

    chart_type = data["chart_type"]
    builder = CHART_BUILDERS.get(chart_type)
    if builder is None:
        raise ValidationError(f"No builder for chart_type '{chart_type}'.")

    # Skip rendering if there are no series with data points
    if not any(s.get("data_points") for s in data["series"]):
        print(f"  WARNING: No data points found. Generating empty chart.")

    fig = builder(data)
    apply_layout(fig, data)
    return fig


def process_file(input_path: Path, output_path: Path) -> None:
    """Read a JSON file, generate the chart, and write an HTML file."""
    print(f"Processing: {input_path.name}")

    try:
        with open(input_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as exc:
        print(f"  ERROR: Invalid JSON — {exc}")
        return
    except OSError as exc:
        print(f"  ERROR: Cannot read file — {exc}")
        return

    try:
        fig = generate_chart(data)
    except ValidationError as exc:
        print(f"  VALIDATION ERROR: {exc}")
        return

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.write_html(str(output_path), include_plotlyjs=True, full_html=True)
    print(f"  -> {output_path}")


# ─── CLI ──────────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate interactive HTML charts from JSON chart descriptions.",
    )
    parser.add_argument(
        "input",
        nargs="?",
        help="Path to a JSON file (or omit for batch mode over output/ directory).",
    )
    parser.add_argument(
        "--output", "-o",
        help="Path for the output HTML file (single-file mode only).",
    )
    args = parser.parse_args()

    if args.input:
        input_path = Path(args.input).resolve()
        if not input_path.exists():
            sys.exit(f"ERROR: File not found: {input_path}")
        if args.output:
            output_path = Path(args.output).resolve()
        else:
            output_path = DEFAULT_OUTPUT_DIR / input_path.with_suffix(".html").name
        process_file(input_path, output_path)
    else:
        # Batch mode — process every JSON in the default output directory
        json_files = sorted(DEFAULT_INPUT_DIR.glob("*.json"))
        if not json_files:
            sys.exit(f"No JSON files found in {DEFAULT_INPUT_DIR}")
        print(f"Batch mode: found {len(json_files)} JSON file(s) in {DEFAULT_INPUT_DIR}\n")
        for jf in json_files:
            out = DEFAULT_OUTPUT_DIR / jf.with_suffix(".html").name
            process_file(jf, out)
        print(f"\nDone. HTML files written to {DEFAULT_OUTPUT_DIR}")


if __name__ == "__main__":
    main()
