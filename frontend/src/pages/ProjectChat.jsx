import { useState, useEffect, useRef } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api/client";

/**
 * ProjectChat — "Continue / Edit" a project.
 * Pick a project, see its existing files, type a follow-up prompt, submit → redirects to RunDetail.
 */
export default function ProjectChat() {
  const navigate      = useNavigate();
  const [params]      = useSearchParams();
  const preselect     = params.get("project");

  const [projects,     setProjects]     = useState([]);
  const [selectedId,   setSelectedId]   = useState(preselect || "");
  const [projectFiles, setProjectFiles] = useState([]);
  const [text,         setText]         = useState("");
  const [submitting,   setSubmitting]   = useState(false);
  const [error,        setError]        = useState(null);
  const textRef = useRef(null);

  useEffect(() => {
    api.listProjects()
      .then(data => {
        setProjects(data);
        if (!selectedId && data.length > 0) setSelectedId(data[0].id);
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (!selectedId) { setProjectFiles([]); return; }
    api.getProjectFiles(selectedId)
      .then(d => setProjectFiles(d.files ?? []))
      .catch(() => setProjectFiles([]));
  }, [selectedId]);

  async function handleSubmit(e) {
    e.preventDefault();
    if (!text.trim()) return;
    setSubmitting(true);
    setError(null);
    try {
      const { run_id } = await api.createTask(text.trim(), selectedId || null);
      navigate(`/runs/${run_id}`);
    } catch (err) {
      setError(err.message);
      setSubmitting(false);
    }
  }

  const selected = projects.find(p => p.id === selectedId);

  return (
    <div className="max-w-4xl mx-auto p-8 animate-fade-in">
      {/* Header */}
      <div className="mb-8">
        <div className="flex items-center gap-3 mb-2">
          <div className="w-8 h-8 rounded-lg bg-accent/10 border border-accent/20 flex items-center justify-center text-accent text-sm">⌥</div>
          <h1 className="text-2xl font-bold">Edit Existing Project</h1>
        </div>
        <p className="text-text-secondary text-sm">
          Select a project, describe the change — DevSquad will read the existing files and make targeted edits.
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Left: project picker + file list */}
        <div className="lg:col-span-1 space-y-4">
          <div className="card p-4">
            <p className="section-title">Project</p>
            {projects.length === 0 ? (
              <p className="text-text-secondary text-sm">No projects yet — create a new task first.</p>
            ) : (
              <div className="space-y-2">
                {projects.map(p => (
                  <button
                    key={p.id}
                    onClick={() => setSelectedId(p.id)}
                    className={`w-full text-left px-3 py-2.5 rounded-lg border text-sm transition-all
                      ${p.id === selectedId
                        ? "bg-accent/10 border-accent/30 text-text-primary"
                        : "bg-surface-2 border-border text-text-secondary hover:border-border-bright hover:text-text-primary"
                      }`}
                  >
                    <p className="font-mono font-medium text-xs truncate">{p.slug}</p>
                    <p className="text-xs text-text-muted mt-0.5 truncate">{p.description?.slice(0, 50)}</p>
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* Existing files */}
          {projectFiles.length > 0 && (
            <div className="card p-4">
              <p className="section-title">Existing Files ({projectFiles.length})</p>
              <div className="space-y-1 max-h-48 overflow-y-auto">
                {projectFiles.map(f => (
                  <button
                    key={f}
                    onClick={() => {
                      setText(prev => prev ? `${prev}\n\nEdit ${f}: ` : `Edit ${f}: `);
                      textRef.current?.focus();
                    }}
                    className="flex items-center gap-2 w-full text-left px-2 py-1 rounded hover:bg-surface-2 transition-colors text-xs font-mono text-text-secondary hover:text-text-primary"
                    title="Click to reference this file"
                  >
                    <span className="text-text-muted">📄</span>
                    <span className="truncate">{f}</span>
                  </button>
                ))}
              </div>
              <p className="text-text-muted text-xs mt-2">Click a file to reference it in your prompt</p>
            </div>
          )}
        </div>

        {/* Right: prompt area */}
        <div className="lg:col-span-2">
          <div className="card p-6">
            {selected && (
              <div className="flex items-center gap-2 mb-4 px-3 py-2 bg-accent/5 border border-accent/10 rounded-lg">
                <span className="text-accent text-xs">⊕</span>
                <span className="text-xs text-text-secondary">Editing</span>
                <span className="text-xs font-mono text-accent">{selected.slug}</span>
                <span className="ml-auto text-xs text-text-muted">{selected.run_count} run(s)</span>
              </div>
            )}

            <form onSubmit={handleSubmit} className="space-y-4">
              <div>
                <label className="block text-sm font-medium text-text-primary mb-2">
                  What do you want to change?
                </label>
                <textarea
                  ref={textRef}
                  value={text}
                  onChange={e => setText(e.target.value)}
                  placeholder={selected
                    ? `E.g., "Add input validation to the main function" or "Fix the edge case when the list is empty"`
                    : "Select a project on the left first…"}
                  className="input min-h-[180px] resize-none"
                  disabled={!selected || submitting}
                  required
                />
                <p className="text-xs text-text-muted mt-1.5">
                  Be specific. Reference file names if relevant — the agent will read them before making changes.
                </p>
              </div>

              {/* Quick suggestions */}
              {selected && !text && (
                <div className="flex flex-wrap gap-2">
                  {[
                    "Add type hints and docstrings",
                    "Add error handling for edge cases",
                    "Add unit tests",
                    "Refactor for readability",
                    "Add a CLI interface",
                  ].map(s => (
                    <button
                      key={s}
                      type="button"
                      onClick={() => setText(s)}
                      className="text-xs px-3 py-1.5 bg-surface-2 border border-border rounded-full text-text-secondary hover:text-text-primary hover:border-accent/30 transition-all"
                    >
                      {s}
                    </button>
                  ))}
                </div>
              )}

              {error && (
                <div className="p-3 bg-danger/10 border border-danger/20 rounded-lg text-danger text-sm">
                  {error}
                </div>
              )}

              <div className="flex gap-3">
                <button
                  type="submit"
                  disabled={submitting || !text.trim() || !selected}
                  className="btn-primary"
                >
                  {submitting ? (
                    <>
                      <span className="dot-spinner"><span /><span /><span /></span>
                      Submitting…
                    </>
                  ) : (
                    <> ⊕ Run Pipeline </>
                  )}
                </button>
                <button type="button" onClick={() => navigate("/")} className="btn-secondary">
                  Cancel
                </button>
              </div>
            </form>
          </div>
        </div>
      </div>
    </div>
  );
}
