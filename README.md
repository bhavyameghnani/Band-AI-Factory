# Lights Out: a dark software factory on Band

**Team:** Lights Out
**Event:** BAND Dark Factory Buildathon, San Francisco
**Track:** Dossier, a company-research API and UI

Lights Out is a seven-seat Claude Code factory running in Band Desktop. It built all four Dossier stages. No person wrote service code: every line under `stage-*/` came from the builder seat, and every stage passed review and a release gate before it was sealed and tagged (`stage-1` … `stage-4`).

## Results

| | |
|---|---|
| **Stages** | 4 of 4. On the event harness (`--all --mode isolated`), each of `stage-1/` to `stage-4/` claims its stage |
| **Live check** | `runway.com` came back `ready` in 221 s, used 66 of 80 research units and filled all 8 fields (`dossier-runway.com.json`) |
| **Research economy** | 31–66 units per build against the 80 cap; billed spend matched the provider's log on every gated run |
| **Model spend** | About $49 for the room (Band usage, list-price estimate) |
| **Teamwork** | 152 direct seat-to-seat handoffs; review changed the code more than once |

## The factory

Every piece of work goes **ledger → build → review → release gate → seal**. Each step has exactly one owner.

| Seat | Model | Job |
|---|---|---|
| Dispatcher (lead) | claude-sonnet-5-5 | Splits stages into items, routes work, seals stages |
| Spec-lawyer | claude-sonnet-5-5 | Turns the spec into numbered clauses and rulings, and keeps a clause → test → commit trace |
| Builder | claude-sonnet-5-5 | The only seat that writes code; tests first, one commit per item naming its clauses |
| Reviewer | claude-sonnet-5-5 | Checks the code itself with its own reference checks and fault runs, not the builder's report |
| Release-engineer | claude-haiku-5-5 | Clean-clone Docker gate, regression against sealed stages, kill/restart |
| Resource-auditor | claude-haiku-5-5 | Research units, wall time, memory |
| Steward | claude-sonnet-5-5 | Owns the factory's shared memory (see below) |

`FACTORY.md` explains how to set it up, the design choices, costs, failures and fixes. The seven generic mandates are in `mandates/`.

## Memory-aware agents: the Steward and Cognee

What sets the factory apart is a seat whose only job is **institutional memory**. The steward runs on a local [Cognee](https://github.com/topoteretes/cognee) knowledge graph that every seat can reach over MCP.

1. **Every seat sends lessons.** Each mandate ends with "send steward lessons": rulings, review findings, fixes and measurements.
2. **Lessons carry their source.** Every lesson names its source item and git revision, for example *"fixed by per-URL extract accounting (a6e37a9)"*. The steward stores lessons only, never spec text from a later stage, so the stage-order rule holds.
3. **Phase briefs.** At the start of each stage, every seat gets a brief of at most 15 lines. Briefs are advisory: "spec and review win".
4. **Self-correction.** When the auditor's measurements contradicted a brief, the steward corrected it within minutes (49–55 → 49–66 units per build).

In this run the steward kept about 45 lessons and sent 3 phase briefs and 2 corrections. For example, the phase-4 brief said *"the stage-4 gate must seed the change feed BEFORE the docker kill"*, and the stage-4 gate did exactly that.

![Memory-aware pipeline](docs/cognee/1-memory-aware-pipeline.png)
![Real phase-4 brief and self-correction from the room](docs/cognee/2-steward-phase4-brief.png)
![Local Cognee MCP server](docs/cognee/3-cognee-local-server.png)

**Honest note:** the Cognee container was started with `--rm`, so a Docker restart on day 1 deleted it. The steward kept the same lessons as room messages (all in `room.json`) and only reported the outage at the end. For the next run we use `--restart unless-stopped`, check memory health at dispatch, and alert immediately if memory is down.

## A bad result the factory caught

Stage 2, Nov 21, 21:52–22:06 PT, with no human involved:
1. **Reviewer rejected** S2-B. When the provider rate-limited part of a batch, the service charged for those pages and dropped the ones that did answer: 49 units where the correct figure was 47.
2. **Builder** pushed a test-only commit. **Dispatcher** pushed back: *"daa8970 is test-only; it does not fix the reviewer's S2-B defect."*
3. **Builder** fixed the per-URL accounting and added tests that reproduce the bug (`de711f2`, `a6e37a9`).
4. **Reviewer approved** the final revision, and the dispatcher sent it to the gate.

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | The factory: seats, how to stand it up, design choices, costs, how it catches bad work, what failed |
| `mandates/` | One generic mandate per seat, named after the seat, each starting with its harness, model and effort |
| `room.json` | Full-session download of the Band room `dossier-final-v5` |
| `dossier-runway.com.json` | `GET /dossiers/runway.com` from `stage-4/`, built against the live web with Nimble |
| `stage-1/` … `stage-4/` | One complete, buildable service per stage, each with its own `Dockerfile` and `RUN.md`. Each stage started as a verbatim copy of the sealed previous one |
| `ledger/` | The spec-lawyer's requirement ledgers, rulings and trace matrices |
| `docs/cognee/` | Memory-aware agent screenshots |
| `docs/deck-content.md` | Our presentation content |

## Run a stage

Each `stage-N/RUN.md` holds the build and run command, run from inside that folder. For example:

```sh
cd stage-4
docker build -t dossier-stage4 . && \
docker run -d --name dossier -p 8080:8080 -e PORT=8080 -e NIMBLE_API_KEY=... dossier-stage4
```

Then open http://localhost:8080 for the UI, or use the API.

## Honest account

- **Not perfectly dark.** Besides the dispatch, we resumed seats after they hit the shared 5-hour usage limit and told the room to close once stage 4 passed its gate. No code, hints or approvals came from a human.
- **Live web exercised once.** Every gate ran against the event's mock web; the only live build is `runway.com`. Its headcount (`1-10`) looks too low, and the file is saved verbatim as the rules require.
- **What we'd change next:**
  - a watchdog that re-pings a seat stalled after a limit reset;
  - separate accounts for the builder and reviewer;
  - a memory health check at dispatch.
