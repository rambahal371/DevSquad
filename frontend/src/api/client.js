/**
 * Thin fetch wrapper for the DevSquad API.
 * API_BASE and the bearer token are read from localStorage settings for now —
 * swap the token source for a real Keycloak session once auth is wired up.
 */
const DEFAULT_API_BASE = "http://localhost:8000";

export function getApiBase() {
  return localStorage.getItem("devsquad_api_base") || DEFAULT_API_BASE;
}

export function getToken() {
  return localStorage.getItem("devsquad_token") || "dev-only-change-me";
}

async function request(path, options = {}) {
  const res = await fetch(`${getApiBase()}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${getToken()}`,
      ...options.headers,
    },
  });
  if (!res.ok) {
    const body = await res.text();
    throw new Error(`${res.status} ${res.statusText}: ${body}`);
  }
  const contentType = res.headers.get("content-type") || "";
  return contentType.includes("application/json") ? res.json() : res.text();
}

export const api = {
  // ── Tasks / Runs ──
  listTasks:   ()        => request("/tasks"),
  createTask:  (featureRequest, projectId = null) =>
    request("/tasks", {
      method: "POST",
      body: JSON.stringify({ feature_request: featureRequest, project_id: projectId }),
    }),
  getStatus:   (runId)   => request(`/tasks/${runId}/status`),
  getLogs:     (runId)   => request(`/tasks/${runId}/logs`),
  getDiff:     (runId)   => request(`/tasks/${runId}/diff`),
  getSummary:  (runId)   => request(`/tasks/${runId}/summary`),
  // rejectedFiles: paths the user un-checked in the diff review — they are
  // reverted to the approved state before the merge (per-file accept/reject)
  approve:     (runId, rejectedFiles = []) =>
    request(`/tasks/${runId}/approve`, {
      method: "POST",
      body: JSON.stringify({ rejected_files: rejectedFiles }),
    }),
  reject:      (runId)   => request(`/tasks/${runId}/reject`,   { method: "POST" }),
  deleteTask:  (runId)   => request(`/tasks/${runId}`,          { method: "DELETE" }),

  // ── Projects ──
  listProjects:    ()          => request("/projects"),
  getProjectFiles: (projectId) => request(`/projects/${projectId}/files`),
  getProjectFile:  (projectId, path) =>
    request(`/projects/${projectId}/file?path=${encodeURIComponent(path)}`),
  runProjectFile:  (projectId, filename, stdin = null, probe = false) =>
    request(`/projects/${projectId}/run`, {
      method: "POST",
      body: JSON.stringify({ filename, stdin: stdin ?? null, probe }),
    }),

  // ── Human-in-the-loop ──
  getInterrupted: (runId) => request(`/tasks/${runId}/interrupted`),
  resumeSubtask:  (runId, subtaskId, { retry, guidance }) =>
    request(`/tasks/${runId}/subtasks/${subtaskId}/resume`, {
      method: "POST",
      body: JSON.stringify({ retry, guidance }),
    }),
};

/**
 * Live run progress over Server-Sent Events (replaces 3s polling).
 * The browser EventSource API can't set headers, so the token rides
 * as a query parameter — matched server-side in /tasks/{id}/events.
 * Returns the EventSource; call .close() to stop listening.
 */
export function streamRunEvents(runId, { onEvent, onStatus, onEnd, onError } = {}) {
  const url = `${getApiBase()}/tasks/${runId}/events?token=${encodeURIComponent(getToken())}`;
  const es = new EventSource(url);
  es.addEventListener("agent_event", (e) => onEvent?.(JSON.parse(e.data)));
  es.addEventListener("status", (e) => onStatus?.(JSON.parse(e.data)));
  es.addEventListener("end", (e) => {
    onEnd?.(JSON.parse(e.data));
    es.close();
  });
  es.onerror = (e) => onError?.(e);
  return es;
}
