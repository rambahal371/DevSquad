import { useEffect, useRef } from "react";

const AGENT_COLORS = {
  planner:  { label: "PLANNER",  cls: "text-blue-400",   bg: "bg-blue-500/10 border-blue-500/20"   },
  coder:    { label: "CODER",    cls: "text-purple-400", bg: "bg-purple-500/10 border-purple-500/20"},
  reviewer: { label: "REVIEWER", cls: "text-yellow-400", bg: "bg-yellow-500/10 border-yellow-500/20"},
  tester:   { label: "TESTER",   cls: "text-cyan-400",   bg: "bg-cyan-500/10 border-cyan-500/20"   },
  system:   { label: "SYSTEM",   cls: "text-text-secondary", bg: "bg-surface-2 border-border"       },
};

const EVENT_ICONS = {
  plan_created:            "◈",
  code_generated:          "⌥",
  review_result:           "⊛",
  max_attempts_reached:    "⚠",
  human_guidance_provided: "👤",
  git_committed:           "⊕",
  git_commit_failed:       "✕",
};

function formatPayload(payload) {
  if (!payload) return null;
  if (payload.subtasks) {
    return `${payload.subtasks.length} subtask(s) planned`;
  }
  if (payload.approved !== undefined) {
    return payload.approved
      ? "✓ Approved"
      : `✕ Issues: ${(payload.issues || []).join("; ").slice(0, 120)}`;
  }
  if (payload.filename) {
    return `${payload.filename}  (attempt ${payload.attempt ?? "?"}, ${payload.iterations ?? "?"} iters)`;
  }
  if (payload.commit_sha) {
    return `${payload.branch} @ ${payload.commit_sha.slice(0, 8)}`;
  }
  if (payload.error) {
    return `Error: ${payload.error.slice(0, 120)}`;
  }
  return null;
}

export default function LogPanel({ events }) {
  const bottomRef = useRef(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [events]);

  return (
    <div className="bg-bg border border-border rounded-xl h-72 overflow-y-auto p-3 space-y-1.5 font-mono text-xs">
      {events.length === 0 && (
        <div className="flex items-center justify-center h-full text-text-muted">
          <div className="text-center">
            <p className="mb-1">No events yet</p>
            <div className="dot-spinner text-text-muted">
              <span /><span /><span />
            </div>
          </div>
        </div>
      )}

      {events.map((e, i) => {
        const agentCfg = AGENT_COLORS[e.agent] ?? AGENT_COLORS.system;
        const icon     = EVENT_ICONS[e.event_type] ?? "·";
        const summary  = formatPayload(e.payload);
        const time     = e.created_at
          ? new Date(e.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })
          : null;

        return (
          <div
            key={i}
            className={`flex items-start gap-2 px-2.5 py-1.5 rounded-lg border animate-fade-in ${agentCfg.bg}`}
            style={{ animationDelay: `${Math.min(i * 20, 300)}ms` }}
          >
            {/* Icon */}
            <span className={`${agentCfg.cls} mt-px shrink-0`}>{icon}</span>

            {/* Body */}
            <div className="flex-1 min-w-0">
              <div className="flex items-center gap-2 flex-wrap">
                <span className={`${agentCfg.cls} font-semibold text-[10px] uppercase tracking-wider`}>
                  {agentCfg.label}
                </span>
                <span className="text-text-secondary">{e.event_type.replace(/_/g, " ")}</span>
                {time && <span className="text-text-muted ml-auto shrink-0">{time}</span>}
              </div>
              {summary && (
                <p className="text-text-secondary mt-0.5 truncate">{summary}</p>
              )}
            </div>
          </div>
        );
      })}
      <div ref={bottomRef} />
    </div>
  );
}
