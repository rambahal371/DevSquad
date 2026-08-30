import { useEffect, useState, useCallback } from "react";
import { useParams, Link } from "react-router-dom";
import { api } from "../api/client";
import StatusBadge from "../components/StatusBadge";
import Stepper from "../components/Stepper";
import LogPanel from "../components/LogPanel";
import DiffViewer from "../components/DiffViewer";

const POLL_MS   = 3000;
const ACTIVE    = new Set(["planning","in_progress","coding","reviewing","testing"]);

const SUBTASK_ORDER = ["coding","reviewing","testing","passed","needs_human_review","awaiting_guidance","pending","failed_llm_error"];
function subtaskSort(a, b) {
  return SUBTASK_ORDER.indexOf(a.status) - SUBTASK_ORDER.indexOf(b.status);
}

function SubtaskRow({ subtask }) {
  const isActive = ["coding","reviewing","testing"].includes(subtask.status);

  return (
    <div className={`flex items-start gap-3 px-4 py-3 rounded-lg border transition-all animate-slide-up
        ${isActive ? "border-accent/25 bg-accent/[0.03]" : "border-border bg-surface-2/30 hover:bg-surface-2/60"}`}
    >
      {/* Active pulse / status dot */}
      <div className="mt-0.5 shrink-0">
        {isActive ? (
          <span className="relative flex h-2.5 w-2.5">
            <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-accent opacity-60" />
            <span className="relative inline-flex rounded-full h-2.5 w-2.5 bg-accent" />
          </span>
        ) : subtask.status === "passed" ? (
          <span className="w-2.5 h-2.5 rounded-full bg-success flex items-center justify-center text-[8px] text-white">✓</span>
        ) : subtask.status === "pending" ? (
          <span className="w-2.5 h-2.5 rounded-full border border-text-muted" />
        ) : (
          <span className="w-2.5 h-2.5 rounded-full bg-warning" />
        )}
      </div>

      <div className="flex-1 min-w-0">
        <p className="text-sm text-text-primary leading-snug">{subtask.description}</p>
        {subtask.attempt_count > 0 && (
          <p className="text-xs text-text-muted mt-0.5">
            {subtask.attempt_count} attempt{subtask.attempt_count !== 1 ? "s" : ""}
          </p>
        )}
      </div>

      <div className="shrink-0">
        <StatusBadge status={subtask.status} />
      </div>
    </div>
  );
}

function Section({ title, children, collapsible = false, defaultOpen = true, action }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="card overflow-hidden">
      <div
        className={`flex items-center justify-between px-6 py-4 border-b border-border ${collapsible ? "cursor-pointer hover:bg-white/[0.02]" : ""}`}
        onClick={collapsible ? () => setOpen(o => !o) : undefined}
      >
        <h2 className="text-sm font-semibold text-text-primary">{title}</h2>
        <div className="flex items-center gap-3">
          {action}
          {collapsible && <span className={`text-text-muted transition-transform duration-200 ${open ? "rotate-180" : ""}`}>▾</span>}
        </div>
      </div>
      {(!collapsible || open) && <div className="p-6">{children}</div>}
    </div>
  );
}

