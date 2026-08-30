import { useEffect, useState } from "react";
import { getApiBase, getToken } from "../api/client";

export default function EvalResults() {
  const [report, setReport] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetch(`${getApiBase()}/eval/report`, {
      headers: { Authorization: `Bearer ${getToken()}` },
    })
      .then((r) => r.text())
      .then(setReport)
      .catch((e) => setError(e.message));
  }, []);

  return (
    <div className="max-w-3xl mx-auto p-8">
      <h1 className="text-xl font-semibold mb-6">Evaluation results</h1>
      {error && <p className="text-danger text-sm">{error}</p>}
      {!error && !report && <p className="text-text-secondary text-sm">Loading…</p>}
      {report && (
        <pre className="bg-surface border border-border rounded-md p-4 text-xs font-mono whitespace-pre-wrap">
          {report}
        </pre>
      )}
    </div>
  );
}
