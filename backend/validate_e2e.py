"""
End-to-end validation driver — run against a live backend when LLM quota
is available:

    python validate_e2e.py [base_url] [scenario,scenario,...]
    python validate_e2e.py http://localhost:8000 simple,modification,multi-file

Drives the LIVE API through the final-validation scenarios:
  1. simple      — new program in a new project, no reviewer expected
  2. modification — follow-up prompt on the SAME project must modify the
                    existing file (no file_1.py variants)
  3. multi-file  — a small package with more than one planned file

For each run it consumes the SSE stream (validating live events), then
inspects the diff, approves, and checks the files really landed on main.
"""
import json
import sys
import time

import httpx

from devsquad.config import settings

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
SCENARIOS = set((sys.argv[2] if len(sys.argv) > 2 else "simple,modification,multi-file").split(","))
TOKEN = settings.API_KEY
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
TERMINAL = {"awaiting_approval", "done", "rejected", "failed_llm_error", "needs_human_review"}


def wait_for_server(timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = httpx.get(f"{BASE}/health", timeout=5)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(2)
    sys.exit("server never came up")


def run_scenario(name, prompt, project_id=None, timeout=600):
    print(f"\n=== SCENARIO: {name} ===")
    body = {"feature_request": prompt}
    if project_id:
        body["project_id"] = project_id
    r = httpx.post(f"{BASE}/tasks", json=body, headers=HEADERS, timeout=30)
    r.raise_for_status()
    run_id = r.json()["run_id"]
    print(f"run_id={run_id}")

    events = []
    end_status = None
    url = f"{BASE}/tasks/{run_id}/events?token={TOKEN}"
    try:
        with httpx.stream("GET", url, timeout=httpx.Timeout(timeout, read=timeout)) as resp:
            event_name = None
            for line in resp.iter_lines():
                if line.startswith("event:"):
                    event_name = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    data = json.loads(line.split(":", 1)[1].strip())
                    if event_name == "agent_event":
                        events.append(data)
                        et = data.get("event_type")
                        p = data.get("payload") or {}
                        if et == "route_created":
                            print(f"  [route] complexity={p.get('complexity')} deliverable={p.get('deliverable')} "
                                  f"files={[f['path'] for f in p.get('file_plan', [])]}")
                        elif et == "file_written":
                            print(f"  [file_written] {p.get('filename')} ({p.get('action')})")
                        elif et in ("tests_run", "program_run"):
                            print(f"  [{et}] ok={p.get('passed', p.get('success'))}")
                        elif et == "review_result":
                            print(f"  [review] approved={p.get('approved')}")
                    elif event_name == "end":
                        end_status = data.get("status")
                        print(f"  [end] status={end_status}")
    except httpx.ReadTimeout:
        sys.exit(f"SSE stream timed out after {timeout}s")

    st = httpx.get(f"{BASE}/tasks/{run_id}/status", headers=HEADERS, timeout=30).json()
    print(f"final status={st['status']} project={st.get('project_slug')} subtasks={len(st['subtasks'])}")
    return {"run_id": run_id, "status": st["status"], "project_id": st.get("project_id"),
            "project_slug": st.get("project_slug"), "subtasks": st["subtasks"], "events": events}


def get_diff(run_id):
    d = httpx.get(f"{BASE}/tasks/{run_id}/diff", headers=HEADERS, timeout=30).json()
    for f in d.get("files", []):
        print(f"  diff: [{f.get('status')}] {f.get('filename')}")
    return d


def approve(run_id, rejected=None):
    r = httpx.post(f"{BASE}/tasks/{run_id}/approve", headers=HEADERS,
                   json={"rejected_files": rejected or []}, timeout=60)
    r.raise_for_status()
    print(f"  approve -> {r.json().get('status')} commit={str(r.json().get('commit_sha'))[:8]}")
    return r.json()


def project_files(project_id):
    r = httpx.get(f"{BASE}/projects/{project_id}/files", headers=HEADERS, timeout=30).json()
    print(f"  files on disk: {r['files']}")
    return r["files"]


def main():
    wait_for_server()
    results = {}

    # --- 1. simple ---
    s1 = None
    if "simple" in SCENARIOS:
        s1 = run_scenario("simple", "Create a program that checks if a number is a palindrome")
        assert s1["status"] == "awaiting_approval", f"expected awaiting_approval, got {s1['status']}"
        routes = [e for e in s1["events"] if e["event_type"] == "route_created"]
        assert routes, "no route_created event"
        review_events = [e for e in s1["events"] if e["event_type"] == "review_result"]
        if routes[0]["payload"].get("complexity") == "simple":
            assert not review_events, "simple run should skip reviewer"
        d1 = get_diff(s1["run_id"])
        assert d1["files"], "empty diff"
        approve(s1["run_id"])
        f1 = project_files(s1["project_id"])
        assert f1, "no files on disk after approve"
        assert not any("_1." in f or "_2." in f for f in f1), f"variant files created: {f1}"
        results["simple"] = "PASS"

    # --- 2. modification on the same project ---
    if "modification" in SCENARIOS and s1:
        f1 = project_files(s1["project_id"])
        s2 = run_scenario("modification",
                          "Change the palindrome program so it also prints the reversed number",
                          project_id=s1["project_id"])
        assert s2["status"] == "awaiting_approval", f"expected awaiting_approval, got {s2['status']}"
        d2 = get_diff(s2["run_id"])
        statuses = {f["filename"]: f["status"] for f in d2["files"]}
        assert any(v == "modified" for v in statuses.values()), f"expected a modified file, got {statuses}"
        approve(s2["run_id"])
        f2 = project_files(s2["project_id"])
        assert not any("_1." in f or "_2." in f for f in f2), f"variant files created: {f2}"
        assert len([f for f in f2 if f.endswith(".py")]) == len([f for f in f1 if f.endswith(".py")]), \
            f"modification should not add new py files: before={f1} after={f2}"
        results["modification"] = "PASS"

    # --- 3. multi-file ---
    if "multi-file" in SCENARIOS:
        s3 = run_scenario("multi-file",
                          "Create a small calculator package: calculator.py with add, subtract, multiply "
                          "and divide functions, and main.py, a CLI program that uses calculator.py")
        assert s3["status"] == "awaiting_approval", f"expected awaiting_approval, got {s3['status']}"
        d3 = get_diff(s3["run_id"])
        py_files = [f["filename"] for f in d3["files"] if f["filename"].endswith(".py")]
        assert len(py_files) >= 2, f"expected >=2 py files, got {py_files}"
        approve(s3["run_id"])
        f3 = project_files(s3["project_id"])
        assert "calculator.py" in " ".join(f3) and "main.py" in " ".join(f3), f"missing expected files: {f3}"
        results["multi-file"] = "PASS"

    print("\n=== RESULTS ===")
    for k, v in results.items():
        print(f"{k}: {v}")


if __name__ == "__main__":
    main()
