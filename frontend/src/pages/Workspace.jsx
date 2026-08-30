import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useParams, useNavigate, useSearchParams } from "react-router-dom";
import Editor, { DiffEditor } from "@monaco-editor/react";
import { api, streamRunEvents } from "../api/client";

const LANG_BY_EXT = {
  py: "python", js: "javascript", jsx: "javascript", ts: "typescript", tsx: "typescript",
  json: "json", md: "markdown", html: "html", css: "css", yml: "yaml", yaml: "yaml",
  sh: "shell", sql: "sql", toml: "ini", txt: "plaintext",
};
const langFor = (path) => LANG_BY_EXT[(path || "").split(".").pop()?.toLowerCase()] || "plaintext";

function buildTree(paths) {
  const root = {};
  for (const p of paths) {
    const parts = p.split("/");
    let node = root;
    parts.forEach((part, i) => {
      if (i === parts.length - 1) {
        (node.__files ??= []).push({ name: part, path: p });
      } else {
        node = node[part] ??= {};
      }
    });
  }
  return root;
}

const MONACO_OPTS = {
  readOnly: true, minimap: { enabled: false }, fontSize: 13,
  fontFamily: "IBM Plex Mono, ui-monospace, monospace",
  scrollBeyondLastLine: false, renderLineHighlight: "none",
  padding: { top: 12 },
};

const RUN_ACTIVE = new Set(["planning", "in_progress"]);
const RUN_TERMINAL = new Set(["awaiting_approval", "done", "rejected", "needs_human_review", "failed_llm_error"]);

function describeEvent(ev) {
  const p = ev.payload || {};
  switch (ev.event_type) {
    case "route_created":
      return { tone: "accent", text: `Planned: ${p.complexity} · ${p.deliverable} · ${(p.file_plan || []).map((f) => f.path).join(", ") || "(none)"}` };
    case "workspace_ready":
      return { tone: "muted", text: `Workspace ready on branch ${p.branch}` };
    case "file_written":
      return { tone: "success", text: `${p.action === "created" ? "Created" : "Updated"} ${p.filename}` };
    case "file_deleted":
      return { tone: "danger", text: `Deleted ${p.filename}` };
    case "tests_run":
      return { tone: p.passed ? "success" : "danger", text: p.passed ? "Tests passed" : "Tests failed", detail: p.output };
    case "program_run":
      return { tone: p.success ? "success" : "danger", text: `Ran ${p.filename} — ${p.success ? "ok" : "failed"}`, detail: p.output };
    case "code_generated":
      return { tone: "accent", text: `Coder done: ${p.summary || (p.files_changed || []).join(", ")}` };
    case "review_result":
      return { tone: p.approved ? "success" : "warning", text: p.approved ? "Reviewer approved" : `Reviewer: ${(p.issues || []).join("; ")}` };
    case "candidate_committed":
      return { tone: "muted", text: "Ready for your review" };
    default:
      return { tone: "muted", text: `${ev.agent}: ${ev.event_type}` };
  }
}

const TONE_CLASS = {
  success: "text-success", danger: "text-danger", warning: "text-warning",
  accent: "text-accent", muted: "text-text-secondary",
};

const SUBTASK_CLASS = {
  pending: "bg-surface-2 text-text-secondary border-border",
  coding: "bg-accent/10 text-accent border-accent/30",
  reviewing: "bg-purple/10 text-purple border-purple/30",
  passed: "bg-success/10 text-success border-success/30",
  needs_human_review: "bg-warning/10 text-warning border-warning/30",
  awaiting_guidance: "bg-warning/10 text-warning border-warning/30",
};

