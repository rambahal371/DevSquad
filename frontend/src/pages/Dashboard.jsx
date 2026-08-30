import { useEffect, useState, useCallback } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api/client";
import StatusBadge from "../components/StatusBadge";

const ACTIVE = new Set(["planning", "in_progress", "coding", "reviewing", "testing"]);

function timeAgo(iso) {
  if (!iso) return "—";
  const diff = Date.now() - new Date(iso).getTime();
  const s = Math.floor(diff / 1000);
  if (s < 60)  return `${s}s ago`;
  const m = Math.floor(s / 60);
  if (m < 60)  return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24)  return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
}

function RunRow({ run, onDelete }) {
  const [confirm, setConfirm] = useState(false);
  const [busy,    setBusy]    = useState(false);

  async function del() {
    setBusy(true);
    try { await onDelete(run.id); }
    finally { setBusy(false); }
  }

  return (
    <div className={`flex items-center gap-4 px-4 py-3 rounded-lg border transition-all
        ${ACTIVE.has(run.status)
          ? "border-accent/20 bg-accent/[0.03]"
          : "border-border bg-surface-2/40 hover:bg-surface-2"}`}
    >
      {/* Active pulse */}
      {ACTIVE.has(run.status) && (
        <span className="shrink-0 w-1.5 h-1.5 rounded-full bg-accent animate-ping" />
      )}

      <Link to={`/runs/${run.id}`} className="flex-1 min-w-0 hover:text-accent transition-colors">
        <p className="text-sm font-medium truncate">
          {run.feature_request?.slice(0, 80)}{run.feature_request?.length > 80 ? "…" : ""}
        </p>
        <p className="text-xs text-text-muted mt-0.5 font-mono">{timeAgo(run.created_at)}</p>
      </Link>

      <StatusBadge status={run.status} />

      {confirm ? (
        <div className="flex gap-1 shrink-0">
          <button onClick={del} disabled={busy}
            className="text-xs px-2 py-1 bg-danger text-white rounded-md hover:bg-danger/90 disabled:opacity-50">
            {busy ? "…" : "Delete"}
          </button>
          <button onClick={() => setConfirm(false)}
            className="text-xs px-2 py-1 bg-surface border border-border text-text-secondary rounded-md hover:bg-surface-2">
            Cancel
          </button>
        </div>
      ) : (
        <button onClick={() => setConfirm(true)}
          className="shrink-0 text-xs px-2 py-1 text-danger/60 hover:text-danger hover:bg-danger/10 rounded-md transition-all">
          ✕
        </button>
      )}
    </div>
  );
}

function ProjectCard({ project, runs, onDeleteRun }) {
  const navigate = useNavigate();
  const [expanded, setExpanded] = useState(false);
  const activeRuns = runs.filter(r => ACTIVE.has(r.status));
  const latestRun  = runs[0];

  return (
    <div className={`card transition-all duration-200 ${expanded ? "border-accent/20" : ""}`}>
      {/* Card header */}
      <div
        className="flex items-center gap-3 px-5 py-4 cursor-pointer hover:bg-white/[0.02] rounded-t-xl transition-colors"
        onClick={() => setExpanded(e => !e)}
      >
        <div className="w-8 h-8 rounded-lg bg-accent/10 border border-accent/20 flex items-center justify-center text-accent text-xs font-bold shrink-0">
          {project.slug.slice(0, 2).toUpperCase()}
        </div>
        <div className="flex-1 min-w-0">
          <p className="font-mono text-sm font-semibold text-text-primary truncate">{project.slug}</p>
          <p className="text-xs text-text-secondary truncate">{project.description?.slice(0, 70)}</p>
        </div>
        <div className="flex items-center gap-3 shrink-0">
          {activeRuns.length > 0 && (
            <span className="flex items-center gap-1.5 text-xs text-accent">
              <span className="w-1.5 h-1.5 rounded-full bg-accent animate-ping" />
              {activeRuns.length} active
            </span>
          )}
          <span className="text-xs text-text-muted">{runs.length} run{runs.length !== 1 ? "s" : ""}</span>
          <button
            onClick={e => { e.stopPropagation(); navigate(`/chat?project=${project.id}`); }}
            className="text-xs px-3 py-1 bg-accent/10 border border-accent/20 text-accent rounded-lg hover:bg-accent/20 transition-all"
          >
            ⌥ Edit
          </button>
          <span className={`text-text-muted transition-transform duration-200 ${expanded ? "rotate-180" : ""}`}>▾</span>
        </div>
      </div>

      {/* Expanded runs */}
      {expanded && (
        <div className="px-4 pb-4 space-y-2 border-t border-border/50 pt-3 animate-slide-up">
          {runs.length === 0 && (
            <p className="text-text-muted text-sm text-center py-4">No runs yet</p>
          )}
          {runs.map(r => (
            <RunRow key={r.id} run={r} onDelete={onDeleteRun} />
          ))}
          {latestRun && (
            <Link
              to={`/runs/${latestRun.id}`}
              className="block text-center text-xs text-accent hover:underline mt-2 py-1"
            >
              Open latest run →
            </Link>
          )}
        </div>
      )}
    </div>
  );
}

