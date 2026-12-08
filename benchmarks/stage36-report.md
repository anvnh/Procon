# HEXUDON Stage 3.6 engineering report

## Executive summary

The starting HEAD was `7352fca556f082dace292bd9d0ed00624be1c35e`. The frozen build passed 87 tests and reproduced **32 / 313 / 389**. The Stage 3.6 build passed **114 tests** and reproduced all ten archived action matrices and the same score. The baseline bundle, independent checkout and frozen binary remain available. The checkpoint index records the Stage 3.6 commit, bundle and binary hashes. [Checkpoint index](../runtime/replays/stage36/checkpoint/index.json) · [Baseline replay](../runtime/replays/stage36/baseline/matrix-A-1.json) · [Stage 3.6 practice replay](../runtime/replays/stage36/final-practice/matrix-A-1.json)

**Verdict.** The solver is ready for the organizer's technical check. All 53 synthetic days passed request-schema validation, the C++ simulator and a separate Python replay. The open competition qualification items are the LAN and clock measurements, an authorized Active role and action round trip, and confirmation of Active response fields and simulator timing against a resolved server day. [Benchmark records](stage36-results.json) · [Technical-check checklist](stage36-technical-check.md)

| Confirmed defect or failure path | Stage 3.6 correction |
|---|---|
| Official configuration could omit `players` and silently forecast one team. The optional traffic guide also used an unscaled threshold as raw occupancy when history was absent. | Require the runtime count and thresholds for official boards. Use the same raw carry estimate and normalized threshold comparisons in forecasting and the traffic guide. |
| A rejected seed or lookahead simulation could abort the search and discard the valid incumbent. | Skip rejected layouts and retain the best validated plan. Validate the outbound matrix again against the current-day simulation before dispatch. |
| A sufficiently large runtime fuel limit could overflow a 32-bit role tie-break or per-patrol cumulative refueling total. | Widen both totals and remove an unused sum from the simulator score. |
| The countdown started at response receipt, and the child process and fresh dispatch calls could overrun the observed window. | Charge response transit against the window. Bound active subprocesses and dispatch requests by the observed deadline, and recompute the final window before POST. |
| An empty JSON object could count as a successful acknowledgement. An invalid JSON body labelled `application/json` could reach the same success path. | Require affirmative acknowledgement, check an action acknowledgement's day when present, and retain pending state on ambiguous replies. |
| Two local runners could race through the same checkpoint. Reconciliation could use another submission's route for local occupancy reporting. | Lock the checkpoint while running. Use a reconciled report's occupancy only when history verifies its action matrix. Reconcile a pending final-day write on a finished restart when server evidence is available. |

## Official configuration compatibility

Scores are match-wide distinct types, cumulative daily distinct types and total servings. Daily coverage uses `distinct brands × days` as its ceiling. The separate serving ceiling sums `min(spot stock, patrol count)` over all spots and days. These are theoretical ceilings, independent of reachability, travel time and fuel. The fourth official tiebreak is the lower cumulative response time of each day's last valid answer. Offline scores leave that component null and report wall time separately. [Competition rules](../Procon%202026.pdf) · [Machine-readable scores](stage36-results.json)

| Configuration | Supported | Validated | Score | Maximum daily runtime | Issues |
|---|---|---|---|---:|---|
| Easy V1–V2 | Yes | 6/6 synthetic days, 4 teams | **16 / 96 / 435** · 96/96, 100% | 5.032 s | Screenshot stock and brand count used. Several searches reached the cutoff. |
| Medium V1–V2 | Yes | 7/7 synthetic days per variant, 6 teams | **20 / 127 / 167** · 127/140, 90.71% | 0.747 s | Live-sheet variant scored **16 / 107 / 153** · 107/112, 95.54%, at 0.627 s maximum. |
| Hard V1–V2 | Yes | 8/8 synthetic days, 8 teams | **24 / 192 / 427** · 192/192, 100% | 2.416 s | Shared traffic differed from the forecast on 42 road-cell days. |
| Very Hard V1–V2 | Yes | 10/10 synthetic days, 10 teams | **32 / 310 / 549** · 310/320, 96.88% | 4.622 s | The shorter days limited daily coverage. |
| Medium V3 | Yes | 7/7 synthetic days, 1 team | **18 / 126 / 318** · 126/126, 100% | 1.254 s | The exact next-road replay agreed with the forecast throughout. |
| Hard V3 | Yes | 8/8 synthetic days, 10 teams | **26 / 208 / 854** · 208/208, 100% | 5.013 s | Six of eight ALNS phases reached the deadline. |

