import React, { useState, useRef, useEffect } from 'react';
import './Chatbot.css';

export default function Chatbot({ chartId }) {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const bottomRef = useRef(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  const send = async () => {
    const q = input.trim();
    if (!q || sending) return;

    setMessages((prev) => [...prev, { role: 'user', text: q }]);
    setInput('');
    setSending(true);

    try {
      const res = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chart_id: chartId, question: q }),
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
      send();
    }
  };

  /** Parse markdown links [text](url) into text + clickable source buttons */
  const renderMessageText = (text) => {
    const linkRegex = /\[([^\]]+)\]\((https?:\/\/[^)]+)\)/g;
    const parts = [];
    const sources = [];
    let lastIndex = 0;
    let match;

    while ((match = linkRegex.exec(text)) !== null) {
      // Text before the link
      if (match.index > lastIndex) {
        parts.push(text.slice(lastIndex, match.index));
      }
      // Collect source for button rendering
      sources.push({ label: match[1], url: match[2] });
      lastIndex = match.index + match[0].length;
    }
    // Remaining text after last link
    if (lastIndex < text.length) {
      parts.push(text.slice(lastIndex));
    }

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
    <div className="chatbot">
      <div className="chat-messages">
        {messages.length === 0 && (
          <p className="chat-placeholder">Ask any follow-up question about this chart...</p>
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
          placeholder="Type your question..."
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={handleKey}
          disabled={sending}
        />
        <button className="chat-send" onClick={send} disabled={sending || !input.trim()}>
          Send
        </button>
      </div>
    </div>
  );
}