export default function Dashboard() {
  const navigate = useNavigate();
  const [runs,     setRuns]     = useState([]);
  const [projects, setProjects] = useState([]);
  const [error,    setError]    = useState(null);
  const [loading,  setLoading]  = useState(true);

  const load = useCallback(async () => {
    try {
      const [r, p] = await Promise.all([api.listTasks(), api.listProjects()]);
      setRuns(r);
      setProjects(p);
      setError(null);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  // Auto-refresh while any run is active
  useEffect(() => {
    const hasActive = runs.some(r => ACTIVE.has(r.status));
    if (!hasActive) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [runs, load]);

  async function handleDeleteRun(runId) {
    await api.deleteTask(runId);
    setRuns(prev => prev.filter(r => r.id !== runId));
  }

  // Group runs by project_slug
  const runsWithoutProject = runs.filter(r => !r.project_slug);
  const runsByProject       = {};
  for (const r of runs) {
    if (r.project_slug) {
      (runsByProject[r.project_id] ??= []).push(r);
    }
  }

  const activeCount = runs.filter(r => ACTIVE.has(r.status)).length;
  const doneCount   = runs.filter(r => r.status === "done").length;

  return (
    <div className="max-w-6xl mx-auto p-8 animate-fade-in">
      {/* Header */}
      <div className="flex items-center justify-between mb-8">
        <div>
          <h1 className="text-2xl font-bold mb-1">Dashboard</h1>
          <p className="text-text-secondary text-sm">
            {projects.length} project{projects.length !== 1 ? "s" : ""} · {runs.length} run{runs.length !== 1 ? "s" : ""}
            {activeCount > 0 && (
              <span className="ml-2 text-accent animate-pulse-slow">· {activeCount} running</span>
            )}
          </p>
        </div>
        <div className="flex gap-2">
          {projects.length > 0 && (
            <button onClick={() => navigate("/chat")} className="btn-secondary">
              ⌥ Edit Project
            </button>
          )}
          <Link to="/new" className="btn-primary">+ New Task</Link>
        </div>
      </div>

      {error && (
        <div className="mb-6 p-4 bg-danger/10 border border-danger/20 rounded-xl text-danger text-sm">
          {error}
        </div>
      )}

      {/* Stats row */}
      {!loading && runs.length > 0 && (
        <div className="grid grid-cols-3 gap-4 mb-8">
          {[
            { label: "Total Runs",  value: runs.length,   color: "text-text-primary" },
            { label: "Running",     value: activeCount,   color: "text-accent"       },
            { label: "Completed",   value: doneCount,     color: "text-success"      },
          ].map(stat => (
            <div key={stat.label} className="card px-5 py-4 flex items-center justify-between">
              <span className="text-text-secondary text-sm">{stat.label}</span>
              <span className={`text-2xl font-bold ${stat.color}`}>{stat.value}</span>
            </div>
          ))}
        </div>
      )}

      {/* Skeleton loading */}
      {loading && (
        <div className="space-y-4">
          {[1,2,3].map(i => (
            <div key={i} className="card p-4 space-y-3">
              <div className="skeleton h-4 w-1/3 rounded" />
              <div className="skeleton h-3 w-2/3 rounded" />
            </div>
          ))}
        </div>
      )}

      {/* Projects */}
      {!loading && projects.length > 0 && (
        <div className="space-y-4">
          <p className="section-title">Projects</p>
          {projects.map(p => (
            <ProjectCard
              key={p.id}
              project={p}
              runs={runsByProject[p.id] ?? []}
              onDeleteRun={handleDeleteRun}
            />
          ))}
        </div>
      )}

      {/* Orphaned runs (no project) */}
      {!loading && runsWithoutProject.length > 0 && (
        <div className="mt-8">
          <p className="section-title">Other Runs</p>
          <div className="card overflow-hidden">
            <table className="w-full text-sm">
              <thead className="bg-bg/50 border-b border-border text-left">
                <tr>
                  <th className="px-5 py-3 text-xs font-semibold text-text-secondary uppercase tracking-wider">Request</th>
                  <th className="px-5 py-3 text-xs font-semibold text-text-secondary uppercase tracking-wider">Status</th>
                  <th className="px-5 py-3 text-xs font-semibold text-text-secondary uppercase tracking-wider">When</th>
                  <th className="px-5 py-3 w-16" />
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {runsWithoutProject.map(r => (
                  <tr key={r.id} className="hover:bg-bg/50 transition-colors">
                    <td className="px-5 py-3">
                      <Link to={`/runs/${r.id}`} className="hover:text-accent transition-colors font-medium">
                        {r.feature_request?.slice(0, 70)}{r.feature_request?.length > 70 ? "…" : ""}
                      </Link>
                    </td>
                    <td className="px-5 py-3"><StatusBadge status={r.status} /></td>
                    <td className="px-5 py-3 text-text-muted text-xs font-mono">{timeAgo(r.created_at)}</td>
                    <td className="px-5 py-3">
                      <button onClick={() => handleDeleteRun(r.id)}
                        className="text-xs text-danger/60 hover:text-danger hover:bg-danger/10 px-2 py-1 rounded-md transition-all">
                        ✕
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Empty state */}
      {!loading && runs.length === 0 && !error && (
        <div className="flex flex-col items-center justify-center py-24 text-center">
          <div className="w-16 h-16 rounded-2xl bg-accent/10 border border-accent/20 flex items-center justify-center text-2xl mb-6">
            ⊕
          </div>
          <h2 className="text-lg font-semibold mb-2">No runs yet</h2>
          <p className="text-text-secondary text-sm mb-6 max-w-sm">
            Submit your first feature request and DevSquad will plan, code, review, and test it automatically.
          </p>
          <Link to="/new" className="btn-primary">+ Create your first task</Link>
        </div>
      )}
    </div>
  );
}