The organizer's Schedule tab lists Round 1 as six groups of four teams playing four matches, the repechage as two groups of six playing three matches, Round 2 as two groups of eight playing four matches and the final as one group of ten playing four matches. The fixture team counts exercise those group sizes and ordinary single-team practice. The association between a synthetic board and a team count is a test choice. [Organizer schedule](https://docs.google.com/spreadsheets/d/1dBbp9bCWN5Jb6Bozx9a8xEeX4a39cBn77PfKXwgJn5o/edit?gid=43450219) · [Organizer game configurations](https://docs.google.com/spreadsheets/d/1dBbp9bCWN5Jb6Bozx9a8xEeX4a39cBn77PfKXwgJn5o/edit?gid=1751705082)

- The live sheet leaves the Easy brand and stock cells blank. The Easy fixture uses the supplied screenshot's 16 brands and stock 4. The two Medium V1–V2 fixtures cover screenshot 20/5 and live sheet 16/4. The screenshot's stock 5 with four agents exceeds the PDF's stated stock range of 1 through agents per team. The runtime model uses the server's per-spot stock and caps servings by eligible patrols.
- Fuel limits are described as “recommended” in the organizer sheet. The synthetic capacities 33, 43, 52, 67, 112 and 193 and their traffic thresholds are test values. The six categories exercise 20, 24, 26 and 32-cell sides, 4/5/7 agents, 6/7/8/10 days, stock 4/5/7, both endpoints of the recommended daily step range, mixed step schedules, all four terrain types and peripheral spots.
- The repository's 8 × 8 two-day fixture tests API wiring. Its two-day schedule and null `endsAt` differ from the PDF's 4–10-day match and the Formats document's numeric UNIX deadline. Captured play responses carry numeric deadlines. The runner uses the actual countdown or timestamp for Active and the server step schedule for planning. [API integration notes](../API_CHECKLIST.md) · [Practice fixture](../tests/fixtures/official_day.json) · [Formats linked in the slides](https://drive.google.com/file/d/1Oc6RyIBX3oQa6RGeZ4MNDN4tKeOL6t1V/view)

### Generalization and duplicate brands

The board bitset has 1,024 entries, matching the maximum 32 × 32 board. The recovery mask encodes up to 12 mandatory cells and two optional contact cells using a separate bound. Routes, spot visits, brand coverage, stock, agent schedules and daily step budgets use input-sized structures. The route cache is local to the current grid and path cost model. The tanker schedule aggregates contact from all tankers. The three/four role candidate limits and six-patrol sweep limit bound search effort. Absolute fuel cutoffs in the greedy heuristic can affect quality on low-capacity maps. [Model](../cpp/src/model.hpp) · [Planner](../cpp/src/planner.hpp) · [Joint route model](../cpp/src/alns_routes.hpp) · [Recovery](../cpp/src/traffic_recovery.hpp)

Stock is keyed by spot and coverage is keyed by brand. Tests cover repeated visits by one patrol, crowded stock with multiple patrols, duplicate-brand visits at different spots, known global brands, daily resets, aggregate match scoring, and recovery through a reachable alternative to a remote spot with the same brand. ALNS checkpoint scores and terminal states matched exact simulation on the duplicate-brand fixture. The full synthetic suite recorded zero ALNS simulator rejections. The search can finish with all daily brands covered while some spots remain unvisited. [Generalization regressions](../tests/test_stage36.py)

## Multiplayer audit

For each road, let `P` be the participating-team count. Exact classification uses the sum of agent-steps across all teams over the preceding two days, divided by `P`. With integer thresholds this is equivalent to comparing raw occupancy against `busyThreshold × P` and `jammedThreshold × P`. Equality starts the higher condition. Day 1 is smooth. Day 2 uses only Day 1. From Day 3 forward the oldest day expires as the new day is added. All teams receive the same conditions for the entire day. [Road rules](../Procon%202026.pdf)

