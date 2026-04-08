"""
SVG Chart Data Extractor + Evidence Enricher
=============================================
Extracts structured chart data from SVG/XML files, outputs JSON for LLM
consumption, and automatically fetches web evidence explaining WHY notable
chart events happened (via RSS news feeds).

Supported chart types:
  - Line charts (single and multi-series)
  - Area charts (stacked, zero-crossing positive/negative)
  - Bar charts (horizontal and vertical)
  - Logarithmic and linear Y-axis scales
  - Temporal, numeric, and categorical axes

Outputs per chart:
  1. <name>.json — Extracted chart data + web evidence (single file)
     Chart data is tagged with _source_type = "graph_extracted_data"
     Web evidence is nested under "web_evidence" key, tagged with _source_type = "web_scraped_evidence"

Usage:
  python svg_chart_analyzer.py <input.svg> [--output output.json]
  python svg_chart_analyzer.py                  # batch: all SVGs in Chart SVGs/
  python svg_chart_analyzer.py --no-evidence    # skip web evidence scraping
"""

from __future__ import annotations

import argparse
import html
import json
import math
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, UTC
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
import statistics


# ─── Constants ────────────────────────────────────────────────────────────────

NUMBER_RE = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SVG_DIR = PROJECT_ROOT / "Chart SVGs"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"
ML_PREDICTION_OUTPUT_DIR = PROJECT_ROOT / "ML Prediction Output"

DATE_FORMATS = (
    "%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%m/%d/%Y", "%Y/%m/%d",
    "%b %Y", "%B %Y", "%b %d %Y", "%B %d %Y", "%d %b %Y", "%d %B %Y",
    "%Y-%m", "%b-%Y", "%B-%Y",
)


# ─── Data Classes ─────────────────────────────────────────────────────────────

@dataclass
class TextElement:
    text: str
    x: float
    y: float
    font_size: float = 0.0
    css_class: str = ""


@dataclass
class ChartRect:
    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height


@dataclass
class PolylineData:
    points: list[tuple[float, float]]
    css_class: str
    stroke_color: str | None
    parent_group_id: str | None


@dataclass
class RectData:
    x: float
    y: float
    width: float
    height: float
    fill_color: str | None
    css_class: str


@dataclass
class AxisScale:
    mode: str          # "linear", "log10", "categorical", "index"
    slope: float = 0.0
    intercept: float = 0.0
    is_temporal: bool = False   # True if the linear axis represents years/dates
    ticks: list[dict[str, Any]] = field(default_factory=list)


# ─── Utility Functions ────────────────────────────────────────────────────────


def now_utc_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def save_forecast_to_json(
    *,
    chart_file: str,
    chart_type: str,
    series_label: str,
    forecast: list[tuple[int, float]],
    periods: int,
    model_meta: dict[str, float],
) -> Path:
    """
    Save time-series forecast for a single series as JSON inside
    'ML Prediction Output/'.
    """

    ML_PREDICTION_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", chart_file).strip("_") or "chart"
    output_path = ML_PREDICTION_OUTPUT_DIR / f"{safe_name}_forecast.json"

    payload = {
        "chart_type": chart_type,
        "chart_file": chart_file,
        "generated_at_utc": now_utc_iso(),
        "forecast_horizon": periods,
        "frequency": "yearly_batches",
        "series_label": series_label,
        "model": {
            "type": "linear_regression_index_time",
            "slope": round(model_meta["slope"], 6),
            "intercept": round(model_meta["intercept"], 6),
        },
        "forecast": [{"x": x, "y": y} for x, y in forecast],
    }

    output_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )
    return output_path


def save_all_forecasts_to_json(
    *,
    chart_file: str,
    chart_type: str,
    all_forecasts: list[dict[str, Any]],
    periods: int,
) -> Path:
    """
    Save multi-series forecast as a single JSON file inside
    'ML Prediction Output/'.

    all_forecasts: list of dicts with keys:
        series_label, forecast (list of (x, y) tuples), model_meta
    """
    ML_PREDICTION_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", chart_file).strip("_") or "chart"
    output_path = ML_PREDICTION_OUTPUT_DIR / f"{safe_name}_forecast.json"

    series_payloads = []
    for entry in all_forecasts:
        series_payloads.append({
            "series_label": entry["series_label"],
            "model": {
                "type": "linear_regression_index_time",
                "slope": round(entry["model_meta"]["slope"], 6),
                "intercept": round(entry["model_meta"]["intercept"], 6),
            },
            "forecast": [{"x": x, "y": y} for x, y in entry["forecast"]],
        })

    payload = {
        "chart_type": chart_type,
        "chart_file": chart_file,
        "generated_at_utc": now_utc_iso(),
        "forecast_horizon": periods,
        "frequency": "yearly_batches",
        "series": series_payloads,
    }

    output_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )
    return output_path


def time_series_forecast_plain(
    *,
    points: list[dict[str, Any]],
    x_tick_values: list[str],
    periods: int = 5,
) -> tuple[list[tuple[int, float]], dict[str, float]]:
    """
    Forecast using linear regression on Y values.
    X-axis is extended using x_axis.tick_values (years).
    """

    if len(points) < 5:
        raise ValueError("At least 5 data points are required")

    # ---- Robust Y extraction (supports y_value OR y) -------------------
    y_values = []
    for p in points:
        if "y_value" in p:
            y_values.append(float(p["y_value"]))
        elif "y" in p:
            y_values.append(float(p["y"]))
        else:
            raise ValueError("Point is missing Y value (expected 'y' or 'y_value')")

    t_values = list(range(len(y_values)))

    # ---- Regression -------------------------------------------
    mean_t = statistics.fmean(t_values)
    mean_y = statistics.fmean(y_values)

    denom = sum((t - mean_t) ** 2 for t in t_values)
    slope = (
        sum((t - mean_t) * (y - mean_y) for t, y in zip(t_values, y_values))
        / denom if denom != 0 else 0.0
    )
    intercept = mean_y - slope * mean_t

    # ---- X-axis tick handling ---------------------------------------------
    years = [int(v) for v in x_tick_values if str(v).isdigit()]
    if len(years) < 2:
        raise ValueError("At least two X-axis tick values are required")

    last_year = years[-1]
    prev_year = years[-2]
    step = last_year - prev_year

    if step <= 0:
        raise ValueError("Invalid X-axis step")

    # ---- Forecast ---------------------------------------------------------
    forecast: list[tuple[int, float]] = []

    for i in range(1, periods + 1):
        future_x = last_year + step * i
        future_t = len(t_values) + i - 1
        future_y = intercept + slope * future_t
        forecast.append((future_x, round(future_y, 4)))

    model_meta = {
        "slope": slope,
        "intercept": intercept,
    }

    return forecast, model_meta


def local_name(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def parse_float(value: str | None) -> float | None:
    if value is None:
        return None
    m = NUMBER_RE.search(value.strip())
    return float(m.group()) if m else None


def safe_round(v: float | None, digits: int = 2) -> Any:
    if v is None:
        return None
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return round(float(v), digits)


def text_content(el: ET.Element) -> str:
    return " ".join(p.strip() for p in el.itertext() if p.strip()).strip()


def parse_numeric_label(text: str) -> float | None:
    """Parse a numeric label like '10', '2.5', '-20', '10%', '$200', '1,000'."""
    cleaned = text.strip().replace(",", "").replace(" ", "")
    if not cleaned:
        return None
    # Percentage
    if cleaned.endswith("%"):
        return parse_float(cleaned[:-1])
    # Currency prefix
    for prefix in ("$", "€", "£", "¥"):
        cleaned = cleaned.removeprefix(prefix)
    # Suffix multipliers
    multiplier = 1.0
    if cleaned and cleaned[-1].lower() == "k":
        multiplier, cleaned = 1e3, cleaned[:-1]
    elif cleaned and cleaned[-1].lower() == "m":
        multiplier, cleaned = 1e6, cleaned[:-1]
    elif cleaned and cleaned[-1].lower() == "b":
        multiplier, cleaned = 1e9, cleaned[:-1]
    v = parse_float(cleaned)
    return v * multiplier if v is not None else None


def parse_date_label(text: str) -> datetime | None:
    """Try to parse text as a date/year."""
    cleaned = re.sub(r"\s+", " ", text.strip().replace(",", " "))
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    return None


def is_pure_number_text(text: str) -> bool:
    """True if text looks like a pure number (not 'Jan 2020' or '16-24 years')."""
    return bool(re.match(r"^[\d\.\-\+\,\s\$€£¥%]+$", text.strip()))


def parse_points_attr(raw: str) -> list[tuple[float, float]]:
    """Parse SVG points attribute into (x,y) tuples."""
    vals = [float(v) for v in re.findall(NUMBER_RE, raw)]
    if len(vals) < 4:
        return []
    return [(vals[i], vals[i + 1]) for i in range(0, len(vals) - 1, 2)]


# ─── CSS Parsing ──────────────────────────────────────────────────────────────

def parse_css_block(style_text: str) -> dict[str, dict[str, str]]:
    """Parse CSS <style> text into {class_name: {property: value}}."""
    classes: dict[str, dict[str, str]] = {}
    for match in re.finditer(r"\.([\w-]+)\s*\{([^}]*)\}", style_text):
        cls_name = match.group(1)
        props = {}
        for prop in match.group(2).split(";"):
            if ":" in prop:
                k, v = prop.split(":", 1)
                props[k.strip()] = v.strip()
        classes[cls_name] = props
    return classes


# ─── Transform / Matrix Handling ──────────────────────────────────────────────

Matrix = tuple[float, float, float, float, float, float]


def identity() -> Matrix:
    return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def mat_mul(a: Matrix, b: Matrix) -> Matrix:
    return (
        a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1],
        a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
        a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5],
    )


