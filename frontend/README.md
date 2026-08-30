# DevSquad Control Center (Frontend)

React + Vite + Tailwind dashboard for the DevSquad backend. Dark, developer-tool
aesthetic (IBM Plex Mono for logs/code, IBM Plex Sans for UI, steel-blue accent).

## Honest status

`src/api/client.js` is plain JS and was syntax-checked with `node --check` —
verified. Every `.jsx` file was written carefully but **could not be
syntax-checked or run** in the environment that generated this (no `npm
install` possible — no network access). JSX needs Babel/esbuild to even
parse, which Vite provides once installed. Treat these as a strong, complete
first draft — expect to fix a handful of small issues on first `npm run dev`,
same as any code that's never been executed once.

## Setup

```bash
npm install
npm run dev
```

Then open the app and, before anything will load, set your API connection —
there's no settings UI for this yet (a good small first Cursor task), so for
now open the browser console on any page and run:

```js
localStorage.setItem("devsquad_api_base", "http://localhost:8000");
localStorage.setItem("devsquad_token", "dev-only-change-me"); // match your backend's API_KEY
```

## Pages

- `/` — Dashboard: table of all runs
- `/new` — New task submission form
- `/runs/:runId` — Live status stepper, log feed (polls every 4s), diff viewer + approve/reject once awaiting_approval
- `/eval` — Evaluation report

## Known gaps (by design — see the enterprise prompt playbook for these)

- No login screen — auth is a shared bearer token in localStorage, not Keycloak
- No websockets — status/logs update via polling, which is fine at this scale
- No settings page for API base/token — set via browser console for now (see Setup)
