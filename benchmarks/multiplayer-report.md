# Stage 3.7B exact multiplayer arena

## Executive summary

| Item | Result |
|---|---|
| Starting commit | `1042a821e5f26d46d2390dddf650b7a186b3ebf2` |
| Final implementation commit | `50e507a8c477bf366a025e9acb9254658fa14c3d` |
| Complete Stage 3.7B checkpoint | `stage-3.7b` on branch `stage-3.7b-multiplayer` |
| Automated tests | 137 passing (114 existing, 23 new) |
| Original practice board | **32 / 313 / 389**, all ten action matrices identical |
| Representative matrix | 14 complete matches, 95 match-days, 592 independently replayed team-days and 592 valid plans |
| Active contract | Organizer-authorized confirmation remains open for the items below. |

The production executable reproduced the published Stage 3.6 SHA-256 `997803846282bcc1854c80b8bb00deeaf313ee21e7a665fbd8f3c21207cdfec4`. The `main` branch and `stage-3.6-published` point to the published candidate. `stage-3.5-fallback` pins `7352fca556f082dace292bd9d0ed00624be1c35e`. Both earlier local bundles verified successfully. The existing Stage 3.6 scripted-opponent oracle again validated all 53 synthetic days across seven fixtures. [Stage 3.6 report](stage36-report.md) · [Stage 3.6 results](stage36-results.json) · [Stage 3.5 report](stage35-report.md)

## Multiplayer correctness