The simulator counts one occupancy step per agent at its cell during each step. A move occupies the origin until arrival, including all four steps when departing a jammed road. Waiting and an idle tanker count as occupancy. A refill changes fuel and adds zero occupancy steps of its own. An arrival on the last step contributes zero dwell at the destination that day. Fuel is reserved at departure. The simulator applies same-team contact after the step's arrivals and preserves the committed fuel during an unfinished move. Practice and local exact traces support these mechanics. Active timing for same-step contact, day-start spot collection and eligibility of other teams' tankers remain technical-check questions. [Simulator](../cpp/src/simulator.hpp) · [Independent trace](traffic_diagnostics.py)

The offline shared-traffic oracle uses known own-team occupancy plus scripted opponent occupancy. Each scripted opponent team sends one patrol from a plain to an adjacent road on Day 1, then waits there. The oracle computes the next `traffics` using exact normalized aggregate occupancy and feeds it through the official adapter. This establishes current-day legality and traffic accounting under known inputs. The synthetic scores establish no ranking or expected scores against human teams. [Benchmark driver](stage36.py)

### Production forecasting

For a road observed as smooth, congested or jammed, `lower` is 0, the busy threshold or the jam threshold, respectively. `recent` and `older` are the own-team occupancies known for the preceding two days. The forecast estimates `unobserved = max(0, lower × P − recent − older)`. On Day 1 the carry is zero. With known single-team history the carry is `recent`. With missing single-team recent history, it uses `unobserved`. For multiple teams the estimate is `recent + unobserved` on Day 2 and `recent + ceil(unobserved / 2)` after Day 2. The projected next road class uses this carry plus this candidate's own occupancy. Future opponent occupancy is unknown and contributes no explicit new volume in this predictor.

The predictor affects successor layouts and ALNS/recovery finalist rankings. Terminal readiness also uses projected roads for patrol reach and tanker arrival time, which can overestimate fuel availability after an unexpectedly jammed departure. The role planner's two-day simulation uses the same projection. Each actual day uses the fresh daily API's road data. Across the 53-day suite the scripted multiplayer replays produced 248 next-road cell/day differences across 40 multiplayer transitions. The eight-team Hard fixture retained full coverage despite 42 road differences. The Very Hard forecast missed next-day daily types by 0.44 on average in its nine comparisons. The single-team Medium V3 run had zero differences over six transitions. [Traffic evidence](stage36-results.json) · [Lookahead](../cpp/src/lookahead.hpp) · [Readiness and refinement](../cpp/src/traffic.hpp)

### Opponent information

