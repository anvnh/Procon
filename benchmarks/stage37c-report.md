# Stage 3.7C real-world competition replay

The organizer-authorized PROCON 2026 Technical Check replay reproduces **25 match-wide brands, 150 cumulative daily brands, and 582 servings**. The server recorded **fourth place out of 24 teams**. Both simulators agreed on all six submissions and every comparison with available server evidence passed. The archive supports a fixed-state benchmark for evaluating candidate matrices on each of the six recorded starts. [Machine-readable results](stage37c-results.json) · [Sanitized fixture](fixtures/stage37c/technical-check.json)

## Capture and sanitization

The primary source is `procon-env17-runtime.zip`, SHA-256 `a1c88c410cc982676044d4799f4b626447824a4bac8a961aa3ce925974373414`. Inspection covered the directory entry and all 32 JSON members. The sanitizer reads the archive in memory and projects explicitly selected fields. It removes the archive directory name, game and team identifiers, absolute timestamps, display annotations, and unused opponent details. Each opponent's observed kind and position are retained by anonymous roster slot because the existing solver can consume those fields. The slot order preserves the native solver's traversal order across days. The fixture contains one team's matrices and its own result and rank. [Capture projection](stage37c_capture.py)

| Artifacts inspected | Count | Evidence retained |
| --- | ---: | --- |
| `config.json` | 1 | Board, spots and stock, spawn order, step and time schedules, fuel cap, thresholds and participant count |
| `roles.payload.json`, `roles.response.json`, `roles.timing.json` | 3 | Role order, acknowledgement and relative durations |
| `day-*.input.json` | 6 | Own roster in wire order, every road category, anonymous start positions and kinds for the visible roster |
| `day-*.payload.json`, `day-*.response.json` | 12 | Exact official matrices, matching zero-based days and acceptance |
| `day-*.report.json` | 6 | Local outcomes, road stays, fuel and refueling events, ALNS and lookahead telemetry and relative timings |
| `checkpoint.json` | 1 | Roles acknowledged, all six wire days submitted, zero pending submissions or unverified road histories |
| `state.json`, `result.json`, `daily-results.json` | 3 | Finished own agents, remaining stock and roads, own standings and daily brand counts, roster and submission counts |

The config, finished state and standings agree on 24 teams. Nineteen submitted zero days, five submitted at least once, and four submitted every day. Each start still shows all 23 opponent roster slots. The documented normalization uses all 24 teams, giving raw road stay thresholds of 24 for congestion and 48 for a jam. [Sanitized fixture](fixtures/stage37c/technical-check.json) · [Competition rules, pp. 11–14](../Procon%202026.pdf)

## Replay and server verification

Each day starts from the archived `/day` road categories and ordered own agent snapshot. The role submission selects six patrols and one tanker, and the patrol fuel capacity is 86. The config supplies per-team stock, which resets to its maximum each day under the match rules. The archived server replay summary reports all 25 board brands on Day 1, establishing the match-wide brand set for each later start. The original runtime's own rolling occupancy input is reconstructed from earlier acknowledged local reports. The C++ replay uses `simulate_official` on each frozen start. The existing independent Python `trace` rebuilds arrivals, waits, spot visits, fuel and road occupancy from the same official actions. [Competition rules, pp. 11–14](../Procon%202026.pdf) · [C++ simulator](../cpp/src/simulator.hpp) · [Python replay](traffic_diagnostics.py)

| Quantity | Comparison | Outcome |
| --- | --- | --- |
| Actions and scores | Exact matrix round-trip, eight local outcome fields for each day, both engines, six server daily brand counts and final server totals | All agree. Server daily servings are available in aggregate and replay yields 112, 106, 88, 97, 87 and 92. |
| Positions and fuel | Following `/day` starts through Day 5, then the finished `/state` after Day 6 | All 42 terminal positions and 36 patrol fuel values agree. The tanker wire fuel values normalize to the simulator's fuel-free role. |
| Refueling | 47 events and per-patrol received fuel across both engines and the local reports. Server terminal fuel and replayed movement cost imply the same received fuel. | Event details come from local evidence. Server evidence gives the net fuel balance. |
| Road occupancy | Exact own road stay by cell in both engines and local reports. Own stay across the relevant one- or two-day window fits the bounds implied by each server category. | All checks pass. The finished state's 64 categories equal the last playable day's categories. This final snapshot is a second view of Day 6 roads. |
| Stock and rank | Independent Day 6 ending stock versus finished `/state`, and placement in `/result` | All 32 stock values agree. Fourth place is the recorded server placement. |