def mat_apply(m: Matrix, x: float, y: float) -> tuple[float, float]:
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def parse_transform(t: str | None) -> Matrix:
    if not t:
        return identity()
    cur = identity()
    for name, args in re.findall(r"([a-zA-Z]+)\s*\(([^)]*)\)", t):
        vals = [float(p) for p in re.findall(NUMBER_RE, args)]
        op = identity()
        if name == "translate" and vals:
            tx = vals[0]
            ty = vals[1] if len(vals) > 1 else 0.0
            op = (1, 0, 0, 1, tx, ty)
        elif name == "scale" and vals:
            sx = vals[0]
            sy = vals[1] if len(vals) > 1 else sx
            op = (sx, 0, 0, sy, 0, 0)
        elif name == "rotate" and vals:
            a = math.radians(vals[0])
            c_, s_ = math.cos(a), math.sin(a)
            rot: Matrix = (c_, s_, -s_, c_, 0, 0)
            if len(vals) >= 3:
                cx, cy = vals[1], vals[2]
                op = mat_mul(mat_mul((1, 0, 0, 1, cx, cy), rot), (1, 0, 0, 1, -cx, -cy))
            else:
                op = rot
        elif name == "matrix" and len(vals) == 6:
            op = (vals[0], vals[1], vals[2], vals[3], vals[4], vals[5])
        elif name == "skewX" and vals:
            op = (1, 0, math.tan(math.radians(vals[0])), 1, 0, 0)
        elif name == "skewY" and vals:
            op = (1, math.tan(math.radians(vals[0])), 0, 1, 0, 0)
        cur = mat_mul(cur, op)
    return cur


# ─── SVG Path d-attribute Parser ──────────────────────────────────────────────

def parse_svg_path(d: str) -> list[tuple[float, float]]:
    """Parse an SVG path d-attribute into a list of (x,y) points."""
    tokens = re.findall(r"[AaCcHhLlMmQqSsTtVvZz]|[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", d)
    if not tokens:
        return []

    points: list[tuple[float, float]] = []
    cmd = ""
    idx = 0
    cur = (0.0, 0.0)
    start = (0.0, 0.0)

    def num(i: int) -> float:
        return float(tokens[i])

    while idx < len(tokens):
        tok = tokens[idx]
        if re.fullmatch(r"[AaCcHhLlMmQqSsTtVvZz]", tok):
            cmd = tok
            idx += 1
        if not cmd:
            break

        rel = cmd.islower()
        op = cmd.upper()

        if op == "M":
            x, y = num(idx), num(idx + 1)
            idx += 2
            cur = (cur[0] + x, cur[1] + y) if rel else (x, y)
            start = cur
            points.append(cur)
            cmd = "l" if rel else "L"
        elif op == "L":
            x, y = num(idx), num(idx + 1)
            idx += 2
            cur = (cur[0] + x, cur[1] + y) if rel else (x, y)
            points.append(cur)
        elif op == "H":
            x = num(idx)
            idx += 1
            cur = (cur[0] + x, cur[1]) if rel else (x, cur[1])
            points.append(cur)
        elif op == "V":
            y = num(idx)
            idx += 1
            cur = (cur[0], cur[1] + y) if rel else (cur[0], y)
            points.append(cur)
        elif op == "C":
            if idx + 5 >= len(tokens):
                break
            # Skip control points, just take endpoint
            x, y = num(idx + 4), num(idx + 5)
            idx += 6
            cur = (cur[0] + x, cur[1] + y) if rel else (x, y)
            points.append(cur)
        elif op == "S":
            if idx + 3 >= len(tokens):
                break
            x, y = num(idx + 2), num(idx + 3)
            idx += 4
            cur = (cur[0] + x, cur[1] + y) if rel else (x, y)
            points.append(cur)
        elif op == "Q":
            if idx + 3 >= len(tokens):
                break
            x, y = num(idx + 2), num(idx + 3)
            idx += 4
            cur = (cur[0] + x, cur[1] + y) if rel else (x, y)
            points.append(cur)
        elif op == "T":
            x, y = num(idx), num(idx + 1)
            idx += 2
            cur = (cur[0] + x, cur[1] + y) if rel else (x, y)
            points.append(cur)
        elif op == "A":
            if idx + 6 >= len(tokens):
                break
            x, y = num(idx + 5), num(idx + 6)
            idx += 7
            cur = (cur[0] + x, cur[1] + y) if rel else (x, y)
            points.append(cur)
        elif op == "Z":
            cur = start
        else:
            break

    # Deduplicate consecutive identical points
    deduped: list[tuple[float, float]] = []
    for p in points:
        if not deduped or p != deduped[-1]:
            deduped.append(p)
    return deduped


# ─── SVG Parser ───────────────────────────────────────────────────────────────

IGNORED_STROKES = frozenset({
    "none", "inherit", "transparent",
    "#000", "#000000", "black", "#fff", "#ffffff", "white",
})

IGNORED_FILLS = frozenset({
    "none", "inherit", "transparent",
    "#000", "#000000", "black", "#fff", "#ffffff", "white",
})


