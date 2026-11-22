# Dossier service — stage 1

Build and start (no manual setup):

```sh
docker build -t dossier-stage1 . && \
docker run --rm -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY=... -e NIMBLE_BASE_URL=... \
  [-e TAVILY_API_KEY=... -e TAVILY_BASE_URL=...] dossier-stage1
```

- `GET /health` -> 200 `{"status":"ok"}` (no provider call).
- Providers are reached only through `web_router` (`webrouter[search,extract,research]>=0.12.0`).
  Nimble alone suffices; Tavily is never called. Leave `NIMBLE_BASE_URL` unset (never empty) for the live provider.
- Control endpoints: `POST /_test/reset`, `POST /_test/clock`, `GET /_test/export`, `POST /_test/import`.
- State is in memory (ephemeral). Tests: `pip install pytest httpx` then `pytest tests` (API tests need the mock web).

## Design notes
Per build (cap 80 units, nimble only): 1 lite search of the exact domain (1), 3 lite searches with other
queries (3), 1 research run (25), extract of pages whose snippet may be truncated (1/URL). Support is decided by
Appendix A alone (`app/support.py`); Facts headers are never used.

## Stage 2 additions
- Browser UI is served by the same container (`/`, `/login`, `/signup`, `/contested`, `/dossiers/{domain}`,
  `/dossiers/{domain}/evidence`); assets are bundled under `app/static` (no external requests).
  `GET /dossiers/{domain}` returns the UI when `Accept` contains `text/html`, otherwise the JSON API.
- Each field carries `candidates[]`; status is `known`, `unknown` or `contested` (see `app/select.py`).
- Tests: `pip install pytest httpx playwright && playwright install chromium`, run the mock web, then
  `MOCK_URL=http://localhost:8090 pytest tests` (UI tests start their own service on `UI_PORT`, default 8099).