The archive preserves server-confirmed daily brand counts, aggregate servings, terminal agent states, and traffic categories. It contains local event traces for timed refuels and own occupancy. The category bounds constrain aggregate road occupancy and leave individual opponent actions and exact aggregate road volumes unresolved. For example, Day 6 categories require at least 733 opponent road stay steps across the previous two days after accounting for our replayed stays. The benchmark keeps the server's reported 92-second response-time tiebreaker as recorded metadata. The client measured 90.01 seconds to acknowledgement across the action submissions using its own clock and boundaries. [Benchmark checks](stage37c.py) · [Machine-readable evidence](stage37c-results.json)

## Serving headroom, motion and terminal readiness

With six patrols each able to serve once per spot per day, the stock and visit ceiling is `sum(min(spot stock, 6))`, or **114 per day and 684 overall**. The baseline serves **85.1%** of that ceiling, leaving a theoretical gap of **102 servings** before travel and fuel constraints. Raw daily stock totals 119, with five extra portions above the six-visitor cap. The raw stock left after all six days sums to 132. [Per-spot and per-agent metrics](stage37c-results.json)

| Day | Steps | Brands | Served / ceiling | Uncollected | Patrol fuel spent / received | Refuels | Wait steps, patrol / tanker | Slowed-road stay steps | Extra movement steps vs. smooth |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 84 | 25 | 112 / 114 | 2 | 532 / 409 | 9 | 1 / 56 | 0 | 0 |
| 2 | 76 | 25 | 106 / 114 | 8 | 408 / 394 | 8 | 2 / 58 | 82 | 41 |
| 3 | 72 | 25 | 88 / 114 | 26 | 287 / 310 | 7 | 9 / 56 | 144 | 94 |
| 4 | 84 | 25 | 97 / 114 | 17 | 371 / 309 | 7 | 0 / 40 | 158 | 107 |
| 5 | 72 | 25 | 87 / 114 | 27 | 335 / 417 | 14 | 2 / 48 | 168 | 115 |
| 6 | 88 | 25 | 92 / 114 | 22 | 323 / 116 | 2 | 7 / 70 | 258 | 179 |
| Total | 476 | 150 | 582 / 684 | 102 | 2,256 / 1,955 | 47 | 21 / 328 | 810 | 536 |

The submitted routes occupy roads for 1,295 agent-steps, including 286 on congested roads and 524 on jammed roads. All 21 patrol wait steps are trailing waits. The delay column compares the same road departures against smooth-road travel times. [Motion and exposure definitions](stage37c_metrics.py)

| Day | End patrol fuel, minimum / total | Patrols at tanker | Patrols below fuel bound to stationary tanker | Agents ending on roads |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 51 / 393 | 2 | 0 | 0 |
| 2 | 47 / 379 | 0 | 0 | 0 |
| 3 | 58 / 402 | 1 | 0 | 0 |
| 4 | 48 / 340 | 1 | 0 | 0 |
| 5 | 58 / 422 | 1 | 0 | 0 |
| 6 | 2 / 215 | 1 | 3 | 0 |

Every patrol has enough fuel for its first departure from its terminal cell. The tanker fuel bound uses the minimum movement fuel from each terminal position to the tanker's terminal position, with the tanker held stationary. Day 6 is the final day, so its weaker endpoint reserves carry no next-day cost in the recorded match. [Terminal readiness definitions](stage37c_metrics.py)

## ALNS and deadline use

All 48 workers stopped at `iteration_limit`, each at 100,000 iterations, for 4.8 million total iterations. Each day retained 64 entries in each of the score and terminal pools, which can overlap. All six rounds stopped at `forecast_limit`, with 16 exact validations and 16 finalist evaluations each, including Day 6 with depth one. There were zero simulator rejections in the archived finalist passes. Lookahead reached the scheduled horizon on Days 1–5, with layout generation also reaching its configured limits. Traffic refinement recorded `full_coverage` each day. [ALNS limits and telemetry](../cpp/src/alns.hpp) · [Archived search counts](stage37c-results.json)

| Day | Forecast depth | Seed → selected servings | Worker wall s | Finalist phase s | Solver wall s | Solver budget s | Unused budget s | Before POST s |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 4 | 91 → 112 | 7.114 | 7.734 | 20.628 | 26.469 | 5.841 | 8.756 |
| 2 | 4 | 87 → 106 | 6.245 | 7.647 | 19.022 | 26.577 | 7.555 | 10.447 |
| 3 | 4 | 78 → 88 | 5.976 | 7.170 | 17.972 | 26.422 | 8.450 | 11.360 |
| 4 | 3 | 80 → 97 | 6.366 | 4.217 | 14.575 | 26.659 | 12.085 | 14.934 |
| 5 | 2 | 74 → 87 | 5.863 | 1.392 | 9.759 | 26.615 | 16.855 | 19.761 |
| 6 | 1 | 84 → 92 | 5.490 | 0.0005 | 6.193 | 26.472 | 20.279 | 23.112 |