function TreeLevel({ node, depth, selected, changedSet, onSelect }) {
  const dirs = Object.keys(node).filter((k) => k !== "__files").sort();
  const files = (node.__files || []).sort((a, b) => a.name.localeCompare(b.name));
  return (
    <div>
      {dirs.map((d) => (
        <div key={d}>
          <div className="flex items-center gap-1.5 px-2 py-1 text-xs text-text-secondary font-medium"
               style={{ paddingLeft: 8 + depth * 12 }}>
            <span className="text-text-muted">▸</span>{d}/
          </div>
          <TreeLevel node={node[d]} depth={depth + 1} selected={selected}
                     changedSet={changedSet} onSelect={onSelect} />
        </div>
      ))}
      {files.map((f) => (
        <button key={f.path} onClick={() => onSelect(f.path)}
          className={`w-full text-left flex items-center gap-1.5 px-2 py-1 text-xs font-mono rounded transition-colors
            ${selected === f.path ? "bg-accent/15 text-accent" : "text-text-primary hover:bg-surface-2"}`}
          style={{ paddingLeft: 8 + depth * 12 }}>
          <span className={changedSet.has(f.path) ? "text-warning" : "text-text-muted"}>
            {changedSet.has(f.path) ? "●" : "·"}
          </span>
          <span className="truncate">{f.name}</span>
        </button>
      ))}
    </div>
  );
}

