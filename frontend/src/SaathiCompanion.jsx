import React from "react";

export default function SaathiCompanion({ state = "idle", micLevel = 0, label = "" }) {
  const isOffline = state === "offline";
  const isAlert = state === "alert";
  const bodyFill = isOffline ? "#C48A2F" : "#4E6F58";
  const headFill = isOffline ? "#D9A44E" : "#E3A94B";

  return (
    <div
      className="saathi-companion"
      data-state={state}
      style={{ "--mic-level": Number(micLevel || 0).toFixed(3) }}
      role="img"
      aria-label={label || `Saathi companion (${state})`}
    >
      <svg
        className="companion-svg"
        xmlns="http://www.w3.org/2000/svg"
        viewBox="0 0 180 120"
        width="180"
        height="120"
        aria-hidden="true"
      >
        <circle className="companion-ring r2" cx="84" cy="60" r="48" />
        <circle className="companion-ring r1" cx="84" cy="60" r="39" />

        <ellipse className="companion-ground" cx="80" cy="108" rx="30" ry="5" />

        <g className="companion-character">
          <rect
            className="companion-body"
            x="48"
            y="34"
            width="64"
            height="68"
            rx="24"
            fill={bodyFill}
            stroke={isAlert ? "#B4452F" : "none"}
            strokeWidth={isAlert ? "3" : "0"}
          />
          <path
            d="M 94 48 C 94 37, 64 37, 64 53 C 64 69, 98 65, 98 81 C 98 95, 66 95, 66 84"
            fill="none"
            stroke="#F8F7F1"
            strokeWidth="6.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <circle className="companion-head" cx="108" cy="36" r="14" fill={headFill} />
          {isOffline ? (
            <g stroke="#1E2B24" strokeWidth="2.2" strokeLinecap="round">
              <line x1="101.5" y1="36" x2="106.5" y2="36" />
              <line x1="110.5" y1="36" x2="115.5" y2="36" />
            </g>
          ) : (
            <g fill="#1E2B24">
              <ellipse className="companion-eye" cx="104" cy="35.5" rx="2" ry="2.5" />
              <ellipse className="companion-eye" cx="113" cy="35.5" rx="2" ry="2.5" />
            </g>
          )}
        </g>

        {state === "thinking" && (
          <g className="companion-thinking-dots" fill="#4E6F58">
            <circle className="companion-dot d1" cx="136" cy="28" r="3.2" />
            <circle className="companion-dot d2" cx="147" cy="28" r="3.2" />
            <circle className="companion-dot d3" cx="158" cy="28" r="3.2" />
          </g>
        )}
      </svg>

      {label && <span className="companion-caption">{label}</span>}
    </div>
  );
}
