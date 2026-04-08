"""
Flask API Server — Orchestrates the full SVG chart analysis pipeline.

Endpoints:
  POST /api/upload          Upload SVG → full pipeline → return results
  POST /api/chat            Follow-up question about an analyzed chart
  GET  /api/chart/<id>/svg  Serve the uploaded SVG file
  GET  /api/chart/<id>/html Serve the recreated interactive chart HTML
  GET  /api/chart/<id>/forecast      Serve forecast JSON
  GET  /api/chart/<id>/forecast-html Serve forecast interactive chart HTML
"""

import json
import os
import re
import sys
import uuid
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, request, send_file
from flask_cors import CORS

# ── Ensure backend/ is importable ─────────────────────────────────────────────
BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))

load_dotenv(PROJECT_ROOT / ".env")

from svg_chart_analyzer import analyze_svg, enrich_with_evidence, time_series_forecast_plain, save_all_forecasts_to_json
from svg_chart_comparison import validate_charts_compatible, build_comparison_output
from json_to_chart import generate_chart, process_file as generate_chart_html
from chart_api import _call_llm

# ── Directories ───────────────────────────────────────────────────────────────
UPLOAD_DIR = PROJECT_ROOT / "uploads"
OUTPUT_DIR = PROJECT_ROOT / "output"
CHARTS_DIR = BACKEND_DIR / "charts"
ML_DIR = PROJECT_ROOT / "ML Prediction Output"
FORECAST_CHARTS_DIR = BACKEND_DIR / "forecast_charts"

for d in (UPLOAD_DIR, OUTPUT_DIR, CHARTS_DIR, ML_DIR, FORECAST_CHARTS_DIR):
    d.mkdir(parents=True, exist_ok=True)

# ── App ───────────────────────────────────────────────────────────────────────
app = Flask(__name__)
CORS(app)

# In-memory store: chart_id → metadata
_store: dict[str, dict] = {}

# In-memory store: comparison_id → comparison metadata
_comparison_store: dict[str, dict] = {}

ALLOWED_EXTENSIONS = {".svg", ".xml"}
MAX_FILE_SIZE = 10 * 1024 * 1024  # 10 MB


def _safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", Path(name).stem).strip("_") or "chart"