For each road cell, let `A[d]` be the sum of stay steps across all agents and teams on day `d`, and let `N` be the roster size. Day 1 is smooth. Day 2 compares `A[1]` to `busy × N` and `jam × N`. On later days the arena compares `A[d-1] + A[d-2]` to the same limits. Jam takes precedence at equality with the jam limit, then congested at equality with the busy limit. Both occupancy and threshold products use 64-bit integers. The arena retains two exact aggregates in memory and writes each resolved day to the evaluator artifact. The roster sizes are one for Practice and 4, 6, 8 and 10 for the competition rounds. The arena derives `N` from the validated roster and supports other positive counts. [Competition rules, pp. 10–14](../Procon%202026.pdf) · [Organizer schedule](https://docs.google.com/spreadsheets/d/1dBbp9bCWN5Jb6Bozx9a8xEeX4a39cBn77PfKXwgJn5o/edit?gid=43450219) · [Arena](../cpp/arena/arena.hpp)

The arena produces all observations from one frozen snapshot. The benchmark collects every response before handing the complete batch to the evaluator. The evaluator validates and stages each outcome with the existing exact simulator and the same current-day grid, then commits all terminal states and the shared transition together. Each simulation starts with a separate copy of spot stock. Patrol fuel, served portions, distinct-brand masks, and own occupancy history are independent. Every new day resets daily brands and replenishes each team's stock. Co-location, road departure duration, waits, refueling during a stay, and collection on a final-step arrival all follow the existing simulator. Occupancy counts the departure cell during the entire move and excludes a terminal arrival with no remaining steps. [Simulator](../cpp/src/simulator.hpp)

`own` visibility sends the board, schedule, participating count and thresholds, shared current road categories, own agents, own coverage, and own two-day occupancy history. `positions` adds `others[].id` and each opponent agent's `kind` and `pos` from the start of that day. The evaluator keeps submitted opponent matrices, aggregate volumes, predicted successors and planning diagnostics in its own session. The current solver executables consume the same local planning fields in both visibility modes. Tests compare the full solver requests in forward and reverse invocation order and verify that changing a hidden plan affects the resolved shared roads while leaving the earlier observation and local forecast identical. [Stage 3.6 visibility evidence](stage36-report.md#opponent-information) · [Arena regressions](../tests/test_multiplayer.py)

Each measured team-day is checked against the archived OpenAPI request schema and exact C++ action validation. A second replay reconstructs movement, fuel, refuels, brands, servings and occupancy independently. The Python `Fraction` oracle uses the independently verified occupancies to check every shared transition and both traffic-history columns. The focused tests also cover threshold equality, 32-bit product overflow, day-two initialization, expiration, isolated stock and fuel during cross-team co-location, and ranking ties. [OpenAPI snapshot](../tests/fixtures/openapi.json) · [Independent replay](traffic_diagnostics.py) · [Stage 3.6 traffic oracle](stage36.py)

Invalid, missing, failed or timed-out plans are recorded and resolved as a full-day wait. The Formats document describes waiting when a team has no accepted answer. Such a team stays in the standings and contributes its actual fallback occupancy. A mismatch in a planner's reported terminal state is a benchmark failure even if its matrix is legal. Exact arena or replay inconsistencies are reported as benchmark errors. [Formats document](https://drive.google.com/file/d/1Oc6RyIBX3oQa6RGeZ4MNDN4tKeOL6t1V/view) · [API checklist](../API_CHECKLIST.md)

### Remaining Active assumptions

- Confirm the assigned mode, participant count, thresholds, exact day schedule, initial positions and which board fields are withheld at role selection. The offline hidden-board mode gives the selector the agent count only.
- Confirm `others` and own submission history on the assigned Active endpoints. Archived daily payloads exposed opponent identifiers, roles and positions. The Formats document also lists opponent fuel. The two arena visibility modes cover the archived daily field set and the conservative own-team view. Additional fields require independent confirmation. [Technical presentation](../Techinical_Presentation.pptx) · [Technical-check checklist](stage36-technical-check.md)
- Compare an authorized resolved day for time-zero collection, final-step arrivals, simultaneous spot arrivals, refueling contact order and fuel committed to an ongoing move. The offline arena uses own-team refueling, including where teams share a cell.
- Compare first-day smooth roads, day-two exact normalized occupancy, two-day expiration and threshold equality with observed Active traffic. Confirm how the server handles no accepted answer and missing selection, and measure the timing of the last accepted answer and updates between days. [Organizer checklist](https://docs.google.com/spreadsheets/d/1dBbp9bCWN5Jb6Bozx9a8xEeX4a39cBn77PfKXwgJn5o/edit?gid=391693311)

## Reproduction and match design

```sh
sh run.sh --test
python3 -m benchmarks.multiplayer --output runtime/replays/stage37b-repeat
python3 -m benchmarks.multiplayer --matches practice corridor-self-play-4 \
  --output runtime/replays/stage37b-correctness
```

The command builds the production and arena executables as needed. It builds the Stage 2 solver from `6f78977b5e5259316ca935b15fd2406e8a4ddfbd` into the output directory when a Stage 2 seat is present. It records the path, executable hash and request configuration for every policy. If the checkpoint cannot be built, the result records the reason and labels the current-build `stage2` profile as an emulation. `--stage2-emulation` selects that control explicitly. The command uses local fixtures and local executables. The archive fixture includes the ten Stage 3.6 practice matrices, verified against their published hashes. [Policy definitions and benchmark runner](multiplayer.py) · [Fixtures](fixtures/stage37b/)

| Policy | Configuration |
|---|---|
| Recovery | Stage 3.6 `recovery`, 5 s, 6 trials, lookahead depth 2, `coverage`, 400 ALNS iterations and 4 workers |
| Stage 2 ALNS | Archived Stage 2 solver with the same search settings and its native traffic behavior |
| Greedy | Fuel-constrained paths, fresh match brands first, then fresh daily brands, then time and remaining fuel. Tankers stay at their starts and the exact simulator verifies each route extension. |
| Traffic | Stage 3.6 `traffic` profile with the same search configuration as Recovery |
| Lookahead | Stage 3.6 depth 2 with ALNS iterations set to zero |
| Homogeneous self-play | Independent invocations of the same policy on the same board, seeds, roles and starting positions |

The master seed is 42 for all teams. The solver receives the existing day-minus-one offset and uses the checkpoint's short-day iteration scaling. Fixed-role runs use the practice assignment or a shared vector with the last car set to refuel. Automatic visible and hidden role selection are separate benchmark cases using the current production role selector. In the controlled Medium V1–V2 pair, seats 1 and 2 exchange Recovery and Stage 2 ALNS on the same seed-42 starting assignments, and the second run reverses solver invocation. Other Stage 3.6 configurations use identical fixture positions across teams. The mixed corridor test uses hand-authored synthetic positions and exercises the positions-and-roles visibility mode. [Original practice fixture](fixtures/stage2-practice.json) · [Stage 3.6 synthetic fixtures](fixtures/stage36/)

The seven Stage 3.6 synthetic fixtures cover the six organizer configuration categories and both recorded Medium V1–V2 parameter variants. They span 4, 5 and 7 agents per team, map sides of 20, 24, 26 and 32, and schedules of 6–10 days. Fuel, board layouts, thresholds and spawn assignments in these fixtures are synthetic inputs. The four-team Medium V3 run explicitly overrides the fixture's one-team setting. The legacy Medium V1–V2 sample retains stock five with four agents for Stage 3.6 coverage. The published stock range ends at the number of team agents. The 8×8 corridor fixture adds short days, shared routes, road intersections, waiting and low fuel as an engineering stress case. [Organizer configurations](https://docs.google.com/spreadsheets/d/1dBbp9bCWN5Jb6Bozx9a8xEeX4a39cBn77PfKXwgJn5o/edit?gid=1751705082) · [Stage 3.6 fixture provenance](stage36-report.md)

For custom matches, `--spec` accepts a JSON array of named cases with paths relative to the specification file. The `policies` array sets participation and maps each policy to its independent team ID in order. `starts` accepts `fixture`, `spread`, or explicit per-team position lists. `roles` accepts `fixed`, `auto-visible`, `auto-hidden`, or a shared role vector. `visibility` accepts `own` or `positions`. `reverse_invocation` controls solver invocation order while retaining team IDs and seat assignments.

## Competitive results

The deterministic tuple is match-wide distinct brands, cumulative daily distinct brands and total servings, ordered lexicographically. Exact ties share competition rank, so two teams in first are followed by rank three. The official lower-response-time tiebreaker remains null offline. Top-k includes every team with rank at most k. Frequencies and pairwise counts describe this schedule of unequal rosters and replicated self-play. Daily brand ceilings are the board's distinct brands for each day. The serving ceiling sums `min(stock, patrols)` over spots and days. [Competition rules, pp. 13–14](../Procon%202026.pdf) · [Complete machine-readable results](multiplayer-results.json)

| Match | Teams | Fixture | Evaluated policy | Score | Rank | Validity |
|---|---:|---|---|---|---:|---:|
| `practice` | 1 | Original practice | Recovery | 32 / 313 / 389 | 1 | 10/10 |
| `corridor-self-play-4` | 4 | Road corridors | Greedy self-play | 5 / 17 / 17 | 1 (4-way tie) | 20/20 |
| `corridor-self-play-6` | 6 | Road corridors | Greedy self-play | 5 / 17 / 17 | 1 (6-way tie) | 30/30 |
| `corridor-self-play-8` | 8 | Road corridors | Greedy self-play | 5 / 17 / 17 | 1 (8-way tie) | 40/40 |
| `corridor-self-play-10` | 10 | Road corridors | Greedy self-play | 5 / 17 / 17 | 1 (10-way tie) | 50/50 |
| `easy-recovery-self-play` | 4 | Easy V1–V2 | Recovery self-play | 16 / 96 / 427 | 1 (4-way tie) | 24/24 |
| `medium-mixed` | 6 | Medium V1–V2 | Recovery | 20 / 127 / 175 | 3 | 42/42 |
| `medium-mixed-swap` | 6 | Medium V1–V2 | Recovery | 20 / 129 / 167 | 2 | 42/42 |
| `hard-v12` | 8 | Hard V1–V2 | Recovery | 24 / 192 / 420 | 1 | 64/64 |
| `very-hard-v12` | 10 | Very Hard V1–V2 | Recovery | 32 / 306 / 550 | 1 | 100/100 |
| `medium-v3-auto-visible` | 4 | Medium V3 | Recovery | 18 / 126 / 312 | 1 | 28/28 |
| `hard-v3` | 10 | Hard V3 | Recovery | 26 / 208 / 856 | 1 | 80/80 |
| `medium-live-variant-auto-hidden` | 6 | Medium V1–V2 sheet variant | Recovery | 16 / 108 / 164 | 1 | 42/42 |
| `corridor-mixed` | 4 | Road corridors | Recovery | 12 / 35 / 36 | 1 | 20/20 |

Traffic won both Medium V1–V2 runs with 20 / 129 / 170. Recovery and archived Stage 2 exchanged second and third as they swapped seats. All 42 matrices per run matched by seat, including the two swapped seats. Seat 2 scored 20 / 129 / 167 and seat 1 scored 20 / 127 / 175 with either policy. Traffic took first over seat 2 on servings. The pair measures a seat-sensitive result for this board and lineup.

All four visible automatic selections chose car 4 as the tanker on Medium V3. The hidden-board case used the existing last-car fallback for all six seats. In the mixed corridor case, Recovery collected 12 match-wide brands to Lookahead’s 11, which placed Recovery first despite Lookahead’s higher daily-brand and serving totals.

<details>
<summary>Complete opponent standings</summary>

| Match | Team IDs | Policy | Score | Rank | Daily coverage | Serving ceiling used |
|---|---|---|---|---:|---:|---:|
| `practice` | 1 | Recovery | 32 / 313 / 389 | 1 | 97.81% | 30.39% |
| `corridor-self-play-4` | 1, 2, 3, 4 | Greedy | 5 / 17 / 17 | 1 | 28.33% | 10.62% |
| `corridor-self-play-6` | 1, 2, 3, 4, 5, 6 | Greedy | 5 / 17 / 17 | 1 | 28.33% | 10.62% |
| `corridor-self-play-8` | 1, 2, 3, 4, 5, 6, 7, 8 | Greedy | 5 / 17 / 17 | 1 | 28.33% | 10.62% |
| `corridor-self-play-10` | 1, 2, 3, 4, 5, 6, 7, 8, 9, 10 | Greedy | 5 / 17 / 17 | 1 | 28.33% | 10.62% |
| `easy-recovery-self-play` | 1, 2, 3, 4 | Recovery | 16 / 96 / 427 | 1 | 100.00% | 55.60% |
| `medium-mixed` | 4 | Traffic | 20 / 129 / 170 | 1 | 92.14% | 40.48% |
| `medium-mixed` | 2 | Stage 2 ALNS | 20 / 129 / 167 | 2 | 92.14% | 39.76% |
| `medium-mixed` | 1 | Recovery | 20 / 127 / 175 | 3 | 90.71% | 41.67% |
| `medium-mixed` | 5 | Lookahead | 20 / 124 / 136 | 4 | 88.57% | 32.38% |
| `medium-mixed` | 6 | Greedy | 16 / 44 / 44 | 5 | 31.43% | 10.48% |
| `medium-mixed` | 3 | Greedy | 16 / 39 / 39 | 6 | 27.86% | 9.29% |
| `medium-mixed-swap` | 4 | Traffic | 20 / 129 / 170 | 1 | 92.14% | 40.48% |
| `medium-mixed-swap` | 2 | Recovery | 20 / 129 / 167 | 2 | 92.14% | 39.76% |
| `medium-mixed-swap` | 1 | Stage 2 ALNS | 20 / 127 / 175 | 3 | 90.71% | 41.67% |
| `medium-mixed-swap` | 5 | Lookahead | 20 / 124 / 136 | 4 | 88.57% | 32.38% |
| `medium-mixed-swap` | 6 | Greedy | 16 / 44 / 44 | 5 | 31.43% | 10.48% |
| `medium-mixed-swap` | 3 | Greedy | 16 / 39 / 39 | 6 | 27.86% | 9.29% |
| `hard-v12` | 1 | Recovery | 24 / 192 / 420 | 1 | 100.00% | 50.48% |
| `hard-v12` | 2, 3, 4, 5, 6, 7, 8 | Greedy | 23 / 67 / 70 | 2 | 34.90% | 8.41% |
| `very-hard-v12` | 1 | Recovery | 32 / 306 / 550 | 1 | 95.62% | 42.97% |
| `very-hard-v12` | 2, 3, 4, 5, 6, 7, 8, 9, 10 | Greedy | 32 / 88 / 90 | 2 | 27.50% | 7.03% |
| `medium-v3-auto-visible` | 1 | Recovery | 18 / 126 / 312 | 1 | 100.00% | 46.43% |
| `medium-v3-auto-visible` | 2, 3, 4 | Greedy | 18 / 59 / 61 | 2 | 46.83% | 9.08% |
| `hard-v3` | 1 | Recovery | 26 / 208 / 856 | 1 | 100.00% | 55.73% |
| `hard-v3` | 2, 3, 4, 5, 6, 7, 8, 9, 10 | Greedy | 26 / 87 / 195 | 2 | 41.83% | 12.70% |
| `medium-live-variant-auto-hidden` | 1 | Recovery | 16 / 108 / 164 | 1 | 96.43% | 39.05% |
| `medium-live-variant-auto-hidden` | 2, 3, 4, 5, 6 | Greedy | 15 / 36 / 37 | 2 | 32.14% | 8.81% |
| `corridor-mixed` | 1 | Recovery | 12 / 35 / 36 | 1 | 58.33% | 22.50% |
| `corridor-mixed` | 4 | Lookahead | 11 / 38 / 41 | 2 | 63.33% | 25.62% |
| `corridor-mixed` | 3 | Greedy | 6 / 19 / 23 | 3 | 31.67% | 14.38% |
| `corridor-mixed` | 2 | Greedy | 5 / 19 / 22 | 4 | 31.67% | 13.75% |

</details>

| Policy | Competitive seats | Rank distribution (rank × seats) | First | Top 3 | Top 5 | Pairwise W / L / T |
|---|---:|---|---:|---:|---:|---:|
| Recovery | 12 | 1 × 10, 2 × 1, 3 × 1 | 83.33% | 100.00% | 100.00% | 43 / 3 / 12 |
| Stage 2 ALNS | 2 | 2 × 1, 3 × 1 | 0.00% | 100.00% | 100.00% | 7 / 3 / 0 |
| Traffic | 2 | 1 × 2 | 100.00% | 100.00% | 100.00% | 10 / 0 / 0 |
| Lookahead | 3 | 2 × 1, 4 × 2 | 0.00% | 33.33% | 100.00% | 6 / 7 / 0 |
| Greedy | 67 | 1 × 28, 2 × 33, 3 × 1, 4 × 1, 5 × 2, 6 × 2 | 41.79% | 92.54% | 97.01% | 3 / 56 / 400 |

Each pair contributes a result from both seat perspectives. The JSON includes opponent-specific counts. Recovery went 1 / 1 / 0 against Stage 2, 0 / 2 / 0 against Traffic and 39 / 0 / 0 against Greedy. The 28 first places for Greedy came from the four homogeneous corridor ties.

## Traffic prediction analysis

`actual_condition` is the road state observed at the start of each day. `previous_day_occupancy` and `preceding_two_day_occupancy` are the raw occupancy inputs for those conditions. `resolved_occupancy` is the aggregate just played and each team row has its own and the opposing teams' share of that aggregate. All columns align with `road_cells`. Codes 0, 1 and 2 stand for smooth, congested and jam. A null next-day column denotes the final day. Occupancy values beyond JSON's safe integer range are encoded as decimal strings. [Machine-readable traffic diagnostics](multiplayer-traffic-diagnostics.json)

The predicted next-day category uses the production `advance_day` estimate, which adds the local team's exact current occupancy to its estimated carry from the observation and own history. The actual next-day category comes from the complete resolved batch. Each forecast enters the confusion matrix once per team, road and playable transition. Frequent roads had at least two next-day departures across the roster. The departure-weighted rate uses the evaluated team's own next-day departures. The missed-brand rate uses the road cells on a shortest opening path to each missed brand from the following day's patrol starts. This is a post-resolution relevance proxy. [Production predictor](../cpp/src/simulator.hpp) · [Metrics definitions](multiplayer_metrics.py)

Across 59,818 team-road forecasts, 58,495 were correct (97.79%). Multiplayer-only accuracy was 97.67%, with 128 missed jams out of 176 actual jams and 27.27% jam recall. The practice baseline predicted every road condition correctly. Accuracy was 97.80% on frequently traversed roads, 98.19% weighted by own departures and 98.34% on missed-brand opening routes.

| Actual road state | Predicted smooth | Predicted congested | Predicted jam |
|---|---:|---:|---:|
| Smooth | 57,184 | 2 | 0 |
| Congested | 1,193 | 846 | 0 |
| Jam | 18 | 110 | 465 |

There were 1,193 smooth-to-congested errors, 18 smooth-to-jammed errors, 110 congested-to-jammed errors and zero false jam predictions. Including practice, jam recall was 78.41%.

| Teams | Forecast samples | Accuracy | Jam recall |
|---:|---:|---:|---:|
| 1 | 3,132 | 100.00% | 100.00% |
| 4 | 5,592 | 91.36% | 22.50% |
| 6 | 4,860 | 92.59% | 50.00% |
| 8 | 13,304 | 99.40% | 25.00% |
| 10 | 32,930 | 98.79% | 25.00% |

The four homogeneous corridor rosters had the same shared road categories on every day. They went from 36 smooth roads on Day 1 to seven congested and one jammed on Days 2 and 3, then retained one jam through Day 5. Forecast jam recall on that controlled board fell from 75% with four teams to 50% with six and 25% with eight or ten. With ten teams, the stationary tankers at cell 27 produced 80 stay steps on Day 1 and all ten forecasts called Day 2 smooth there. From Day 2 onward, all corridor self-play road occupancy came from waits. The team-count table also contains different boards and opponent mixes.

| Example | Forecast made on day | Road | Actual next state | Observed exposure |
|---|---:|---:|---|---|
| Easy Recovery self-play | 1 | 64 | Congested | The forecast was smooth. Each team departed three times on Day 2. |
| Easy Recovery self-play | 2 | 59 | Jam | All four forecasts were smooth. The two resolved days supplied the jam volume. |
| Hard V3 | 3 | 219 | Congested | Recovery forecast smooth and departed four times on Day 4. All 52 carry steps came from Day 2. |
| Mixed corridor | 1 | 31 | Congested | Two smooth forecasts were on opening paths to brands the teams later missed. |

For movement diagnostics the evaluator holds the submitted path fixed and compares departure durations under actual, smooth and previously predicted roads. Departure fuel cost depends on terrain, so the same path has the same fuel cost in all three cases. The successor control replans with deterministic Greedy under the two road snapshots while holding terminal positions, fuel, brands and next-day steps fixed. Scores in that control have match-wide brands through the successor, the successor day's distinct brands, and the successor day's servings. Realized successor scores come from the actual next submissions. A separate field records a planner's own completed depth-two forecast where available. [Evaluator controls](../cpp/arena/diagnostics.hpp)

Submitted routes recorded 9,388 smooth, 618 congested and 1,820 jammed stay steps. Their movement took 645 additional steps relative to smooth roads, of which 170 came from multiplayer matches. On the same routes, realized movement took 137 net steps more than previously forecast, with zero direct fuel difference.

The 505 paired successor controls yielded 482 equal, 14 better and nine worse tuples on actual roads. Replanning on actual roads changed the aggregate by +2 daily brands, +13 servings and −113 patrol fuel spent. This control measures the deterministic Greedy policy on fixed starts. Very Hard had two worse successors and two fewer daily brands. Easy had both gains and losses while the daily-brand sum stayed constant. Of the 116 native depth-two forecasts, 12 matched the full realized successor tuple and the mean absolute daily-brand error was 0.21. The realized comparison includes the next day’s independently planned routes.

The actual-road Greedy control matched 388 realized successors and the submitted policy exceeded it on 117. On Day 4 of the mixed corridor match, Recovery started two patrols at zero fuel. The shortest opening path to brand 11 took at least nine steps within an eight-step day. Its smooth lower bound was six, and the direct-fuel route check also failed. On Day 7 of the mixed Medium match, Recovery missed two brands for which individual direct routes fit the starting resources. These observations leave several possible explanations for the full-day results.

Opening travel and fuel bounds, brand location counts, refueling detour lower bounds, available patrols and terminal positions provide context when a team misses brands. Search termination and same-state Greedy scores provide route-quality and search-budget comparisons. These diagnostics use fixed states or explicit route and roster samples. They leave individual missed-brand causes open when several factors vary together.

## Runtime analysis

The host was an AMD Ryzen 5 7530U with 12 logical CPUs available. The full arena matrix took 224.176 s and solver subprocess wall times summed to 217.038 s. The highest daily plan time was 5.010 s on Hard V3. All 592 plans were accepted with zero invalid submissions and zero offline missed deadlines.

| Policy | Plans | Mean wall s | Max wall s | ALNS iterations |
|---|---:|---:|---:|---:|
| Recovery | 93 | 2.147 | 5.010 | 177,600 |
| Stage 2 ALNS | 14 | 0.383 | 0.604 | 25,600 |
| Traffic | 14 | 0.556 | 0.875 | 25,600 |
| Lookahead | 19 | 0.133 | 0.315 | 0 |
| Greedy | 452 | 0.004 | 0.036 | 0 |

The current solver reported 428 ALNS worker iteration-limit exits. Its ALNS finalist searches ended at the forecast cap 99 times, at an internal deadline seven times and after exhausting the candidate pool once. The archived Stage 2 solver reports worker iteration counts and leaves phase termination labels and tuned caps unavailable. Its workers completed 400 or 600 iterations, which matches that checkpoint’s short-day scaling. Visible automatic role selection took 0.946–0.964 s, and hidden selection took 0.002–0.003 s including process startup.

One solver subprocess plans at a time. Up to four native ALNS workers run within that process. The subprocess watchdog is the minimum of the 5 s search budget plus 0.25 s of process allowance and the fixture's reference window, when present. `--timeout-limit` can shorten the watchdog for fault probes. An internal search deadline can produce a valid incumbent. The offline missed-deadline count covers process timeouts and runs beyond the configured reference window. Arena wall time includes local validation, selection where enabled, evaluator probes and reporting work. Sequential offline times measure these executables on this host. [Runtime details](multiplayer-results.json)

## Stage 3.8 recommendations

1. Test separate estimates for fresh opponent demand and persistent prior occupancy. The cell 27 jam and the four-to-ten-team corridor control isolate the missing fresh volume in the baseline estimate. The Hard V3 cell 219 miss isolates underestimated carry. Begin with the observed categories and own history, then test a variant that uses opponent positions and roles if the Active contract confirms them. Keep the single-team transition exact.
2. Focus forecast effort on roads used by successor finalists, early refueling approaches and opening paths to missed brands. Test a small number of traffic scenarios around the busy and jam limits. Compare departure-weighted errors, jam recall and changed successor scores on identical states. The paired control changed only 23 of 505 tuples, so track route and score effects alongside board-wide accuracy.
3. Preserve the seed-42 budget and compare finalists at equal limits. Evaluate paired starts and independent opponents across the existing fixture set. Keep exact aggregate occupancy in the evaluator, and use fresh observed shared roads for actual play.
