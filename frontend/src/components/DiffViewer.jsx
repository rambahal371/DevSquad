import { useState } from "react";

function getLanguage(filename = "") {
  const ext = filename.split(".").pop()?.toLowerCase();
  const MAP = { py: "python", js: "javascript", jsx: "javascript", ts: "typescript",
                tsx: "typescript", json: "json", md: "markdown", sh: "bash",
                yml: "yaml", yaml: "yaml", toml: "toml", txt: "text" };
  return MAP[ext] ?? "text";
}

function getFileIcon(filename = "") {
  const ext = filename.split(".").pop()?.toLowerCase();
  const ICONS = { py: "🐍", js: "⚡", jsx: "⚛", ts: "💎", tsx: "⚛",
                  json: "{ }", md: "📝", sh: "⌥", yml: "⚙", yaml: "⚙",
                  toml: "⚙", txt: "📄" };
  return ICONS[ext] ?? "📄";
}

function lineClass(line) {
  if (line.startsWith("+")) return "bg-success/5 text-success";
  if (line.startsWith("-")) return "bg-danger/5 text-danger";
  return "text-text-secondary";
}

export default function DiffViewer({ files }) {
  const [activeTab, setActiveTab] = useState(0);
  const [copied, setCopied] = useState(false);

  if (!files || files.length === 0) {
    return (
      <p className="text-text-secondary text-sm py-4 text-center">No generated files yet.</p>
    );
  }

  const activeFile = files[activeTab];

  function copyCode() {
    navigator.clipboard.writeText(activeFile?.code ?? "");
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  return (
    <div className="border border-border rounded-xl overflow-hidden bg-bg">
      {/* Tab bar */}
      <div className="flex items-center gap-0 overflow-x-auto border-b border-border bg-surface">
        {files.map((f, i) => (
          <button
            key={i}
            onClick={() => setActiveTab(i)}
            className={`flex items-center gap-2 px-4 py-2.5 text-xs font-mono whitespace-nowrap border-r border-border transition-colors
              ${i === activeTab
                ? "bg-bg text-text-primary border-b-2 border-b-accent -mb-px"
                : "text-text-secondary hover:text-text-primary hover:bg-bg/50"}`}
          >
            <span>{getFileIcon(f.filename)}</span>
            <span>{f.filename || "unknown"}</span>
          </button>
        ))}
        {/* Copy button */}
        <button
          onClick={copyCode}
          className="ml-auto mr-2 px-3 py-1.5 text-xs text-text-secondary hover:text-text-primary hover:bg-surface-2 rounded transition-all"
        >
          {copied ? "✓ Copied" : "Copy"}
        </button>
      </div>

      {/* Code area */}
      {activeFile && (
        <div className="overflow-auto max-h-[480px]">
          <table className="w-full text-xs font-mono border-collapse">
            <tbody>
              {(activeFile.code ?? "").split("\n").map((line, i) => (
                <tr key={i} className={`group hover:bg-white/[0.02] ${lineClass(line)}`}>
                  <td className="select-none text-right text-text-muted w-10 pr-4 pl-3 py-0.5 border-r border-border/40 group-hover:text-text-secondary">
                    {i + 1}
                  </td>
                  <td className="pl-4 pr-3 py-0.5 whitespace-pre">
                    {line || " "}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