export default function Workspace() {
  const { projectId: routeProjectId } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const runIdFromUrl = searchParams.get("run");

  const [projects, setProjects] = useState([]);
  const [projectId, setProjectId] = useState(routeProjectId || null);
  const [files, setFiles] = useState([]);
  const [selectedFile, setSelectedFile] = useState(null);
  const [fileContent, setFileContent] = useState("");

  const [prompt, setPrompt] = useState("");
  const [runId, setRunId] = useState(runIdFromUrl);
  const [runStatus, setRunStatus] = useState(null);
  const [activity, setActivity] = useState([]);
  const [submitting, setSubmitting] = useState(false);

  const [tab, setTab] = useState("editor");
  const [changes, setChanges] = useState([]);
  const [decisions, setDecisions] = useState({});
  const [selectedChange, setSelectedChange] = useState(null);
  const [deciding, setDeciding] = useState(false);

  const [guidance, setGuidance] = useState({});
  const [resuming, setResuming] = useState(false);
  const [recentRuns, setRecentRuns] = useState([]);

  const [consoleOpen, setConsoleOpen] = useState(true);
  const [termHeight, setTermHeight] = useState(220);
  const [termLines, setTermLines] = useState([]);
  const [awaitingInput, setAwaitingInput] = useState(false);
  const [runStdin, setRunStdin] = useState("");
  const [runBusy, setRunBusy] = useState(false);

  const esRef = useRef(null);
  const runLogEndRef = useRef(null);
  const stdinRef = useRef(null);
  const restoredRef = useRef(null);
  const resizingRef = useRef(false);

  const pidRef = useRef(projectId);
  const selectedRef = useRef(selectedFile);
  useEffect(() => { pidRef.current = projectId; }, [projectId]);
  useEffect(() => { selectedRef.current = selectedFile; }, [selectedFile]);

  const setRunInUrl = useCallback((rid, pid) => {
    const params = new URLSearchParams();
    if (rid) params.set("run", rid);
    const path = pid ? `/workspace/${pid}` : "/workspace";
    navigate({ pathname: path, search: params.toString() ? `?${params}` : "" }, { replace: true });
  }, [navigate]);

  const loadProjects = useCallback(async () => {
    const list = await api.listProjects();
    setProjects(list);
    return list;
  }, []);

  const loadFiles = useCallback(async (pid) => {
    if (!pid) { setFiles([]); return; }
    try {
      const res = await api.getProjectFiles(pid);
      setFiles(res.files || []);
    } catch { setFiles([]); }
  }, []);

  const loadFileContent = useCallback(async (pid, path) => {
    if (!pid || !path) return;
    try {
      const res = await api.getProjectFile(pid, path);
      setFileContent(res.content);
    } catch (e) {
      setFileContent(`// could not load ${path}: ${e.message}`);
    }
  }, []);

  const loadDiff = useCallback(async (rid, switchTab = false) => {
    try {
      const diff = await api.getDiff(rid);
      const fs = diff.files || [];
      setChanges(fs);
      setDecisions(Object.fromEntries(fs.map((f) => [f.filename, true])));
      setSelectedChange(fs[0]?.filename || null);
      if (switchTab && fs.length) setTab("changes");
      return fs;
    } catch { return []; }
  }, []);

  const attachStream = useCallback((rid) => {
    esRef.current?.close();
    esRef.current = streamRunEvents(rid, {
      onEvent: (ev) => {
        setActivity((prev) => [...prev.slice(-400), ev]);
        const t = ev.event_type;
        if (t === "file_written" || t === "file_deleted") {
          loadFiles(pidRef.current);
          if (ev.payload?.filename === selectedRef.current) {
            loadFileContent(pidRef.current, ev.payload.filename);
          }
        }
        if (t === "route_created") {
          loadProjects().then(() => {
            api.getStatus(rid).then((st) => {
              if (st.project_id && st.project_id !== pidRef.current) {
                setProjectId(st.project_id);
                setRunInUrl(rid, st.project_id);
              }
            }).catch(() => {});
          });
        }
      },
      onStatus: (snap) => {
        setRunStatus(snap);
        if (snap.project_id && snap.project_id !== pidRef.current) {
          setProjectId(snap.project_id);
          setRunInUrl(rid, snap.project_id);
        }
      },
      onEnd: async (end) => {
        setRunStatus((prev) => ({ ...(prev || {}), status: end.status }));
        loadFiles(pidRef.current);
        if (end.status === "awaiting_approval" || end.status === "needs_human_review") {
          await loadDiff(rid, true);
        }
      },
    });
  }, [loadFiles, loadFileContent, loadProjects, loadDiff, setRunInUrl]);

  /* restore session when returning from another nav tab */
  useEffect(() => {
    if (routeProjectId) setProjectId(routeProjectId);
  }, [routeProjectId]);

  useEffect(() => { loadProjects(); }, [loadProjects]);
  useEffect(() => { loadFiles(projectId); }, [projectId, loadFiles]);

  useEffect(() => {
    if (!projectId) { setRecentRuns([]); return; }
    api.listTasks().then((runs) => {
      setRecentRuns(
        runs.filter((r) => r.project_id === projectId).slice(0, 5)
      );
    }).catch(() => setRecentRuns([]));
  }, [projectId, runStatus?.status]);

  useEffect(() => {
    if (selectedFile) loadFileContent(projectId, selectedFile);
  }, [projectId, selectedFile, loadFileContent]);
  useEffect(() => () => esRef.current?.close(), []);

  useEffect(() => {
    const rid = runIdFromUrl;
    if (!rid || restoredRef.current === rid) return;
    restoredRef.current = rid;

    (async () => {
      setRunId(rid);
      try {
        const [st, logs] = await Promise.all([api.getStatus(rid), api.getLogs(rid)]);
        setRunStatus(st);
        setActivity(logs || []);
        if (st.project_id) {
          setProjectId(st.project_id);
          if (routeProjectId !== st.project_id) {
            navigate(`/workspace/${st.project_id}?run=${rid}`, { replace: true });
          }
        }
        if (st.status === "awaiting_approval" || st.status === "needs_human_review") {
          await loadDiff(rid, true);
        }
        if (!RUN_TERMINAL.has(st.status)) {
          attachStream(rid);
        }
      } catch {
        setSearchParams({}, { replace: true });
        setRunId(null);
        restoredRef.current = null;
      }
    })();
  }, [runIdFromUrl, attachStream, loadDiff, navigate, routeProjectId, setSearchParams]);

  const submitPrompt = async () => {
    if (!prompt.trim() || submitting) return;
    setSubmitting(true);
    setChanges([]); setDecisions({}); setSelectedChange(null); setTab("editor");
    try {
      const res = await api.createTask(prompt.trim(), projectId);
      setRunId(res.run_id);
      setRunStatus({ status: "planning", subtasks: [] });
      setActivity([]);
      setRunInUrl(res.run_id, projectId);
      restoredRef.current = res.run_id;
      attachStream(res.run_id);
      setPrompt("");
    } catch (e) {
      setActivity((prev) => [...prev, { agent: "ui", event_type: "error", payload: { error: e.message } }]);
    } finally {
      setSubmitting(false);
    }
  };

  const decide = async (approveAll) => {
    if (!runId || deciding) return;
    setDeciding(true);
    try {
      if (approveAll === false) {
        await api.reject(runId);
      } else {
        const rejected = changes.filter((f) => decisions[f.filename] === false).map((f) => f.filename);
        await api.approve(runId, rejected);
      }
      setChanges([]); setDecisions({}); setTab("editor");
      setRunStatus((prev) => ({ ...(prev || {}), status: approveAll === false ? "rejected" : "done" }));
      await loadFiles(projectId);
      if (selectedFile) await loadFileContent(projectId, selectedFile);
    } catch (e) {
      setActivity((prev) => [...prev, { agent: "ui", event_type: "error", payload: { error: e.message } }]);
    } finally {
      setDeciding(false);
    }
  };

  const resumeSubtask = async (subtaskId, retry) => {
    if (!runId || resuming) return;
    setResuming(true);
    try {
      await api.resumeSubtask(runId, subtaskId, { retry, guidance: guidance[subtaskId] || null });
      const st = await api.getStatus(runId);
      setRunStatus(st);
      if (retry) attachStream(runId);
    } catch (e) {
      setActivity((prev) => [...prev, { agent: "ui", event_type: "error", payload: { error: e.message } }]);
    } finally {
      setResuming(false);
    }
  };

  const isRunnable = selectedFile?.endsWith(".py");
  const isTestFile = selectedFile && (selectedFile.split("/").pop()?.startsWith("test_") ?? false);
  const needsStdin = isRunnable && !isTestFile && /\binput\s*\(/.test(fileContent);

  useEffect(() => {
    setTermLines([]);
    setAwaitingInput(false);
    setRunStdin("");
  }, [selectedFile]);

  useEffect(() => {
    const onMove = (e) => {
      if (!resizingRef.current) return;
      const h = window.innerHeight - e.clientY - 53;
      setTermHeight(Math.min(Math.max(h, 96), window.innerHeight * 0.65));
    };
    const onUp = () => { resizingRef.current = false; document.body.style.cursor = ""; };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
  }, []);

  useEffect(() => {
    if (consoleOpen) stdinRef.current?.focus();
  }, [awaitingInput, consoleOpen, selectedFile]);

  const runCommandLabel = useCallback(() => {
    if (!selectedFile) return "";
    return isTestFile
      ? `pytest "${selectedFile}" -v`
      : `python "${selectedFile}"`;
  }, [selectedFile, isTestFile]);

  const resultAfterInput = (stdout, prefix) => {
    if (!stdout) return "";
    let rest = stdout;
    if (prefix && rest.startsWith(prefix)) rest = rest.slice(prefix.length);
    return rest.replace(/^\s*\n/, "").replace(/\[TIMED OUT\]\s*/g, "").trimEnd();
  };

  const runSelectedFile = async ({ direct = false } = {}) => {
    if (!projectId || !selectedFile || runBusy) return;
    setConsoleOpen(true);
    setRunBusy(true);

    const submittingInput = awaitingInput && runStdin.trim();
    let stdinPayload = submittingInput
      ? (runStdin.endsWith("\n") ? runStdin : `${runStdin}\n`)
      : null;
    if (direct && !submittingInput && runStdin.trim()) {
      stdinPayload = runStdin.endsWith("\n") ? runStdin : `${runStdin}\n`;
    }
    if (direct && !submittingInput) setAwaitingInput(false);

    const probe = !direct && needsStdin && !submittingInput && !stdinPayload;
    const activePrompt = termLines.find((l) => l.type === "prompt" && l.answer === null);

    if (submittingInput && activePrompt) {
      setTermLines((prev) =>
        prev.map((l) =>
          l.type === "prompt" && l.answer === null ? { ...l, answer: runStdin } : l,
        ),
      );
    } else if (!submittingInput) {
      setTermLines((prev) => [...prev, { type: "cmd", text: runCommandLabel() }]);
    }

    try {
      const res = await api.runProjectFile(projectId, selectedFile, stdinPayload, probe);
      const chunks = [];

      if (submittingInput && activePrompt) {
        const rest = resultAfterInput(res.stdout, activePrompt.prefix);
        if (rest) chunks.push({ type: "out", text: rest });
        if (res.stderr && !res.stderr.includes("[TIMED OUT]")) {
          chunks.push({ type: "err", text: res.stderr });
        }
        setAwaitingInput(false);
        setRunStdin("");
      } else if (probe && res.timed_out && res.stdout) {
        chunks.push({
          type: "prompt",
          prefix: res.stdout.replace(/\n$/, ""),
          answer: null,
        });
        setAwaitingInput(true);
        setRunStdin("");
      } else {
        if (res.stdout) chunks.push({ type: "out", text: res.stdout });
        if (res.stderr) chunks.push({ type: "err", text: res.stderr });
        if (res.timed_out) chunks.push({ type: "err", text: "[timed out]" });
        setAwaitingInput(false);
      }

      if (chunks.length) setTermLines((prev) => [...prev, ...chunks]);
    } catch (e) {
      setTermLines((prev) => [...prev, { type: "err", text: e.message }]);
      setAwaitingInput(false);
    } finally {
      setRunBusy(false);
      setTimeout(() => stdinRef.current?.focus(), 0);
    }
  };

  const onShellKeyDown = (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      runSelectedFile({ direct: !needsStdin });
    }
  };

  const tree = useMemo(() => buildTree(files), [files]);
  const changedSet = useMemo(() => new Set(changes.map((f) => f.filename)), [changes]);
  const selectedDiff = useMemo(
    () => changes.find((f) => f.filename === selectedChange) || null,
    [changes, selectedChange],
  );
  const runActive = runStatus && RUN_ACTIVE.has(runStatus.status);
  const acceptedCount = changes.filter((f) => decisions[f.filename] !== false).length;

  const needsReview = runStatus && (
    runStatus.status === "awaiting_approval" ||
    runStatus.status === "needs_human_review" ||
    (runStatus.subtasks || []).some((s) => s.status === "needs_human_review")
  );
  const awaitingGuidance = (runStatus?.subtasks || []).filter((s) => s.status === "awaiting_guidance");
  const canDecide = needsReview && changes.length > 0 && runStatus?.status !== "done";

  useEffect(() => {
    runLogEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [termLines, activity]);

  return (
    <div className="flex flex-col" style={{ height: "calc(100vh - 53px)" }}>
      <div className="flex flex-1 min-h-0">

        {/* left: project + files */}
        <aside className="w-60 shrink-0 border-r border-border bg-surface flex flex-col">
          <div className="p-3 border-b border-border">
            <div className="section-title !mb-2 !text-[10px]">Project</div>
            <select
              className="input-dark !py-1.5 !text-xs w-full"
              value={projectId || ""}
              onChange={(e) => {
                const v = e.target.value || null;
                setProjectId(v);
                setSelectedFile(null);
                setRunId(null);
                setRunStatus(null);
                setChanges([]);
                restoredRef.current = null;
                navigate(v ? `/workspace/${v}` : "/workspace", { replace: true });
              }}
            >
              <option value="">New project</option>
              {projects.map((p) => (
                <option key={p.id} value={p.id}>{p.slug}</option>
              ))}
            </select>
          </div>
          <div className="flex-1 overflow-y-auto p-2">
            <div className="section-title !mb-2 !text-[10px] px-1">Files</div>
            {files.length === 0 ? (
              <div className="text-xs text-text-muted px-2 py-4">
                {projectId ? "No files yet." : "Pick a project or type a prompt on the right."}
              </div>
            ) : (
              <TreeLevel node={tree} depth={0} selected={selectedFile}
                         changedSet={changedSet} onSelect={(p) => { setSelectedFile(p); setTab("editor"); }} />
            )}
          </div>
          {recentRuns.length > 0 && (
            <div className="border-t border-border p-2 shrink-0 max-h-36 overflow-y-auto">
              <div className="section-title !mb-1 !text-[10px] px-1">Recent runs</div>
              {recentRuns.map((r) => (
                <button key={r.id}
                  onClick={() => { restoredRef.current = null; setRunInUrl(r.id, projectId); }}
                  className={`w-full text-left px-2 py-1.5 rounded text-[11px] truncate hover:bg-surface-2
                    ${runId === r.id ? "text-accent bg-accent/10" : "text-text-secondary"}`}>
                  {r.feature_request?.slice(0, 40)}{(r.feature_request?.length > 40 ? "…" : "")}
                  <span className="text-text-muted"> · {r.status.replace(/_/g, " ")}</span>
                </button>
              ))}
            </div>
          )}
        </aside>

        {/* center: editor / changes */}
        <section className="flex-1 min-w-0 flex flex-col bg-bg">
          <div className="flex items-center border-b border-border bg-surface px-2">
            <button onClick={() => setTab("editor")}
              className={`px-4 py-2 text-xs font-medium border-b-2 transition-colors
                ${tab === "editor" ? "border-accent text-text-primary" : "border-transparent text-text-secondary hover:text-text-primary"}`}>
              Editor{selectedFile ? ` — ${selectedFile}` : ""}
            </button>
            <button onClick={() => setTab("changes")}
              className={`px-4 py-2 text-xs font-medium border-b-2 transition-colors relative
                ${tab === "changes" ? "border-accent text-text-primary" : "border-transparent text-text-secondary hover:text-text-primary"}
                ${needsReview ? "text-warning" : ""}`}>
              Review changes{changes.length ? ` (${changes.length})` : ""}
              {needsReview && changes.length > 0 && (
                <span className="absolute -top-0.5 -right-0.5 w-2 h-2 rounded-full bg-warning animate-pulse" />
              )}
            </button>
            {runActive && (
              <div className="ml-auto flex items-center gap-2 pr-2 text-xs text-accent">
                <span className="dot-spinner"><span /><span /><span /></span>
                working…
              </div>
            )}
            {!runActive && tab === "editor" && projectId && isRunnable && (
              <button
                type="button"
                className="btn-primary !py-1 !px-3 !text-xs ml-auto mr-2"
                disabled={runBusy}
                onClick={() => runSelectedFile({ direct: !needsStdin })}
              >
                {runBusy ? "Running…" : isTestFile ? "Run tests" : "Run file"}
              </button>
            )}
          </div>

          {tab === "editor" ? (
            selectedFile ? (
              <Editor height="100%" language={langFor(selectedFile)} value={fileContent}
                      theme="vs-dark" options={MONACO_OPTS} />
            ) : (
              <div className="flex-1 flex items-center justify-center text-sm text-text-muted px-8 text-center">
                {needsReview
                  ? "Agents finished — open Review changes to accept or reject files."
                  : "Select a file from the tree, or type a prompt on the right and press Run."}
              </div>
            )
          ) : (
            <div className="flex-1 min-h-0 flex flex-col">
              {changes.length === 0 ? (
                <div className="flex-1 flex flex-col items-center justify-center text-sm text-text-muted gap-2">
                  <span>No file diffs yet.</span>
                  {needsReview && (
                    <button className="btn-secondary !text-xs" onClick={() => runId && loadDiff(runId, false)}>
                      Reload diff
                    </button>
                  )}
                </div>
              ) : (
                <>
                  <div className="border-b border-border bg-surface px-3 py-2 flex items-center gap-2 flex-wrap">
                    {changes.map((f) => (
                      <div key={f.filename}
                        className={`flex items-center gap-2 px-2 py-1 rounded-lg border text-xs font-mono cursor-pointer
                          ${selectedChange === f.filename ? "border-accent/60 bg-accent/10" : "border-border bg-surface-2"}`}
                        onClick={() => setSelectedChange(f.filename)}>
                        <input type="checkbox" className="accent-current"
                          checked={decisions[f.filename] !== false}
                          onChange={(e) => setDecisions((d) => ({ ...d, [f.filename]: e.target.checked }))}
                          onClick={(e) => e.stopPropagation()} />
                        <span className={f.status === "added" ? "text-success" : f.status === "deleted" ? "text-danger" : "text-warning"}>
                          {f.status === "added" ? "+" : f.status === "deleted" ? "−" : "~"}
                        </span>
                        <span className={decisions[f.filename] === false ? "line-through text-text-muted" : ""}>
                          {f.filename}
                        </span>
                      </div>
                    ))}
                  </div>
                  {selectedDiff ? (
                    selectedDiff.status === "deleted" ? (
                      <div className="flex-1 p-6 text-sm text-danger font-mono">{selectedDiff.filename} will be deleted.</div>
                    ) : (
                      <DiffEditor height="100%" language={langFor(selectedDiff.filename)}
                        original={selectedDiff.previous_code || ""} modified={selectedDiff.code || ""}
                        theme="vs-dark" options={{ ...MONACO_OPTS, renderSideBySide: true }} />
                    )
                  ) : (
                    <div className="flex-1 flex items-center justify-center text-sm text-text-muted">Pick a file above.</div>
                  )}
                </>
              )}
            </div>
          )}
        </section>

        {/* right: prompt + review actions + activity */}
        <aside className="w-96 shrink-0 border-l border-border bg-surface flex flex-col min-h-0">

          {/* review banner — always visible when action is needed */}
          {needsReview && (
            <div className="p-3 border-b border-warning/30 bg-warning/10 shrink-0">
              <p className="text-xs font-semibold text-warning mb-1">Your review is needed</p>
              <p className="text-[11px] text-text-secondary mb-3 leading-snug">
                Agents finished (some steps may have failed). Check the files, then accept or reject.
              </p>
              <div className="flex gap-2">
                <button className="btn-primary flex-1 justify-center !text-xs !py-1.5"
                        disabled={deciding || !canDecide}
                        onClick={() => { if (!changes.length && runId) loadDiff(runId, true).then(() => decide(true)); else decide(true); }}>
                  {deciding ? "Applying…" : `Accept${changes.length ? ` (${acceptedCount}/${changes.length})` : ""}`}
                </button>
                <button className="btn-danger flex-1 justify-center !text-xs !py-1.5"
                        disabled={deciding} onClick={() => decide(false)}>
                  Reject all
                </button>
              </div>
              {changes.length > 0 && (
                <button className="text-[11px] text-accent hover:underline mt-2 w-full text-center"
                        onClick={() => setTab("changes")}>
                  View diffs →
                </button>
              )}
            </div>
          )}

          {/* stuck subtask — retry with guidance */}
          {awaitingGuidance.length > 0 && (
            <div className="p-3 border-b border-warning/30 bg-surface shrink-0 space-y-3">
              <p className="text-xs font-semibold text-warning">Agent stuck — needs your help</p>
              {awaitingGuidance.map((s) => (
                <div key={s.id} className="space-y-2">
                  <p className="text-[11px] text-text-secondary leading-snug">{s.description}</p>
                  <textarea className="input-dark !text-xs resize-none w-full" rows={2}
                    placeholder="Tell the agent what to fix…"
                    value={guidance[s.id] || ""}
                    onChange={(e) => setGuidance((g) => ({ ...g, [s.id]: e.target.value }))} />
                  <div className="flex gap-2">
                    <button className="btn-primary flex-1 justify-center !text-xs !py-1"
                            disabled={resuming}
                            onClick={() => resumeSubtask(s.id, true)}>
                      Retry
                    </button>
                    <button className="btn-danger flex-1 justify-center !text-xs !py-1"
                            disabled={resuming}
                            onClick={() => resumeSubtask(s.id, false)}>
                      Skip
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="p-3 border-b border-border shrink-0">
            <div className="section-title !mb-2 !text-[10px]">Prompt</div>
            <textarea
              className="input-dark !text-xs font-mono resize-none w-full"
              rows={4}
              placeholder={projectId
                ? "Describe a change to this project…"
                : "Describe what to build…"}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) submitPrompt(); }}
            />
            <button className="btn-primary w-full justify-center !text-xs mt-2"
                    disabled={submitting || runActive || !prompt.trim()}
                    onClick={submitPrompt}>
              {runActive ? "Run in progress…" : submitting ? "Starting…" : "Run (Ctrl+Enter)"}
            </button>
          </div>

          {runStatus && (
            <div className="p-3 border-b border-border shrink-0">
              <div className="flex items-center justify-between mb-2">
                <span className="section-title !mb-0 !text-[10px]">Run status</span>
                <span className={`pill border text-[10px] ${
                  needsReview ? "bg-warning/10 text-warning border-warning/30" :
                  runStatus.status === "done" ? "bg-success/10 text-success border-success/30" :
                  runStatus.status?.startsWith("failed") || runStatus.status === "rejected" ? "bg-danger/10 text-danger border-danger/30" :
                  "bg-accent/10 text-accent border-accent/30"
                }`}>
                  {runStatus.status}
                </span>
              </div>
              <div className="space-y-1">
                {(runStatus.subtasks || []).map((s) => (
                  <div key={s.id} className="flex items-start gap-1.5 text-[11px]">
                    <span className={`pill border shrink-0 !text-[9px] ${SUBTASK_CLASS[s.status] || SUBTASK_CLASS.pending}`}>
                      {s.status.replace(/_/g, " ")}
                    </span>
                    <span className="text-text-secondary leading-tight">{s.description}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="flex-1 min-h-0 overflow-y-auto p-3 space-y-1">
            <div className="section-title !mb-1 !text-[10px]">Activity</div>
            {activity.length === 0 ? (
              <div className="text-xs text-text-muted">Live updates appear here during a run.</div>
            ) : (
              activity.map((ev, i) => {
                const d = describeEvent(ev);
                return (
                  <div key={i} className="text-[11px] leading-snug">
                    <span className={TONE_CLASS[d.tone]}>{d.text}</span>
                  </div>
                );
              })
            )}
          </div>
        </aside>
      </div>

      <div
        className="border-t border-border bg-[#0a0e14] shrink-0 flex flex-col relative"
        style={{ height: consoleOpen ? termHeight : 32 }}
      >
        {consoleOpen && (
          <div
            className="absolute top-0 left-0 right-0 h-1 cursor-ns-resize hover:bg-accent/40 z-10"
            onMouseDown={() => {
              resizingRef.current = true;
              document.body.style.cursor = "ns-resize";
            }}
          />
        )}
        <button
          type="button"
          className="w-full flex items-center justify-between px-3 h-8 text-xs text-text-secondary hover:text-text-primary shrink-0 bg-surface border-b border-border"
          onClick={() => setConsoleOpen((o) => !o)}
        >
          <span className="font-medium uppercase tracking-widest text-[10px]">Terminal</span>
          <span className="text-[10px] text-text-muted">{consoleOpen ? "drag top edge to resize · click to collapse" : "▸"}</span>
        </button>
        {consoleOpen && (
          <div className="flex-1 min-h-0 flex flex-col font-mono text-[11px]">
            <div className="flex-1 min-h-0 overflow-y-auto px-3 py-2 leading-relaxed">
              {termLines.length === 0 && (
                <div className="text-text-muted">
                  {projectId && selectedFile && isRunnable
                    ? "Click Run file — if the program asks for input, type right after its prompt"
                    : "Select a project and .py file"}
                </div>
              )}
              {termLines.map((line, i) => {
                if (line.type === "cmd") {
                  return <div key={i} className="text-accent">$ {line.text}</div>;
                }
                if (line.type === "prompt") {
                  const isActive = line.answer === null && awaitingInput && !runBusy && i === termLines.length - 1;
                  if (isActive) {
                    return (
                      <div key={i} className="flex flex-wrap items-baseline text-text-primary">
                        <span>{line.prefix}</span>
                        <input
                          ref={stdinRef}
                          autoFocus
                          className="flex-1 min-w-[10ch] bg-transparent border-none outline-none text-text-primary caret-accent font-mono text-[11px] p-0 m-0"
                          value={runStdin}
                          onChange={(e) => setRunStdin(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" && !e.shiftKey && runStdin.trim()) {
                              e.preventDefault();
                              runSelectedFile();
                            }
                          }}
                          disabled={runBusy}
                        />
                      </div>
                    );
                  }
                  return (
                    <div key={i} className="text-text-primary">
                      {line.prefix}{line.answer ?? ""}
                    </div>
                  );
                }
                if (line.type === "err") {
                  return <pre key={i} className="whitespace-pre-wrap text-danger">{line.text}</pre>;
                }
                return <pre key={i} className="whitespace-pre-wrap text-text-primary">{line.text}</pre>;
              })}
              {runBusy && <div className="text-text-muted">…</div>}
              <div ref={runLogEndRef} />
            </div>

            {projectId && selectedFile && isRunnable && !runActive && !awaitingInput && (
              <div className="shrink-0 border-t border-border bg-[#0a0e14] px-3 py-1.5 flex items-center gap-2">
                <span className="text-accent shrink-0 select-none">$</span>
                <span className="flex-1 text-text-muted text-[11px] truncate">
                  {isTestFile ? runCommandLabel() : `run ${selectedFile.split("/").pop()}`}
                </span>
                {!runBusy && (
                  <button
                    type="button"
                    className="btn-primary !py-0.5 !px-2 !text-[10px] shrink-0"
                    onClick={() => runSelectedFile({ direct: !needsStdin })}
                    onKeyDown={onShellKeyDown}
                  >
                    {isTestFile ? "Run tests" : "Run file"}
                  </button>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
