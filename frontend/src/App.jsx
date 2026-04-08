import React, { useState, useEffect } from 'react';
import Header from './components/Header';
import UploadPanel from './components/UploadPanel';
import AnalysisView from './components/AnalysisView';
import ForecastView from './components/ForecastView';
import ChartComparison from './components/ChartComparison';
import './App.css';

const TABS = { ANALYSIS: 'analysis', FORECAST: 'forecast', COMPARISON: 'comparison' };

export default function App() {
  const [activeTab, setActiveTab] = useState(TABS.ANALYSIS);
  const [chartResult, setChartResult] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [darkMode, setDarkMode] = useState(() => {
    const saved = localStorage.getItem('theme');
    return saved === 'dark';
  });

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', darkMode ? 'dark' : 'light');
    localStorage.setItem('theme', darkMode ? 'dark' : 'light');
  }, [darkMode]);

  const handleUpload = async (file) => {
    setLoading(true);
    setError('');
    setChartResult(null);

    const formData = new FormData();
    formData.append('file', file);

    try {
      const res = await fetch('/api/upload', { method: 'POST', body: formData });
      const data = await res.json();
      if (!data.ok) {
        setError(data.error || 'Upload failed.');
        return;
      }
      setChartResult(data);
      setActiveTab(TABS.ANALYSIS);
    } catch (err) {
      setError('Could not connect to the backend. Is the server running?');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="app">
      <Header
        darkMode={darkMode}
        onToggleDark={() => setDarkMode((d) => !d)}
        onNavCompare={() => setActiveTab(TABS.COMPARISON)}
        compareActive={activeTab === TABS.COMPARISON}
      />

      <main className="main-content">
        {activeTab === TABS.COMPARISON ? (
          <ChartComparison />
        ) : (
          <>
            <UploadPanel onUpload={handleUpload} loading={loading} error={error} />

            <nav className="tab-bar">
              {chartResult && (
                <>
                  <button
                    className={`tab-btn ${activeTab === TABS.ANALYSIS ? 'active' : ''}`}
                    onClick={() => setActiveTab(TABS.ANALYSIS)}
                  >
                    Analysis
                  </button>
                  <button
                    className={`tab-btn ${activeTab === TABS.FORECAST ? 'active' : ''}`}
                    onClick={() => setActiveTab(TABS.FORECAST)}
                    disabled={!chartResult.has_forecast}
                    title={!chartResult.has_forecast ? 'Forecast not available for this chart type' : ''}
                  >
                    ML Predictions
                  </button>
                </>
              )}
            </nav>

            {chartResult && activeTab === TABS.ANALYSIS && (
              <AnalysisView chartResult={chartResult} />
            )}
            {chartResult && activeTab === TABS.FORECAST && chartResult.has_forecast && (
              <ForecastView chartResult={chartResult} />
            )}
          </>
        )}
      </main>
    </div>
  );
}
