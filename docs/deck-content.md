# Deck content: Lights Out, a Band AI Factory (Dossier track)

Instructions for the deck builder: 11 slides. Team name: **Lights Out**. Use the three PNGs in `docs/cognee/` of the repo on the memory slide., clean and technical, one idea per slide, numbers large. Speaker notes are under each slide.

---

## Slide 1: Title
**Lights Out**: a dark software factory on Band
A seven-seat Claude Code software factory that built Dossier, all four stages
BAND Dark Factory Buildathon, San Francisco · Team Lights Out
Repo: github.com/bhavyameghnani/Band-AI-Factory

Notes: We didn't hand-write the service. We built a factory of AI seats in Band Desktop and gave it the job.

---

## Slide 2: The result
- **4 of 4 stages** reached. Each of `stage-1/` to `stage-4/` claims its stage on the event harness (isolated mode, no internet).
- **Live check:** `runway.com` came back `ready` in 221 s, using 66 of 80 research units, with all 8 fields filled.
- **About $49 of model spend** for the whole room (list-price estimate).
- **0 lines** of service code written by a human.

Notes: Stage 1 is a company-research API. Stage 2 adds a browser UI. Stage 3 adds history and a change feed. Stage 4 adds independent origins, batches under a shared budget, and resilience to provider failures.

---

## Slide 3: The factory: seven seats, one pipeline
Every piece of work goes **ledger → build → review → release gate → seal**. Each step has exactly one owner.

| Seat | Model | Job |
|---|---|---|
| Dispatcher (lead) | Sonnet 5.5 | Splits stages into items, routes work, seals stages |
| Spec-lawyer | Sonnet 5.5 | Turns the spec into numbered clauses and rulings |
| Builder | Sonnet 5.5 | The only seat that writes code; tests first |
| Reviewer | Sonnet 5.5 | Checks the code itself, not the builder's report |
| Release-engineer | Haiku 5.5 | Clean-clone Docker gate, regression, kill/restart |
| Resource-auditor | Haiku 5.5 | Research units, time, memory |
| Steward | Sonnet 5.5 | Owns the factory's memory (Cognee): lessons in, phase briefs out |

Notes: Cheap Haiku seats run the scripted, repeatable jobs. Sonnet does the judgement work.

---

## Slide 4: Design choices that mattered
- **A ledger before code:** 74 clauses for stage 1 and 48 rulings across the run. Every commit names the clauses it covers, so the work is checked against the spec, not the visible tests.
- **The reviewer checks the code, not the report.** It builds its own reference checks and fault-injection runs.
- **Each stage starts as a verbatim copy of the sealed previous one.** The gate diffs earlier stages against their tags on every run, so nothing breaks quietly.
- **A fixed handoff format:** item, clauses, revision, commands, result, next owner, time.
- **A two-rejection limit**, after which the item goes back to the dispatcher instead of looping.

---

## Slide 5: A bad result it caught (the hero slide)
**Stage 2, 21:52 to 22:06 PT, 14 minutes, no human involved**
1. **Reviewer REJECTED** item S2-B. When a provider rate-limited part of a batch (HTTP 429), the service still charged for those pages and dropped the ones that did answer. That came to 49 units where the correct figure was 47.
2. **Builder** pushed a test-only commit. **Dispatcher** pushed back: "this does not fix the defect."
3. **Builder** fixed the per-URL accounting (refund the 429s, keep the answered pages, retry only what failed) and added tests that reproduce the bug.
4. **Reviewer APPROVED** the final revision, and the **dispatcher** sent it to the gate.

Notes: This is the factory working as designed. Review changed the code, and the lead refused a fake fix.

---

