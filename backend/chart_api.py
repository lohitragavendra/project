"""
Chart Analysis API — Backend logic for React frontend
======================================================

Two independent functions your React team calls:

  analyze_and_summarize(svg_file_path)
      → SVG upload button triggers this
      → Runs analyzer → sends JSON to LLM → returns summary + chart_id

  ask_followup(chart_id, question)
      → Chatbot section triggers this
      → Sends chart JSON + question to LLM → returns short answer

How to import:
    from backend.chart_api import analyze_and_summarize, ask_followup
"""

import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

import requests
from dotenv import load_dotenv

# ── Config ────────────────────────────────────────────────────────────────────
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

API_URL = os.getenv("LLM_API_URL")
API_KEY = os.getenv("LLM_API_KEY")
PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_ROOT / "output"
ANALYZER_SCRIPT = Path(__file__).resolve().parent / "svg_chart_analyzer.py"
MAX_TOKENS = 4096

# ── Chart store (chart_id → chart JSON) ──────────────────────────────────────
# Keeps analyzed data in memory so follow-ups don't re-run the analyzer.
_chart_store: dict[str, dict] = {}


# ── Internal helpers ──────────────────────────────────────────────────────────

def _run_analyzer(svg_path: str) -> dict | None:
    """Run svg_chart_analyzer.py on an SVG file, return parsed chart JSON."""
    svg_path = Path(svg_path)
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", svg_path.stem).strip("_") or "chart"
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    json_path = OUTPUT_DIR / f"{safe_name}.json"

    result = subprocess.run(
        [sys.executable, str(ANALYZER_SCRIPT), str(svg_path), "--output", str(json_path)],
        capture_output=True,
        text=True,
    )

    if result.returncode != 0 or not json_path.exists():
        return None

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("data", data) if isinstance(data, dict) else data


def _call_llm(input_text: str) -> str:
    """Send text to the company LLM and return the response."""
    try:
        response = requests.post(
            url=API_URL,
            headers={
                "Content-type": "application/json",
                "Authorization": f"Bearer {API_KEY}",
            },
            json={
                "max_tokens": MAX_TOKENS,
                "input": input_text,
            },
            timeout=120,
        )
        response.raise_for_status()
        result = response.json()

        if isinstance(result, dict):
            for key in ["output", "response", "text", "content", "message", "result", "completion"]:
                if key in result:
                    val = result[key]
                    if isinstance(val, str):
                        return val
                    if isinstance(val, list) and val:
                        item = val[0]
                        if isinstance(item, dict):
                            return item.get("text", item.get("content", str(item)))
                        return str(item)
            return json.dumps(result, indent=2)
        return str(result)

    except requests.exceptions.Timeout:
        return "[ERROR] Request timed out."
    except requests.exceptions.ConnectionError:
        return "[ERROR] Could not connect to the LLM API."
    except requests.exceptions.HTTPError as e:
        return f"[ERROR] API returned HTTP {e.response.status_code}: {e.response.text[:500]}"
    except Exception as e:
        return f"[ERROR] {e}"


# ══════════════════════════════════════════════════════════════════════════════
# FUNCTION 1 — Upload SVG → get summary (dropbox button)
# ══════════════════════════════════════════════════════════════════════════════

def analyze_and_summarize(svg_file_path: str) -> dict:
    """
    Run analyzer on SVG → call LLM for summary → return result.

    Args:
        svg_file_path: Absolute path to the uploaded .svg file.

    Returns:
        {
            "ok": True,
            "chart_id": "a1b2c3d4e5f6",
            "summary": "The chart shows...",
            "chart_title": "US Unemployment Rate",
            "chart_type": "line"
        }
        OR: { "ok": False, "error": "reason" }
    """
    chart_data = _run_analyzer(svg_file_path)
    if chart_data is None:
        return {"ok": False, "error": "Analyzer failed to process this SVG."}

    chart_id = uuid.uuid4().hex[:12]
    _chart_store[chart_id] = chart_data

    prompt = json.dumps(chart_data, indent=2, ensure_ascii=False)
    summary = _call_llm(prompt)

    return {
        "ok": True,
        "chart_id": chart_id,
        "summary": summary,
        "chart_title": chart_data.get("chart_title", "Unknown"),
        "chart_type": chart_data.get("chart_type", "unknown"),
    }


# ══════════════════════════════════════════════════════════════════════════════
# FUNCTION 2 — Ask follow-up question (chatbot section)
# ══════════════════════════════════════════════════════════════════════════════

def ask_followup(chart_id: str, question: str) -> dict:
    """
    Send a follow-up question about a previously analyzed chart.

    Args:
        chart_id: The ID returned by analyze_and_summarize().
        question: The user's question.

    Returns:
        { "ok": True, "answer": "..." }
        OR: { "ok": False, "error": "reason" }
    """
    if not chart_id or chart_id not in _chart_store:
        return {"ok": False, "error": "Chart not found. Upload the SVG first."}
    if not question or not question.strip():
        return {"ok": False, "error": "Question is empty."}

    chart_data = _chart_store[chart_id]
    chart_json = json.dumps(chart_data, indent=2, ensure_ascii=False)
    prompt = (
        f"{chart_json}\n\n{question}\n\n"
        "Answer the question in 5-6 concise bullet points.\n"
        "IMPORTANT: For EVERY point, include the source as a clickable hyperlink in Markdown format: [Source Title](URL).\n"
        "Extract source URLs from the web_evidence section in the chart data above.\n"
        "If a point comes from the chart data itself, cite 'Chart Data' as the source.\n"
        "Do not provide any point without a source link."
    )

    answer = _call_llm(prompt)
    return {"ok": True, "answer": answer}