# ═══════════════════════════════════════════════════════════════════════════════
# POST /api/upload — Full pipeline
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/api/upload", methods=["POST"])
def upload_svg():
    if "file" not in request.files:
        return jsonify({"ok": False, "error": "No file provided."}), 400

    file = request.files["file"]
    if not file.filename:
        return jsonify({"ok": False, "error": "Empty filename."}), 400

    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        return jsonify({"ok": False, "error": f"Invalid file type '{ext}'. Upload .svg or .xml."}), 400

    # Read and validate size
    file_data = file.read()
    if len(file_data) > MAX_FILE_SIZE:
        return jsonify({"ok": False, "error": "File too large (max 10 MB)."}), 400

    chart_id = uuid.uuid4().hex[:12]
    safe = _safe_name(file.filename)

    # Save uploaded SVG
    svg_path = UPLOAD_DIR / f"{chart_id}_{safe}.svg"
    svg_path.write_bytes(file_data)

    # ── Step 1: Analyze SVG → structured JSON ─────────────────────────────
    try:
        chart_data = analyze_svg(str(svg_path))
    except Exception as exc:
        return jsonify({"ok": False, "error": f"Analysis failed: {exc}"}), 500

    # ── Step 2: Evidence enrichment ───────────────────────────────────────
    try:
        evidence = enrich_with_evidence(chart_data)
        chart_data["web_evidence"] = {
            "_source_type": (
                "web_scraped_evidence — News articles explaining WHY chart events happened. "
                "Use ONLY for causal explanations when asked 'why' something happened."
            ),
            **evidence,
        }
    except Exception as exc:
        print(f"WARN evidence: {exc}")

    # Save JSON
    json_path = OUTPUT_DIR / f"{chart_id}_{safe}.json"
    json_path.write_text(
        json.dumps(chart_data, indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )

    # ── Step 3: Generate recreated interactive HTML chart ─────────────────
    chart_html_path = CHARTS_DIR / f"{chart_id}_{safe}.html"
    try:
        generate_chart_html(json_path, chart_html_path)
    except Exception as exc:
        print(f"WARN chart HTML: {exc}")

    # ── Step 4: ML Forecast (line/area/stacked_area only) ─────────────────
    forecast_data = None
    forecast_html_available = False
    if chart_data.get("chart_type") in {"line", "area", "stacked_area"}:
        x_tick_values = chart_data.get("x_axis", {}).get("tick_values", [])
        all_forecasts = []

        for series in chart_data.get("series", []):
            try:
                points = series["data_points"]
                forecast_pts, model_meta = time_series_forecast_plain(
                    points=points,
                    x_tick_values=x_tick_values,
                    periods=5,
                )
                all_forecasts.append({
                    "series_label": series.get("name", "series"),
                    "color": series.get("color"),
                    "historical_points": points,
                    "forecast": forecast_pts,
                    "model_meta": model_meta,
                })
            except Exception as exc:
                print(f"WARN forecast for {series.get('name')}: {exc}")

        if all_forecasts:
            try:
                save_all_forecasts_to_json(
                    chart_file=f"{chart_id}_{safe}",
                    chart_type="line",
                    all_forecasts=all_forecasts,
                    periods=5,
                )
            except Exception as exc:
                print(f"WARN forecast save: {exc}")

            # Build forecast data for API response
            forecast_data = {
                "series": [
                    {
                        "series_label": f["series_label"],
                        "forecast_points": [{"x": x, "y": y} for x, y in f["forecast"]],
                        "model": f["model_meta"],
                    }
                    for f in all_forecasts
                ],
            }

            # Generate forecast HTML using json_to_chart-compatible JSON
            try:
                _generate_forecast_html(chart_id, safe, chart_data, all_forecasts)
                forecast_html_available = True
            except Exception as exc:
                print(f"WARN forecast HTML: {exc}")

    # ── Step 5: LLM Summary ──────────────────────────────────────────────
    summary = ""
    try:
        prompt = json.dumps(chart_data, indent=2, ensure_ascii=False, default=str)
        summary = _call_llm(prompt)
    except Exception as exc:
        summary = f"[LLM unavailable: {exc}]"

    # Build forecast HTML path for serving
    forecast_html_path = str(FORECAST_CHARTS_DIR / f"{chart_id}_{safe}_forecast.html")

    # Store for follow-up questions
    _store[chart_id] = {
        "chart_data": chart_data,
        "svg_path": str(svg_path),
        "json_path": str(json_path),
        "chart_html_path": str(chart_html_path),
        "forecast_html_path": forecast_html_path,
        "summary": summary,
        "forecast_data": forecast_data,
        "forecast_html_available": forecast_html_available,
    }

    return jsonify({
        "ok": True,
        "chart_id": chart_id,
        "chart_title": chart_data.get("chart_title", "Unknown"),
        "chart_type": chart_data.get("chart_type", "unknown"),
        "summary": summary,
        "has_forecast": forecast_data is not None,
        "forecast": forecast_data,
    })


def _generate_forecast_html(chart_id, safe, chart_data, all_forecasts):
    """Build a Plotly HTML chart showing historical data + forecast for ALL series."""
    import plotly.graph_objects as go

    # Color palette for forecasts if original color is missing
    FORECAST_COLORS = [
        "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
        "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf",
    ]

    fig = go.Figure()

    for idx, entry in enumerate(all_forecasts):
        label = entry["series_label"]
        hist_pts = entry["historical_points"]
        fore_pts = entry["forecast"]
        color = entry.get("color") or FORECAST_COLORS[idx % len(FORECAST_COLORS)]

        hist_x = [p["x"] for p in hist_pts]
        hist_y = [p["y"] for p in hist_pts]
        fore_x = [p[0] for p in fore_pts]
        fore_y = [p[1] for p in fore_pts]

        # Historical trace
        fig.add_trace(go.Scatter(
            x=hist_x, y=hist_y,
            mode="lines+markers",
            name=f"{label} (Historical)",
            line=dict(color=color),
            marker=dict(size=4),
            legendgroup=label,
        ))

        # Forecast trace — connect from last historical point
        bridge_x = [hist_x[-1]] + fore_x
        bridge_y = [hist_y[-1]] + fore_y

        fig.add_trace(go.Scatter(
            x=bridge_x, y=bridge_y,
            mode="lines+markers",
            name=f"{label} (Forecast)",
            line=dict(color=color, dash="dash"),
            marker=dict(symbol="diamond", size=7),
            legendgroup=label,
        ))

    title = chart_data.get("chart_title", "Chart")
    fig.update_layout(
        title=dict(text=f"{title} — ML Forecast (Linear Regression)", x=0.5),
        template="plotly_white",
        hovermode="closest",
        legend=dict(orientation="h", yanchor="bottom", y=-0.25, xanchor="center", x=0.5),
        xaxis_title=chart_data.get("x_axis", {}).get("label", ""),
        yaxis_title=chart_data.get("y_axis", {}).get("label", ""),
    )

    out_path = FORECAST_CHARTS_DIR / f"{chart_id}_{safe}_forecast.html"
    fig.write_html(str(out_path), include_plotlyjs=True, full_html=True)


# ═══════════════════════════════════════════════════════════════════════════════
# POST /api/chat — Follow-up questions
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/api/chat", methods=["POST"])
def chat():
    body = request.get_json(silent=True)
    if not body:
        return jsonify({"ok": False, "error": "Invalid JSON body."}), 400

    chart_id = body.get("chart_id", "").strip()
    question = body.get("question", "").strip()

    if not chart_id or chart_id not in _store:
        return jsonify({"ok": False, "error": "Chart not found. Upload an SVG first."}), 404

    if not question:
        return jsonify({"ok": False, "error": "Question is empty."}), 400

    chart_data = _store[chart_id]["chart_data"]
    chart_json = json.dumps(chart_data, indent=2, ensure_ascii=False, default=str)
    prompt = (
        f"{chart_json}\n\n{question}\n\n"
        "Answer the question in 5-6 concise bullet points.\n"
        "IMPORTANT: For EVERY point, include the source as a clickable hyperlink in Markdown format: [Source Title](URL).\n"
        "Extract source URLs from the web_evidence section in the chart data above.\n"
        "If a point comes from the chart data itself, cite 'Chart Data' as the source.\n"
        "Do not provide any point without a source link."
    )

    try:
        answer = _call_llm(prompt)
    except Exception as exc:
        answer = f"[LLM error: {exc}]"

    return jsonify({"ok": True, "answer": answer})


# ═══════════════════════════════════════════════════════════════════════════════
# GET endpoints — Serve files
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/api/chart/<chart_id>/svg")
def serve_svg(chart_id):
    entry = _store.get(chart_id)
    if not entry:
        return jsonify({"ok": False, "error": "Chart not found."}), 404
    path = Path(entry["svg_path"])
    if not path.exists():
        return jsonify({"ok": False, "error": "SVG file missing."}), 404
    return send_file(str(path), mimetype="image/svg+xml")


@app.route("/api/chart/<chart_id>/html")
def serve_chart_html(chart_id):
    entry = _store.get(chart_id)
    if not entry:
        return jsonify({"ok": False, "error": "Chart not found."}), 404
    path = Path(entry["chart_html_path"])
    if not path.exists():
        return jsonify({"ok": False, "error": "Chart HTML not generated."}), 404
    return send_file(str(path), mimetype="text/html")


@app.route("/api/chart/<chart_id>/forecast-html")
def serve_forecast_html(chart_id):
    entry = _store.get(chart_id)
    if not entry or not entry.get("forecast_html_available"):
        return jsonify({"ok": False, "error": "Forecast not available for this chart."}), 404

    path = Path(entry["forecast_html_path"])
    if not path.exists():
        return jsonify({"ok": False, "error": "Forecast HTML file missing."}), 404
    return send_file(str(path), mimetype="text/html")


@app.route("/api/chart/<chart_id>/forecast")
def serve_forecast_json(chart_id):
    entry = _store.get(chart_id)
    if not entry or not entry.get("forecast_data"):
        return jsonify({"ok": False, "error": "Forecast not available."}), 404
    return jsonify({"ok": True, **entry["forecast_data"]})


# ── Health ────────────────────────────────────────────────────────────────────

# ═══════════════════════════════════════════════════════════════════════════════
# POST /api/compare — Multi-chart comparison
# ═══════════════════════════════════════════════════════════════════════════════

@app.route("/api/compare", methods=["POST"])
def compare_charts():
    files = request.files.getlist("files")
    if len(files) < 2:
        return jsonify({"ok": False, "error": "Upload at least 2 SVG files to compare."}), 400

    if len(files) > 6:
        return jsonify({"ok": False, "error": "Maximum 6 files for comparison."}), 400

    svg_paths = []
    file_names = []
    for f in files:
        if not f.filename:
            continue
        ext = Path(f.filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            return jsonify({"ok": False, "error": f"Invalid file type '{ext}' for {f.filename}."}), 400
        data = f.read()
        if len(data) > MAX_FILE_SIZE:
            return jsonify({"ok": False, "error": f"File {f.filename} too large (max 10 MB)."}), 400
        cid = uuid.uuid4().hex[:12]
        safe = _safe_name(f.filename)
        path = UPLOAD_DIR / f"{cid}_{safe}.svg"
        path.write_bytes(data)
        svg_paths.append(path)
        file_names.append(f.filename)

    # Analyze each chart
    charts = []
    for sp in svg_paths:
        try:
            charts.append(analyze_svg(str(sp)))
        except Exception as exc:
            return jsonify({"ok": False, "error": f"Analysis failed for {sp.name}: {exc}"}), 500

    # Validate compatibility
    is_compatible, messages = validate_charts_compatible(charts, file_names)
    warnings = messages if is_compatible else []

    # Build comparison output (skip evidence for speed in API mode)
    comparison = build_comparison_output(charts, file_names, skip_evidence=False)

    # LLM summary of comparison
    summary = ""
    try:
        prompt = json.dumps(comparison, indent=2, ensure_ascii=False, default=str)
        summary = _call_llm(prompt)
    except Exception as exc:
        summary = f"[LLM unavailable: {exc}]"

    comp_id = uuid.uuid4().hex[:12]
    _comparison_store[comp_id] = {
        "comparison_data": comparison,
        "charts": charts,
        "file_names": file_names,
        "summary": summary,
    }

    return jsonify({
        "ok": True,
        "comparison_id": comp_id,
        "charts_compared": len(charts),
        "chart_titles": [c.get("chart_title", "Unknown") for c in charts],
        "chart_types": [c.get("chart_type", "unknown") for c in charts],
        "is_compatible": is_compatible,
        "warnings": warnings,
        "summary": summary,
    })


@app.route("/api/compare/chat", methods=["POST"])
def compare_chat():
    body = request.get_json(silent=True)
    if not body:
        return jsonify({"ok": False, "error": "Invalid JSON body."}), 400

    comp_id = body.get("comparison_id", "").strip()
    question = body.get("question", "").strip()

    if not comp_id or comp_id not in _comparison_store:
        return jsonify({"ok": False, "error": "Comparison not found. Upload SVGs first."}), 404

    if not question:
        return jsonify({"ok": False, "error": "Question is empty."}), 400

    comparison_data = _comparison_store[comp_id]["comparison_data"]
    comp_json = json.dumps(comparison_data, indent=2, ensure_ascii=False, default=str)
    prompt = (
        f"{comp_json}\n\n{question}\n\n"
        "You are comparing MULTIPLE charts. Answer the question in 5-6 concise bullet points.\n"
        "Compare values/trends across charts. Highlight similarities and differences.\n"
        "IMPORTANT: For EVERY point, include the source as a clickable hyperlink in Markdown format: [Source Title](URL).\n"
        "Extract source URLs from the web_evidence section in the chart data above.\n"
        "If a point comes from the chart data itself, cite 'Chart Data' as the source.\n"
        "Do not provide any point without a source link."
    )

    try:
        answer = _call_llm(prompt)
    except Exception as exc:
        answer = f"[LLM error: {exc}]"

    return jsonify({"ok": True, "answer": answer})


# ── Health (original) ─────────────────────────────────────────────────────────

@app.route("/api/health")
def health():
    return jsonify({"status": "ok"})


# ── Run ───────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)
