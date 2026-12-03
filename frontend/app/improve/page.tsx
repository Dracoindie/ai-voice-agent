"use client";

import {
  BookOpen,
  CircleAlert,
  CircleHelp,
  ClipboardCheck,
  GitBranch,
  History,
  Inbox,
  Lightbulb,
  Lock,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  UserRound,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import {
  API_URL,
  ApiError,
  apiGet,
  apiSend,
  setDashboardToken,
  type ImproveOverview,
  type Improvement,
} from "@/lib/api";

const fmtTime = (iso?: string | null) =>
  iso ? new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "–";
const PLACEHOLDER = "[[Staff: write the approved answer here]]";
const APPROVER_KEY = "clinic-approver-name";

function savedApprover(): string {
  try {
    return localStorage.getItem(APPROVER_KEY) || "";
  } catch {
    return "";
  }
}

export default function ImprovePage() {
  const [data, setData] = useState<ImproveOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [needsToken, setNeedsToken] = useState(false);
  const [tokenInput, setTokenInput] = useState("");
  const [approver, setApprover] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => setApprover(savedApprover()), []);

  const load = useCallback(async () => {
    try {
      setData(await apiGet<ImproveOverview>("/api/improve"));
      setError(null);
      setNeedsToken(false);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) setNeedsToken(true);
      else setError(`Can't reach the clinic API at ${API_URL}. Is it running?`);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong.");
    } finally {
      setBusy(false);
    }
  };

  const rememberApprover = (name: string) => {
    setApprover(name);
    try {
      localStorage.setItem(APPROVER_KEY, name);
    } catch {
      /* private mode */
    }
  };

  if (needsToken) {
    return (
      <div className="card narrow">
        <h1 className="page-title">
          <span className="page-icon" aria-hidden>
            <Lock size={22} />
          </span>
          Dashboard token
        </h1>
        <p className="muted">Enter the DASHBOARD_TOKEN from the server&apos;s .env.</p>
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

  const open = (data?.improvements ?? []).filter((i) => ["proposed", "validated", "failed_validation"].includes(i.status));
  const closed = (data?.improvements ?? []).filter((i) => !open.includes(i));

  return (
    <div className="improve">
      <div className="dash-head">
        <div>
          <h1 className="page-title">
            <span className="page-icon" aria-hidden>
              <Lightbulb size={22} />
            </span>
            Improve Asha
          </h1>
          <p className="muted small intro">
            Questions Asha couldn&apos;t answer and calls handed to staff are grouped into themes. Each fix is a
            knowledge-base entry plus a regression test. Nothing reaches callers until it passes validation and a
            named person approves it, and every approved change can be rolled back.
          </p>
        </div>
        <span className="muted small live-note">
          <BookOpen size={14} aria-hidden /> Knowledge base version v{data?.current_version ?? 0}
        </span>
      </div>
      <ol className="steps" aria-label="Process">
        <li className="done">1. Analyse failed and escalated calls</li>
        <li className="done">2. Group into themes</li>
        <li>3. Propose a fix and a regression test</li>
        <li>4. Staff write the approved answer</li>
        <li>5. Validate against all regressions</li>
        <li>6. Named approval deploys it</li>
        <li>7. Roll back any time</li>
      </ol>
      {error && (
        <p className="error" role="alert">
          <CircleAlert size={16} aria-hidden /> {error}
        </p>
      )}

      <div className="improve-grid">
        <div className="improve">
          <section className="card">
            <div className="dash-head">
              <h2>
                <Sparkles size={18} className="icon-muted" aria-hidden /> Themes from failed and escalated calls
              </h2>
              <button className="btn primary" disabled={busy || !data?.themes.length} onClick={() => act(() => apiSend("/api/improve/propose"))}>
                <Sparkles size={15} aria-hidden /> Propose fixes
              </button>
            </div>
            {!data?.themes.length ? (
              <p className="empty">
                <Inbox size={18} aria-hidden style={{ flex: "none" }} /> No gaps yet. When a caller asks something the
                knowledge base doesn&apos;t cover, or a call is handed to staff, it shows up here.
              </p>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Theme</th>
                      <th className="num">Calls</th>
                      <th>Source</th>
                      <th>Example questions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.themes.map((t) => (
                      <tr key={t.key}>
                        <td>{t.theme}</td>
                        <td className="num">{t.count}</td>
                        <td className="small">
                          {Object.entries(t.sources)
                            .map(([k, v]) => `${k.replace("_", " ")} ${v}`)
                            .join(" · ")}
                        </td>
                        <td className="small">{t.examples.slice(0, 3).join(" · ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="card">
            <h2>
              <ClipboardCheck size={18} className="icon-muted" aria-hidden /> Proposals waiting for review
            </h2>
            {open.length === 0 ? (
              <p className="empty">
                <Inbox size={18} aria-hidden /> Nothing to review.
              </p>
            ) : (
              open.map((imp) => (
                <ProposalCard key={`${imp.id}-${imp.updated_at}`} imp={imp} approver={approver} busy={busy} act={act} />
              ))
            )}
          </section>

          {closed.length > 0 && (
            <section className="card">
              <h2>
                <History size={18} className="icon-muted" aria-hidden /> History
              </h2>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Entry</th>
                      <th>Status</th>
                      <th>Decided by</th>
                      <th>KB version</th>
                      <th>Updated</th>
                    </tr>
                  </thead>
                  <tbody>
                    {closed.map((i) => (
                      <tr key={i.id}>
                        <td>{i.id}</td>
                        <td>
                          {i.proposal.draft.title}
                          <div className="muted small">{i.proposal.draft.answer}</div>
                        </td>
                        <td>
                          <span className={`pill ${i.status}`}>{i.status.replace(/_/g, " ")}</span>
                        </td>
                        <td>{i.decided_by ?? "–"}</td>
                        <td>{i.kb_version ? `v${i.kb_version}` : "–"}</td>
                        <td>{fmtTime(i.updated_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </div>

        <div className="improve">
          <section className="card">
            <h2>
              <UserRound size={18} className="icon-muted" aria-hidden /> Reviewer
            </h2>
            <label className="field">
              Your name (recorded with every approval and rollback)
              <input value={approver} onChange={(e) => rememberApprover(e.target.value)} placeholder="e.g. Dr. Ananya Rao" />
            </label>
          </section>

          <section className="card">
            <h2>
              <GitBranch size={18} className="icon-muted" aria-hidden /> Versions
            </h2>
            {!data?.versions.length ? (
              <p className="muted small">A baseline snapshot is taken before the first approved change.</p>
            ) : (
              <ul className="versions">
                {data.versions.map((v) => (
                  <li key={v.version}>
                    <div className="proposal-head">
                      <strong className="version-tag">
                        {v.version === data.current_version ? <ShieldCheck size={15} aria-hidden /> : null}v{v.version}
                        {v.version === data.current_version ? <span className="pill approved">live</span> : null}
                      </strong>
                      <span className="muted small">{fmtTime(v.at)}</span>
                    </div>
                    <span>{v.reason}</span>
                    <span className="muted small">{v.files.length ? v.files.join(", ") : "no learned entries"}</span>
                    {v.version !== data.current_version && (
                      <div>
                        <button
                          className="btn small-btn"
                          disabled={busy || !approver.trim()}
                          title={approver.trim() ? "" : "Enter your name first"}
                          onClick={() => act(() => apiSend(`/api/improve/rollback/${v.version}`, { approver: approver.trim() }))}
                        >
                          <RotateCcw size={13} aria-hidden /> Roll back to v{v.version}
                        </button>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="card">
            <h2>
              <CircleHelp size={18} className="icon-muted" aria-hidden /> Recent unanswered questions
            </h2>
            {!data?.gaps.length ? (
              <p className="muted small">None.</p>
            ) : (
              <ul className="examples">
                {data.gaps.slice(0, 12).map((g) => (
                  <li key={g.id}>{g.query}</li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}

function ProposalCard({
  imp,
  approver,
  busy,
  act,
}: {
  imp: Improvement;
  approver: string;
  busy: boolean;
  act: (fn: () => Promise<unknown>) => Promise<void>;
}) {
  const draft = imp.proposal.draft;
  const [title, setTitle] = useState(draft.title);
  const [answer, setAnswer] = useState(draft.answer === PLACEHOLDER ? "" : draft.answer);
  const dirty = title !== draft.title || (answer || PLACEHOLDER) !== draft.answer;
  const checks = imp.validation?.checks ?? [];
  const canApprove = imp.status === "validated" && !dirty && approver.trim().length >= 2;

  return (
    <div className="proposal">
      <div className="proposal-head">
        <strong>
          #{imp.id} · {imp.proposal.theme}
        </strong>
        <span className={`pill ${imp.status}`}>{imp.status.replace(/_/g, " ")}</span>
      </div>
      <p className="small muted" style={{ margin: 0 }}>
        {imp.proposal.recommendation}
      </p>
      <ul className="examples">
        {imp.proposal.examples.slice(0, 4).map((e) => (
          <li key={e}>&ldquo;{e}&rdquo;</li>
        ))}
      </ul>
      <label className="field">
        Entry title
        <input value={title} onChange={(e) => setTitle(e.target.value)} />
      </label>
      <label className="field">
        Approved answer (what Asha may say)
        <textarea
          value={answer}
          onChange={(e) => setAnswer(e.target.value)}
          placeholder="Write the clinic's approved answer. If the clinic doesn't offer this, say so clearly, e.g. 'We don't do MRI scans at the clinic; the nearest diagnostic centre is…'"
        />
      </label>
      <p className="muted small" style={{ margin: 0 }}>
        Regression test added on approval: {imp.proposal.regression_test.queries.length} question(s) must be answered
        from <span className="mono">{imp.proposal.regression_test.expect_doc}</span>.
      </p>
      {checks.length > 0 && !dirty && (
        <ul className="checks" aria-label="Validation">
          {checks.map((c) => (
            <li key={c.check} className={c.passed ? "" : "fail"}>
              {c.check}
              {!c.passed && c.detail ? <span className="muted"> ({c.detail})</span> : null}
            </li>
          ))}
        </ul>
      )}
      <div className="actions">
        {dirty && (
          <button
            className="btn"
            disabled={busy || answer.trim().length < 10}
            onClick={() => act(() => apiSend(`/api/improve/${imp.id}/draft`, { title, answer }))}
          >
            Save draft
          </button>
        )}
        <button className="btn" disabled={busy || dirty} onClick={() => act(() => apiSend(`/api/improve/${imp.id}/validate`))}>
          Validate
        </button>
        <button
          className="btn primary"
          disabled={busy || !canApprove}
          title={canApprove ? "" : "Validate the saved draft and enter your name first"}
          onClick={() => act(() => apiSend(`/api/improve/${imp.id}/approve`, { approver: approver.trim() }))}
        >
          Approve and deploy
        </button>
        <button
          className="btn"
          disabled={busy || approver.trim().length < 2}
          onClick={() => act(() => apiSend(`/api/improve/${imp.id}/reject`, { approver: approver.trim() }))}
        >
          Reject
        </button>
      </div>
    </div>
  );
}
