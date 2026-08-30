import { useState, useEffect } from "react";
import { useNavigate, Link } from "react-router-dom";
import { api } from "../api/client";

const EXAMPLES = [
  "Build a REST API endpoint to register a user with email and password validation",
  "Write a function to find the longest common substring of two strings",
  "Create a CLI tool that reads a CSV file and outputs summary statistics",
  "Implement a rate limiter using a sliding window algorithm",
  "Add JWT authentication middleware to the existing FastAPI app",
];

export default function NewTask() {
  const navigate = useNavigate();
  const [text,        setText]        = useState("");
  const [submitting,  setSubmitting]  = useState(false);
  const [error,       setError]       = useState(null);
  const [projects,    setProjects]    = useState([]);
  const [selectedId,  setSelectedId]  = useState("");
  const [exampleIdx,  setExampleIdx]  = useState(0);

  useEffect(() => {
    api.listProjects().then(setProjects).catch(() => {});
    // Cycle placeholder examples
    const t = setInterval(() => setExampleIdx(i => (i + 1) % EXAMPLES.length), 4000);
    return () => clearInterval(t);
  }, []);

  async function handleSubmit(e) {
    e.preventDefault();
    if (!text.trim()) return;
    setSubmitting(true); setError(null);
    try {
      const { run_id } = await api.createTask(text.trim(), selectedId || null);
      navigate(`/runs/${run_id}`);
    } catch (err) {
      setError(err.message);
      setSubmitting(false);
    }
  }

  return (
    <div className="max-w-3xl mx-auto p-8 animate-fade-in">
      {/* Header */}
      <div className="mb-8">
        <div className="flex items-center gap-3 mb-3">
          <div className="w-9 h-9 rounded-xl bg-accent/10 border border-accent/20 flex items-center justify-center text-accent text-base">+</div>
          <div>
            <h1 className="text-2xl font-bold">New Task</h1>
            <p className="text-text-secondary text-sm">Describe what you want built</p>
          </div>
        </div>
      </div>

      {/* Quick continue box — only if projects exist */}
      {projects.length > 0 && (
        <div className="card p-4 mb-6 border-accent/10">
          <div className="flex items-center justify-between mb-3">
            <p className="text-xs font-semibold text-text-secondary uppercase tracking-widest">Continue existing project</p>
            <Link to="/chat" className="text-xs text-accent hover:underline">Open editor →</Link>
          </div>
          <div className="flex gap-2 overflow-x-auto pb-1">
            {projects.slice(0, 5).map(p => (
              <Link
                key={p.id}
                to={`/chat?project=${p.id}`}
                className="shrink-0 flex items-center gap-2 px-3 py-2 bg-surface-2 border border-border rounded-lg text-xs hover:border-accent/30 hover:text-accent transition-all"
              >
                <span className="w-5 h-5 rounded bg-accent/10 border border-accent/20 flex items-center justify-center text-accent text-[10px] font-bold">
                  {p.slug.slice(0, 2).toUpperCase()}
                </span>
                <span className="font-mono">{p.slug.slice(0, 24)}</span>
              </Link>
            ))}
          </div>
        </div>
      )}

      {/* Main form */}
      <div className="card p-6">
        <form onSubmit={handleSubmit} className="space-y-6">

          {/* Project picker (optional) */}
          {projects.length > 0 && (
            <div>
              <label htmlFor="proj" className="block text-sm font-medium text-text-primary mb-2">
                Project <span className="text-text-muted font-normal">(optional)</span>
              </label>
              <select id="proj" value={selectedId} onChange={e => setSelectedId(e.target.value)} className="input">
                <option value="">Auto-detect — let DevSquad decide new vs. continue</option>
                {projects.map(p => (
                  <option key={p.id} value={p.id}>{p.slug} — {p.description?.slice(0, 55)}</option>
                ))}
              </select>
            </div>
          )}

          {/* Feature request */}
          <div>
            <label htmlFor="req" className="block text-sm font-medium text-text-primary mb-2">
              Feature Request
            </label>
            <textarea
              id="req"
              value={text}
              onChange={e => setText(e.target.value)}
              placeholder={EXAMPLES[exampleIdx]}
              className="input min-h-[160px] resize-none"
              required
            />
            <p className="text-xs text-text-muted mt-1.5">
              Be specific. The planner will break this into subtasks automatically.
            </p>
          </div>

          {/* Quick examples */}
          {!text && (
            <div>
              <p className="text-xs text-text-muted mb-2">Or try an example:</p>
              <div className="flex flex-wrap gap-2">
                {EXAMPLES.slice(0, 3).map((ex, i) => (
                  <button
                    key={i} type="button" onClick={() => setText(ex)}
                    className="text-xs px-3 py-1.5 bg-surface-2 border border-border rounded-full text-text-secondary hover:text-text-primary hover:border-accent/30 transition-all"
                  >
                    {ex.slice(0, 45)}…
                  </button>
                ))}
              </div>
            </div>
          )}

          {error && (
            <div className="p-3 bg-danger/10 border border-danger/20 rounded-lg text-danger text-sm">
              {error}
            </div>
          )}

          <div className="flex gap-3">
            <button type="submit" disabled={submitting || !text.trim()} className="btn-primary">
              {submitting ? (
                <> <span className="dot-spinner"><span /><span /><span /></span> Submitting… </>
              ) : "⊕ Submit Task"}
            </button>
            <button type="button" onClick={() => navigate("/")} disabled={submitting} className="btn-secondary">
              Cancel
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
