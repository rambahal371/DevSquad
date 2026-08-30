const STAGES = [
  { key: "planning",          label: "Planning",         icon: "◈" },
  { key: "coding",            label: "Coding",           icon: "⌥" },
  { key: "reviewing",         label: "Reviewing",        icon: "⊛" },
  { key: "testing",           label: "Testing",          icon: "⊕" },
  { key: "awaiting_approval", label: "Approval",         icon: "◎" },
  { key: "done",              label: "Done",             icon: "✓" },
];

// Map run/subtask statuses → which stage index is active
const STATUS_TO_INDEX = {
  planning:          0,
  in_progress:       1,   // treat in_progress as "coding" level
  coding:            1,
  reviewing:         2,
  testing:           3,
  awaiting_approval: 4,
  awaiting_guidance: 4,
  needs_human_review:4,
  done:              5,
  rejected:          5,
  failed_llm_error:  3,   // failed at testing stage
};

export default function Stepper({ currentStatus, subtasks = [] }) {
  const isFailed   = currentStatus === "failed_llm_error" || currentStatus === "failed";
  const isRejected = currentStatus === "rejected";
  const isDone     = currentStatus === "done";
  const activeIdx  = STATUS_TO_INDEX[currentStatus] ?? 1;

  // Derive a finer active stage from subtask statuses when run is in_progress
  let derivedIdx = activeIdx;
  if (currentStatus === "in_progress" && subtasks.length) {
    const anyReviewing = subtasks.some(s => s.status === "reviewing");
    const anyCoding    = subtasks.some(s => s.status === "coding");
    if (anyReviewing) derivedIdx = 2;
    else if (anyCoding) derivedIdx = 1;
  }

  // Progress fraction (0–1) for the connecting bar
  const progressFraction = isDone ? 1 : derivedIdx / (STAGES.length - 1);

  return (
    <div className="space-y-3">
      {/* Progress bar track */}
      <div className="relative">
        {/* Track */}
        <div className="absolute top-3.5 left-0 right-0 h-px bg-border" />
        {/* Filled portion */}
        <div
          className="absolute top-3.5 left-0 h-px bg-gradient-to-r from-accent to-accent/60 transition-all duration-700"
          style={{ width: `${progressFraction * 100}%` }}
        />
        {/* Stage dots */}
        <div className="relative flex justify-between">
          {STAGES.map((stage, i) => {
            const isPast    = derivedIdx > i;
            const isCurrent = derivedIdx === i;
            const isFuture  = derivedIdx < i;
            const isFailHere = isFailed && i === derivedIdx;
            const isRejectHere = isRejected && i === 4;

            let circleClass = "w-7 h-7 rounded-full border flex items-center justify-center text-xs font-bold transition-all duration-300 ";
            let labelClass  = "text-[10px] font-medium mt-1 transition-colors duration-300 ";

            if (isFailHere || isRejectHere) {
              circleClass += "bg-danger/20 border-danger text-danger shadow-[0_0_8px_rgba(248,81,73,0.4)]";
              labelClass  += "text-danger";
            } else if (isPast) {
              circleClass += "bg-success/20 border-success text-success";
              labelClass  += "text-success";
            } else if (isCurrent) {
              circleClass += "bg-accent/20 border-accent text-accent shadow-[0_0_12px_rgba(79,157,222,0.5)] animate-glow";
              labelClass  += "text-accent font-semibold";
            } else {
              circleClass += "bg-surface border-border text-text-muted";
              labelClass  += "text-text-muted";
            }

            return (
              <div key={stage.key} className="flex flex-col items-center">
                <div className={circleClass}>
                  {isPast && !isFailHere && !isRejectHere ? (
                    <span>✓</span>
                  ) : isCurrent && !isFailHere && !isRejectHere ? (
                    <span className="animate-pulse-fast">{stage.icon}</span>
                  ) : (
                    <span>{isFailHere || isRejectHere ? "✕" : stage.icon}</span>
                  )}
                </div>
                <span className={labelClass}>{stage.label}</span>
              </div>
            );
          })}
        </div>
      </div>

      {/* Indeterminate progress bar while active */}
      {!isFailed && !isRejected && !isDone && (
        <div className="progress-bar mt-2" />
      )}
    </div>
  );
}
