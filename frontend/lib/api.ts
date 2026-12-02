export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/$/, "");

const TOKEN_KEY = "clinic-dashboard-token";

export function getDashboardToken(): string {
  try {
    return localStorage.getItem(TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

export function setDashboardToken(token: string) {
  try {
    localStorage.setItem(TOKEN_KEY, token);
  } catch {
    /* private mode: token lives for this page view only */
  }
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function apiGet<T>(path: string): Promise<T> {
  const token = getDashboardToken();
  const res = await fetch(`${API_URL}${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    cache: "no-store",
  });
  if (!res.ok) throw new ApiError(res.status, await res.text());
  return res.json();
}

export type SessionDetails = {
  server_url: string;
  participant_token: string;
  room_name: string;
  participant_identity: string;
};

export async function createSession(language: string): Promise<SessionDetails> {
  const res = await fetch(`${API_URL}/api/session`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ language }),
  });
  if (!res.ok) {
    let detail = `Could not start the call (${res.status}).`;
    try {
      const body = await res.json();
      if (body?.detail) detail = body.detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, detail);
  }
  return res.json();
}

export type Stats = {
  appointments: Record<string, number>;
  voice_actions: Record<string, number>;
  calls_completed: number;
  calls_active: number;
  task_completion_rate: number | null;
  latency_ms: { p50: number | null; p90: number | null; p95: number | null; samples: number };
  avg_cost_usd: number | null;
  avg_cost_per_minute_usd: number | null;
  total_cost_usd: number;
};

export type Appointment = {
  ref: string;
  doctor_name: string;
  specialty: string;
  date: string;
  time: string;
  when: string;
  status: string;
  patient: string;
  phone: string;
  reason: string;
  channel: string;
  reschedule_count: number;
  updated_at: string;
};

export type TurnMetric = {
  turn: number;
  e2e_ms: number | null;
  stt_ms: number | null;
  eou_ms: number | null;
  llm_ttft_ms: number | null;
  tts_ttfb_ms: number | null;
  interrupted: boolean;
};

export type CallRow = {
  id: string;
  channel: string;
  status: string;
  started_at: string;
  ended_at: string | null;
  duration_s: number | null;
  language: string | null;
  outcome: string | null;
  latency: {
    e2e_ms_avg?: number | null;
    e2e_ms_p50?: number | null;
    e2e_ms_p95?: number | null;
    llm_ttft_ms_avg?: number | null;
    tts_ttfb_ms_avg?: number | null;
    eou_ms_avg?: number | null;
  };
  usage: Record<string, number>;
  cost: { total_usd?: number; per_minute_usd?: number | null; stt_usd?: number; llm_usd?: number; tts_usd?: number };
  turns: number;
  tool_calls: number;
  errors: number;
  models: Record<string, string>;
};

export type CallDetail = CallRow & {
  transcript: { role: string; text: string; t: number; interrupted?: boolean }[];
  turn_metrics: TurnMetric[];
  actions: { action: string; ref?: string; t: number }[];
};