class SVGParser:
    """Parse an SVG file and extract text elements, polylines, and rects
    with absolute (transformed) coordinates."""

    def __init__(self, svg_path: str | Path):
        self.path = Path(svg_path)
        self.tree = ET.parse(str(self.path))
        self.root = self.tree.getroot()

        # Parse CSS classes from <style> block
        self.css: dict[str, dict[str, str]] = {}
        for el in self.root.iter():
            if local_name(el.tag) == "style" and el.text:
                self.css = parse_css_block(el.text)
                break

        # Extracted elements
        self.texts: list[TextElement] = []
        self.polylines: list[PolylineData] = []
        self.rects: list[RectData] = []
        self.clip_rect: ChartRect | None = self._find_clip_rect()
        self.viewbox: ChartRect | None = self._read_viewbox()

        # Track whether multi-segment merging occurred (zero-crossing charts)
        self.had_multi_segment_merge: bool = False

        # Walk the SVG tree
        self._walk(self.root, identity(), None, None, [])

        # Merge polyline segments within the same parent group (zero-crossing charts)
        self._merge_grouped_polylines()

    # ── internal helpers ──────────────────────────────────────────────────

    def _read_viewbox(self) -> ChartRect | None:
        vb = self.root.attrib.get("viewBox")
        if vb:
            vals = [float(v) for v in re.findall(NUMBER_RE, vb)]
            if len(vals) == 4:
                return ChartRect(vals[0], vals[1], vals[2], vals[3])
        w = parse_float(self.root.attrib.get("width"))
        h = parse_float(self.root.attrib.get("height"))
        if w and h:
            return ChartRect(0, 0, w, h)
        return None

    def _find_clip_rect(self) -> ChartRect | None:
        """Find the <clipPath> <rect> that defines the chart's data area."""
        for el in self.root.iter():
            if local_name(el.tag) == "clipPath":
                for child in el:
                    if local_name(child.tag) == "rect":
                        x = parse_float(child.attrib.get("x"))
                        y = parse_float(child.attrib.get("y"))
                        w = parse_float(child.attrib.get("width"))
                        h = parse_float(child.attrib.get("height"))
                        if None not in (x, y, w, h):
                            return ChartRect(x, y, w, h)
        return None

    def _resolve_stroke(self, el: ET.Element, inherited: str | None) -> str | None:
        s = el.attrib.get("stroke")
        if not s:
            style = el.attrib.get("style", "")
            m = re.search(r"\bstroke\s*:\s*([^;]+)", style)
            if m:
                s = m.group(1).strip()
        if not s or s.lower() in ("none", "inherit"):
            for cls in (el.attrib.get("class") or "").split():
                if cls in self.css and "stroke" in self.css[cls]:
                    s = self.css[cls]["stroke"]
                    break
        if not s or s.lower() in ("none", "inherit"):
            s = inherited
        if s and s.lower() in IGNORED_STROKES:
            return None
        return s

    def _resolve_fill(self, el: ET.Element, inherited: str | None) -> str | None:
        f = el.attrib.get("fill")
        if not f:
            style = el.attrib.get("style", "")
            m = re.search(r"(?<![a-z-])fill\s*:\s*([^;]+)", style)
            if m:
                f = m.group(1).strip()
        if not f or f.lower() in ("none", "inherit", "transparent"):
            for cls in (el.attrib.get("class") or "").split():
                if cls in self.css and "fill" in self.css[cls]:
                    f = self.css[cls]["fill"]
                    break
        if not f or f.lower() in ("none", "inherit", "transparent"):
            f = inherited
        if f and f.lower() in IGNORED_FILLS:
            return None
        return f

    def _resolve_font_size(self, el: ET.Element) -> float:
        for cls in (el.attrib.get("class") or "").split():
            if cls in self.css and "font-size" in self.css[cls]:
                v = parse_float(self.css[cls]["font-size"])
                if v:
                    return v
        style = el.attrib.get("style", "")
        m = re.search(r"font-size\s*:\s*(\d+)", style)
        return float(m.group(1)) if m else 0.0

    def _walk(self, el: ET.Element, matrix: Matrix,
              inh_stroke: str | None, inh_fill: str | None,
              ancestors: list[ET.Element]) -> None:
        local_mat = mat_mul(matrix, parse_transform(el.attrib.get("transform")))
        tag = local_name(el.tag)
        stroke = self._resolve_stroke(el, inh_stroke)
        fill = self._resolve_fill(el, inh_fill)
        css_cls = el.attrib.get("class", "")

        # ── Text elements ─────────────────────────────────────────────────
        if tag == "text":
            txt = text_content(el)
            x = parse_float(el.attrib.get("x"))
            y = parse_float(el.attrib.get("y"))
            if txt and x is not None and y is not None:
                tx, ty = mat_apply(local_mat, x, y)
                fs = self._resolve_font_size(el)
                self.texts.append(TextElement(txt, tx, ty, fs, css_cls))

        # ── Polylines ─────────────────────────────────────────────────────
        if tag == "polyline" and el.attrib.get("points"):
            pts = parse_points_attr(el.attrib["points"])
            if pts:
                tpts = [mat_apply(local_mat, px, py) for px, py in pts]
                group_id = self._find_parent_group_id(ancestors)
                self.polylines.append(PolylineData(
                    points=tpts, css_class=css_cls,
                    stroke_color=stroke, parent_group_id=group_id,
                ))

        # ── Paths (treated like polylines) ────────────────────────────────
        if tag == "path" and el.attrib.get("d"):
            pts = parse_svg_path(el.attrib["d"])
            if len(pts) >= 2:
                tpts = [mat_apply(local_mat, px, py) for px, py in pts]
                group_id = self._find_parent_group_id(ancestors)
                self.polylines.append(PolylineData(
                    points=tpts, css_class=css_cls,
                    stroke_color=stroke, parent_group_id=group_id,
                ))

        # ── Rects (potential bar chart bars) ──────────────────────────────
        if tag == "rect":
            rx = parse_float(el.attrib.get("x"))
            ry = parse_float(el.attrib.get("y"))
            rw = parse_float(el.attrib.get("width"))
            rh = parse_float(el.attrib.get("height"))
            if None not in (rx, ry, rw, rh) and rw > 2 and rh > 2:
                trx, try_ = mat_apply(local_mat, rx, ry)
                trx2, try2 = mat_apply(local_mat, rx + rw, ry + rh)
                tw, th = abs(trx2 - trx), abs(try2 - try_)
                bar_fill = fill or inh_fill
                self.rects.append(RectData(
                    min(trx, trx2), min(try_, try2), tw, th, bar_fill, css_cls,
                ))

        # Recurse into children
        child_stroke = stroke if stroke else inh_stroke
        child_fill = fill if fill else inh_fill
        for child in el:
            self._walk(child, local_mat, child_stroke, child_fill, ancestors + [el])

    def _find_parent_group_id(self, ancestors: list[ET.Element]) -> str | None:
        """Find the nearest ancestor <g> with id like 'n0', 'n1', etc."""
        for anc in reversed(ancestors):
            if local_name(anc.tag) == "g":
                gid = anc.attrib.get("id", "")
                if re.match(r"^n\d+$", gid):
                    return gid
        return None

    def _merge_grouped_polylines(self) -> None:
        """Merge polyline segments sharing a parent group id.

        This handles zero-crossing charts (e.g., US import prices) where a single
        data series is split into many short polyline segments that alternate
        between positive and negative regions.
        """
        groups: dict[str, list[PolylineData]] = {}
        ungrouped: list[PolylineData] = []

        for pl in self.polylines:
            if pl.parent_group_id:
                groups.setdefault(pl.parent_group_id, []).append(pl)
            else:
                ungrouped.append(pl)

        merged: list[PolylineData] = list(ungrouped)

        for gid, members in sorted(groups.items()):
            if len(members) <= 1:
                merged.extend(members)
                continue

            # Multiple polylines in same group — merge them.
            # Sort by first x-coordinate so points are in correct order.
            members_sorted = sorted(members, key=lambda p: p.points[0][0] if p.points else 0)
            all_points: list[tuple[float, float]] = []
            first_stroke = None
            for m in members_sorted:
                # Avoid duplicate boundary points where segments connect
                for pt in m.points:
                    if not all_points or pt != all_points[-1]:
                        all_points.append(pt)
                if first_stroke is None and m.stroke_color:
                    first_stroke = m.stroke_color

            if len(all_points) >= 3:
                merged.append(PolylineData(
                    points=all_points,
                    css_class=members[0].css_class,
                    stroke_color=first_stroke,
                    parent_group_id=gid,
                ))
                # Many segments (>5) per group indicates a zero-crossing/area chart
                # (e.g., alternating above/below zero). Fewer segments (2-3) are
                # just split line segments (e.g., main line + forecast tail).
                if len(members) > 5:
                    self.had_multi_segment_merge = True
            else:
                merged.extend(members)

        self.polylines = merged


# ─── Chart Type Detection ─────────────────────────────────────────────────────

def detect_chart_type(parser: SVGParser) -> str:
    """Detect chart type from SVG element composition.

    Returns: 'line', 'area', 'bar', or 'stacked_area'.
    """
    clip = parser.clip_rect

    # Count data-relevant rects (within chart area, colored, bar-shaped)
    bar_rects = _find_bar_rects(parser)

    # Count substantial polylines (enough points to be a data series)
    data_polylines = [
        pl for pl in parser.polylines
        if len(pl.points) >= 5
        and _polyline_spans_chart(pl, clip)
    ]

    # Check for polygons with fill (area charts have polyline + polygon pairs)
    has_filled_polygons = False
    for el in parser.root.iter():
        if local_name(el.tag) == "polygon":
            pts = el.attrib.get("points", "")
            if len(parse_points_attr(pts)) > 5:
                has_filled_polygons = True
                break

    # Zero-crossing: multi-segment merge actually happened during parsing
    has_zero_crossing = parser.had_multi_segment_merge

    if len(bar_rects) >= 5 and len(data_polylines) == 0:
        return "bar"
    if has_filled_polygons and len(data_polylines) >= 2:
        return "stacked_area"
    if has_zero_crossing:
        return "area"
    return "line"


def _polyline_spans_chart(pl: PolylineData, clip: ChartRect | None) -> bool:
    """Check if a polyline spans a significant portion of the chart area."""
    if not pl.points or len(pl.points) < 5:
        return False
    xs = [p[0] for p in pl.points]
    width = max(xs) - min(xs)
    if clip:
        return width > clip.width * 0.15
    return width > 50


def _find_bar_rects(parser: SVGParser) -> list[RectData]:
    """Find rects that are likely bar chart bars (not background/decoration)."""
    clip = parser.clip_rect
    if not clip:
        return []

    candidates: list[RectData] = []
    for r in parser.rects:
        # Must be within or near the chart area
        if r.x < clip.x - 10 or r.x > clip.right + 10:
            continue
        if r.y < clip.y - 10 or r.y > clip.bottom + 10:
            continue
        # Must have a colored fill
        if not r.fill_color:
            continue
        # Exclude very large rects (backgrounds)
        if r.width > clip.width * 0.95 and r.height > clip.height * 0.5:
            continue
        # Exclude tiny rects (tick marks, decorations)
        if r.width < 5 and r.height < 5:
            continue
        # Bar shape: one dimension is thin/consistent, the other varies
        if r.height <= 30 or r.width <= 30:
            candidates.append(r)

    # Verify bars have a consistent "thin" dimension (bar thickness)
    if len(candidates) < 3:
        return []

    heights = [r.height for r in candidates]
    widths = [r.width for r in candidates]
    height_spread = max(heights) - min(heights) if heights else 999
    width_spread = max(widths) - min(widths) if widths else 999

    # Horizontal bars: consistent height, varying width
    # Vertical bars: consistent width, varying height
    if height_spread < 5 or width_spread < 5:
        return candidates
    return []


# ─── Text Classification ─────────────────────────────────────────────────────

