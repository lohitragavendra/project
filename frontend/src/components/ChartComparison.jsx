import React, { useState, useRef, useEffect } from 'react';
import './ChartComparison.css';

export default function ChartComparison() {
  const [files, setFiles] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState(null);
  const [svgPreviews, setSvgPreviews] = useState([]);

  // Chat state
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [chatOpen, setChatOpen] = useState(false);
  const bottomRef = useRef(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  const handleFiles = (e) => {
    const selected = Array.from(e.target.files).filter((f) => {
      const ext = f.name.split('.').pop().toLowerCase();
      return ext === 'svg' || ext === 'xml';
    });
    setFiles(selected);
    setError('');

    // Generate SVG previews
    const previews = [];
    selected.forEach((file) => {
      const reader = new FileReader();
      reader.onload = (ev) => {
        previews.push({ name: file.name, url: ev.target.result });
        if (previews.length === selected.length) {
          setSvgPreviews([...previews]);
        }
      };
      reader.readAsDataURL(file);
    });
    if (selected.length === 0) setSvgPreviews([]);
  };

  const handleCompare = async () => {
    if (files.length < 2) {
      setError('Please select at least 2 SVG files.');
      return;
    }
    setLoading(true);
    setError('');
    setResult(null);
    setMessages([]);

    const formData = new FormData();
    files.forEach((f) => formData.append('files', f));

    try {
      const res = await fetch('/api/compare', { method: 'POST', body: formData });
      const data = await res.json();
      if (!data.ok) {
        setError(data.error || 'Comparison failed.');
      } else {
        setResult(data);
      }
    } catch {
      setError('Could not connect to the backend.');
    } finally {
      setLoading(false);
    }
  };

  const sendChat = async () => {
    const q = input.trim();
    if (!q || sending || !result) return;

    setMessages((prev) => [...prev, { role: 'user', text: q }]);
    setInput('');
    setSending(true);

    try {
      const res = await fetch('/api/compare/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ comparison_id: result.comparison_id, question: q }),
      });
      const data = await res.json();
      const answer = data.ok ? data.answer : data.error || 'Something went wrong.';
      setMessages((prev) => [...prev, { role: 'assistant', text: answer }]);
    } catch {
      setMessages((prev) => [...prev, { role: 'assistant', text: 'Could not reach the server.' }]);
    } finally {
      setSending(false);
    }
  };

  const handleKey = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendChat();
    }
  };

  /** Parse markdown links into text + clickable source buttons */
  const renderMessageText = (text) => {
    const linkRegex = /\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g;
    const parts = [];
    const sources = [];
    let lastIndex = 0;
    let match;

    while ((match = linkRegex.exec(text)) !== null) {
      if (match.index > lastIndex) parts.push(text.slice(lastIndex, match.index));
      sources.push({ label: match[1], url: match[2] });
      lastIndex = match.index + match[0].length;
    }
    if (lastIndex < text.length) parts.push(text.slice(lastIndex));

    return (
      <>
        <span style={{ whiteSpace: 'pre-wrap' }}>{parts.join('')}</span>
        {sources.length > 0 && (
          <div className="source-buttons">
            {sources.map((s, idx) => (
              <a
                key={idx}
                href={s.url}
                target="_blank"
                rel="noopener noreferrer"
                className="source-btn"
                title={s.label}
              >
                🔗 {s.label.length > 50 ? s.label.slice(0, 50) + '…' : s.label}
              </a>
            ))}
          </div>
        )}
      </>
    );
  };

  return (
    <div className="chart-comparison">
      {/* ── Upload area ──────────────────────────────── */}
      <div className="comp-upload-area">
        <h3 className="comp-upload-title">Compare Multiple Charts</h3>
        <p className="comp-upload-hint">Select 2–6 SVG files to compare side by side</p>
        <div className="comp-upload-row">
          <input
            type="file"
            accept=".svg,.xml"
            multiple
            onChange={handleFiles}
            className="comp-file-input"
          />
          <button
            className="comp-compare-btn"
            onClick={handleCompare}
            disabled={loading || files.length < 2}
          >
            {loading ? 'Comparing…' : `Compare ${files.length} Chart${files.length !== 1 ? 's' : ''}`}
          </button>
        </div>
        {files.length > 0 && (
          <div className="comp-file-list">
            {files.map((f, i) => (
              <span key={i} className="comp-file-tag">{f.name}</span>
            ))}
          </div>
        )}
        {svgPreviews.length > 0 && (
          <div className="comp-svg-previews">
            {svgPreviews.map((p, i) => (
              <div key={i} className="comp-svg-preview-card">
                <span className="comp-svg-preview-label">{p.name}</span>
                <div className="comp-svg-preview-frame">
                  <img src={p.url} alt={p.name} className="comp-svg-preview-img" />
                </div>
              </div>
            ))}
          </div>
        )}
        {error && <p className="comp-error">{error}</p>}
      </div>

      {/* ── Results ──────────────────────────────────── */}
      {result && (
        <div className="comp-results">
          {/* Warnings */}
          {result.warnings && result.warnings.length > 0 && (
            <div className="comp-warnings">
              {result.warnings.map((w, i) => (
                <p key={i} className="comp-warning-item">⚠️ {w}</p>
              ))}
            </div>
          )}

          {/* Chart titles grid */}
          <div className="comp-charts-grid">
            {result.chart_titles.map((title, i) => (
              <div key={i} className="comp-chart-card">
                <span className="comp-chart-index">Chart {i + 1}</span>
                <h4 className="comp-chart-title">{title}</h4>
                <span className="chart-type-badge">{result.chart_types[i]}</span>
              </div>
            ))}
          </div>

          {/* LLM Summary */}
          <section className="comp-summary-section">
            <div className="comp-summary-header">
              <h2 className="comp-summary-title">Comparison Summary</h2>
              <button
                className="chat-toggle-btn"
                onClick={() => setChatOpen((o) => !o)}
              >
                {chatOpen ? '✕ Close Chat' : '💬 Ask Follow-up'}
              </button>
            </div>
            <div className="comp-summary-body">
              <p className="summary-text">{result.summary}</p>
            </div>
          </section>

          {/* Chat */}
          {chatOpen && (
            <div className="chatbot">
              <div className="chat-messages">
                {messages.length === 0 && (
                  <p className="chat-placeholder">Ask any comparison question about these charts...</p>
                )}
                {messages.map((m, i) => (
                  <div key={i} className={`chat-msg ${m.role}`}>
                    <span className="msg-label">{m.role === 'user' ? 'You' : 'NOVA-C'}</span>
                    <div className="msg-text">
                      {m.role === 'assistant' ? renderMessageText(m.text) : m.text}
                    </div>
                  </div>
                ))}
                {sending && (
                  <div className="chat-msg assistant">
                    <span className="msg-label">NOVA-C</span>
                    <p className="msg-text typing">Thinking...</p>
                  </div>
                )}
                <div ref={bottomRef} />
              </div>
              <div className="chat-input-bar">
                <input
                  type="text"
                  className="chat-input"
                  placeholder="Ask about the comparison..."
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={handleKey}
                  disabled={sending}
                />
                <button className="chat-send" onClick={sendChat} disabled={sending || !input.trim()}>
                  Send
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
