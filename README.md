# DevSquad — Complete Codebase

Real, written-from-scratch source code for both backend and frontend —
not prompts this time. See `backend/README.md` and `frontend/README.md`
for what's actually been tested vs. what's a strong first draft, and exact
first-hour setup steps for each.

## The short version

- **Verified working right now, live-tested during generation:** AST code
  chunker (`backend/devsquad/libs/rag/chunker.py`), local git operations
  (`backend/devsquad/libs/git_integration/git_ops.py`), and `frontend/src/api/client.js`
- **Written carefully, syntax-checked, not executed:** everything else —
  needs `pip install` / `npm install` and real services (Postgres, a
  Hugging Face token) to run for the first time
- **Not included, needs your accounts:** Keycloak, OPA, GitHub App, Langfuse,
  Kubernetes, Terraform, CI — genuinely can't be built and tested blind. The
  prompts for all of these are in the Cursor playbook from earlier in our
  conversation — use those once this core is running.

## Order of operations

1. `cd backend`, follow `backend/README.md`'s first-hour checklist
2. Once the backend runs and `python -m devsquad.scripts.run_pipeline "..."` works end to end, start the API: `uvicorn devsquad.api.main:app --reload`
3. `cd ../frontend`, `npm install`, `npm run dev`, point it at the running API
4. From there, hand any remaining bugs and the Phase 2/3 prompts to Cursor — that's real, cheap, targeted work instead of writing this from a blank file