def classify_texts(parser: SVGParser) -> dict[str, Any]:
    """Classify text elements into title, subtitle, source, x-ticks, y-ticks, legend."""
    clip = parser.clip_rect
    vb = parser.viewbox

    if not clip:
        # Estimate chart area from viewbox if no clipPath
        if vb:
            margin = min(vb.width, vb.height) * 0.08
            clip = ChartRect(margin, margin, vb.width - 2 * margin, vb.height - 2 * margin)
        else:
            clip = ChartRect(50, 80, 860, 520)

    result: dict[str, Any] = {
        "title": None,
        "subtitle": None,
        "source": None,
        "x_ticks": [],
        "y_ticks": [],
        "y_categories": [],
        "legend_texts": [],
    }

    above_chart: list[TextElement] = []
    below_x_axis: list[TextElement] = []
    left_of_chart: list[TextElement] = []
    far_below: list[TextElement] = []

    x_margin = clip.width * 0.15
    y_margin = clip.height * 0.1

    for t in parser.texts:
        # Above the chart area
        if t.y < clip.y:
            above_chart.append(t)
            continue

        # Left of chart area, vertically within chart bounds
        if t.x < clip.x and clip.y - y_margin <= t.y <= clip.bottom + y_margin:
            left_of_chart.append(t)
            continue

        # Below the chart area
        if t.y > clip.bottom:
            below_x_axis.append(t)
            continue

    # ── Title & Subtitle: above chart, sorted by y (topmost first) ────────
    above_chart.sort(key=lambda t: t.y)
    for i, t in enumerate(above_chart):
        if t.text.lower().startswith("source"):
            result["source"] = t.text
        elif i == 0:
            result["title"] = t.text
        elif i == 1:
            result["subtitle"] = t.text

    # ── Y-axis ticks: left of chart, numeric ──────────────────────────────
    for t in left_of_chart:
        num_val = parse_numeric_label(t.text)
        if num_val is not None:
            result["y_ticks"].append({"pixel_y": t.y, "value": num_val, "text": t.text})
        else:
            # Non-numeric text left of chart → categorical y-axis (bar chart labels)
            result["y_categories"].append({"pixel_y": t.y, "text": t.text.strip()})

    # Sort y_ticks by pixel position (top to bottom)
    result["y_ticks"].sort(key=lambda t: t["pixel_y"])
    result["y_categories"].sort(key=lambda t: t["pixel_y"])

    # ── Below chart: separate x-tick row from legend/source row ───────────
    if below_x_axis:
        # Find typical x-tick y-position (first row of text below chart)
        below_chart_sorted = sorted(below_x_axis, key=lambda t: t.y)
        first_row_y = below_chart_sorted[0].y
        row_gap = clip.height * 0.08

        for t in below_chart_sorted:
            # Source line
            if t.text.lower().startswith("source"):
                result["source"] = t.text
                continue

            # X-axis tick labels: first row below chart, within chart x-range
            if abs(t.y - first_row_y) < row_gap and clip.x - x_margin <= t.x <= clip.right + x_margin:
                parsed_date = parse_date_label(t.text)
                num_val = parse_numeric_label(t.text)
                is_valid = parsed_date is not None or (num_val is not None and is_pure_number_text(t.text))
                if is_valid:
                    result["x_ticks"].append({
                        "pixel_x": t.x,
                        "text": t.text.strip(),
                        "numeric_value": num_val,
                        "date_value": parsed_date,
                    })
                    continue

            # Legend or other annotation text (further below x-axis)
            if t.y > first_row_y + row_gap * 0.5:
                if re.search(r"[a-zA-Z]{2,}", t.text) and not t.text.lower().startswith("source"):
                    result["legend_texts"].append(t)

    # Sort x_ticks by pixel position (left to right)
    result["x_ticks"].sort(key=lambda t: t["pixel_x"])

    # Deduplicate x-ticks and y-ticks (some charts render labels twice)
    result["x_ticks"] = _dedupe_ticks(result["x_ticks"], "pixel_x")
    result["y_ticks"] = _dedupe_ticks(result["y_ticks"], "pixel_y")

    return result


def _dedupe_ticks(ticks: list[dict], pixel_key: str) -> list[dict]:
    """Remove near-duplicate tick entries (same text, close pixel position)."""
    deduped: list[dict] = []
    for tick in ticks:
        is_dup = any(
            abs(tick[pixel_key] - existing[pixel_key]) < 3
            and tick["text"] == existing["text"]
            for existing in deduped
        )
        if not is_dup:
            deduped.append(tick)
    return deduped


# ─── Axis Scale Building ─────────────────────────────────────────────────────

