import React, { useRef, useState } from 'react';
import './UploadPanel.css';

export default function UploadPanel({ onUpload, loading, error }) {
  const inputRef = useRef(null);
  const [dragActive, setDragActive] = useState(false);
  const [fileName, setFileName] = useState('');

  const handleFile = (file) => {
    if (!file) return;
    setFileName(file.name);
    onUpload(file);
  };

  const handleDrop = (e) => {
    e.preventDefault();
    setDragActive(false);
    const file = e.dataTransfer.files?.[0];
    handleFile(file);
  };

  const handleDragOver = (e) => {
    e.preventDefault();
    setDragActive(true);
  };

  const handleDragLeave = () => setDragActive(false);

  return (
    <section className="upload-section">
      <div
        className={`drop-zone ${dragActive ? 'drag-active' : ''} ${loading ? 'processing' : ''}`}
        onDrop={handleDrop}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onClick={() => !loading && inputRef.current?.click()}
      >
        <input
          ref={inputRef}
          type="file"
          accept=".svg,.xml"
          hidden
          onChange={(e) => handleFile(e.target.files?.[0])}
        />

        {loading ? (
          <div className="upload-status">
            <div className="spinner" />
            <p>Analyzing <strong>{fileName}</strong>...</p>
            <p className="hint">Extracting data, scraping evidence, running ML forecast, calling LLM...</p>
          </div>
        ) : (
          <div className="upload-prompt">
            <div className="upload-icon">↑</div>
            <p><strong>Drop an SVG chart here</strong> or click to browse</p>
            <p className="hint">Supports .svg and .xml chart files</p>
          </div>
        )}
      </div>

      {error && <div className="upload-error">{error}</div>}
    </section>
  );
}