The client spent 88.149 of its 159.214 budgeted solver seconds, leaving 71.065 seconds unused. The unused solver budget is the recorded solver allowance minus its wall time. The remaining time before POST includes the reserved deadline margin and is a separate client measurement. The record shows that the iteration and finalist caps ended search before the solver deadline. The marginal gain from additional search remains open. [Relative runtime telemetry](stage37c-results.json)

## Serving opportunities for later experiments

1. **Route substitutions around under-served stock.** Of the 102 missing servings, 99 are at spots that at least one patrol already visited, and 80 are at spots stocked with six or seven. Screen extra visits using remaining stock and patrol-specific first visits. The route diagnostic found zero free-tail visits and zero refuel-free, fixed-anchor insertion windows that survive shortest-time and minimum-fuel bounds. The latter holds first-visit times and terminal positions fixed and excludes windows that contain a refuel after their start. The evidence favors testing reorderings and exchanges that change the current visit sequence.
2. **Congestion-sensitive route changes.** Days 3, 5 and 6 account for 75 missing servings. They are useful fixed starts for testing whether exchanges between patrol routes or different approach paths retain all 25 brands with fewer congested departures. Rank candidates from each day's observed travel times and track served stock and fuel together with terminal readiness.
3. **Same-budget finalist comparisons.** Test alternative ordering of available finalists within the recorded budget. Day 6 offers a separate end-of-match test because its 16 depth-one evaluations consumed about half a millisecond and left 20.279 solver seconds unused. Report gross serving changes alongside daily brand coverage and exact validation. For Days 1–5 retain the terminal fuel and position metrics so a same-day gain with a weaker overnight state is visible.

## Reproduction and fixed observations

Run from the repository root with its existing Python dependencies and C++17 toolchain. The checked-in fixture and both replay implementations are sufficient for an offline comparison. Results contain capture telemetry and deterministic replay metrics. [Replay entry point](stage37c.py)

```sh
sh cpp/build.sh --if-needed
sh cpp/build.sh --arena --if-needed
python3 -m benchmarks.stage37c --output /tmp/procon-replay-results.json \
  --export-observations /tmp/procon-frozen-observations.json
cmp benchmarks/stage37c-results.json /tmp/procon-replay-results.json
python3 -m unittest discover -s tests
```

With the private archive available locally, regenerate the fixture and check the exact projection.

```sh
python3 -m benchmarks.stage37c_capture procon-env17-runtime.zip \
  --output /tmp/procon-sanitized-fixture.json
cmp benchmarks/fixtures/stage37c/technical-check.json /tmp/procon-sanitized-fixture.json
```

The export includes the normalized game and its SHA-256 for each one-based day. Submit candidate matrices in a `days` array, each with `day`, `observation_sha256`, and `official_actions`. The exact native simulator and independent trace check each candidate on the same starting positions, fuel, stock, brand history, observed roads and participant count as its recorded counterpart. For example, this control evaluates a full-day wait on the first frozen day.

```sh
python3 - <<'PY'
import json
from pathlib import Path

first = json.loads(Path('/tmp/procon-frozen-observations.json').read_text())['days'][0]
game = first['game']
row = {key: first[key] for key in ('day', 'observation_sha256')}
row['official_actions'] = [[-game['steps']] for _ in game['agents']]
Path('/tmp/procon-candidate.json').write_text(json.dumps({'days': [row]}))
PY
python3 -m benchmarks.stage37c --candidate /tmp/procon-candidate.json \
  --output /tmp/procon-fixed-state-comparison.json
```

The candidate output contains paired day-level deltas. Each candidate's own state changes stop at the close of its evaluated day. Closed-loop match evaluation requires a complete batch of teams' actions or policies, with shared traffic recomputed from the resulting occupancy. Later roads in this capture are historical observations tied to the recorded match. [Separate multiplayer arena](multiplayer-report.md#multiplayer-correctness)

Validation passed 168 tests, including the existing single-team practice replay at **32 / 313 / 389**. The checkpoint adds benchmark assets only, using the existing native simulator and runtime settings. [Technical Check regressions](../tests/test_stage37c.py) · [Practice regression](../tests/test_multiplayer.py)
