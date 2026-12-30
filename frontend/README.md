> **Reference note:** Earlier frontend development and verification guide, retained for useful local workflows. For accepted V7/cloud/public build modes, release topology and current evidence see [operations](../docs/operations.md) and [project status](../docs/project-status.md).

# Ownio frontend

Read the operating guide (private implementation history retained) for Windows Git Bash and Ubuntu instructions. Use the existing managed Central on http://127.0.0.1:8000. No Node server is required at runtime.

## Build and test

From frontend/ with Node 24.24.0 and npm 11.21.3 (tested versions) run the following.

```bash
npm ci
npm run check
npm run lint
npm test
npm run build
```

Vite builds index.html and ui-assets in ignored dist/. Central registers only the supported HTML routes and allowed asset names at startup. The HTML, theme script and SVG favicon revalidate. Hashed scripts, styles and WOFF2 fonts are immutable. Swagger retains /assets. There is no generic HTML fallback, browser database client, service worker, production fixture mode or Vite credential proxy. Rebuild before starting Central. Without a build the original API remains usable.

## Integration tests

Run from an isolated test shell with project Python active, Central test requirements installed and Chromium available to Playwright. Use a new disposable PostgreSQL cluster **per command** with a fresh database named ownio_test. Never point a test at a managed installation. The existing backend suite modifies and resets test data. The Playwright server migrates and seeds its own empty test database, creates temporary TLS and state, and binds only loopback. Do not run against an existing listener. No Ollama needed.

Example for Ubuntu Bash from the repository root, with PostgreSQL 16 tools on PATH and a dedicated unprivileged test user on an isolated machine. Use the Playwright bundled Chromium or set OWNIO_CHROMIUM to the path of an installed compatible executable. Optional OWNIO_EVIDENCE should be an absolute directory outside Git for synthetic screenshots. Each invocation below starts a separate temporary test cluster. Loopback trust is appropriate only on a single-user disposable test machine.

```bash
python -m venv .venv-check
source .venv-check/bin/activate
python -m pip install -r central/test-requirements.txt
export PATH="/usr/lib/postgresql/16/bin:$PATH"
(cd frontend && npm ci && npx playwright install chromium)
bash scripts/phase06-check.sh all

```

Discard the disposable environment after the checks. The managed suite exercises real endpoints and synthetic credentials. Visual and failure suites intercept JSON only in Playwright. Use no live data, tracing, recordings or real credentials. Keep screenshots out of Git.

## Implementation boundaries

React Router owns the public information and access pages, /pending, /console/, /console/settings, /models, /console/models and /console/playground. Each protected page validates me. The client sends same-origin POSTs with the CSRF marker and HttpOnly browser cookie. Zod projects known response fields. The authentication boundary clears identity-scoped TanStack Query data when sessions change. Cross-tab messages carry only change signals. A local preference stores appearance and a session-only flag indicates unconfirmed sign-out. No persisted authentication data. See the local chat policy below.

The overview reads usage, catalog, seven-day analytics and requests independently. The server defines limits, eligibility and publication. Reads have a 12-second timeout, 30-second foreground interval and bounded backoff. Stale snapshots lose their current availability indication after 45 seconds. Form actions use explicit submission without automatic replay. Separate routes own key management, Playground and detailed reporting. Administrative workflows remain outside this console.

The split mark and outlined wordmark were manually traced from the approved Task 011 proof. The decorative infrastructure drawing uses inline SVG. Geist and Geist Mono variable fonts ship locally through Fontsource under SIL OFL 1.1, with notices in licenses/. Button and drawer follow customized shadcn/ui composition using Radix Slot, Dialog, class-variance-authority, Tailwind and local CSS. Lucide React supplies interface icons. Recharts loads with the overview. See the npm lockfile and installed packages for third-party versions and notices.

## Playground

The separate fleet invocation runs managed.fleet.ts. The disposable server uses the existing Phase 04 Fleet fixture with managed Central, the real scheduler, TLS Connector and synthetic account. Only the Ollama transport is replaced by a deterministic local fake. The ordinary browser invocation uses the no-inventory server and Playwright network fixtures for controlled failures and visual captures. Never set the fleet flag on an owner installation. Use separate fresh clusters as above.

