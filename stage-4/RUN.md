# Dossier service — stage 4

Build and start (no manual setup):

```sh
docker build -t dossier-stage4 . && \
docker run -d --name dossier -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY=... -e NIMBLE_BASE_URL=... \
  [-e TAVILY_API_KEY=... -e TAVILY_BASE_URL=...] dossier-stage4
```

- `GET /health` -> 200 `{"status":"ok"}` (no provider call; only after saved state is loaded).
- Providers are reached only through `web_router` (`webrouter[search,extract,research]>=0.12.0`).
  Nimble alone suffices; Tavily is never called. Leave `NIMBLE_BASE_URL` unset (never empty) for the live provider.
- Control endpoints: `POST /_test/reset`, `POST /_test/clock`, `GET /_test/export`, `POST /_test/import`.

## Persistence and restart (stage 3, M3-50 / R34)
- State is durable. It lives in SQLite (WAL, `synchronous=FULL`) at `$DOSSIER_DATA_DIR/state.db`
  (default `/app/data`, in the container's writable layer; no volume needed).
- Every state change (accounts, tokens, dossiers, builds, history, change feed and its `seq`, idempotency records,
  clock and clock mode) is committed before the HTTP response is sent. Nothing is wiped or reseeded on startup;
  `/health` answers 200 only after the saved state has loaded.
- The container may be killed abruptly and restarted with the same filesystem, e.g.
  `docker kill dossier && docker start dossier`: logins, bearer tokens, dossiers (with and without `as_of`),
  `/values`, `/history`, `/changes` (same `seq`; new entries continue above it), idempotent replays and the clock
  all answer as before. A build that was running when the process died is not resumed: that dossier reverts to its
  last completed build (no history/feed entry, never stuck in `building`).
- `docker rm` / a new container starts empty; `POST /_test/reset` also clears everything, including the feed.

## API additions over stage 2
- `GET /dossiers/{domain}?as_of=<RFC 3339>`, `GET /dossiers/{domain}/values?true_at=YYYY-MM-DD&as_of=`,
  `GET /dossiers/{domain}/history`, `GET /changes?since=&limit=`.
- Fields gain `true_from` / `learned_at`; a 7th field `executives` (cfo, coo, cto) follows the six.
- Upgrade: exports of the sealed stage-1 and stage-2 services import. They keep no per-build records, so each
  imported dossier becomes one synthetic ready build at its `researched_at` (ruling R33).

## Browser UI (stage 2)
Served by the same container (`/`, `/login`, `/signup`, `/contested`, `/dossiers/{domain}`,
`/dossiers/{domain}/evidence`); assets are bundled under `app/static` (no external requests).
`GET /dossiers/{domain}` returns the UI when `Accept` contains `text/html`, otherwise the JSON API.

## Design notes
Per build (cap 80 units, nimble only): 1 lite search of the exact domain, 3 lite searches with other queries
(including one for CFO/COO/CTO), 1 research run (six fields only, 25 units), then a plain extract (1 unit/URL) of
evidence pages in priority order: research-cited, company-domain, then search rank. Support is decided by
Appendix A alone (`app/support.py`); `Facts` headers are never used. Selection/status: `app/select.py`;
history, feed and learned-at: `app/history.py`; durable store: `app/db.py`.

## Tests
`pip install pytest httpx playwright && playwright install chromium`, run the mock web, then
`MOCK_URL=http://localhost:8090 pytest tests` (UI tests start their own service on `UI_PORT`, default 8099; tests use a
temporary `DOSSIER_DATA_DIR`). Without the mock most tests skip, so run them with it.


## Stage 4 additions
- Lineage and origins: `Registrant`, `Canonical` (<=3 hops, originals fetched only for pages that yielded candidates),
  `First-Published-By`; own pages need the company as registrant (lookalikes are aggregators). Every field carries
  `origins`, `corroborated`, `corroborated_since`; candidates carry `origin`. Eighth field `investors`.
- `POST /batches` / `GET /batches/{id}`: up to 50 domains, a hard `budget_units` ceiling enforced by atomic
  reserve-before-call, builds run concurrently (each still capped at 80 units).
- Retries (nimble only, no web_router-internal retries): 5xx up to 3 retries after 0.3 s, 429 after >= 1.1 s.
- Write-ahead spend journal (`$DOSSIER_DATA_DIR/inflight.db`): a build still running when the process is killed ends
  FAILED at the next start (fields, history and feed untouched); every unit reserved or billed counts in its dossier
  and batch. A new `POST /dossiers/{d}/refresh` then starts a fresh build.
- Upgrade: exports of the sealed stage-1, stage-2 and stage-3 services import (no provider call; investors unknown).