def linear_fit(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    """Least-squares linear fit. Returns (slope, intercept, r_squared)."""
    n = len(xs)
    if n < 2:
        return (0.0, 0.0, 0.0)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom == 0:
        return (0.0, mean_y, 0.0)
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denom
    intercept = mean_y - slope * mean_x
    ss_tot = sum((y - mean_y) ** 2 for y in ys)
    ss_res = sum((y - (slope * x + intercept)) ** 2 for x, y in zip(xs, ys))
    r_sq = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0
    return (slope, intercept, r_sq)


def build_y_scale(y_ticks: list[dict[str, Any]]) -> AxisScale:
    """Build a pixel_y → value mapper for the Y-axis.

    Automatically detects linear vs logarithmic scale by comparing
    fit errors in both spaces.
    """
    if len(y_ticks) < 2:
        return AxisScale(mode="index")

    pixels = [t["pixel_y"] for t in y_ticks]
    values = [t["value"] for t in y_ticks]

    # Try linear fit
    lin_slope, lin_int, lin_r2 = linear_fit(pixels, values)
    lin_preds = [lin_slope * p + lin_int for p in pixels]
    lin_err = sum(abs(a - p) for a, p in zip(values, lin_preds))

    # Try log10 fit (only if all values are positive)
    log_err = float("inf")
    log_slope, log_int = 0.0, 0.0
    if all(v > 0 for v in values):
        log_vals = [math.log10(v) for v in values]
        log_slope, log_int, log_r2 = linear_fit(pixels, log_vals)
        log_preds = [10 ** (log_slope * p + log_int) for p in pixels]
        log_err = sum(abs(a - p) for a, p in zip(values, log_preds))

    # Choose the better fit (log must be significantly better)
    if log_err < lin_err * 0.6:
        return AxisScale(
            mode="log10", slope=log_slope, intercept=log_int,
            ticks=[{"value": t["value"], "text": t["text"]} for t in y_ticks],
        )
    else:
        return AxisScale(
            mode="linear", slope=lin_slope, intercept=lin_int,
            ticks=[{"value": t["value"], "text": t["text"]} for t in y_ticks],
        )


def build_x_scale(x_ticks: list[dict[str, Any]]) -> AxisScale:
    """Build a pixel_x → value mapper for the X-axis.

    Detects temporal (year/date) vs purely numeric axes.
    Also handles abbreviated 2-digit years (e.g., "00", "02", ... "26").
    """
    if len(x_ticks) < 2:
        return AxisScale(mode="index")

    # Check if ticks are dates/years
    dated = [t for t in x_ticks if t.get("date_value") is not None]
    numeric = [t for t in x_ticks if t.get("numeric_value") is not None and is_pure_number_text(t["text"])]

    if len(dated) >= 2:
        # Convert dates to fractional years for interpolation
        pixels = [t["pixel_x"] for t in dated]
        frac_years = [_to_fractional_year(t["date_value"]) for t in dated]
        slope, intercept, _ = linear_fit(pixels, frac_years)
        return AxisScale(
            mode="linear", slope=slope, intercept=intercept, is_temporal=True,
            ticks=[{"value": t["text"]} for t in x_ticks],
        )
    elif len(numeric) >= 2:
        pixels = [t["pixel_x"] for t in numeric]
        values = [t["numeric_value"] for t in numeric]

        # Detect abbreviated 2-digit years: all values are integers 0-99 AND
        # the tick labels are 1-2 digit strings (e.g., "00", "02", "98").
        # Additional validation: the spacing between consecutive ticks must be
        # small (1-5), typical of year intervals. Larger spacing (10, 20, etc.)
        # indicates numeric axis values like percentages — not years.
        all_small_ints = all(0 <= v <= 99 and v == int(v) for v in values)
        all_short_labels = all(len(t["text"].strip()) <= 2 for t in numeric)
        # At least some labels must be zero-padded 2-digit (e.g., "00", "02")
        # to distinguish from plain numbers like "0", "10", "20"
        has_zero_padded = any(
            len(t["text"].strip()) == 2 and t["text"].strip().startswith("0")
            for t in numeric
        )
        sorted_vals = sorted(values)
        intervals = [sorted_vals[i + 1] - sorted_vals[i] for i in range(len(sorted_vals) - 1)]
        small_intervals = all(0 < iv <= 5 for iv in intervals) if intervals else False

        if all_small_ints and all_short_labels and has_zero_padded and small_intervals and len(values) >= 3:
            # Convert 2-digit → 4-digit years (standard windowing: >=50 → 1900s, <50 → 2000s)
            full_years = [int(v) + (1900 if v >= 50 else 2000) for v in values]
            slope, intercept, _ = linear_fit(pixels, full_years)
            tick_labels = [str(int(fy)) for fy in full_years]
            return AxisScale(
                mode="linear", slope=slope, intercept=intercept, is_temporal=True,
                ticks=[{"value": lbl} for lbl in tick_labels],
            )

        slope, intercept, _ = linear_fit(pixels, values)
        # Check if these look like years (1900-2100 range)
        is_year = all(1900 <= v <= 2100 for v in values)
        return AxisScale(
            mode="linear", slope=slope, intercept=intercept, is_temporal=is_year,
            ticks=[{"value": t["text"]} for t in x_ticks],
        )
    else:
        return AxisScale(
            mode="categorical",
            ticks=[{"pixel_x": t["pixel_x"], "value": t["text"]} for t in x_ticks],
        )


def _to_fractional_year(dt: datetime) -> float:
    """Convert a datetime to a fractional year (e.g., 2021.5 = mid-2021)."""
    year_start = datetime(dt.year, 1, 1)
    year_end = datetime(dt.year + 1, 1, 1)
    total_seconds = (year_end - year_start).total_seconds()
    elapsed = (dt - year_start).total_seconds()
    return dt.year + elapsed / total_seconds


# ─── Pixel → Value Conversion ─────────────────────────────────────────────────

def pixel_to_y(pixel_y: float, scale: AxisScale) -> float | None:
    """Convert a pixel Y coordinate to the data value using the Y-axis scale."""
    if scale.mode == "linear":
        return scale.slope * pixel_y + scale.intercept
    elif scale.mode == "log10":
        return 10 ** (scale.slope * pixel_y + scale.intercept)
    return None


def pixel_to_x(pixel_x: float, scale: AxisScale) -> Any:
    """Convert a pixel X coordinate to the data value using the X-axis scale."""
    if scale.mode == "linear":
        val = scale.slope * pixel_x + scale.intercept
        if scale.is_temporal:
            return safe_round(val, 2)
        return val
    elif scale.mode == "categorical":
        # Find nearest tick label
        if not scale.ticks:
            return None
        nearest = min(scale.ticks, key=lambda t: abs(pixel_x - t.get("pixel_x", 0)))
        return nearest["value"]
    return None


# ─── Legend Extraction ────────────────────────────────────────────────────────

def extract_legend_color_map(parser: SVGParser) -> dict[str, str]:
    """Build a mapping from stroke color (uppercase hex) → legend label text.

    Scans for short horizontal polyline/line indicators in the legend area
    and matches each to the nearest text label to its right.
    """
    vb = parser.viewbox
    clip = parser.clip_rect
    if not vb and not clip:
        return {}

    legend_y_min = (vb.height * 0.70) if vb else ((clip.bottom + 30) if clip else 500)
    color_map: dict[str, str] = {}

    def _walk_legend(el: ET.Element, matrix: Matrix, inh_stroke: str | None) -> None:
        local_mat = mat_mul(matrix, parse_transform(el.attrib.get("transform")))
        tag = local_name(el.tag)
        stroke = parser._resolve_stroke(el, inh_stroke)

        if tag in ("polyline", "line"):
            pts: list[tuple[float, float]] = []
            if tag == "polyline" and el.attrib.get("points"):
                pts = parse_points_attr(el.attrib["points"])
            elif tag == "line":
                x1 = parse_float(el.attrib.get("x1"))
                y1 = parse_float(el.attrib.get("y1"))
                x2 = parse_float(el.attrib.get("x2"))
                y2 = parse_float(el.attrib.get("y2"))
                if None not in (x1, y1, x2, y2):
                    pts = [(x1, y1), (x2, y2)]

            if pts and stroke:
                tpts = [mat_apply(local_mat, px, py) for px, py in pts]
                avg_y = sum(p[1] for p in tpts) / len(tpts)
                path_len = sum(
                    math.dist(tpts[i], tpts[i + 1]) for i in range(len(tpts) - 1)
                )
                # Legend indicator: short horizontal line in the legend area
                if avg_y >= legend_y_min and 5 <= path_len <= 120 and len(pts) <= 4:
                    sc = stroke.upper()
                    if sc not in color_map:
                        right_x = max(p[0] for p in tpts)
                        nearest = min(
                            (t for t in parser.texts
                             if t.x >= right_x - 10
                             and abs(t.y - avg_y) < 25
                             and re.search(r"[a-zA-Z]{2,}", t.text)
                             and not t.text.lower().startswith("source")),
                            key=lambda t: (abs(t.y - avg_y), abs(t.x - right_x)),
                            default=None,
                        )
                        if nearest:
                            color_map[sc] = nearest.text

        child_stroke = stroke or inh_stroke
        for child in el:
            _walk_legend(child, local_mat, child_stroke)

    _walk_legend(parser.root, identity(), None)
    return color_map


# ─── Series Extraction ────────────────────────────────────────────────────────

def extract_line_series(
    parser: SVGParser,
    x_scale: AxisScale,
    y_scale: AxisScale,
    legend_map: dict[str, str],
) -> list[dict[str, Any]]:
    """Extract data series from polylines (line/area charts).

    Each polyline with enough points that spans the chart area is treated
    as a data series.
    """
    clip = parser.clip_rect
    series_list: list[dict[str, Any]] = []
    used_colors = set()

    # Filter to significant polylines
    candidates = [
        pl for pl in parser.polylines
        if len(pl.points) >= 5 and _polyline_spans_chart(pl, clip)
    ]

    # Sort by number of points descending (most substantial first)
    candidates.sort(key=lambda pl: len(pl.points), reverse=True)

    for pl in candidates:
        color = (pl.stroke_color or "").upper()

        # Convert pixel points to data values
        data_points = []
        for px, py in pl.points:
            x_val = pixel_to_x(px, x_scale)
            y_val = pixel_to_y(py, y_scale)
            if x_val is not None and y_val is not None:
                data_points.append({
                    "x": safe_round(x_val, 2) if isinstance(x_val, float) else x_val,
                    "y": safe_round(y_val, 2),
                })

        if not data_points:
            continue

        # Determine series name from legend
        name = legend_map.get(color) or legend_map.get(pl.stroke_color or "")
        if not name:
            name = f"Series {len(series_list) + 1}"

        series_list.append({
            "name": name,
            "color": pl.stroke_color,
            "data_points": data_points,
        })
        used_colors.add(color)

    return series_list


def extract_bar_series(
    parser: SVGParser,
    x_scale: AxisScale,
    y_scale: AxisScale,
    classified: dict[str, Any],
) -> list[dict[str, Any]]:
    """Extract data series from bar chart rects.

    For horizontal bars: rect width → value (via x-axis scale),
                         rect y-position → category (matched to y-axis text).
    For vertical bars:   rect height → value (via y-axis scale),
                         rect x-position → category (matched to x-axis text).
    """
    bar_rects = _find_bar_rects(parser)
    if not bar_rects:
        return []

    clip = parser.clip_rect

    # Determine orientation: horizontal bars have consistent height, varying width
    heights = [r.height for r in bar_rects]
    widths = [r.width for r in bar_rects]
    height_spread = max(heights) - min(heights) if heights else 999
    width_spread = max(widths) - min(widths) if widths else 999
    is_horizontal = height_spread <= width_spread

    y_categories = classified.get("y_categories", [])

    data_points = []
    if is_horizontal:
        # Horizontal bars: value from right edge pixel_x, category from y-position
        for r in sorted(bar_rects, key=lambda r: r.y):
            bar_center_y = r.y + r.height / 2
            bar_right_x = r.x + r.width

            # Map bar right edge to value using x-axis scale
            value = pixel_to_x(bar_right_x, x_scale)
            if value is None and x_scale.mode != "index":
                value = r.width  # fallback

            # Find category label by matching y position to nearest text
            category = _match_category(bar_center_y, y_categories, "pixel_y")
            if category is None:
                category = f"Bar {len(data_points) + 1}"

            data_points.append({
                "x": category,
                "y": safe_round(value, 2) if isinstance(value, (int, float)) else value,
            })
    else:
        # Vertical bars: value from top edge pixel_y, category from x-position
        x_ticks = classified.get("x_ticks", [])
        x_cats = [{"pixel_x": t["pixel_x"], "text": t["text"]} for t in x_ticks]
        for r in sorted(bar_rects, key=lambda r: r.x):
            bar_center_x = r.x + r.width / 2
            bar_top_y = r.y

            value = pixel_to_y(bar_top_y, y_scale)
            category = _match_category(bar_center_x, x_cats, "pixel_x")
            if category is None:
                category = f"Bar {len(data_points) + 1}"

            data_points.append({
                "x": category,
                "y": safe_round(value, 2) if isinstance(value, (int, float)) else value,
            })

    if not data_points:
        return []

    return [{"name": "Data", "color": bar_rects[0].fill_color, "data_points": data_points}]


def _match_category(
    pixel_pos: float,
    categories: list[dict[str, Any]],
    pixel_key: str,
) -> str | None:
    """Find the nearest category label to a pixel position."""
    if not categories:
        return None
    nearest = min(categories, key=lambda c: abs(pixel_pos - c[pixel_key]))
    if abs(pixel_pos - nearest[pixel_key]) > 20:
        return None
    return nearest.get("text", "")


# ─── Output Builder ───────────────────────────────────────────────────────────

def build_output(
    parser: SVGParser,
    chart_type: str,
    classified: dict[str, Any],
    x_scale: AxisScale,
    y_scale: AxisScale,
    series: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build the final JSON output structured for LLM consumption."""

    # Determine axis labels
    subtitle = classified.get("subtitle")
    y_axis_label = subtitle  # In LSEG charts, the subtitle IS the y-axis unit
    x_axis_label = _infer_x_axis_label(x_scale, classified.get("x_ticks", []))

    # X-axis type
    if x_scale.is_temporal:
        x_type = "temporal"
    elif x_scale.mode == "categorical":
        x_type = "categorical"
    else:
        x_type = "numeric"

    # Y-axis scale type
    y_scale_name = "logarithmic" if y_scale.mode == "log10" else "linear"

    # Extract tick value lists — prefer corrected values from scale (e.g.,
    # abbreviated "00"→"2000") over raw SVG text when the scale has them.
    if x_scale.ticks:
        x_tick_values = [t["value"] for t in x_scale.ticks]
    else:
        x_tick_values = [t["text"] for t in classified.get("x_ticks", [])]
    y_tick_values = [t["value"] for t in classified.get("y_ticks", [])]

    # For bar charts, also include categorical y-axis
    if chart_type == "bar" and classified.get("y_categories"):
        y_type = "categorical"
        y_tick_values = [c["text"] for c in classified["y_categories"]]
    else:
        y_type = "numeric"

    return {
        "_source_type": (
            "graph_extracted_data \u2014 Numerical data extracted directly from the SVG chart. "
            "Use THIS section for all trend analysis, numbers, comparisons, and data-driven answers. "
            "NEVER use the web_evidence section for numbers or trend directions."
        ),
        "chart_title": classified.get("title"),
        "chart_type": chart_type,
        "subtitle": subtitle,
        "source": classified.get("source"),
        "x_axis": {
            "label": x_axis_label,
            "type": x_type,
            "scale": "linear",
            "tick_values": x_tick_values,
        },
        "y_axis": {
            "label": y_axis_label,
            "type": y_type,
            "scale": y_scale_name,
            "tick_values": y_tick_values,
        },
        "series": series,
    }


def _infer_x_axis_label(x_scale: AxisScale, x_ticks: list[dict]) -> str | None:
    """Infer a human-readable x-axis label from the tick data."""
    if not x_ticks:
        return None
    if x_scale.is_temporal:
        # Check if ticks are just years vs full dates
        sample = x_ticks[0].get("text", "")
        if re.match(r"^\d{4}$", sample.strip()):
            return "Year"
        return "Date"
    if x_scale.mode == "categorical":
        return None
    # Numeric non-temporal
    return None


# ─── Main Analysis Function ──────────────────────────────────────────────────

def analyze_svg(svg_path: str | Path) -> dict[str, Any]:
    """Core function: analyze an SVG chart file and return structured JSON data.

    Pipeline:
      1. Parse SVG XML → extract text, polyline, rect elements
      2. Detect chart type (line / area / bar / stacked_area)
      3. Classify text elements → title, subtitle, axis ticks, legend
      4. Build axis scale mappers (linear / log10 / categorical)
      5. Extract data series with pixel → value conversion
      6. Match series to legend labels via stroke color
      7. Assemble JSON output for LLM consumption
    """
    # Phase 1: Parse SVG
    parser = SVGParser(svg_path)

    # Phase 2: Detect chart type
    chart_type = detect_chart_type(parser)

    # Phase 3: Classify text elements
    classified = classify_texts(parser)

    # Phase 4: Build axis scales
    y_scale = build_y_scale(classified["y_ticks"])
    x_scale = build_x_scale(classified["x_ticks"])

    # Phase 5: Extract legend color map
    legend_map = extract_legend_color_map(parser)

    # Phase 6: Extract data series
    if chart_type == "bar":
        series = extract_bar_series(parser, x_scale, y_scale, classified)
    else:
        series = extract_line_series(parser, x_scale, y_scale, legend_map)

    # Phase 7: Build output
    output = build_output(parser, chart_type, classified, x_scale, y_scale, series)

    return output


# ═══════════════════════════════════════════════════════════════════════════════
# EVIDENCE ENRICHMENT — Web scraping via RSS to explain WHY chart events happened
# ═══════════════════════════════════════════════════════════════════════════════

_EVIDENCE_UA = "NOVA-C-EvidenceBot/1.0 (+chart-evidence; hackathon)"
_EVIDENCE_TIMEOUT = 15
_MAX_ARTICLES_PER_EVENT = 8
_MAX_EVENTS_PER_CHART = 10
_RATE_LIMIT_SEC = 0.6


class _HTMLTextExtractor(HTMLParser):
    """Strip HTML tags and extract readable text."""

    def __init__(self, max_chars: int = 1200):
        super().__init__()
        self.parts: list[str] = []
        self.max_chars = max_chars
        self._skip = False

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self._skip = True
        if tag in ("p", "br", "div", "li", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript"}:
            self._skip = False

    def handle_data(self, data):
        if not self._skip:
            d = data.strip()
            if d:
                self.parts.append(d + " ")

    def get_text(self) -> str:
        text = "".join(self.parts)
        text = re.sub(r"\n\s*\n+", "\n\n", text)
        text = re.sub(r"[ \t]+", " ", text)
        return text.strip()[: self.max_chars]


def _evidence_fetch_url(url: str, timeout: int = _EVIDENCE_TIMEOUT, retries: int = 2) -> str:
    """Fetch URL content with retries and rate-limiting."""
    headers = {
        "User-Agent": _EVIDENCE_UA,
        "Accept": "application/rss+xml, application/xml;q=0.9, text/html;q=0.8, */*;q=0.7",
    }
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                ct = r.headers.get("Content-Type", "")
                charset = "utf-8"
                m = re.search(r"charset=([^\s;]+)", ct, re.I)
                if m:
                    charset = m.group(1)
                try:
                    return raw.decode(charset, errors="ignore")
                except Exception:
                    return raw.decode("utf-8", errors="ignore")
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(_RATE_LIMIT_SEC * (attempt + 1))
    raise last_err  # type: ignore[misc]


def _parse_rss_feed(xml_text: str) -> list[dict[str, str]]:
    """Parse RSS 2.0 / Atom feeds into article dicts."""
    items: list[dict[str, str]] = []
    xml_text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", (xml_text or "").strip())
    if not xml_text:
        return items
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items

    # RSS 2.0
    channel = root.find("channel")
    if channel is not None:
        for it in channel.findall("item"):
            title = (it.findtext("title") or "").strip()
            link = (it.findtext("link") or "").strip()
            pub = (it.findtext("pubDate") or "").strip()
            src_el = it.find("source")
            source = src_el.text.strip() if src_el is not None and src_el.text else ""
            desc = html.unescape((it.findtext("description") or "").strip())
            desc = re.sub(r"<[^>]+>", " ", desc)
            desc = re.sub(r"\s+", " ", desc).strip()
            items.append({
                "title": html.unescape(title), "link": link,
                "published": pub, "source": source, "snippet": desc[:600],
            })
        return items

    # Atom fallback
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for entry in root.findall("atom:entry", ns):
        title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip()
        link = ""
        for l_el in entry.findall("atom:link", ns):
            if l_el.attrib.get("rel", "alternate") == "alternate":
                link = l_el.attrib.get("href", "")
                break
        pub = (entry.findtext("atom:updated", default="", namespaces=ns) or "").strip()
        summary = (entry.findtext("atom:summary", default="", namespaces=ns) or "").strip()
        items.append({
            "title": html.unescape(title), "link": link,
            "published": pub, "source": "",
            "snippet": re.sub(r"\s+", " ", html.unescape(summary)).strip()[:600],
        })
    return items


def _search_news_rss(query: str, max_results: int = _MAX_ARTICLES_PER_EVENT) -> list[dict[str, str]]:
    """Search Google News + Bing News RSS, deduplicate, return top results."""
    q = urllib.parse.quote_plus(query)
    feeds = [
        ("GoogleNews", f"https://news.google.com/rss/search?q={q}&hl=en&gl=US&ceid=US:en"),
        ("BingNews", f"https://www.bing.com/news/search?q={q}&format=rss&mkt=en-US"),
    ]
    all_items: list[dict[str, str]] = []
    for name, url in feeds:
        try:
            xml_text = _evidence_fetch_url(url)
            items = _parse_rss_feed(xml_text)
            for it in items:
                it["feed"] = name
            all_items.extend(items)
        except Exception:
            pass
        time.sleep(_RATE_LIMIT_SEC)

    seen: set[str] = set()
    deduped: list[dict[str, str]] = []
    for it in all_items:
        link = it.get("link", "")
        if link and link not in seen:
            seen.add(link)
            deduped.append(it)
    return deduped[:max_results]


def _evt_year_label(x: Any) -> str:
    """Convert x value to a year-ish label for queries."""
    if isinstance(x, str):
        return x
    if isinstance(x, (int, float)):
        r = round(float(x))
        if 1900 <= r <= 2100:
            return str(r)
        return str(x)
    return str(x)


def _detect_notable_events(chart_data: dict) -> list[dict[str, Any]]:
    """Detect notable events directly from raw chart data_points."""
    events: list[dict[str, Any]] = []

    for series in chart_data.get("series", []):
        label = series.get("name", "series")
        raw_points = series.get("data_points", [])

        # Filter valid points and sort by x
        points = [p for p in raw_points if p.get("y") is not None and p.get("x") is not None]
        if len(points) < 3:
            continue

        points.sort(key=lambda p: (float(p["x"]) if isinstance(p["x"], (int, float)) else 0))
        ys = [p["y"] for p in points]
        xs = [p["x"] for p in points]

        y_range = max(ys) - min(ys)
        if y_range == 0:
            continue

        # 1. Sharp movements between consecutive points (>20% of range)
        for i in range(len(ys) - 1):
            delta = ys[i + 1] - ys[i]
            pct = abs(delta) / y_range * 100
            if pct >= 20:
                direction = "down" if delta < 0 else "up"
                etype = "sharp_dip" if direction == "down" else "sharp_rise"
                events.append({
                    "event_type": etype,
                    "series_label": label,
                    "description": (
                        f"{label}: {'dropped' if direction == 'down' else 'rose'} "
                        f"by {abs(delta):.2f} ({pct:.0f}% of range) "
                        f"from {_evt_year_label(xs[i])} to {_evt_year_label(xs[i + 1])}"
                    ),
                    "x_start": xs[i],
                    "x_end": xs[i + 1],
                    "magnitude": pct,
                })

        # 2. Sliding-window movements (3-point windows for broader trends)
        window = 3
        if len(ys) >= window + 1:
            for i in range(len(ys) - window):
                delta = ys[i + window] - ys[i]
                pct = abs(delta) / y_range * 100
                if pct >= 35:
                    direction = "down" if delta < 0 else "up"
                    etype = "sharp_dip" if direction == "down" else "sharp_rise"
                    events.append({
                        "event_type": etype,
                        "series_label": label,
                        "description": (
                            f"{label}: {'declined' if direction == 'down' else 'grew'} "
                            f"by {abs(delta):.2f} ({pct:.0f}% of range) "
                            f"from {_evt_year_label(xs[i])} to {_evt_year_label(xs[i + window])}"
                        ),
                        "x_start": xs[i],
                        "x_end": xs[i + window],
                        "magnitude": pct * 0.9,
                    })

        # 3. Global peak
        max_idx = ys.index(max(ys))
        events.append({
            "event_type": "peak",
            "series_label": label,
            "description": f"{label}: peak of {ys[max_idx]:.2f} at {_evt_year_label(xs[max_idx])}",
            "x_start": xs[max_idx],
            "x_end": None,
            "magnitude": 50,
        })

        # 4. Global trough
        min_idx = ys.index(min(ys))
        events.append({
            "event_type": "trough",
            "series_label": label,
            "description": f"{label}: trough of {ys[min_idx]:.2f} at {_evt_year_label(xs[min_idx])}",
            "x_start": xs[min_idx],
            "x_end": None,
            "magnitude": 40,
        })

    # Sort by magnitude descending, deduplicate, limit
    events.sort(key=lambda e: e["magnitude"], reverse=True)
    filtered: list[dict[str, Any]] = []
    for ev in events:
        is_dup = any(
            ex["series_label"] == ev["series_label"]
            and _evt_year_label(ex["x_start"]) == _evt_year_label(ev["x_start"])
            and ex["event_type"] == ev["event_type"]
            for ex in filtered
        )
        if not is_dup:
            filtered.append(ev)
        if len(filtered) >= _MAX_EVENTS_PER_CHART:
            break
    return filtered


def _build_evidence_search_query(event: dict[str, Any], chart_title: str) -> str:
    """Build a targeted web search query for a notable event."""
    parts: list[str] = []
    if chart_title:
        clean = re.sub(r"^\d+\.\s*", "", chart_title).strip()
        parts.append(clean)

    label = event.get("series_label", "")
    if label and label.lower() not in (chart_title or "").lower():
        parts.append(label)

    year_start = _evt_year_label(event.get("x_start", ""))
    year_end = _evt_year_label(event.get("x_end")) if event.get("x_end") else None

    if year_start and re.match(r"\d{4}$", year_start):
        if year_end and re.match(r"\d{4}$", year_end) and year_end != year_start:
            parts.append(f"{year_start}-{year_end}")
        else:
            parts.append(year_start)

    etype = event.get("event_type", "")
    if etype in ("sharp_dip", "trough"):
        parts.append("decline fall reason why")
    elif etype in ("sharp_rise", "peak"):
        parts.append("increase rise reason why")
    else:
        parts.append("explained why")

    return " ".join(parts)


def enrich_with_evidence(chart_data: dict[str, Any]) -> dict[str, Any]:
    """Given chart analyzer output, detect notable events and fetch web evidence.

    Returns a dict ready to be serialised as _evidence.json.
    """
    chart_title = chart_data.get("chart_title", "Unknown Chart")
    chart_subtitle = chart_data.get("subtitle")
    chart_type = chart_data.get("chart_type", "line")

    print(f"\n{'=' * 60}")
    print(f"Evidence Enricher: {chart_title}")
    print(f"{'=' * 60}")

    events = _detect_notable_events(chart_data)

    if not events:
        print("  No notable events detected.")
        return _assemble_evidence_output(chart_title, chart_subtitle, chart_type, [])

    print(f"  Found {len(events)} notable events:")
    for i, ev in enumerate(events, 1):
        print(f"    {i}. [{ev['event_type']}] {ev['description']}")

    # Fetch evidence for each event
    evidence_items: list[dict[str, Any]] = []
    for ev in events:
        query = _build_evidence_search_query(ev, chart_title)
        ev["search_query"] = query
        print(f"  Searching: {query}")

        try:
            articles = _search_news_rss(query)

            # Year-boost scoring: prioritise articles mentioning the relevant year
            year_str = _evt_year_label(ev.get("x_start", ""))
            if re.match(r"\d{4}$", year_str):
                scored: list[tuple[float, dict]] = []
                for art in articles:
                    score = 0.0
                    blob = (
                        art.get("title", "") + " " + art.get("snippet", "")
                        + " " + art.get("published", "")
                    ).lower()
                    if year_str in blob:
                        score += 2.0
                    y = int(year_str)
                    for dy in [y - 1, y + 1]:
                        if str(dy) in blob:
                            score += 0.5
                    for word in (chart_title or "").lower().split():
                        if len(word) > 3 and word in blob:
                            score += 0.3
                    scored.append((score, art))
                scored.sort(key=lambda x: x[0], reverse=True)
                articles = [s[1] for s in scored]

            evidence_items.append({
                "event_type": ev["event_type"],
                "series_label": ev["series_label"],
                "description": ev["description"],
                "time_window": {"start": ev["x_start"], "end": ev.get("x_end")},
                "magnitude": round(ev["magnitude"], 2),
                "search_query": query,
                "articles_found": len(articles),
                "articles": [
                    {
                        "title": a.get("title", ""),
                        "link": a.get("link", ""),
                        "published": a.get("published", ""),
                        "source": a.get("source", ""),
                        "snippet": a.get("snippet", "")[:500],
                        "feed": a.get("feed", ""),
                    }
                    for a in articles[:_MAX_ARTICLES_PER_EVENT]
                ],
            })
        except Exception as e:
            print(f"  WARN: Failed for '{ev['description']}': {e}")
            evidence_items.append({
                "event_type": ev["event_type"],
                "series_label": ev["series_label"],
                "description": ev["description"],
                "time_window": {"start": ev["x_start"], "end": ev.get("x_end")},
                "magnitude": round(ev["magnitude"], 2),
                "search_query": query,
                "articles_found": 0,
                "articles": [],
                "error": str(e),
            })
        time.sleep(_RATE_LIMIT_SEC)

    return _assemble_evidence_output(chart_title, chart_subtitle, chart_type, evidence_items)


def _assemble_evidence_output(
    title: str,
    subtitle: str | None,
    chart_type: str,
    evidence_items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build the final evidence JSON structure with Q&A pairs."""
    qna_pairs: list[dict[str, Any]] = []
    for item in evidence_items:
        if not item.get("articles"):
            continue
        etype = item["event_type"]
        tw = item.get("time_window", {})

        if etype in ("sharp_dip", "trough"):
            question = f"Why did {item['series_label']} decline around {_evt_year_label(tw.get('start', ''))}?"
        elif etype in ("sharp_rise", "peak"):
            question = f"Why did {item['series_label']} increase around {_evt_year_label(tw.get('start', ''))}?"
        else:
            question = (
                f"What explains the notable event in {item['series_label']} "
                f"around {_evt_year_label(tw.get('start', ''))}?"
            )

        headlines = [a["title"] for a in item["articles"][:5] if a.get("title")]
        snippets = [a["snippet"] for a in item["articles"][:3] if a.get("snippet")]

        answer_parts = [
            "Based on news sources, the following factors may be associated with this event:",
            "",
        ]
        for j, h in enumerate(headlines, 1):
            answer_parts.append(f"  {j}. {h}")
        if snippets:
            answer_parts.append("")
            answer_parts.append("Key context:")
            for s in snippets:
                answer_parts.append(f"  - {s[:200]}{'...' if len(s) > 200 else ''}")
        answer_parts.append("")
        answer_parts.append(
            "Note: These are possible drivers identified from news sources "
            "and should not be interpreted as confirmed causes."
        )

        qna_pairs.append({
            "question": question,
            "answer": "\n".join(answer_parts),
            "event_type": etype,
            "time_window": tw,
            "source_count": len(item["articles"]),
        })

    total_articles = sum(item.get("articles_found", 0) for item in evidence_items)

    return {
        "chart_title": title,
        "chart_subtitle": subtitle,
        "chart_type": chart_type,
        "generated_at": datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "events_detected": len(evidence_items),
        "total_articles_found": total_articles,
        "notable_events": evidence_items,
        "qna_ready": qna_pairs,
        "disclaimer": (
            "Evidence is retrieved from public RSS news feeds (Google News, Bing News). "
            "Headlines and snippets are presented as-is from their original sources. "
            "These are possible drivers and should not be interpreted as confirmed causes."
        ),
    }


# ─── CLI ──────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Extract chart data from SVG files and output JSON + web evidence."
    )
    ap.add_argument(
        "svg_path", nargs="?", default=None,
        help="Path to an SVG file. If omitted, processes all SVGs in 'Chart SVGs/'.",
    )
    ap.add_argument("--output", "-o", help="Output JSON file path.")
    ap.add_argument("--compact", action="store_true", help="Compact JSON output.")
    ap.add_argument("--no-evidence", action="store_true",
                    help="Skip web evidence scraping (only produce chart data JSON).")
    args = ap.parse_args(argv or sys.argv[1:])

    indent = None if args.compact else 2

    # ── Batch mode ────────────────────────────────────────────────────────
    if args.svg_path is None:
        svg_dir = DEFAULT_SVG_DIR
        files = sorted(svg_dir.glob("*.svg")) + sorted(svg_dir.glob("*.xml"))
        if not files:
            print(f"No SVG/XML files found in {svg_dir}")
            return 1
        output_dir = DEFAULT_OUTPUT_DIR
        output_dir.mkdir(parents=True, exist_ok=True)
        errors = 0
        for f in files:
            out_name = re.sub(r"[^A-Za-z0-9._-]+", "_", f.stem).strip("_") + ".json"
            out_path = output_dir / out_name
            try:
                result = analyze_svg(f)
                # ── Evidence enrichment (merged into same file) ─────────
                if not args.no_evidence:
                    try:
                        evidence = enrich_with_evidence(result)
                        result["web_evidence"] = {
                            "_source_type": (
                                "web_scraped_evidence \u2014 News articles explaining WHY chart events happened. "
                                "Use ONLY for causal explanations when asked 'why' something happened. "
                                "Use hedged language (e.g. 'may be attributed to', 'possibly driven by'). "
                                "NEVER use this section for numbers, trend directions, or data analysis."
                            ),
                            **evidence,
                        }
                    except Exception as exc:
                        print(f"WARN evidence {f.name}: {exc}")

                # ── ML Forecast (line/area/stacked_area charts) ──────
                if result.get("chart_type") in {"line", "area", "stacked_area"}:
                    x_tick_values = result.get("x_axis", {}).get("tick_values", [])
                    all_forecasts: list[dict[str, Any]] = []
                    for series in result.get("series", []):
                        try:
                            points = series["data_points"]
                            forecast, model_meta = time_series_forecast_plain(
                                points=points,
                                x_tick_values=x_tick_values,
                                periods=5,
                            )
                            all_forecasts.append({
                                "series_label": series.get("name", "series"),
                                "forecast": forecast,
                                "model_meta": model_meta,
                            })
                        except Exception as forecast_exc:
                            print(f"\u26a0 Forecast skipped for {f.name}/{series.get('name')}: {forecast_exc}")
                    if all_forecasts:
                        try:
                            save_all_forecasts_to_json(
                                chart_file=f.stem,
                                chart_type="line",
                                all_forecasts=all_forecasts,
                                periods=5,
                            )
                        except Exception as exc:
                            print(f"\u26a0 Forecast save failed for {f.name}: {exc}")

                series_count = len(result.get("series", []))
                points_total = sum(len(s.get("data_points", [])) for s in result.get("series", []))
                ev_events = result.get("web_evidence", {}).get("events_detected", 0)
                ev_articles = result.get("web_evidence", {}).get("total_articles_found", 0)
                out_path.write_text(
                    json.dumps(result, indent=indent, ensure_ascii=False, default=str) + "\n",
                    encoding="utf-8",
                )
                print(f"OK  {f.name} -> {out_path.name}  "
                      f"[{result.get('chart_type', '?')}] "
                      f"{series_count} series, {points_total} points"
                      f"{f', {ev_events} events, {ev_articles} articles' if ev_events else ''}")

            except Exception as exc:
                print(f"ERR {f.name}: {exc}")
                errors += 1

        # ── Auto-generate interactive charts ──────────────────────────
        if not errors:
            try:
                from json_to_chart import main as chart_main
                print("\n── Generating interactive HTML charts ──")
                chart_main()
            except Exception as exc:
                print(f"WARN chart generation: {exc}")

        return 1 if errors else 0

    # ── Single file mode ──────────────────────────────────────────────────
    svg_path = Path(args.svg_path)
    if not svg_path.exists():
        print(f"File not found: {svg_path}")
        return 1

    try:
        result = analyze_svg(svg_path)
    except Exception as exc:
        print(f"Error analyzing {svg_path}: {exc}")
        return 1

    # ── Evidence enrichment (merged into same result) ──────────────
    if not args.no_evidence:
        try:
            evidence = enrich_with_evidence(result)
            result["web_evidence"] = {
                "_source_type": (
                    "web_scraped_evidence \u2014 News articles explaining WHY chart events happened. "
                    "Use ONLY for causal explanations when asked 'why' something happened. "
                    "Use hedged language (e.g. 'may be attributed to', 'possibly driven by'). "
                    "NEVER use this section for numbers, trend directions, or data analysis."
                ),
                **evidence,
            }
        except Exception as exc:
            print(f"WARN evidence: {exc}", file=sys.stderr)

    # ── ML Forecast (line/area/stacked_area charts) ──────────────
    if result.get("chart_type") in {"line", "area", "stacked_area"}:
        x_tick_values = result.get("x_axis", {}).get("tick_values", [])
        all_forecasts: list[dict[str, Any]] = []
        for series in result.get("series", []):
            try:
                points = series["data_points"]
                forecast, model_meta = time_series_forecast_plain(
                    points=points,
                    x_tick_values=x_tick_values,
                    periods=5,
                )
                all_forecasts.append({
                    "series_label": series.get("name", "series"),
                    "forecast": forecast,
                    "model_meta": model_meta,
                })
            except Exception as forecast_exc:
                print(f"\u26a0 Forecast skipped for {series.get('name')}: {forecast_exc}")
        if all_forecasts:
            try:
                save_all_forecasts_to_json(
                    chart_file=svg_path.stem,
                    chart_type="line",
                    all_forecasts=all_forecasts,
                    periods=5,
                )
            except Exception as exc:
                print(f"\u26a0 Forecast save failed: {exc}")

    json_text = json.dumps(result, indent=indent, ensure_ascii=False, default=str)

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json_text + "\n", encoding="utf-8")
        print(f"OK  {out_path}")

        # ── Auto-generate interactive chart ───────────────────────
        try:
            from json_to_chart import process_file as gen_chart
            print("\n── Generating interactive HTML chart ──")
            chart_html = out_path.with_suffix(".html")
            chart_html = Path(__file__).resolve().parent / "charts" / chart_html.name.replace(".json", ".html")
            gen_chart(out_path, chart_html)
        except Exception as exc:
            print(f"WARN chart generation: {exc}")

        # ── Auto-call LLM for summary ────────────────────────────
        try:
            from chart_api import _call_llm
            print("\n── Sending to LLM for summary ──")
            import uuid
            chart_json = json_text
            summary = _call_llm(chart_json)
            chart_id = uuid.uuid4().hex[:12]
            print(f"\nChart ID: {chart_id}")
            print(f"\nSummary:\n{summary}")
        except Exception as exc:
            print(f"WARN LLM summary: {exc}")
    else:
        print(json_text)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