- The browser sends only JSON POSTs to /account/browser/playground with same-origin cookies and the CSRF marker. A synchronous attempt lock binds the current chat, turn prefix and model. It checks fresh usage, publication, context and identity before dispatch. Each edit, retry or regeneration is an explicit new request. Only completed responses replace old turns. Reasoning is transient. The compact example uses sample content.
- A turn moves through checking, waiting for headers, receiving or streaming, and settling. The scheduler permits 180 seconds waiting and 240 seconds execution. Browser Fetch includes connection time in a 435-second header deadline because JSON may wait for completion before headers arrive. The inactivity bound after headers is 250 seconds and the overall transport bound is 455 seconds. Ordinary reads retain 12 seconds. The streaming decoder expects the gateway's role, deltas, finish, optional usage and DONE sequence. The response body is bounded to 16 MiB of wire chunks and 256 KiB of generated UTF-8. React Markdown skips raw HTML and images and restricts links to explicit HTTP(S).
- Stop aborts Fetch. Cancellation, charging and queue outcomes remain server decisions. The client checks usage and owned detail using X-Request-ID, with up to four checks and delays of 0.5, 1.5 and 3 seconds. Early failures may lack a durable row. Without a reference the client can check only outstanding usage. Reload cannot resume a stream. Check settlement manually, never assume that an interrupted turn was refunded. Missing data stays unknown.
- IndexedDB ownio.playground v1 holds validated collections keyed by account UUID. The application limit is 40 chats and 4 MiB per account. Stored metadata includes title, update time, draft, selected model, settings, completed turns and pending request references. Chat data is local and unencrypted. Local profile access can expose it. There is no synchronization. Deleting site data removes history. Do not enter credentials or sensitive content. History lets the user opt out with either retention or erasure of old copies. While disabled, current chat content is memory-only until the Playground unmounts. Enabling saving again explicitly replaces the collection.
- Each local update uses a revision-checked transaction. Conflicting tabs fall back to memory and show a reload notice. Blocked, full or invalid storage also falls back to memory. Reload may lose unsaved changes. A hidden Playground is masked until identity verification on return. Logout, identity change and unmount abort in-flight work. No prompt text is sent in cross-tab notifications or stored in query caches.

## Task 013 · API keys and integration

Read the operating manual (private implementation history retained) for startup, real-write warnings and shutdown. The protected /console/keys and /console/docs routes use the existing origin, session boundary and lazy-loaded React modules. Swagger remains at /docs. No new dependencies are needed.

Personal inventory, slot counts and explicitly opened analytics use account-scoped queries. Pages replace one another in batches of 50. Requests use full UUIDs, never names or short references. The seven-day checklist filters API completions. Usage includes non-success outcomes for the chosen key. Only nonsensitive checklist flags are stored by account. Writes use the existing bounded transport directly, without mutation retries. Keep the secret out of all caches, browser persistence, fixtures, logs and example strings. The private dialog retains a transient reference until dismissal or unmount. Visibility changes mask the workflow and require session verification. A page exit can lose an issued secret. Reconcile before creating another credential.

Task 013 used a temporary fixture adapter under its migration prohibition. For Task 014 the committed runner replaces those instructions. It runs the original upgrade test and all original assertions unmodified. If even disposable migration is prohibited, do not run this suite. The fleet stage executes the guide blocks with Bash, cURL 7.76+, awk, Python and Node on PATH.

Keep trace, video and automatic screenshots disabled for every issuance journey. The visual matrix captures only intercepted synthetic data with the secret hidden. Never collect network archives, terminal transcripts or screenshots of revealed values.

## Task 014 · Personal reports

Use /console/analytics for complete UTC aggregates and /console/history for the related metadata. Both pages use the managed reporting contract in central/CONSOLE_API.md. A shared draft becomes active on Apply. Today, seven days (default), thirty days and inclusive custom windows use admission time. A shared server cutoff excludes new admissions but settlement, retention and current labels can change results. Refresh starts again. A report link transfers its selection through a short-lived account-bound memory entry. Reload, opening a new tab and revisiting an old link can reset to defaults. Closing a detail keeps the page and filters.

- Zod projects the report responses. Personal reads use a fresh identity check before display. No report data goes into persistent storage. History keeps up to 50 cursor positions and requests at most 50 rows at a time. The key directory uses separate 50-item pages. A missing name falls back to the public reference.
- Totals and group statistics come from Central. Charged amounts may include holds and conservative charges. Live capacity is independent of historical filters. The daily chart has a text alternative. Missing telemetry displays as a dash.
- Export sends one explicit, cancellable POST for the applied scope, without a cursor. It checks account, media type, window headers, UTF-8, column order, row width, formula protection and limits before offering the original bytes. The client allows 45 seconds and 16 MiB. Central limits one snapshot to 10,000 matches and aggregates to 5,000 groups. Narrow filters after refusal. The browser cannot confirm that the file was saved.
- Settings shares the Playground IndexedDB record and revision channel. Disabling saving preserves earlier copies. Clearing removes this user's saved chats, drafts and local checklist flags. Other tabs may still contain memory-only copies. Close them first. Theme, server metadata, keys and downloaded files are unaffected.

The all stage runs clean npm installation, check, lint, Vitest, production build, backend, browser and fleet in order. Individual stages backend, browser and fleet use the same isolation checks. Build before browser or fleet. Each requires a free loopback port 56291, PostgreSQL tools and an unprivileged private environment. Browser and fleet also need 8000 and the test Connector ports free. The script drops inherited connection variables, verifies the fresh data directory, database, loopback address and empty schema, and stops and discards its own cluster on exit. Never run these tests against live Central or Supabase. For manual checks see the Phase 06 guide (private implementation history retained).
