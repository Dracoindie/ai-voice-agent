"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import LatencyChart from "@/components/LatencyChart";
import {
  ApiError,
  apiGet,
  setDashboardToken,
  type Appointment,
  type CallDetail,
  type CallRow,
  type Stats,
} from "@/lib/api";

const fmtMs = (v?: number | null) => (v == null ? "–" : v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${Math.round(v)} ms`);
const fmtUsd = (v?: number | null, digits = 4) => (v == null ? "–" : `$${v.toFixed(digits)}`);
const fmtPct = (v?: number | null) => (v == null ? "–" : `${Math.round(v * 100)}%`);
const fmtDur = (s?: number | null) => (s == null ? "–" : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`);
const fmtTime = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "–";

export default function DashboardPage() {
  return (
    <Suspense fallback={<p className="muted">Loading…</p>}>
      <Dashboard />
    </Suspense>
  );
}

function Dashboard() {
  const params = useSearchParams();
  const [stats, setStats] = useState<Stats | null>(null);
  const [appts, setAppts] = useState<Appointment[]>([]);
  const [calls, setCalls] = useState<CallRow[]>([]);
  const [selected, setSelected] = useState<string | null>(params.get("call"));
  const [detail, setDetail] = useState<CallDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [needsToken, setNeedsToken] = useState(false);
  const [tokenInput, setTokenInput] = useState("");
  const [updated, setUpdated] = useState<Date | null>(null);

  const load = useCallback(async () => {
    try {
      const [s, a, c] = await Promise.all([
        apiGet<Stats>("/api/dashboard/stats"),
        apiGet<Appointment[]>("/api/dashboard/appointments"),
        apiGet<CallRow[]>("/api/dashboard/calls"),
      ]);
      setStats(s);
      setAppts(a);
      setCalls(c);
      setError(null);
      setNeedsToken(false);
      setUpdated(new Date());
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setNeedsToken(true);
      else setError("Can't reach the clinic API. Is it running on port 8000?");
    }
  }, []);

  useEffect(() => {
    load();
    const id = setInterval(load, 5000);
    return () => clearInterval(id);
  }, [load]);

  useEffect(() => {
    if (!selected) {
      setDetail(null);
      return;
    }
    apiGet<CallDetail>(`/api/dashboard/calls/${encodeURIComponent(selected)}`)
      .then(setDetail)
      .catch(() => setDetail(null));
  }, [selected, calls]);

  if (needsToken) {
    return (
      <div className="card narrow">
        <h1>Dashboard token</h1>
        <p className="muted">This dashboard is protected. Enter the DASHBOARD_TOKEN from the server&apos;s .env.</p>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            setDashboardToken(tokenInput.trim());
            load();
          }}
          className="row"
        >
          <input type="password" value={tokenInput} onChange={(e) => setTokenInput(e.target.value)} aria-label="Token" />
          <button className="btn primary">Open</button>
        </form>
      </div>
    );
  }

  const booked = stats?.appointments?.booked ?? 0;
  const actions = stats?.voice_actions ?? {};

  return (
    <div className="dashboard">
      <div className="dash-head">
        <h1>Dashboard</h1>
        <span className="muted small">{updated ? `Updated ${updated.toLocaleTimeString()} · refreshes every 5 s` : "Loading…"}</span>
      </div>
      {error && <p className="error">{error}</p>}

      <div className="kpis">
        <Kpi label="Calls handled" value={String(stats?.calls_completed ?? "–")} sub={`${stats?.calls_active ?? 0} live now`} />
        <Kpi label="Task completion" value={fmtPct(stats?.task_completion_rate)} sub="calls that booked, changed or answered" />
        <Kpi
          label="Response latency (p50)"
          value={fmtMs(stats?.latency_ms.p50)}
          sub={`p95 ${fmtMs(stats?.latency_ms.p95)} · ${stats?.latency_ms.samples ?? 0} turns`}
        />
        <Kpi
          label="Cost per call"
          value={fmtUsd(stats?.avg_cost_usd)}
          sub={`${fmtUsd(stats?.avg_cost_per_minute_usd)} per minute`}
        />
        <Kpi
          label="Upcoming bookings"
          value={String(booked)}
          sub={`by voice: ${actions.booked ?? 0} booked · ${actions.rescheduled ?? 0} moved · ${actions.cancelled ?? 0} cancelled`}
        />
      </div>

      <section className="card">
        <h2>Calls</h2>
        {calls.length === 0 ? (
          <p className="muted">No calls yet. Start one from the Call page.</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Started</th>
                  <th>Channel</th>
                  <th>Lang</th>
                  <th>Duration</th>
                  <th>Outcome</th>
                  <th className="num">Turns</th>
                  <th className="num">p50 latency</th>
                  <th className="num">LLM TTFT</th>
                  <th className="num">TTS TTFB</th>
                  <th className="num">Cost</th>
                </tr>
              </thead>
              <tbody>
                {calls.map((c) => (
                  <tr
                    key={c.id}
                    className={`clickable ${selected === c.id ? "selected" : ""}`}
                    onClick={() => setSelected(selected === c.id ? null : c.id)}
                    tabIndex={0}
                    onKeyDown={(e) => e.key === "Enter" && setSelected(c.id)}
                  >
                    <td>{fmtTime(c.started_at)}</td>
                    <td>{c.channel}</td>
                    <td>{c.language ?? "–"}</td>
                    <td>{c.status === "active" ? <span className="pill live">live</span> : fmtDur(c.duration_s)}</td>
                    <td>{c.outcome ? <span className={`pill ${c.outcome}`}>{c.outcome}</span> : "–"}</td>
                    <td className="num">{c.turns}</td>
                    <td className="num">{fmtMs(c.latency?.e2e_ms_p50)}</td>
                    <td className="num">{fmtMs(c.latency?.llm_ttft_ms_avg)}</td>
                    <td className="num">{fmtMs(c.latency?.tts_ttfb_ms_avg)}</td>
                    <td className="num">{fmtUsd(c.cost?.total_usd)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {detail && <CallDetailPanel call={detail} onClose={() => setSelected(null)} />}

      <section className="card">
        <h2>Appointments</h2>
        <p className="muted small">Patient names and numbers are masked here and encrypted in the database.</p>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Ref</th>
                <th>Patient</th>
                <th>Phone</th>
                <th>Doctor</th>
                <th>When</th>
                <th>Status</th>
                <th>Via</th>
                <th>Updated</th>
              </tr>
            </thead>
            <tbody>
              {appts.map((a) => (
                <tr key={a.ref}>
                  <td className="mono">{a.ref}</td>
                  <td>{a.patient}</td>
                  <td className="mono">{a.phone}</td>
                  <td>
                    {a.doctor_name}
                    <div className="muted small">{a.specialty}</div>
                  </td>
                  <td>{a.when}</td>
                  <td>
                    <span className={`pill ${a.status}`}>{a.status}</span>
                    {a.reschedule_count > 0 && <span className="pill rescheduled">moved ×{a.reschedule_count}</span>}
                  </td>
                  <td>{a.channel}</td>
                  <td>{fmtTime(a.updated_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

function Kpi({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="card kpi">
      <div className="kpi-label">{label}</div>
      <div className="kpi-value">{value}</div>
      {sub && <div className="kpi-sub">{sub}</div>}
    </div>
  );
}

function CallDetailPanel({ call, onClose }: { call: CallDetail; onClose: () => void }) {
  const u = call.usage || {};
  return (
    <section className="card detail">
      <div className="dash-head">
        <h2>
          Call <span className="mono">{call.id}</span>
        </h2>
        <button className="btn" onClick={onClose}>
          Close
        </button>
      </div>
      <div className="detail-grid">
        <div>
          <h3>Latency per turn</h3>
          <LatencyChart turns={call.turn_metrics || []} />
          <h3>Cost breakdown</h3>
          <dl className="facts">
            <dt>Speech to text</dt>
            <dd>
              {fmtUsd(call.cost?.stt_usd, 5)} <span className="muted">· {u.stt_audio_s ?? 0} s audio</span>
            </dd>
            <dt>LLM</dt>
            <dd>
              {fmtUsd(call.cost?.llm_usd, 5)}{" "}
              <span className="muted">
                · {u.llm_input_tokens ?? 0} in / {u.llm_output_tokens ?? 0} out tokens
              </span>
            </dd>
            <dt>Text to speech</dt>
            <dd>
              {fmtUsd(call.cost?.tts_usd, 5)} <span className="muted">· {u.tts_characters ?? 0} characters</span>
            </dd>
            <dt>Total</dt>
            <dd>
              <strong>{fmtUsd(call.cost?.total_usd, 5)}</strong>{" "}
              <span className="muted">· {fmtUsd(call.cost?.per_minute_usd)} per minute</span>
            </dd>
            <dt>Models</dt>
            <dd className="small">
              {Object.entries(call.models || {})
                .map(([k, v]) => `${k}: ${v}`)
                .join(" · ")}
            </dd>
            <dt>Tool calls / errors</dt>
            <dd>
              {call.tool_calls} / {call.errors}
            </dd>
          </dl>
        </div>
        <div>
          <h3>Transcript (PII redacted)</h3>
          <div className="transcript static">
            {(call.transcript || []).map((t, i) => (
              <div key={i} className={`bubble ${t.role === "user" ? "me" : "agent"}`}>
                {t.text}
                {t.interrupted && <span className="muted small"> (interrupted)</span>}
              </div>
            ))}
            {(!call.transcript || call.transcript.length === 0) && (
              <p className="muted small">{call.status === "active" ? "Call in progress…" : "No transcript."}</p>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
