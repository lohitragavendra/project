import React, { useState } from 'react';
import Chatbot from './Chatbot';
import './AnalysisView.css';

export default function AnalysisView({ chartResult }) {
  const [chatOpen, setChatOpen] = useState(false);
  const { chart_id, chart_title, chart_type, summary } = chartResult;

  return (
    <div className="analysis-view">
      {/* ── Side-by-side: Original SVG | Recreated HTML ─────────── */}
      <div className="chart-compare">
        <div className="chart-panel">
          <h3 className="panel-title">Original SVG</h3>
          <div className="chart-frame">
            <img
              src={`/api/chart/${chart_id}/svg`}
              alt="Original SVG chart"
              className="svg-preview"
            />
          </div>
        </div>
        <div className="chart-panel">
          <h3 className="panel-title">Recreated Interactive Chart</h3>
          <div className="chart-frame">
            <iframe
              src={`/api/chart/${chart_id}/html`}
              title="Recreated chart"
              className="chart-iframe"
            />
          </div>
        </div>
      </div>

      {/* ── Summary section ─────────────────────────────────────── */}
      <section className="summary-section">
        <div className="summary-header">
          <div>
            <h2 className="summary-title">{chart_title || 'Chart Analysis'}</h2>
            <span className="chart-type-badge">{chart_type}</span>
          </div>
          <button
            className="chat-toggle-btn"
            onClick={() => setChatOpen((o) => !o)}
          >
            {chatOpen ? '✕ Close Chat' : '💬 Ask Follow-up'}
          </button>
        </div>
        <div className="summary-body">
          <h4>LLM Summary</h4>
          <p className="summary-text">{summary}</p>
        </div>
      </section>

      {/* ── Chatbot ─────────────────────────────────────────────── */}
      {chatOpen && <Chatbot chartId={chart_id} />}
    </div>
  );
}
