import React, { useState } from 'react';
import './ForecastView.css';

export default function ForecastView({ chartResult }) {
  const { chart_id, chart_title, forecast } = chartResult;
  const series = forecast?.series || [];
  const [expandedIdx, setExpandedIdx] = useState(0);

  return (
    <div className="forecast-view">
      {/* ── Interactive forecast chart (all series) ────────── */}
      <div className="forecast-chart-panel">
        <h3 className="panel-title">ML Forecast — Linear Regression (All Series)</h3>
        <div className="forecast-frame">
          <iframe
            src={`/api/chart/${chart_id}/forecast-html`}
            title="ML Forecast chart"
            className="chart-iframe"
          />
        </div>
      </div>

      {/* ── Per-series forecast details ───────────────────── */}
      {series.length > 0 && (
        <div className="forecast-details">
          <div className="forecast-meta">
            <h3>{chart_title} — Forecast Details</h3>
            <p className="meta-line">
              {series.length} series forecasted &nbsp;|&nbsp; 5-period horizon &nbsp;|&nbsp; Linear Regression
            </p>
          </div>

          <div className="series-accordion">
            {series.map((s, idx) => (
              <div
                key={idx}
                className={`series-item ${expandedIdx === idx ? 'expanded' : ''}`}
              >
                <button
                  className="series-header"
                  onClick={() => setExpandedIdx(expandedIdx === idx ? -1 : idx)}
                >
                  <span className="series-name">{s.series_label}</span>
                  <span className="series-model">
                    slope: {s.model?.slope?.toFixed(4)} &nbsp;|&nbsp;
                    intercept: {s.model?.intercept?.toFixed(4)}
                  </span>
                  <span className="expand-icon">{expandedIdx === idx ? '▾' : '▸'}</span>
                </button>

                {expandedIdx === idx && (
                  <table className="forecast-table">
                    <thead>
                      <tr>
                        <th>Period (X)</th>
                        <th>Predicted Value (Y)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {s.forecast_points.map((pt, i) => (
                        <tr key={i}>
                          <td>{pt.x}</td>
                          <td>{typeof pt.y === 'number' ? pt.y.toFixed(2) : pt.y}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
