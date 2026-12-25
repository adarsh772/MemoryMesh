# MemoryMesh Admin

A dependency-light admin console for MemoryMesh, built with **Vite + React +
TypeScript** and hand-written CSS. It has no component library, router, or graph
library. The production build is emitted to `admin/dist` and is designed to be
mounted by the FastAPI app at **`/admin/`**.

## Pages

| Tab | What it does |
| --- | --- |
| **Stats** | `GET /v1/stats` — DAU, active keys, facts added, queries, conflicts resolved, total requests, and the reporting window. |
| **Review Queue** | `GET /v1/conflicts?status=open&limit=100` — incoming/existing facts, queue reason, entity/attribute. Resolve with `replace`, `coexist`, or `reject` plus a required human reason, then refresh. |
| **Entity Timeline** | `GET /v1/entities/{entity}/history` — facts sorted by `valid_from` (`observed_at`), status chips, values, validity windows, decision audit, and relations. Entity type is optional. |
| **Graph View** | Reuses the same history response and renders an SVG graph: one node per fact, attribute lanes, edges for `supersedes` / `contradicts` (and other relation types), a compact legend, and an accessible relation table. |

Each page has explicit loading, empty, and API-error states. Error notices show
the API detail and the `X-Request-ID` when present.

## Requirements

- Node.js 20+ recommended (Vite 5 requires Node 18+)
- npm
- On Windows PowerShell, use `npm.cmd` if `npm.ps1` is blocked by the execution
  policy.

## Install and build

```powershell
cd admin
npm.cmd install
npm.cmd run build
```

`npm run build` runs `tsc --noEmit` first, then `vite build`. Output:

```text
admin/dist/
  index.html
  favicon.svg
  assets/index-*.js
  assets/index-*.css
```

The Vite config sets `base: "/admin/"`, so generated asset URLs are rooted at
`/admin/` for serving by FastAPI. `dist/` is intentionally git-ignored; build it
in CI or before deployment.

## Local development

```powershell
cd admin
npm.cmd run dev
```

Open <http://localhost:5173/admin/>. The dev server proxies `/v1`, `/healthz`,
and `/readyz` to `http://127.0.0.1:8000`, so the default API base
(`window.location.origin`) works without CORS. If the backend runs elsewhere,
update the proxy target in `vite.config.ts`.

## Serving from FastAPI

Mount the built directory after the API routers:

```python
from fastapi.staticfiles import StaticFiles

app.mount(
    "/admin",
    StaticFiles(directory="admin/dist", html=True),
    name="admin",
)
```

Open **`/admin/`** (with the trailing slash). The build's asset URLs assume the
exact `/admin/` mount point; a different path requires rebuilding with a
matching `base`. No backend files were changed by this frontend work.

## Connection model

- **API base URL** defaults to `window.location.origin`. Empty input also falls
  back to the origin. Inputs like `localhost:8000` are normalized to
  `http://localhost:8000`; trailing slashes and paths are handled.
- **API key** is sent as `Authorization: Bearer <key>`.
- Both values are persisted in `localStorage` under:

  ```text
  memorymesh.admin.baseUrl
  memorymesh.admin.apiKey
  ```

- On load and on every **Connect**, the console calls `GET /v1/whoami` and shows
  the resolved tenant, key ID, and scopes. It warns if the database tenant
  context differs from the key tenant, and if the key lacks `write`/`admin`.
- The key is never placed in a URL, logged to the console, or rendered in the
  page. It is only sent to the configured base URL.

### Security caveats

`localStorage` is readable by any JavaScript running on the same origin, so an
XSS bug anywhere on that origin could exfiltrate the key. Use HTTPS, a
least-privilege key, and a trusted deployment; use **Clear key** when finished
on a shared machine. This console is an operator tool, not a public endpoint.

## API contract used

Types in `src/types.ts` mirror `app/api/schemas.py`:

| Call | Used for |
| --- | --- |
| `GET /v1/whoami` | Connection/identity state |
| `GET /v1/stats?days=30` | Stats (7/30/90-day selector) |
| `GET /v1/conflicts?status=open&limit=100` | Review queue |
| `POST /v1/conflicts/{id}/resolve` | `{ action: "replace" \| "coexist" \| "reject", reason }` |
| `GET /v1/entities/{entity}/history?entity_type=...` | Timeline and graph |

If the backend adds or renames fields, update `src/types.ts` and the affected
view together.

## Project layout

```text
admin/
  index.html
  package.json
  package-lock.json
  tsconfig.json
  vite.config.ts
  public/favicon.svg
  src/
    main.tsx
    App.tsx
    api.ts          # fetch wrapper, types, errors, localStorage
    types.ts        # exact response shapes
    format.ts
    graph.ts        # deterministic SVG layout, no graph library
    styles.css
    hooks/useEntityHistory.ts
    components/     # connection bar, chips, states, fact panels, graph
    pages/          # Stats, ReviewQueue, Timeline, Graph
```

## Validation

- `npm.cmd run build` — TypeScript strict type-check plus Vite production build.
- No browser test suite is included by design. The client was additionally
  exercised during implementation against a temporary local mock implementing
  the exact response shapes and a server-render smoke test, then the temporary
  harnesses were removed.

## Known limitations

- Tabs are local component state; there is no URL router or deep linking.
- The review queue requests the first 100 open conflicts. Use the API to page
  through larger queues.
- The graph only draws relations whose other fact is also in the loaded entity
  history. Relations to facts outside the entity are omitted from the drawing.
- The FastAPI app has no CORS middleware. Production is same-origin; the Vite
  dev proxy handles local development. Pointing the console at a different
  origin requires CORS configuration on the backend.