## Slide 6: Memory-aware agents: our unique twist
**A dedicated Steward seat owns the factory's memory, a local Cognee knowledge graph exposed to every seat over MCP.**
1. **Every seat sends lessons.** Each generic mandate ends with "send steward lessons": the spec-lawyer's rulings, the reviewer's findings, the builder's fixes, the auditor's measurements.
2. **The steward remembers with provenance.** Every lesson carries its source item and git revision (e.g. "fixed by per-URL extract accounting (a6e37a9)"). It stores lessons only, never spec text from later stages, so the stage-order rule holds.
3. **Phase briefs.** At the start of each stage, every seat gets a brief of at most 15 lines. It's advisory: "spec and review win".
4. **Self-correcting.** When the auditor measured more than the brief claimed, the steward corrected itself within 4 minutes (49–55 → 49–66 units, "headroom ~14, not ~25").

**In this run:** 3 phase briefs, 2 corrections, about 45 lessons. Example: the phase-4 brief said "the stage-4 gate must seed the change feed BEFORE the docker kill". The stage-4 gate did exactly that.

**Honest note:** the Cognee container was started with `--rm` and was deleted when Docker restarted on day 1. The steward carried on with the same lessons as room messages and only told the room at the end. Fix for the next run: `--restart unless-stopped`, a memory health check at dispatch, and an immediate alert if memory is down.

Visuals: `docs/cognee/1-memory-aware-pipeline.png` (flow), `2-steward-phase4-brief.png` (real brief + self-correction), `3-cognee-local-server.png` (local server + tools).

Notes: Most multi-agent setups lose everything between phases. Ours has a seat whose only job is institutional memory, with citations, a size budget and a correction loop. That's the part another team can reuse on any problem.

---

## Slide 7: Research economy
- **Nimble only, cheapest correct plan:** 1 lite search, 1 research run, a few extra lite searches, then extract only the pages that get cited.
- **31–66 units per build** against the 80 cap. Billed spend matched the provider's log on every gated run.
- No deep or fast search, no rendering, no second provider.
- Stage-4 batches: up to 50 builds at once under one shared budget, with atomic reservations.

---

## Slide 8: Cost and time
- **Model spend:** about **$49** for the room. Builder $21, reviewer $14, dispatcher $7, the other four under $3 each.
- **Active build time** (from commits):
  - stage 1: 11 min for the full service;
  - stage 2: about 18 min;
  - stage 3: about 8 min after its ledger;
  - stage 4: about 30 min.
- **Messages:** 152 direct seat-to-seat handoffs (builder 36, dispatcher 34, spec-lawyer 28, auditor 20, reviewer 17, release-engineer 9, steward 7).
- **Wall clock:** about 150 hours in the room. Almost all of it is waiting: seats hit the shared usage limit and sat idle until resumed.

---

## Slide 9: What failed (and how we fixed it)
- **Attempts 1–3 died in the first minutes.** Messages between seats weren't being delivered: one was denied by the permission classifier, one used plain `@handle` text Band doesn't deliver, one used a blocked `--body-file` path.
  Fix: allow rules for the band messaging commands, and message bodies passed inline.
- **Usage-limit stalls:** all seats share one account, and the builder and reviewer hit the 5-hour limit mid-task. Nothing wakes a seat after the reset.
- **Memory outage was silent:** a Docker restart deleted the `--rm` Cognee container. The steward fell back to room notes and only said so at the end.
- **The gate's own bug:** the release-engineer's kill-during-batch check compared in the wrong direction. It fixed the check, not the product, and re-ran it.

---

## Slide 10: Honest account and what's next
- The run wasn't perfectly dark. Besides the dispatch, the owner resumed seats after usage-limit stops and told the room to close. No code, hints or approvals came from a human.
- **Next:**
  - a watchdog that re-pings a stalled seat after a limit reset;
  - separate accounts for the builder and reviewer;
  - a health check of shared memory at dispatch;
  - the reviewer reviewing the gate scripts once before the first gate.

---

## Slide 11: Thank you
**Team Lights Out**: github.com/bhavyameghnani/Band-AI-Factory
`FACTORY.md` explains how to stand the factory up. `mandates/` holds the seven generic seat mandates. `room.json` has the full room log.
