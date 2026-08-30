const STATUS_CONFIG = {
  planning:          { label: "Planning",          bg: "bg-blue-500/10",    text: "text-blue-400",    border: "border-blue-500/20",   dot: "bg-blue-400",    pulse: true  },
  in_progress:       { label: "In Progress",       bg: "bg-purple-500/10",  text: "text-purple-400",  border: "border-purple-500/20", dot: "bg-purple-400",  pulse: true  },
  coding:            { label: "Coding",            bg: "bg-purple-500/10",  text: "text-purple-400",  border: "border-purple-500/20", dot: "bg-purple-400",  pulse: true  },
  reviewing:         { label: "Reviewing",         bg: "bg-yellow-500/10",  text: "text-yellow-400",  border: "border-yellow-500/20", dot: "bg-yellow-400",  pulse: true  },
  testing:           { label: "Testing",           bg: "bg-cyan-500/10",    text: "text-cyan-400",    border: "border-cyan-500/20",   dot: "bg-cyan-400",    pulse: true  },
  awaiting_approval: { label: "Awaiting Approval", bg: "bg-warning/10",     text: "text-warning",     border: "border-warning/20",    dot: "bg-warning",     pulse: true  },
  awaiting_guidance: { label: "Awaiting Guidance", bg: "bg-warning/10",     text: "text-warning",     border: "border-warning/20",    dot: "bg-warning",     pulse: false },
  done:              { label: "Done",              bg: "bg-success/10",     text: "text-success",     border: "border-success/20",    dot: "bg-success",     pulse: false },
  rejected:          { label: "Rejected",          bg: "bg-danger/10",      text: "text-danger",      border: "border-danger/20",     dot: "bg-danger",      pulse: false },
  failed_llm_error:  { label: "Failed",            bg: "bg-danger/10",      text: "text-danger",      border: "border-danger/20",     dot: "bg-danger",      pulse: false },
  needs_human_review:{ label: "Needs Review",      bg: "bg-warning/10",     text: "text-warning",     border: "border-warning/20",    dot: "bg-warning",     pulse: false },
  pending:           { label: "Pending",           bg: "bg-surface-2",      text: "text-text-secondary", border: "border-border",     dot: "bg-text-muted",  pulse: false },
  passed:            { label: "Passed",            bg: "bg-success/10",     text: "text-success",     border: "border-success/20",    dot: "bg-success",     pulse: false },
};

export default function StatusBadge({ status, size = "sm" }) {
  const cfg = STATUS_CONFIG[status] ?? {
    label: status?.replace(/_/g, " ") ?? "unknown",
    bg: "bg-surface-2", text: "text-text-secondary", border: "border-border",
    dot: "bg-text-muted", pulse: false,
  };

  return (
    <span className={`badge ${cfg.bg} ${cfg.text} ${cfg.border}`}>
      {/* Animated dot */}
      <span className="relative inline-flex items-center justify-center w-1.5 h-1.5">
        {cfg.pulse && (
          <span className={`absolute inline-flex h-full w-full rounded-full ${cfg.dot} opacity-60 animate-ping`} />
        )}
        <span className={`relative inline-flex rounded-full w-1.5 h-1.5 ${cfg.dot}`} />
      </span>
      <span className="font-medium">{cfg.label}</span>
    </span>
  );
}
