# Band AI Factory: Dossier

**Team:** Bhavya Meghnani
**Event:** BAND Dark Factory Buildathon, San Francisco
**Track:** Dossier, the company-research API and UI

A seven-seat Claude Code factory in Band Desktop built all four Dossier stages. Every stage passed review and a release gate before it was sealed and tagged (`stage-1` … `stage-4`). On the event harness (`--all --mode isolated`), each of `stage-1/` to `stage-4/` claims its stage.

There is no `dossier-runway.com.json`. The live build was blocked when Nimble rejected our API key, so the service has not been run against the live web (see `FACTORY.md`, *Known limits*).

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | The factory: seats, how to stand it up, design choices, costs, how it catches bad work, what failed |
| `mandates/` | One mandate per seat, named after the seat, each starting with its harness, model and effort |
| `room.json` | Full-session download of the Band room the stages were built in |
| `stage-1/` … `stage-4/` | One complete, buildable service per stage, each with its own `Dockerfile` and `RUN.md`. Each stage started as a verbatim copy of the sealed previous one |
| `ledger/` | The spec-lawyer's requirement ledgers, rulings and trace matrices per stage |

## Run a stage

Each `stage-N/RUN.md` holds the build and run command, run from inside that folder. For example:

```sh
cd stage-4
docker build -t dossier-stage4 . && \
docker run -d --name dossier -p 8080:8080 -e PORT=8080 -e NIMBLE_API_KEY=... dossier-stage4
```

## Commit history

Commits are named after their work item and ledger clauses (for example `S4-C: ... (M4-30..M4-35 ...)`), so every change traces back to the spec and to the room. Sealed stages are tagged.
