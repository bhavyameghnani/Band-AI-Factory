# Dossier service — stage 1

Build and start (no manual setup):

```sh
docker build -t dossier-stage1 . && \
docker run --rm -p 8080:8080 -e PORT=8080 \
  -e NIMBLE_API_KEY=... -e NIMBLE_BASE_URL=... \
  [-e TAVILY_API_KEY=... -e TAVILY_BASE_URL=...] dossier-stage1
```

`GET /health` answers 200 `{"status":"ok"}`. Providers are reached only through `web_router`.
Leave `*_BASE_URL` unset (never empty) to use the live providers.