export default function RunDetail() {
  const { runId } = useParams();
  const [status,   setStatus]   = useState(null);
  const [logs,     setLogs]     = useState([]);
  const [diff,     setDiff]     = useState(null);
  const [error,    setError]    = useState(null);
  const [busy,     setBusy]     = useState(false);
  const [guidance, setGuidance] = useState({});
  const [tab,      setTab]      = useState("subtasks"); // subtasks | logs | code

  const poll = useCallback(async () => {
    try {
      const [s, l] = await Promise.all([api.getStatus(runId), api.getLogs(runId)]);
      setStatus(s);
      setLogs(l);
      setError(null);
      // Fetch diff when code is available
      const wantDiff = s.status === "awaiting_approval" || s.status === "done"
        || s.subtasks?.some(st => st.status === "needs_human_review");
      if (wantDiff && !diff) {
        api.getDiff(runId).then(setDiff).catch(() => {});
      }
    } catch (e) {
      setError(e.message);
    }
  }, [runId, diff]);

  useEffect(() => {
    poll();
    const t = setInterval(() => {
      if (status && ACTIVE.has(status.status)) poll();
    }, POLL_MS);
    return () => clearInterval(t);
  }, [poll, status?.status]);

  async function doAction(fn, label) {
    setBusy(true); setError(null);
    try {
      await fn();
      const s = await api.getStatus(runId);
      setStatus(s);
    } catch (e) { setError(`${label} failed: ${e.message}`); }
    finally { setBusy(false); }
  }

  if (!status) return (
    <div className="max-w-5xl mx-auto p-8 space-y-4">
      {[1,2,3].map(i => <div key={i} className="card p-6"><div className="skeleton h-4 w-1/2 rounded" /></div>)}
    </div>
  );

  const isActive     = ACTIVE.has(status.status);
  const canApprove   = status.status === "awaiting_approval" || status.subtasks?.some(s => s.status === "needs_human_review");
  const needGuidance = status.subtasks?.some(s => s.status === "awaiting_guidance");
  const sortedSubs   = [...(status.subtasks ?? [])].sort(subtaskSort);

  const completedCount = status.subtasks?.filter(s => s.status === "passed").length ?? 0;
  const totalCount     = status.subtasks?.length ?? 0;

  return (
    <div className="max-w-5xl mx-auto p-8 space-y-5 animate-fade-in">

      {/* ── Run header card ── */}
      <div className="card p-6">
        <div className="flex items-start justify-between gap-4 mb-4">
          <div>
            <p className="text-xs font-mono text-text-muted mb-1">{runId}</p>
            <div className="flex items-center gap-3">
              <h1 className="text-xl font-bold">Run Details</h1>
              <StatusBadge status={status.status} />
              {isActive && (
                <span className="text-xs text-accent flex items-center gap-1.5">
                  <span className="animate-spin-slow">⟳</span> Live
                </span>
              )}
            </div>
          </div>
          {status.project_slug && (
            <Link
              to={`/chat?project=${status.project_id}`}
              className="btn-secondary text-xs"
            >
              ⌥ Edit this project
            </Link>
          )}
        </div>

        {status.project_slug && (
          <p className="text-sm text-text-secondary mb-5">
            Project: <span className="font-mono text-accent">{status.project_slug}</span>
          </p>
        )}

        {/* Stepper */}
        <Stepper currentStatus={status.status} subtasks={status.subtasks ?? []} />

        {/* Subtask progress bar */}
        {totalCount > 0 && (
          <div className="mt-5">
            <div className="flex justify-between text-xs text-text-muted mb-1.5">
              <span>Subtask progress</span>
              <span>{completedCount} / {totalCount}</span>
            </div>
            <div className="h-1.5 bg-border rounded-full overflow-hidden">
              <div
                className="h-full bg-gradient-to-r from-accent to-success rounded-full transition-all duration-700"
                style={{ width: totalCount ? `${(completedCount / totalCount) * 100}%` : "0%" }}
              />
            </div>
          </div>
        )}
      </div>

      {/* ── Error banner ── */}
      {error && (
        <div className="p-4 bg-danger/10 border border-danger/20 rounded-xl text-danger text-sm animate-fade-in">
          {error}
        </div>
      )}

      {/* ── Tabs: Subtasks / Logs / Code ── */}
      <div className="card overflow-hidden">
        {/* Tab bar */}
        <div className="flex border-b border-border bg-bg/30">
          {[
            { key: "subtasks", label: `Subtasks (${totalCount})` },
            { key: "logs",     label: `Live Log (${logs.length})` },
            { key: "code",     label: "Generated Code", disabled: !diff?.files?.length },
          ].map(t => (
            <button
              key={t.key}
              disabled={t.disabled}
              onClick={() => setTab(t.key)}
              className={`px-5 py-3 text-sm font-medium transition-colors border-b-2
                ${tab === t.key
                  ? "text-accent border-accent"
                  : "text-text-secondary border-transparent hover:text-text-primary disabled:opacity-30 disabled:cursor-not-allowed"}`}
            >
              {t.label}
            </button>
          ))}
        </div>

        <div className="p-6">
          {tab === "subtasks" && (
            <div className="space-y-2">
              {sortedSubs.length === 0 && (
                <p className="text-text-muted text-sm text-center py-8">Planning subtasks…</p>
              )}
              {sortedSubs.map(s => <SubtaskRow key={s.id} subtask={s} />)}
            </div>
          )}

          {tab === "logs" && <LogPanel events={logs} />}

          {tab === "code" && diff?.files?.length > 0 && (
            <DiffViewer files={diff.files} />
          )}
          {tab === "code" && !diff?.files?.length && (
            <p className="text-text-muted text-sm text-center py-8">Code not yet available.</p>
          )}
        </div>
      </div>

      {/* ── Guidance needed ── */}
      {needGuidance && (
        <Section title="🙋 Human Guidance Needed">
          <p className="text-sm text-text-secondary mb-4">
            These subtasks exhausted their fix attempts and paused. Give guidance for one more try, or confirm giving up.
          </p>
          <div className="space-y-4">
            {status.subtasks.filter(s => s.status === "awaiting_guidance").map(s => (
              <div key={s.id} className="bg-bg border border-border rounded-lg p-4">
                <p className="text-sm mb-3">{s.description}</p>
                <textarea
                  className="input min-h-[80px] resize-none mb-3"
                  placeholder="Optional: describe what to fix, e.g. 'handle the empty list case'"
                  value={guidance[s.id] ?? ""}
                  onChange={e => setGuidance(g => ({ ...g, [s.id]: e.target.value }))}
                />
                <div className="flex gap-2">
                  <button onClick={() => doAction(() => api.resumeSubtask(runId, s.id, { retry: true, guidance: guidance[s.id] || null }), "Resume")}
                    disabled={busy} className="btn-primary">
                    {busy ? "…" : "↩ Retry with guidance"}
                  </button>
                  <button onClick={() => doAction(() => api.resumeSubtask(runId, s.id, { retry: false }), "Give up")}
                    disabled={busy} className="btn-danger">
                    Give up
                  </button>
                </div>
              </div>
            ))}
          </div>
        </Section>
      )}

      {/* ── Approval ── */}
      {canApprove && (
        <Section title="Changes Awaiting Approval">
          {diff?.files?.length > 0 && (
            <div className="mb-6">
              <DiffViewer files={diff.files} />
            </div>
          )}
          {!diff?.files?.length && (
            <div className="p-4 bg-warning/5 border border-warning/20 rounded-lg mb-6 text-warning text-sm">
              Generated code is ready — review the logs tab for details.
            </div>
          )}
          <div className="flex gap-3">
            <button onClick={() => doAction(() => api.approve(runId), "Approve")}
              disabled={busy} className="btn-primary">
              {busy ? <span className="dot-spinner"><span/><span/><span/></span> : "✓ Approve & Commit"}
            </button>
            <button onClick={() => doAction(() => api.reject(runId), "Reject")}
              disabled={busy} className="btn-danger">
              ✕ Reject
            </button>
          </div>
        </Section>
      )}

      {/* ── Done ── */}
      {status.status === "done" && diff?.files?.length > 0 && !canApprove && (
        <Section title="✓ Committed Code" collapsible defaultOpen={false}>
          <DiffViewer files={diff.files} />
        </Section>
      )}
    </div>
  );
}
