import React from 'react';
import './Header.css';

export default function Header({ darkMode, onToggleDark, onNavCompare, compareActive }) {
  return (
    <header className="header">
      <div className="header-inner">
        <div className="logo">
          <img
            src={darkMode ? '/logo-dark.png' : '/logo-light.png'}
            alt="LSEG"
            className="logo-img"
          />
        </div>
        <span className="header-subtitle">LSEG Trend Analytics</span>
        <button
          className={`nav-btn ${compareActive ? 'active' : ''}`}
          onClick={onNavCompare}
        >
          Chart Comparison
        </button>
        <div className="header-right">
          <button className="theme-toggle" onClick={onToggleDark} title={darkMode ? 'Switch to light mode' : 'Switch to dark mode'}>
            {darkMode ? '☀️' : '🌙'}
          </button>
        </div>
      </div>
    </header>
  );
}
