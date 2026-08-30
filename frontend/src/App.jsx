import { Routes, Route, Navigate, Link, useLocation } from "react-router-dom";
import Workspace   from "./pages/Workspace";
import EvalResults from "./pages/EvalResults";

function NavLink({ to, children }) {
  const loc = useLocation();
  const active = loc.pathname === to || loc.pathname.startsWith(to + "/");
  return (
    <Link
      to={to}
      className={`text-sm px-3 py-1.5 rounded-lg transition-all duration-150
        ${active
          ? "text-text-primary bg-surface-2 border border-border"
          : "text-text-secondary hover:text-text-primary hover:bg-surface-2/50"}`}
    >
      {children}
    </Link>
  );
}

/** Old routes → Workspace with the same intent preserved in query params. */
function LegacyRunRedirect() {
  const loc = useLocation();
  const runId = loc.pathname.split("/runs/")[1]?.split("/")[0];
  return <Navigate to={runId ? `/workspace?run=${runId}` : "/workspace"} replace />;
}

function LegacyChatRedirect() {
  const params = new URLSearchParams(useLocation().search);
  const projectId = params.get("project");
  return <Navigate to={projectId ? `/workspace/${projectId}` : "/workspace"} replace />;
}

export default function App() {
  return (
    <div className="min-h-screen bg-bg text-text-primary">
      <nav className="sticky top-0 z-50 border-b border-border bg-bg/80 backdrop-blur-xl">
        <div className="max-w-[1600px] mx-auto px-6 py-3 flex items-center justify-between">
          <div className="flex items-center gap-6">
            <Link to="/" className="flex items-center gap-2 group">
              <div className="w-7 h-7 rounded-lg bg-accent/20 border border-accent/30 flex items-center justify-center text-accent text-xs font-bold group-hover:bg-accent/30 transition-colors">
                DS
              </div>
              <span className="text-sm font-bold tracking-tight">
                Dev<span className="text-accent">Squad</span>
              </span>
            </Link>
            <NavLink to="/">Workspace</NavLink>
          </div>
          <Link to="/eval" className="text-xs text-text-muted hover:text-text-secondary">
            Eval
          </Link>
        </div>
      </nav>

      <main>
        <Routes>
          <Route path="/" element={<Workspace />} />
          <Route path="/workspace" element={<Workspace />} />
          <Route path="/workspace/:projectId" element={<Workspace />} />
          <Route path="/new" element={<Navigate to="/workspace" replace />} />
          <Route path="/chat" element={<LegacyChatRedirect />} />
          <Route path="/runs/:runId" element={<LegacyRunRedirect />} />
          <Route path="/eval" element={<EvalResults />} />
          {/* legacy dashboard URL */}
          <Route path="/dashboard" element={<Navigate to="/workspace" replace />} />
        </Routes>
      </main>
    </div>
  );
}
