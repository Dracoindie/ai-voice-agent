"use client";

import {
  ArrowRightLeft,
  CalendarDays,
  CircleAlert,
  CircleCheck,
  CircleDollarSign,
  Headset,
  Inbox,
  LayoutDashboard,
  Lock,
  PhoneCall,
  PiggyBank,
  Timer,
  X,
  type LucideIcon,
} from "lucide-react";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useState } from "react";

import LatencyChart from "@/components/LatencyChart";
import {
  API_URL,
  ApiError,
  apiGet,
  apiSend,
  setDashboardToken,
  type Appointment,
  type CallDetail,
  type CallRow,
  type Handoff,
  type StaffStatus,
  type Stats,
} from "@/lib/api";

const fmtMs = (v?: number | null) => (v == null ? "–" : v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${Math.round(v)} ms`);
// Costs come from the API in US dollars (provider list prices) and are shown in rupees.
let inrPerUsd = 88;
const fmtUsd = (v?: number | null, _digits?: number) => {
  if (v == null) return "–";
  const inr = v * inrPerUsd;
  const digits = inr >= 100 ? 0 : inr >= 0.01 || inr === 0 ? 2 : 3;
  return `₹${inr.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
};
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
  const [staff, setStaff] = useState<StaffStatus | null>(null);
  const [handoffs, setHandoffs] = useState<Handoff[]>([]);

  const load = useCallback(async () => {
    try {
      const [s, a, c, h] = await Promise.all([
        apiGet<Stats>("/api/dashboard/stats"),
        apiGet<Appointment[]>("/api/dashboard/appointments"),
        apiGet<CallRow[]>("/api/dashboard/calls"),
        apiGet<{ staff: StaffStatus; handoffs: Handoff[] }>("/api/dashboard/handoffs"),
      ]);
      if (s.usd_to_inr) inrPerUsd = s.usd_to_inr;
      setStats(s);
      setAppts(a);
      setCalls(c);
      setStaff(h.staff);
      setHandoffs(h.handoffs);
      setError(null);
      setNeedsToken(false);
      setUpdated(new Date());
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setNeedsToken(true);
      else setError(`Can't reach the clinic API at ${API_URL}. Is it running?`);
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
        <h1 className="page-title">
          <span className="page-icon" aria-hidden>
            <Lock size={22} />
          </span>
          Dashboard token
        </h1>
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

  const clearSample = async () => {
    try {
      await apiSend("/api/dashboard/sample-data", undefined, "DELETE");
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not clear the sample data.");
    }
  };

  const booked = stats?.appointments?.booked ?? 0;
  const actions = stats?.voice_actions ?? {};

  return (
    <div className="dashboard">
      <div className="dash-head">
        <h1 className="page-title">
          <span className="page-icon" aria-hidden>
            <LayoutDashboard size={22} />
          </span>
          Dashboard
        </h1>
        <span className="muted small live-note">
          <span className="dot" aria-hidden />
          {updated ? `Updated ${updated.toLocaleTimeString()} · refreshes every 5 s` : "Loading…"}
        </span>
      </div>
      {!!stats?.sample_calls && (
        <div className="sample-banner" role="note">
          <span className="pill sample">Sample data</span>
          <span className="small">
            {stats.sample_calls} sample calls and their bookings are shown so the dashboard isn&apos;t empty. Real calls
            appear alongside them; reports use real calls only.
          </span>
          <button className="btn small-btn" onClick={clearSample}>
            Clear sample data
          </button>
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          <CircleAlert size={16} aria-hidden /> {error}
        </p>
      )}

      <div className="kpis">
        <Kpi
          Icon={PhoneCall}
          label="Calls handled"
          value={String(stats?.calls_completed ?? "–")}
          sub={`${stats?.calls_active ?? 0} live now · ${stats?.calls_escalated ?? 0} handed to staff`}
        />
        <Kpi
          Icon={CircleDollarSign}
          label="Cost per resolved call"
          value={fmtUsd(stats?.cost_per_resolved_call_usd)}
          sub={`${stats?.calls_resolved ?? 0} resolved · avg ${fmtUsd(stats?.avg_cost_usd)} per call`}
          highlight
        />
        <Kpi
          Icon={Timer}
          tone="teal"
          label="Response latency (p95)"
          value={fmtMs(stats?.latency_ms.p95)}
          sub={`p50 ${fmtMs(stats?.latency_ms.p50)} · ${stats?.latency_ms.samples ?? 0} turns · target 2 s`}
        />
        <Kpi
          Icon={ArrowRightLeft}
          tone="teal"
          label="Transfer success"
          value={fmtPct(stats?.transfers?.success_rate)}
          sub={`${stats?.transfers?.delivered ?? 0} of ${stats?.transfers?.requested ?? 0} with summary · live ${stats?.transfers?.live_ok ?? 0}/${stats?.transfers?.live_attempts ?? 0}, ${stats?.transfers?.live_fallbacks ?? 0} fell back · target 98%`}
        />
        <Kpi Icon={CircleCheck} label="Task completion" value={fmtPct(stats?.task_completion_rate)} sub="calls that booked, changed or answered" />
        <Kpi
          Icon={PiggyBank}
          tone="amber"
          label="LLM tokens saved"
          value={fmtUsd((stats?.llm_savings?.cache_usd ?? 0) + (stats?.llm_savings?.history_trim_usd ?? 0), 4)}
          sub={`${stats?.llm_savings?.cached_tokens ?? 0} cached (${fmtPct(stats?.llm_savings?.cached_ratio)}) · ${stats?.llm_savings?.history_trimmed_tokens ?? 0} trimmed`}
        />
        <Kpi
          Icon={CalendarDays}
          label="Upcoming bookings"
          value={String(booked)}
          sub={`by voice: ${actions.booked ?? 0} booked · ${actions.rescheduled ?? 0} moved · ${actions.cancelled ?? 0} cancelled`}
        />
      </div>

      <HandoffsPanel staff={staff} handoffs={handoffs} onChange={load} />

      <section className="card">
        <h2>
          <PhoneCall size={18} className="icon-muted" aria-hidden /> Calls
        </h2>
        {calls.length === 0 ? (
          <p className="empty">
            <Inbox size={18} aria-hidden /> No calls yet. Start one from the Call page.
          </p>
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
        <h2>
          <CalendarDays size={18} className="icon-muted" aria-hidden /> Appointments
        </h2>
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

function HandoffsPanel({ staff, handoffs, onChange }: { staff: StaffStatus | null; handoffs: Handoff[]; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const open = handoffs.filter((h) => h.status !== "resolved");
  const toggle = async () => {
    if (!staff) return;
    setBusy(true);
    try {
      await apiSend("/api/dashboard/staff", { online: !staff.online_toggle });
      onChange();
    } finally {
      setBusy(false);
    }
  };
  const resolve = async (ticket: string) => {
    await apiSend(`/api/dashboard/handoffs/${ticket}/resolve`);
    onChange();
  };
  return (
    <section className="card">
      <div className="dash-head">
        <h2>
          <Headset size={18} className="icon-muted" aria-hidden /> Front desk handoffs
        </h2>
        {staff && (
          <div className="row center-y">
            <span className="small muted staff-state">
              <span className={`pill ${staff.available ? "live" : staff.online_toggle ? "handoff" : "cancelled"}`}>
                {staff.available ? "online" : staff.online_toggle ? "after hours" : "offline"}
              </span>
              {staff.available
                ? "Staff available: phone calls transfer live"
                : staff.online_toggle
                  ? `Outside front-desk hours (${staff.hours}): callbacks ${staff.callback_promise}`
                  : `Staff offline: callbacks ${staff.callback_promise}`}
            </span>
            <button className={`btn ${staff.online_toggle ? "" : "primary"}`} onClick={toggle} disabled={busy}>
              {staff.online_toggle ? "Set staff offline" : "Set staff online"}
            </button>
          </div>
        )}
      </div>
      {handoffs.length === 0 ? (
        <p className="empty">
          <Inbox size={18} aria-hidden /> No handoffs yet. Ask the agent for a person during a call.
        </p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Ticket</th>
                <th>Reason</th>
                <th>Summary for staff</th>
                <th>Callback</th>
                <th>Status</th>
                <th>Created</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {handoffs.map((h) => (
                <tr key={h.ticket}>
                  <td className="mono">{h.ticket}</td>
                  <td>{h.reason}</td>
                  <td className="summary-cell">{h.summary}</td>
                  <td className="mono">{h.phone || "–"}</td>
                  <td>
                    <span className={`pill ${h.status}`}>{h.status.replace(/_/g, " ")}</span>
                  </td>
                  <td>{fmtTime(h.created_at)}</td>
                  <td>
                    {h.status !== "resolved" && (
                      <button className="btn small-btn" onClick={() => resolve(h.ticket)}>
                        Mark done
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {open.length > 0 && <p className="muted small">{open.length} open. Phone numbers are masked; staff see the full number in the clinic system.</p>}
    </section>
  );
}

function Kpi({
  Icon,
  label,
  value,
  sub,
  highlight,
  tone,
}: {
  Icon: LucideIcon;
  label: string;
  value: string;
  sub?: string;
  highlight?: boolean;
  tone?: "teal" | "amber";
}) {
  return (
    <div className={`card kpi${highlight ? " kpi-highlight" : ""}`}>
      <div className="kpi-top">
        <div className="kpi-label">{label}</div>
        <span className={`kpi-icon${tone ? ` ${tone}` : ""}`} aria-hidden>
          <Icon size={19} />
        </span>
      </div>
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
          <X size={15} aria-hidden /> Close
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
                · {u.llm_input_tokens ?? 0} in ({u.llm_cached_tokens ?? 0} cached) / {u.llm_output_tokens ?? 0} out
                tokens · {u.llm_history_trimmed_tokens ?? 0} trimmed, saved{" "}
                {fmtUsd((call.cost?.savings?.llm_cache_usd ?? 0) + (call.cost?.savings?.history_trim_usd ?? 0), 5)}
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
            <dt>Model routing</dt>
            <dd className="small">
              {call.routing && Object.keys(call.routing).length
                ? `fast ${call.routing.fast ?? 0} · strong ${call.routing.strong ?? 0} LLM calls`
                : "single model"}
              {call.kb_prefetch_hits ? ` · ${call.kb_prefetch_hits} answered from prefetched knowledge` : ""}
            </dd>
            <dt>Tool calls / errors</dt>
            <dd>
              {call.tool_calls} / {call.errors}
            </dd>
            {call.transfer?.requested ? (
              <>
                <dt>Handoff</dt>
                <dd className="small">
                  {call.transfer.delivered ?? 0} of {call.transfer.requested} delivered with summary
                  {call.transfer.live_attempts
                    ? ` · live transfer ${call.transfer.live_ok ? "connected" : "failed, fell back to callback"}`
                    : ""}
                </dd>
              </>
            ) : null}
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