The slide-linked Formats PDF specifies `others:[{id, agents:[{kind,pos,fuel}]}]`. The checked-in practice fixture has `others:[]`. Three local capture sets contained 26 nonempty daily responses, with runtime `players` values of 58, 59 and 61. All 1,516 opponent entries had `id` and `agents`. All 6,604 opponent agent entries had `kind` and `pos`, and omitted `fuel`. Those captures had `others.length + 1 == players`. Their mode flags were absent. [Formats document](https://drive.google.com/file/d/1Oc6RyIBX3oQa6RGeZ4MNDN4tKeOL6t1V/view) · [Aggregate capture evidence](stage36-results.json)

| Information | Availability | Evidence |
|---|---|---|
| Opponent team IDs | Confirmed available | `others[].id` in the Formats document and captures. |
| Opponent positions and roles | Confirmed available | `others[].agents[].pos` and `kind` in the same sources. |
| Opponent fuel | Conditionally available | Formats documents daily fuel. Captured `/day` omitted it for opponents. Archived finished `/state` agent records had a `fuel` field with numeric or null values. Active in-progress visibility is unverified. |
| Opponent scores | Conditionally available | Archived `/state` and `/result` contain aggregate and ranking fields. In-progress Active visibility requires confirmation. |
| Historical actions | Unverified | The archived OpenAPI labels `/actions` history and `/replay` as training/audit endpoints. Team access to opponents' historical answers in Active is unverified. |
| Historical traffic | Conditionally available | Authorized daily snapshots can record past categorical conditions. A server-provided historical series is unverified. |
| Raw occupancy | Confirmed unavailable in the documented `/day` format | `traffics` exposes `pos` and `status`. No authorized Active raw occupancy surface was established. |

Production planning still uses own agents, server-confirmed own scores and shared road conditions. The read-only diagnostic records opponent field names and counts without copying their identifiers or action data. [Diagnostic](stage36_diagnostic.py)

## Runtime and active execution

- **Selection and planning windows.** `budget = min(configured seconds, remaining − margin)`. The runner prefers `/state`'s relative countdown and charges time from the start of that request. Absolute UNIX `endsAt` is the daily fallback, using an HTTP `Date` sample with conservative whole-second rounding or the local wall clock. The shared C++ deadline still covers seed search, ALNS and recovery. Active child-process timeout allows up to 0.25 s for exit and serialization, bounded by the observed server deadline. The 30/45/60 daily and 30/45/90/120 role windows work with the same contract in mocks. [Timing implementation](../cpp/src/runtime.hpp) · [Active tests](../tests/test_stage36_runtime.py)
- **Role selection.** Tests cover 4/5/7 agents, hidden and visible boards, low and high fuel, manual lists, and expiry before a forecast finishes. The last-agent tanker fallback for a hidden board remains available. The visible planner keeps a complete assignment even if it cannot finish its first forecast. The route planner handles zero, two and all tankers. Synthetic role selection took 0.112–4.224 seconds including process startup. The Easy fixture chose two tankers in the measured run. [Role planner](../cpp/src/roles.hpp)
- **End-to-end dispatch.** The runner reads server state and configuration, checks team identity and selection phase, validates roles or the exact action matrix, checks the fresh day and submission evidence, checks the deadline again and records the pending write before POST. The final request timeout is capped by remaining time. The default poll interval is three seconds. GET transport errors and HTTP 408/429/500/502/503/504 use up to four bounded backoffs. Initial reads use the configured 15-second socket timeout. Delayed or retried reads can consume a day, and a socket timeout is distinct from an end-to-end HTTP wall-clock bound. [Runner](../hexudon/runner.py) · [Client](../hexudon/api.py)
- **Acknowledgements and restart.** Affirmative replies finalize the checkpoint. Explicit rejection clears pending state. An interrupted or ambiguous write stays pending and is reconciled using own-team server evidence. A day change by itself establishes elapsed time. A locally reconciled report only contributes road history when its matrix is verified. The match-scoped POSIX lock covers cooperating processes sharing the same runtime directory. Other machines and website submissions require operator coordination. Two days of acknowledged own-team occupancy are loaded when the reports and available end-state evidence agree.
- **Fallback.** The internal seed is an exact full-day wait. Optional phases can stop and return the validated incumbent. If a native plan fails or the outbound matrix fails validation, the runner simulates a fresh `[-daySteps]` row per agent before considering dispatch. The Formats document specifies exact row duration and all-day waiting as the server's default on no accepted answer. An unavailable validator, incomplete current state or expired day stops submission. The independent Stage 3.5 checkout remains the operator fallback for a failed build. [Formats document](https://drive.google.com/file/d/1Oc6RyIBX3oQa6RGeZ4MNDN4tKeOL6t1V/view)
- **Mode access.** A practice configuration carrying `no_reset` is refused by the Practice workflow. The archived OpenAPI has separate `/competitive/actions` and `/competitive/state` endpoints. The organizer's trial-play checklist does not name a mode, and three shared archives omitted the mode flags. Confirm the assigned mode and its flags at the check. The supported Active and ordinary Practice workflows use the endpoints named in the technical slides. [Technical slides](../Techinical_Presentation.pptx) · [Organizer checklist](https://docs.google.com/spreadsheets/d/1dBbp9bCWN5Jb6Bozx9a8xEeX4a39cBn77PfKXwgJn5o/edit?gid=391693311)

### Timing evidence

The control and final practice runs took 22.810 s and 17.615 s respectively, with maximum native planning of 3.649 s and 2.468 s. Single-host scheduler variation affected intermediate synthetic servings and elapsed times while the verified practice matrices stayed identical. Nine final synthetic ALNS phases stopped at the deadline and 44 at the finalist cap. The longest synthetic child elapsed time was 5.032 s, including startup and return work. The 1 µs, 15 ms and 200 ms probes returned legal matrices and recorded cutoff or insufficient-time exits. [Deadline probes](../runtime/replays/stage36/deadline-probes.json) · [Replay timings and termination reasons](stage36-results.json)

Prior archived live practice reached 7.242 s for state retrieval, 10.570 s after the solver and 14.585 s from a tick's start to acknowledgement. The runner preserves the adaptive dispatch margin based on up to four recent acknowledgement overheads plus 0.25 s, with the configured margin as a floor. Stage 3.6 validation used offline fixtures and local network mocks. LAN latency, reverse-proxy clock behavior, Active acknowledgement shape, access to history and the effect of official opponent traffic remain measured acceptance gates for the technical check.

## Engineering details and reproduction

- **Native changes.** `bridge.hpp`, `lookahead.hpp`, `main.cpp`, `planner.hpp`, `roles.hpp`, `runtime.hpp`, `simulator.hpp` and `traffic_paths.hpp` contain the adapter, accounting, validation and fallback corrections.
- **Runtime changes.** `hexudon/api.py`, `native_bridge.py`, `runner.py` and `wire.py` contain clock, deadline, validation and checkpoint changes. The `.env` interface and seed-42, 400-base-iteration policy are preserved. Short official step days can still receive the existing 600-iteration cap per worker.
- **Verification.** The focused tests and synthetic fixtures are checked in. Detailed JSON artifacts contain exact matrices, state, scores, phase termination reasons and occupancy. The committed summary contains scores, coverage ceilings, timings, per-day hashes and archive field shapes. Raw opponent captures and credentials are absent from the deliverables. [Fixtures](fixtures/stage36/) · [Tests](../tests/test_stage36.py) · [Runtime tests](../tests/test_stage36_runtime.py) · [Test log](../runtime/replays/stage36/tests.log) · [Detailed synthetic runs](../runtime/replays/stage36/final-synthetic/)
- **Preservation.** The Stage 3.5 Git bundle holds the full history at the reviewed commit. To restore it independently, clone the bundle with `--no-checkout` and check out the recorded SHA in that clone. Use the archived binary or build with `sh cpp/build.sh`. Stage 3.6 is preserved separately in the checkpoint index. [Stage 3.5 bundle](../runtime/replays/stage36/checkpoint/stage35-7352fca.bundle) · [Checkpoint index](../runtime/replays/stage36/checkpoint/index.json)

```sh
sh run.sh --test
python3 -m benchmarks.stability matrix --binary build/hexudon_solver \
  --output runtime/replays/stage36-repeat/practice --repeats 1 --cases A
python3 -m benchmarks.stage36 --output runtime/replays/stage36-repeat/synthetic
```

Use the connection, mode and team values from the organizer. Keep these existing settings for Stage 3.6 and the independent Stage 3.5 fallback.

```dotenv
HEXUDON_SECONDS=5
HEXUDON_TRIALS=6
HEXUDON_SEED=42
HEXUDON_LOOKAHEAD=2
HEXUDON_TERMINAL_HEURISTIC=coverage
HEXUDON_ALNS_ITERATIONS=400
HEXUDON_ALNS_WORKERS=4
HEXUDON_TRAFFIC_PROFILE=recovery
HEXUDON_TIMEOUT=15
HEXUDON_POLL_SECONDS=3
HEXUDON_DEADLINE_MARGIN=2
HEXUDON_RUNTIME_DIR=runtime
```

## Prioritized next steps

1. **Stage 3.7, verify the Active contract and latency.** Run the checklist on the assigned LAN with organizer authorization. Capture sanitized config/state/day shapes and measured windows for selection, the first playable day and a later day. Verify `players`, mode flags, opponent fields, countdowns, action acknowledgements, and own submission history access. Compare fuel, stock and roads against a resolved day. Accept the runtime only after restart and deadline headroom are demonstrated on the shortest assigned window. Use local fault injection for delays and uncertain writes. Adjust polling, history calls or mode support only where the measurements and official contract justify it. [Operator checklist](stage36-technical-check.md)
2. **Stage 3.8, calibrate multiplayer forecasts.** Keep actual roads authoritative. Use permitted opponent positions, roles and observed shared statuses to evaluate bounded uncertainty scenarios for future congestion. Treat optional or missing fuel as unknown. Compare against today's carry estimate using road classification error, next-day collection error, finalist ranking changes, and wall time on fixed states. Keep the same seed and search cap, retain the single-team exact transition, and require exact validation of every submitted route.
3. **Stage 3.9, improve role candidate selection.** Evaluate the full runtime step schedule in the high-fuel no-tanker prefilter, include geographically separated tanker candidates on uneven boards, and compare only completed forecasts of equal depth. Recheck the tiny-budget and hidden-board fallback cases before changing the role policy.
