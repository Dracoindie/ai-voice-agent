"use client";

import { useState } from "react";

import type { TurnMetric } from "@/lib/api";

// Stacked horizontal bars: where each turn's response time went.
// Series order is fixed (slots 1-3 of the validated categorical palette).
const SERIES = [
  { key: "eou_ms", label: "End-of-turn wait", color: "var(--series-1)" },
  { key: "llm_ttft_ms", label: "LLM first token", color: "var(--series-2)" },
  { key: "tts_ttfb_ms", label: "TTS first audio", color: "var(--series-3)" },
] as const;

type Hover = { turn: number; label: string; value: number; x: number; y: number } | null;

export default function LatencyChart({ turns }: { turns: TurnMetric[] }) {
  const [hover, setHover] = useState<Hover>(null);
  const rows = turns.filter((t) => t.e2e_ms != null || SERIES.some((s) => t[s.key] != null));
  if (rows.length === 0) return <p className="muted small">No latency samples for this call.</p>;

  const totals = rows.map((t) => Math.max(t.e2e_ms ?? 0, SERIES.reduce((a, s) => a + (t[s.key] ?? 0), 0)));
  const max = Math.max(1000, ...totals);
  const ticks = [0, 500, 1000, 1500, 2000, 3000, 4000, 5000].filter((v) => v <= max);

  return (
    <div className="latency-chart">
      <div className="legend" aria-hidden>
        {SERIES.map((s) => (
          <span key={s.key}>
            <i style={{ background: s.color }} /> {s.label}
          </span>
        ))}
      </div>
      <div className="lc-plot" onMouseLeave={() => setHover(null)}>
        <div className="lc-grid" aria-hidden>
          {ticks.map((v) => (
            <span key={v} style={{ left: `${(v / max) * 100}%` }}>
              <em>{v === 0 ? "0" : v >= 1000 ? `${v / 1000}s` : `${v}ms`}</em>
            </span>
          ))}
        </div>
        {rows.map((t, i) => (
          <div className="lc-row" key={t.turn}>
            <span className="lc-label">T{t.turn}</span>
            <div className="lc-track">
              <div className="lc-area">
              <div className="lc-bar" style={{ width: `${(totals[i] / max) * 100}%` }}>
                {SERIES.map((s) => {
                  const v = t[s.key];
                  if (!v) return null;
                  return (
                    <div
                      key={s.key}
                      className="lc-seg"
                      style={{ flexGrow: v, background: s.color }}
                      onMouseMove={(e) => {
                        const box = (e.currentTarget.closest(".lc-plot") as HTMLElement).getBoundingClientRect();
                        setHover({ turn: t.turn, label: s.label, value: v, x: e.clientX - box.left, y: e.clientY - box.top });
                      }}
                    />
                  );
                })}
              </div>
              </div>
              <span className="lc-total">
                {t.e2e_ms != null ? `${t.e2e_ms} ms` : "–"}
                {t.interrupted ? " · interrupted" : ""}
              </span>
            </div>
          </div>
        ))}
        {hover && (
          <div className="tooltip" style={{ left: hover.x + 12, top: hover.y + 12 }} role="status">
            <strong>Turn {hover.turn}</strong>
            <div>
              {hover.label}: {hover.value} ms
            </div>
          </div>
        )}
      </div>
      <details className="small">
        <summary>Show as table</summary>
        <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Turn</th>
              <th className="num">Total (speech end → reply)</th>
              {SERIES.map((s) => (
                <th className="num" key={s.key}>
                  {s.label}
                </th>
              ))}
              <th className="num">STT final</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((t) => (
              <tr key={t.turn}>
                <td>T{t.turn}</td>
                <td className="num">{t.e2e_ms ?? "–"}</td>
                {SERIES.map((s) => (
                  <td className="num" key={s.key}>
                    {t[s.key] ?? "–"}
                  </td>
                ))}
                <td className="num">{t.stt_ms ?? "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
      </details>
    </div>
  );
}
