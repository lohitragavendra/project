"""
SVG Multi-Chart Comparison Tool
================================
Compares 2+ SVG chart files by extracting data from each using
svg_chart_analyzer and combining them into a single JSON file
with clear delimiters for LLM consumption.

Features:
  - Validates charts are related/comparable before processing
  - Runs the full extraction pipeline on each SVG independently
  - Combines all chart data into one JSON with per-chart delimiters
  - Optional web evidence enrichment per chart
  - Designed for LLM-driven comparison analysis

Usage:
  python svg_chart_comparison.py file1.svg file2.svg [file3.svg ...]
  python svg_chart_comparison.py file1.svg file2.svg --output comparison.json
  python svg_chart_comparison.py file1.svg file2.svg --no-evidence
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from svg_chart_analyzer import analyze_svg, enrich_with_evidence, now_utc_iso

# ─── Constants ────────────────────────────────────────────────────────────────

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"

_COMPARISON_LINE_LIMIT = 150_000


# ─── Helper Functions ─────────────────────────────────────────────────────────

def _extract_topic_keywords(title: str | None) -> set[str]:
    """Extract meaningful keywords from a chart title for topic matching."""
    if not title:
        return set()
    cleaned = re.sub(r"^\d+[\.\)]\s*", "", title.strip())
    stopwords = {
        "the", "a", "an", "of", "in", "and", "or", "for", "by", "to",
        "vs", "from", "with", "is", "at", "on", "it", "its",
    }
    words = set()
    for w in re.findall(r"[a-zA-Z]{2,}", cleaned.lower()):
        if w not in stopwords:
            words.add(w)
    return words


def _normalize_axis_label(label: str | None) -> str:
    """Normalize axis label for comparison."""
    if not label:
        return ""
    return re.sub(r"\s+", " ", label.strip().lower())


# ─── Compatibility Validation ─────────────────────────────────────────────────

def validate_charts_compatible(
    charts: list[dict[str, Any]],
    file_names: list[str],
) -> tuple[bool, list[str]]:
    """Validate that multiple charts are compatible for comparison.

    Checks:
      1. X-axis types match (temporal/categorical/numeric)
      2. Y-axis labels/units are the same
      3. Chart titles share a common topic (keyword overlap)

    Returns (is_compatible, list_of_issues_and_warnings).
    """
    if len(charts) < 2:
        return True, []

    issues: list[str] = []
    warnings: list[str] = []

    # 1. X-axis type consistency
    x_types = [c.get("x_axis", {}).get("type", "unknown") for c in charts]
    if len(set(x_types)) > 1:
        issues.append(
            f"X-axis types differ: "
            + ", ".join(f"{file_names[i]}={x_types[i]}" for i in range(len(charts)))
        )

    # 2. Y-axis label consistency
    y_labels = [_normalize_axis_label(c.get("y_axis", {}).get("label")) for c in charts]
    unique_y = set(y_labels) - {""}
    if len(unique_y) > 1:
        issues.append(
            f"Y-axis labels differ: "
            + ", ".join(f'{file_names[i]}="{y_labels[i]}"' for i in range(len(charts)))
        )

    # 3. Chart type consistency (warning only, not blocking)
    chart_types = [c.get("chart_type", "unknown") for c in charts]
    if len(set(chart_types)) > 1:
        warnings.append(
            f"Chart types differ: "
            + ", ".join(f"{file_names[i]}={chart_types[i]}" for i in range(len(charts)))
            + ". Comparison may still be useful but interpret with caution."
        )

    # 4. Title topic overlap
    keyword_sets = [_extract_topic_keywords(c.get("chart_title")) for c in charts]
    if all(ks for ks in keyword_sets):
        common = keyword_sets[0]
        for ks in keyword_sets[1:]:
            common = common & ks
        if not common:
            issues.append(
                "Chart titles share no common topic keywords. "
                f"Titles: {[c.get('chart_title', 'N/A') for c in charts]}"
            )

    return len(issues) == 0, issues + warnings


# ─── Comparison Output Builder ────────────────────────────────────────────────

def build_comparison_output(
    charts: list[dict[str, Any]],
    file_names: list[str],
    skip_evidence: bool = False,
) -> dict[str, Any]:
    """Combine multiple chart analyses into a single comparison JSON.

    Structure:
      - _mode: "comparison"
      - comparison_metadata: common info about all charts
      - charts[]: array of individual chart data, each tagged with delimiters
      - web_evidence: (optional) merged evidence per chart
    """
    titles = [c.get("chart_title", "Unknown") for c in charts]
    keyword_sets = [_extract_topic_keywords(t) for t in titles]
    common_keywords = set.intersection(*keyword_sets) if keyword_sets else set()

    x_types = list({c.get("x_axis", {}).get("type", "unknown") for c in charts})
    y_labels = list({_normalize_axis_label(c.get("y_axis", {}).get("label")) for c in charts} - {""})
    chart_types = list({c.get("chart_type", "unknown") for c in charts})

    # Build tagged chart entries with clear delimiters for LLM
    tagged_charts: list[dict[str, Any]] = []
    for i, (chart, fname) in enumerate(zip(charts, file_names), 1):
        tagged = {
            "_chart_index": i,
            "_chart_file": fname,
            "_delimiter": f"{'═' * 20} CHART {i} OF {len(charts)}: {fname} {'═' * 20}",
            **chart,
        }
        tagged_charts.append(tagged)

    result: dict[str, Any] = {
        "_mode": "comparison",
        "_source_type": (
            "multi_chart_comparison \u2014 This JSON contains data extracted from MULTIPLE SVG charts "
            "for side-by-side comparison. Each chart's data is in the 'charts' array, tagged with "
            "_chart_index, _chart_file, and _delimiter. Use ALL charts together for comparison analysis. "
            "Look for differences in trends, magnitudes, and patterns across charts."
        ),
        "_instructions_for_llm": (
            "You are analysing a COMPARISON of multiple charts on the same topic. "
            "For each question: (1) identify the relevant data in EACH chart, "
            "(2) compare values/trends across charts, (3) highlight similarities and differences, "
            "(4) provide quantitative comparisons where possible (e.g., 'Chart 1 shows X while "
            "Chart 2 shows Y, a difference of Z')."
        ),
        "comparison_metadata": {
            "charts_compared": len(charts),
            "chart_files": file_names,
            "chart_titles": titles,
            "common_topic_keywords": sorted(common_keywords),
            "x_axis_types": x_types,
            "y_axis_labels": y_labels,
            "chart_types": chart_types,
            "generated_at_utc": now_utc_iso(),
        },
        "charts": tagged_charts,
    }

    # Add web evidence only if not skipped and within line limit
    if not skip_evidence:
        preliminary_json = json.dumps(result, indent=2, ensure_ascii=False, default=str)
        preliminary_lines = preliminary_json.count("\n") + 1
        remaining_budget = _COMPARISON_LINE_LIMIT - preliminary_lines

        if remaining_budget > 5000:
            print(f"  Comparison JSON is {preliminary_lines} lines; fetching web evidence...")
            all_evidence: list[dict[str, Any]] = []
            for i, chart in enumerate(charts):
                try:
                    evidence = enrich_with_evidence(chart)
                    evidence["_for_chart_index"] = i + 1
                    evidence["_for_chart_file"] = file_names[i]
                    all_evidence.append(evidence)
                except Exception as exc:
                    print(f"  WARN evidence for chart {i + 1}: {exc}")

            if all_evidence:
                evidence_block = {
                    "_source_type": (
                        "web_scraped_evidence \u2014 News articles explaining WHY chart events happened. "
                        "Use ONLY for causal explanations when asked 'why' something happened. "
                        "NEVER use this section for numbers, trend directions, or data analysis."
                    ),
                    "evidence_per_chart": all_evidence,
                }

                result_with_ev = {**result, "web_evidence": evidence_block}
                full_json = json.dumps(result_with_ev, indent=2, ensure_ascii=False, default=str)
                full_lines = full_json.count("\n") + 1

                if full_lines <= _COMPARISON_LINE_LIMIT:
                    result["web_evidence"] = evidence_block
                    print(f"  Web evidence added ({full_lines} total lines)")
                else:
                    print(
                        f"  Web evidence skipped: would exceed "
                        f"{_COMPARISON_LINE_LIMIT} line limit ({full_lines} lines)"
                    )
        else:
            print(
                f"  Comparison JSON is {preliminary_lines} lines; "
                f"skipping web evidence (over budget)"
            )

    return result


# ─── CLI ──────────────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Compare 2+ SVG chart files and produce a single comparison JSON.",
    )
    ap.add_argument(
        "svg_paths", nargs="+",
        help="Paths to 2 or more SVG files to compare.",
    )
    ap.add_argument("--output", "-o", help="Output JSON file path.")
    ap.add_argument("--compact", action="store_true", help="Compact JSON output.")
    ap.add_argument("--no-evidence", action="store_true",
                    help="Skip web evidence scraping.")
    ap.add_argument("--force", action="store_true",
                    help="Skip compatibility check and compare anyway.")
    args = ap.parse_args(argv or sys.argv[1:])

    indent = None if args.compact else 2

    # ── Validate inputs ───────────────────────────────────────────────────
    svg_files = [Path(p) for p in args.svg_paths]

    if len(svg_files) < 2:
        print("Error: At least 2 SVG files are required for comparison.")
        return 1

    for sf in svg_files:
        if not sf.exists():
            print(f"File not found: {sf}")
            return 1

    print(f"Comparison mode: {len(svg_files)} charts")
    file_names = [sf.name for sf in svg_files]

    # ── Analyze each chart ────────────────────────────────────────────────
    charts: list[dict[str, Any]] = []
    for sf in svg_files:
        try:
            print(f"  Analyzing {sf.name}...")
            chart = analyze_svg(sf)
            charts.append(chart)
        except Exception as exc:
            print(f"ERR {sf.name}: {exc}")
            return 1

    # ── Validate compatibility ────────────────────────────────────────────
    is_compatible, messages = validate_charts_compatible(charts, file_names)
    if messages:
        for msg in messages:
            tag = "ERR " if not is_compatible else "WARN"
            print(f"  {tag}: {msg}")
    if not is_compatible and not args.force:
        print("Charts are NOT compatible for comparison. Use --force to override.")
        return 1
    if not is_compatible and args.force:
        print("  Proceeding anyway (--force).")

    # ── Build comparison output ───────────────────────────────────────────
    result = build_comparison_output(
        charts, file_names, skip_evidence=args.no_evidence,
    )

    json_text = json.dumps(result, indent=indent, ensure_ascii=False, default=str)

    # ── Write output ──────────────────────────────────────────────────────
    if args.output:
        out_path = Path(args.output)
    else:
        stems = [re.sub(r"[^A-Za-z0-9._-]+", "_", sf.stem).strip("_") for sf in svg_files]
        out_name = "comparison_" + "_vs_".join(stems) + ".json"
        out_path = DEFAULT_OUTPUT_DIR / out_name

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json_text + "\n", encoding="utf-8")

    total_series = sum(
        len(c.get("series", [])) for c in result.get("charts", [])
    )
    total_points = sum(
        sum(len(s.get("data_points", [])) for s in c.get("series", []))
        for c in result.get("charts", [])
    )
    line_count = json_text.count("\n") + 1
    print(
        f"OK  Comparison -> {out_path.name}  "
        f"[{len(charts)} charts, {total_series} series, "
        f"{total_points} points, {line_count} lines]"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
