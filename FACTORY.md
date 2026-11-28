# FACTORY: Lights Out

A seven-seat software factory in Band Desktop. Every seat runs Claude Code. Each piece of work goes through the same five steps: **ledger → build → review → release gate → seal**. Each step has exactly one owner, and nothing skips a step.

## Seats

| Seat | Model / effort | Owns | Never does |
|---|---|---|---|
| dispatcher (lead) | claude-sonnet-5-5 / medium | Takes the dispatch, splits a stage into items, routes handoffs, decides when a stage is sealed, writes the closing report | Writes deliverable code |
| spec-lawyer | claude-sonnet-5-5 / medium | Turns the spec into a numbered ledger of clauses, writes rulings on ambiguities and records the costs and limits the spec states; keeps a clause → test → commit trace matrix | Writes implementation code |
| builder | claude-sonnet-5-5 / medium | The only seat that writes service code; one item at a time, tests first, one commit per item that names its ledger clauses | Approves its own work |
| reviewer | claude-sonnet-5-5 / medium | Checks the committed revision on its own (not the builder's report): writes its own checks against reference data, probes faults and runs real-browser UI checks | Writes deliverable code |
| release-engineer | claude-haiku-5-5 / high | Runs the gate from a clean clone: no-cache Docker build, earlier stages unchanged against their tags, full suite plus the earlier-stage regression, concurrency, kill/restart, resource snapshot | Writes feature code |
| resource-auditor | claude-haiku-5-5 / high | Measures research units per build, wall time, memory and CPU, and flags cost regressions | Edits code |
| steward | claude-sonnet-5-5 / medium | Keeps shared memory: collects short lessons from other seats and feeds the relevant ones back at the start of each phase. Meant to use Cognee MCP; in this run it never stored anything there (see *What failed*), so it kept about 45 lessons as room notes | Approves work |

The mandates are in `mandates/`, one per seat, named after the seat. They describe how the factory works and contain nothing specific to this problem.

## Standing it up

1. In Band Desktop, create seven agents named exactly as above. For each one, paste its mandate into **Instructions**, choose Claude Code and the model and effort from its header, and set the working directory to the result repository.
2. Allow Band messaging commands in `~/.claude/settings.json`: `Bash(band send:*)`, `Bash(band reply:*)`, `Bash(band ack:*)`, `Bash(band inbox:*)`. Without these, Auto mode's permission classifier blocks seat-to-seat messages (see *What failed*).
3. Optional: start Cognee locally so the steward has shared memory, and add it as a user-scope MCP server at `http://localhost:8765/mcp`. Start it with `docker run -d --restart unless-stopped --name cognee -e TRANSPORT_MODE=http --env-file ~/.cognee.env -p 8765:8000 cognee/cognee-mcp:main`, with the env file holding `LLM_API_KEY`. Don't use `--rm`: a Docker restart would delete the container. Start the seats after Cognee is healthy. With Cognee down, the steward carries on without memory.
4. Create one room with all seven seats and send the dispatcher the stage dispatch. The dispatch states the goal and the acceptance bar (reviewer approval plus a passing gate on the same revision), and explains how seats message each other.

## Memory-aware agents

The steward is the factory's institutional memory. Every mandate ends with "send steward lessons". The steward stores each lesson with its source item and git revision, sends each stage a brief of at most 15 lines (advisory: spec and review win), and corrects a brief when measured data contradicts it. The backing store is a local Cognee knowledge graph exposed to all seats over MCP. In this run Cognee was lost on day 1 (see *What failed*), so the same lessons travelled as room messages. Screenshots and a real brief are in `docs/cognee/`.

## Design choices and why

- **A ledger before code.** The spec-lawyer numbers every clause (stage 1: L01–L74; stage 4: M4-00..M4-63) and records conservative rulings (R01–R48) on ambiguities. Every commit names the clauses it covers, so review and gate check against the spec, not against the visible tests.
- **The reviewer checks code, not reports.** The reviewer builds its own reference checks, such as an independent oracle over the sample corpus and fault-injection runs, so the builder can't approve its own work by writing a confident report.
- **A separate, cheap release gate.** Haiku runs a scripted, repeatable gate from a clean clone. It catches environment problems the author's machine hides, such as a nested `.git`, files that are tracked but ignored, or an earlier stage folder drifting from its tag.
- **Each stage starts from a copy of the sealed one.** Stage N+1 starts as a commit that copies the sealed stage N verbatim. The gate then diffs stage 1..N against their tags on every run, so later work can't quietly change an earlier folder.
- **A regression gate across stages.** From stage 3 on, the stage-1 API tests are carried along as a regression file and must stay green.
- **Fixed handoff format.** Every handoff names the item ID, ledger clauses, committed revision, commands run, result, next owner and elapsed time. A message must never hand off with a bare reference.
- **Two-rejection limit.** An item rejected twice goes back to the dispatcher to re-scope instead of looping.
- **Cheap models where judgement matters less.** Gate and audit run on Haiku. Build, review and the ledger use Sonnet.

## Research economy

The plan the spec-lawyer recorded and the auditor checked is Nimble only and the cheapest correct option: one lite domain search (1 unit), one research run for all fields (25), a couple of extra lite searches (1 each), and a Nimble extract of every cited URL (1 each), stopping before 80. Deep and fast search, Tavily and render are off by default.

Measured on the sample corpus: **31–66 units per build** against the 80 cap (stage 1 about 36; stage 4 used 49–66 across all 12 companies). `spent_units` equalled the mock provider's billed cost on every gated run. The stage-4 audit found a median build time of 0.36 s (max 0.95 s) on the mock, with 218 MiB peak memory against the 3 GiB limit.

What the audit found but nobody fixed: retries of extracts that returned 500 cost 0 units but still add calls (28 in the stage-4 fault runs).

## Time and model spend

- **Model spend for the submitted room** (Band `usage rooms`, list-price estimate, not a bill): **about $49.09, 353 M tokens**. By seat: builder $21.21, reviewer $13.59, dispatcher $6.98, spec-lawyer $3.07, release-engineer $2.05, steward $1.75, resource-auditor $0.45. The builder and reviewer are about 70% of the cost.
- **Active build time from commits:**
  - stage 1: the skeleton was up 2 min after the ledger and the full service 11 min after it, plus a later deadline fix;
  - stage 2: about 18 min from baseline to the final commit;
  - stage 3: about 8 min of committed work after the ledger;
  - stage 4: about 22 min for A, B and D, and about 6 min for C, E and F after the resume.
- **Wall-clock delivery** for the room (first to last seat message) runs over several days, because of pauses. The seats hit the shared Claude 5-hour usage limit several times and stayed idle until resumed (see below). Most of the delivery time is waiting, not work.

## How the factory catches a bad result

Examples from this run:
- **Reviewer caught a spend-accounting defect** in stage 2: requests rejected with 429 were billed, giving 49 units where the correct figure was 47. The builder added tests that reproduce it and fixed the per-URL accounting (`de711f2`).
- **Reviewer caught flaky test isolation** in stage 4: the mock wasn't quiesced after delay and kill tests, ports were shared, and UI waits weren't null-safe. Fixed in `b0a7fe2`, then the full suite passed three times in a row.
- **Gate caught its own wrong assertion** in stage 4. The kill-during-batch spend check compared units in the wrong direction. The release-engineer corrected the script without changing product code and re-ran it on the same revision, and the stage passed.
- **Gate flags unreviewed commits.** In stage 1 a deadline fix (`3225243`) landed after the reviewer's approval. The gate report marked it "unreviewed, not gated" instead of passing it silently, and it was gated separately before stage 2 started from it.

## What failed, and what it cost

- **Attempt 1:** seat-to-seat `band send` calls were denied by Auto mode's permission classifier. The builder's handoff never reached the reviewer, and the run was dead after 20 minutes.
- **Attempt 2:** the dispatch said "@mention the literal handle". Plain `@handle` text isn't delivered, so no seat got phase 1.
- **Attempt 3:** the dispatch said shell messaging was denied, which removed the only path that worked.
- **Root cause:** Band launches seats with a deny list that includes `band ... --body-file /*`. Inline bodies work. Fix: allow rules for the `band` messaging commands, plus a dispatch that says to pass message bodies inline and split long handoffs.
- **Shared memory never used:** Cognee was up for the first 8 hours of the room, and every seat had its tools, but the steward never called them. At 18:09 PT on day 1, Docker Desktop stopped (the release-engineer found the daemon down and restarted it). The Cognee container had been started with `--rm`, so it was deleted and nothing brought it back. Claude Code then dropped the Cognee tools from every seat, and the steward fell back to room notes. It only told the room at the end. Fix: run Cognee with `--restart unless-stopped`, check it at dispatch, and have the steward report a memory outage immediately.
- **Usage-limit stalls:** all seats share one Claude account. The builder and reviewer hit the 5-hour limit mid-task twice. Nothing in Band wakes a seat after the reset, so the room sat idle for hours.

## Human input in the submitted room (honest account)

This was not a perfectly dark run. Besides the dispatch, the owner:
- posted in the room during stage 1;
- resumed the builder and reviewer after usage-limit stops and pauses;
- told the room to close once stage 4 passed its gate.

The owner gave no code, debugging hints or approvals. Every line under `stage-*/` was written by the builder seat and committed from the room.

## Known limits

- The service ran live once: the `runway.com` build in `dossier-runway.com.json` (stage 4, Nimble only). It came back `ready` in 221 s, spent 66 of 80 units, and filled all eight fields. Every gate and the official harness run used the mock web. A first live attempt failed because the old Nimble key had been revoked (401, 0 units spent).
- That live build returned a headcount of `1-10` for runway.com, which looks too low. The value comes from what the cited page served, and the file is saved verbatim as the rules require.
- In stage 4, investors are API only, with no UI block.
- The spend journal survives a process kill, but not necessarily a power loss.
- After importing an export taken mid-batch, a batch's spend can exceed the sum of its dossiers. The spec is silent on this, and the batch stays within budget.

## What we would change

- Health-check the shared-memory server at dispatch and have the steward report at once if it's down. In this run the steward only told the room at the end that Cognee had been unreachable.

- Add a watchdog seat, or an external timer, that notices a stalled room after a usage-limit reset and re-pings the last owner.
- Use separate accounts, or a mix of models, for the builder and reviewer so they don't exhaust one shared limit.
- Have the release gate's scripts reviewed once by the reviewer before the first gate, so assertion mistakes are caught before they cost a re-run.
