# HEXUDON Stage 3.5 engineering report

## A. Executive summary

The frozen Stage 3 executable reproduced **32 / 313 / 389** at 5 seconds and 400 base ALNS iterations and **32 / 306 / 367** at 10 seconds and 800 iterations. Both repetitions of each configuration matched the reported daily coverage and final vehicle states. The 400-iteration replay also matched all ten archived practice submissions.

The coverage regression followed the **iteration limit**. At 400 iterations, 5, 10 and 20 seconds produced the same actions. Increasing the iteration limit changed the annealing schedule. The 800-iteration search lost the 400-iteration Day 1 winner from its shortlist. The winner also disappeared from the longer pools when fixed cooling reproduced the first 400 iterations exactly. Day 1 returned different full-coverage plans, which sent different fuel, vehicle positions and traffic into the rest of the match. On identical starting states, both planners scored 31 or 29 on Day 2 and 30 or 25 on Day 8, depending on the inherited state.

The audit found a forecast-count overrun, stale forecast reporting after recovery, and comparisons that could combine an objective with readiness from a different forecast. The corrected build enforces the cap, reports a coherent forecast for the submitted plan and carries one absolute search deadline across phases. It retained every baseline action and reproduced the high-budget regression. These defects were independent of the seven-type loss.

Use **5 seconds, 400 base iterations, four workers, two-day coverage lookahead, recovery and seed 42**. Stage 4 can proceed from the corrected 400-iteration reference with the frozen Stage 3 executable available as a fallback. The corrected result comes from exact offline replay of the already verified practice actions. [Final baseline replay](../runtime/replays/stage35/final-confirmation/matrix-A-1.json) · [Final regression replay](../runtime/replays/stage35/final-confirmation/matrix-D-1.json)

## B. Configuration audit

| Setting | Observed behavior |
|---|---|
| Configuration precedence | The CLI loads the root dotenv file or the file named by `--env-file`. Inherited shell values take precedence, including empty values. The first duplicate definition in the file wins through `setdefault`. Explicit command options override parsed settings. |
| Defaults | The code fallback profile is `stage2`. The example file and the local dotenv use `recovery`. The local file specifies four patrols and one tanker and has the Configuration A search values. |
| Native invocation | Python runs `[absolute_path_to_hexudon_solver]`. C++ reads JSON from stdin. On API day 0 the fields are `operation=plan`, `seconds=5` or `10`, `trials=6`, `seed=42`, `seed_offset=0`, `lookahead=2`, `terminal_heuristic=coverage`, `alns.iterations=400` or `800`, `alns.workers=4` and `traffic.profile=recovery`. The live runner passes the zero-based day index as the seed offset. Native rollout derives the same effective planner seeds, 42 through 51, from master seed 42. |
| Runtime validation | Python checks finite positive seconds, iteration and worker limits and horizon. C++ accepts positive seconds up to 86,400. The practice runner passes configured seconds directly. Active planning uses the lesser of configured seconds and the time remaining after its margin. |
| Iteration scaling | The cap is per worker per actual day. With the upper median of 95 steps, the code adds half the base cap when `4 * steps <= 3 * median`. Days 2, 7 and 8 qualify. Base caps 400, 800 and 1,600 yield short-day caps 600, 1,200 and 2,400. Trials control layouts. The forecast uses greedy samples. The recovery profile disables traffic-stage ALNS. |
| Time allocation | With ALNS enabled, 60% of the planning budget goes to the seed planner, with a quarter of that for root generation. ALNS reserves 40% of remaining time for forecasts, or 5% at depth one. Recovery uses leftover time and normally splits it between proposal generation and finalist checks. Fixed layout, iteration and finalist limits can end phases early. |
| Executable selection | `--cpp-binary` overrides `HEXUDON_CPP_BINARY`. Relative overrides resolve against the repository root. `run.sh` sets that root as the working directory and checks the build stamp. Direct Python and benchmark invocations use the selected executable on disk. The frozen binary and exact source contents matched the original build stamp. |
| Resumption | The runner caches the board configuration in memory and scopes disk state to match identity under the configured runtime directory. It checks the day and confirmed submissions, reconciles pending POSTs and resets stale practice markers using server evidence. Confirmed reports supply up to two days of road history. Archived A had ten submissions and no pending POST. Offline controls began from a fresh fixture and replayed each transition. |

The fixture is a 32 × 32 single-team board with 32 brands, stock five, and 320 possible cumulative daily types. Patrols 0–3 start at `[752, 156, 362, 543]` with fuel and capacity 100. Car 4 starts at 804. The busy and jam thresholds are 1 and 2. The ten budgets are `[82, 66, 112, 95, 79, 96, 65, 64, 110, 104]`. Archived A matches the frozen fixture on these fields. Its explicit smooth Day 1 roads and the fixture's empty Day 1 road dictionary both produce smooth roads in C++. The D aggregate and final state came from the user. Its raw practice capture was unavailable locally.

Benchmarks used GCC 16.2.1, Python 3.15.2 and a Ryzen 5 7530U with six physical cores and 12 logical CPUs, with four workers and host-default CPU affinity. The build used `-std=c++17 -O3 -DNDEBUG -Wall -Wextra -Wpedantic -pthread`. The preserved Stage 3 commit is `3883c602a0fa417fe22ad5e7594b005441919939`. The audit includes binary hashes, build IDs, the original stamp and allowlisted requests. [Configuration and build audit](../runtime/replays/stage35/audit.json) · [Archived practice A](../runtime/replays/stage35/practice-A.json)

## C. Controlled benchmark results

Scores list global types, cumulative daily types and total servings. The official fourth component is cumulative response time. The offline records use null for that component and give subprocess wall time separately. Equal collection results are reported as ties.

| Experiment | Seconds | Base iterations | Frozen scores, runs 1 and 2 | Frozen wall seconds | Corrected scores, runs 1 and 2 | Corrected wall seconds |
|---|---:|---:|---|---|---|---|
| A | 5 | 400 | 32 / 313 / 389 both | 19.419, 20.197 | 32 / 313 / 389 both | 17.258, 17.021 |
| B | 10 | 400 | 32 / 313 / 389 both | 19.879, 22.628 | 32 / 313 / 389 both | 17.202, 17.771 |
| C | 5 | 800 | 32 / 306 / 367 and 32 / 306 / 364 | 19.546, 28.058 | 32 / 306 / 367 both | 19.101, 19.192 |
| D | 10 | 800 | 32 / 306 / 367 both | 19.946, 20.937 | 32 / 306 / 367 both | 19.379, 18.944 |
| E | 20 | 400 | 32 / 313 / 389 both | 18.692, 21.521 | 32 / 313 / 389 both | 17.845, 19.212 |
| F | 20 | 1,600 | 32 / 307 / 368 both | 19.987, 24.946 | 32 / 307 / 368 both | 20.850, 21.316 |

| Experiment | Daily distinct types | Daily servings |
|---|---|---|
| A, B, E | 32, 31, 32, 32, 31, 32, 29, 30, 32, 32 | 45, 32, 49, 35, 35, 38, 30, 31, 49, 45 |
| C except frozen run 2, and D | 32, 29, 32, 32, 31, 32, 29, 25, 32, 32 | 40, 30, 37, 40, 34, 40, 29, 26, 43, 48 |
| C run 2, frozen | 32, 29, 32, 32, 31, 32, 29, 25, 32, 32 | 40, 30, 37, 40, 34, 40, 29, 26, 42, 46 |
| F | 32, 31, 32, 32, 31, 32, 28, 25, 32, 32 | 38, 31, 34, 41, 35, 41, 29, 25, 45, 49 |

```mermaid
xychart-beta
    title "Daily distinct types, frozen Stage 3"
    x-axis "Match day" [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
    y-axis "Distinct types" 24 --> 33
    line [32, 31, 32, 32, 31, 32, 29, 30, 32, 32]
    line [32, 29, 32, 32, 31, 32, 29, 25, 32, 32]
```

The first series is A and the second is D. Frozen A and D each repeated every action. Frozen C run 2 used 4.999 seconds on Day 8. Recovery validated one finalist versus three in C run 1, and the actions changed with the same immediate score. The resulting Days 9 and 10 lost one and two servings. Both C runs completed all 36,800 main ALNS iterations. Both corrected C runs matched the 367-serving trajectory under the measured host load. Comparing A/B/E and C/D isolates the cap as the cause of the coverage loss under these conditions. [Frozen matrix](../runtime/replays/stage35/) · [Corrected matrix](../runtime/replays/stage35/corrected/) · [Final binary confirmation](../runtime/replays/stage35/final-confirmation/)

A final rebuild with the extended worker diagnostics again produced the same actions in B, C, E and F. The match wall times were 15.657, 17.398, 15.727 and 19.205 seconds respectively. The final A and D each have two confirmation runs. [Final B, C, E and F](../runtime/replays/stage35/final-other-cases/)

## D. Incumbents, workers and nested search

Workers begin from the same validated warm plan. Their annealing solutions and best records are separate value objects with independent route vectors and coverage counters. Patrol routes and tanker schedules are held through const pointers. Moves replace components in the candidate, leaving retained routes intact. Annealing may take a worse current solution. The best record updates on an improved score or an exact score tie with improved worker readiness and restores the current solution every 60 iterations.

Each worker owns its RNG, operator weights, route caches, counters and finalists. Day seed and worker index determine its RNG seed. Futures are collected in worker order, and stable sorts preserve the first equal candidate. The game, grid, model and warm plan are read-only across workers. The optional tour reconstruction sorts label indices before ranking. A four-worker Clang ThreadSanitizer replay completed 400 iterations per worker with no race diagnostic. Deadline clipping remains a source of variation. [ThreadSanitizer record](../runtime/replays/stage35/thread-sanitizer.json)

The default temperature is `0.65 * (1 - iteration / effective_cap) + 0.04`. At iteration 399 on an ordinary day it is about 0.042 for cap 400 and 0.366 for cap 800. Acceptance changes RNG consumption and operator rewards. A default-run checkpoint differed by iteration 100 on A's Day 2 state. With benchmark-only fixed cooling, the 800- and 1,600-iteration runs exactly reproduced the 400-iteration prefix on all four workers and seven test states. Every worker's immediate incumbent key was monotone. All **936** snapshots matched exact simulation for score, terminal positions and fuel. Repeated Day 1 checkpoint signatures matched.

These are the leading worker incumbents by immediate objective and local readiness on Day 1 in the nested 1,600-iteration run. Coverage is the first component of the independent next-day terminal evaluation.

| Iteration | Worker | Exact objective | Two-day forecast | Coverage | Route signature | Terminal signature |
|---:|---:|---|---|---:|---|---|
| 100 | 0 | 32 / 32 / 48 | 32 / 57 / 75 | 32.255 | `0c2577caf3` | `7147cf23a9` |
| 200 | 3 | 32 / 32 / 48 | 32 / 60 / 78 | 38.055 | `bf8bb67007` | `7dd3d91c13` |
| 400 | 1 | 32 / 32 / 50 | 32 / 58 / 80 | 32.227 | `1c729a7170` | `28342f5dc8` |
| 600 | 1 | 32 / 32 / 50 | 32 / 58 / 79 | 32.959 | `c776283d77` | `74f981c91f` |
| 800 | 1 | 32 / 32 / 50 | 32 / 59 / 82 | 31.507 | `0bb04c9dac` | `4aa22bfb88` |
| 1,200 | 2 | 32 / 32 / 50 | 32 / 60 / 79 | 34.662 | `8e47d92afb` | `b00ceadaad` |
| 1,600 | 1 | 32 / 32 / 50 | 32 / 58 / 79 | 33.238 | `29260e04c3` | `85a6ecd41f` |

Day 1 had the same greedy warm plan under both caps, scoring 32 types, 40 servings and a forecast of **32 / 61 / 69**. The 400-iteration pools contained the submitted 45-serving route with forecast **32 / 61 / 76**. This route was absent from all four workers' final pools under default 800 and fixed-cooling 800 and 1,600. The pools hold at most eight candidates each, rank by immediate score or readiness and deduplicate using endpoints, fuel buckets and per-patrol road dwell. Exact forecasting starts after shortlisting. The 800-iteration selection fell back to the warm plan even though workers had found routes with 50 current-day servings. The shortlisting loss is separate from incumbent preservation under the immediate objective.

Fixed cooling alone scored **32 / 305 / 394** at 800 and **32 / 311 / 376** at 1,600, each twice. A bounded diagnostic kept one extra route, the Day 1 prefix winner, and evaluated it under the same forecast as the nested 800-iteration winner. The prefix route ranked higher at **32 / 61 / 76** versus **32 / 61 / 73**. With the same nested policy continued from each Day 1 result, it improved **32 / 305 / 394** to **32 / 307 / 388**. The verified 400-iteration policy still wins by six daily types. [Per-worker checkpoints and finalists](../runtime/replays/stage35/analysis/checkpoints-A1.json) · [Fixed-cooling replays](../runtime/replays/stage35/fixed-cooling/) · [Retained-prefix experiment](../runtime/replays/stage35/analysis/prefix-guard.json)

## E. Rolling-horizon state divergence

The first divergent action is patrol **2 at step 0 of Day 1**. From cell 362 it moves to 393 under A and 329 under D. Both routes collect all 32 brands. A refuels patrols 0, 2 and 1 at cell 683 at steps 22, 30 and 65. D refuels patrols 0 and 2 at 687 and patrol 3 at 686 at steps 51, 74 and 78. That leaves patrol 1 at cell 936 with 85 fuel under A and 6 under D.

The end states below are the vehicle states used to start the following day. The initial state is in section B. The traces contain each day's step limit, start and end states, refueling events, ordered spot visits, action sequences, collected brands and exact road occupancy.

| Day | A patrol positions / fuel / tanker | D patrol positions / fuel / tanker | Jams at start, A/D | Road conditions differing |
|---:|---|---|---:|---:|
| 1 | 80,936,134,782 / 39,85,47,34 / 683 | 269,936,587,687 / 75,6,92,99 / 686 | 0/0 | 0 |
| 2 | 670,918,42,588 / 74,21,78,100 / 588 | 134,1016,670,322 / 100,69,40,95 / 134 | 14/21 | 83 |
| 3 | 936,126,782,48 / 79,31,93,36 / 687 | 519,432,895,591 / 81,95,66,26 / 335 | 37/49 | 92 |
| 4 | 670,614,98,42 / 100,47,34,63 / 670 | 42,670,432,936 / 50,20,85,59 / 591 | 60/66 | 117 |
| 5 | 976,936,322,126 / 58,100,67,52 / 936 | 335,976,126,519 / 86,60,33,100 / 519 | 59/56 | 130 |
| 6 | 539,390,588,687 / 100,59,80,86 / 539 | 918,432,591,98 / 44,80,57,38 / 537 | 54/41 | 147 |
| 7 | 895,614,946,80 / 58,100,43,73 / 614 | 539,134,946,683 / 5,34,17,91 / 614 | 49/58 | 112 |
| 8 | 1016,98,683,591 / 18,60,73,100 / 591 | 670,519,784,80 / 93,0,68,41 / 539 | 41/51 | 112 |
| 9 | 588,591,48,895 / 100,77,27,13 / 588 | 687,588,98,126 / 100,78,72,40 / 687 | 48/33 | 98 |
| 10 | 42,1016,587,126 / 13,100,55,74 / 1016 | 895,918,42,614 / 17,4,100,46 / 42 | 55/44 | 96 |

**Day 2, 66 steps.** D's patrol 1 had six fuel at the same position occupied by A's 85-fuel patrol. It spent 17 waiting steps in an interval containing a refill, first filling at step 19, and had 44 movement steps versus A's 65. Swapping only A's fuel into D recovered brand 5. Swapping A's road conditions and history into D recovered brands 3 and 5 and lost brand 23. Changing the tanker starting cell alone kept D's original missing set.

**Days 6–8.** The Day 6 plans ended differently after equal coverage. Day 7 inherited different Day 5–6 road occupancy and ended at equal coverage again. A refueled two patrols that day and D one. Three D patrols began Day 8 with 5, 34 and 17 fuel, compared with the corresponding A reserves of 58, 100 and 43. Both tankers began at 614. Shortest travel times from that cell to D's four patrol starts were `[52, 28, 34, 12]`. D patrol 0 moved to a rendezvous at 602, waited 51 steps, refueled at step 55 and visited two brands. The second low-fuel patrol ended at zero. D patrols visited 2, 6, 8 and 10 distinct brands each, versus 5, 7, 10 and 9 in A. Importing only A's fuel into D restored four brands and raised Day 8 to **29**. Importing only A's roads recovered brand 21 and lost 22, holding **25**. Importing D's fuel into A reduced D-policy coverage from **30 to 26**. These synthetic comparisons preserve the other state fields and supplement the exact trajectory replays.

| Day and replay | Brand at cell | Verified constraint or controlled intervention |
|---|---|---|
| 2 D | 3 at 895 | At least 28 extra steps in a fixed-anchor route, with at least 12 extra on smooth roads. The A-road swap recovered this brand. |
| 2 D | 5 at 98 | At least 18 extra steps within fixed anchors, with at least 13 extra on smooth roads. Both the fuel-only and road-only swaps recovered it. |
| 2 A and D | 31 at 126 | The best fixed-anchor window was 27 steps short in either replay. The shortfall persisted with smooth roads. |
| 8 D | 3 at 895, 19 at 918, 30 at 1016, 31 at 126 | Only patrol 0 had time-feasible fixed-anchor windows. Its best windows needed at least 27, 29, 35 and 37 more fuel respectively. The fuel swap recovered 3, 19 and 30. |
| 8 D | 21 at 614 | Best time window was 2 steps short with traffic and had 8 steps of slack on smooth roads. Either the A-road or A-fuel swap recovered it. |
| 8 D | 27 at 42 | At least 17 extra steps with traffic and 8 with smooth roads within the fixed anchors. |
| 8 A and D | 8 at 936 | Fixed-anchor shortfalls were 14 steps for A and 11 for D. Both persisted with smooth roads. |
| 8 A | 31 at 126 | The best fixed-anchor window was 28 steps short with traffic and 27 steps short with smooth roads. |

The insertion bounds keep the selected service anchors and refueling events fixed. Different assignments or schedules can change feasibility. [Exact A trace](../runtime/replays/stage35/frozen-details/trace-A.json) · [Exact D trace](../runtime/replays/stage35/frozen-details/trace-D.json) · [Day 2 state swaps](../runtime/replays/stage35/analysis/state-components-2.json) · [Day 8 state swaps](../runtime/replays/stage35/analysis/state-components-8.json)

### Forecast quality and horizon

The root planner uses layout trials and additional samples, retains the top eight distinct immediate states and fills a root beam from promising terminal states. The root cap is 18, or 22 when the next day is part of a consecutive short stretch. It admits candidates up to two daily types behind the strongest root if they preserve the required global brands. Successor beams retain two terminal states when another forecast day remains and one at the horizon. Both ALNS settings use the same forecast policy. At six trials it samples 12 greedy successor layouts, or 16 on a flagged consecutive short day. Forecast ranks use global types, daily types and servings before terminal readiness.

The coverage heuristic estimates earliest time-limited access by brand, gives extra weight to unseen and uniquely located brands, and accounts for usable fuel, separation and road delay. Tanker travel to the patrol's starting cell approximates availability of a fuel refill. The estimate uses the next budget and projected road conditions. It models individual access. Successor route sampling estimates the team's shared workload. The separate, cheaper readiness used for ALNS finalist retention is a proxy. The higher cap dropped the stronger Day 1 candidate before it reached the coverage forecast, so the evidence points to retention and ranking.

Independent reforecasting of each submitted action matrix gave these next-day predictions. Mean absolute error is 0.56 brands for A and 0.67 for D over nine forecasts. The same errors apply to the two-day sums because the first day's score is exact. Predicted roads matched exact next-day replay in the fixed-state experiments.

| Forecast after day | A prediction → realized | D prediction → realized |
|---:|---|---|
| 1 | 29 → 31 | 29 → 29 |
| 2 | 32 → 32 | 32 → 32 |
| 3 | 32 → 32 | 32 → 32 |
| 4 | 30 → 31 | 29 → 31 |
| 5 | 32 → 32 | 32 → 32 |
| 6 | 28 → 29 | 28 → 29 |
| 7 | 29 → 30 | 22 → 25 |
| 8 | 32 → 32 | 32 → 32 |
| 9 | 32 → 32 | 32 → 32 |

The horizon controls held the budget at 10 seconds and varied only the lookahead policy at each cap. Selective depth three applied when both upcoming budgets were at most 75% of the schedule median, selecting Day 6 on this board. The table gives next-day mean absolute error and complete wall time. At 800 iterations, selective extension recovered four Day 8 types and improved on the two-day D policy. It remained three daily types behind A. At 400, both extensions lost cumulative coverage.

| Base iterations | Horizon | Complete score | Next-day error | Match wall seconds |
|---:|---|---|---:|---:|
| 400 | Two days | 32 / 313 / 389 | 0.56 | 17.202 |
| 400 | Three days | 32 / 308 / 376 | 0.89 | 32.695 |
| 400 | Selective extension | 32 / 312 / 396 | 0.67 | 19.175 |
| 800 | Two days | 32 / 306 / 367 | 0.67 | 19.379 |
| 800 | Three days | 32 / 308 / 356 | 0.78 | 37.986 |
| 800 | Selective extension | 32 / 310 / 372 | 0.67 | 21.021 |

[A terminal evaluations and reforecasts](../runtime/replays/stage35/analysis/forecasts-A.json) · [D terminal evaluations and reforecasts](../runtime/replays/stage35/analysis/forecasts-D.json) · [Horizon controls](../runtime/replays/stage35/horizon/)

## F. Fixed starting states and cross-policy replay

These comparisons ran both planners at **10 seconds** with the same exact starting state, seed 42, depth two, recovery and four workers. At 400 iterations this is B. At 800 it is D. Records contain exact matrices, terminal positions and fuel, tanker endpoints, roads, forecast tuples, readiness, and native wall times. Each terminal state was also continued for one day using Configuration A. Each table entry shows immediate types/servings and the following day's realized types in parentheses.

| Day | A start, 400 | A start, 800 | D start, 400 | D start, 800 |
|---:|---|---|---|---|
| 1 | 32/45 (31) | 32/40 (29) | 32/45 (31) | 32/40 (29) |
| 2 | 31/32 (32) | 31/32 (32) | 29/30 (32) | 29/30 (32) |
| 3 | 32/49 (32) | 32/32 (32) | 32/39 (32) | 32/37 (32) |
| 4 | 32/35 (31) | 32/35 (31) | 32/40 (31) | 32/40 (31) |
| 5 | 31/35 (32) | 31/35 (32) | 31/32 (32) | 31/34 (32) |
| 6 | 32/38 (29) | 32/34 (28) | 32/40 (28) | 32/40 (30) |
| 7 | 29/30 (30) | 29/30 (30) | 30/30 (28) | 29/29 (25) |
| 8 | 30/31 (32) | 30/30 (32) | 25/26 (32) | 25/26 (32) |
| 9 | 32/49 (32) | 32/43 (32) | 32/39 (32) | 32/43 (32) |
| 10 | 32/45 | 32/45 | 32/48 | 32/48 |

D's Day 7 shows a same-state coverage regression. With common continuation, 400 iterations gave 30 + 28 over Days 7–8 and 800 gave 29 + 25. The plans from A's Day 8 start both realized 62 cumulative daily types with common continuation, despite forecasts of 32 / 62 / 64 and 32 / 62 / 68. [A fixed states](../runtime/replays/stage35/frozen-details/fixed-A.json) · [D fixed states](../runtime/replays/stage35/frozen-details/fixed-D.json)

| Exact prefix → continuation | Complete score | Day 2 | Day 7 | Day 8 |
|---|---|---:|---:|---:|
| A through Day 1 → D | 32 / 308 / 376 | 31 | 30 | 24 |
| D through Day 1 → A | 32 / 307 / 358 | 29 | 29 | 27 |
| A through Day 6 → D | 32 / 313 / 382 | 31 | 29 | 30 |
| D through Day 6 → A | 32 / 310 / 363 | 29 | 30 | 28 |
| A through Day 7 → D | 32 / 313 / 383 | 31 | 29 | 30 |
| D through Day 7 → A | 32 / 306 / 362 | 29 | 29 | 25 |

Swapping just the Day 1 prefix exchanged the Day 2 coverage results. The Day 8 loss also developed later. A through Day 1 followed by D still fell to 24 on Day 8, while A through Day 6 followed by D preserved 30. Switching to A after D's Day 6 recovered three Day 8 types, whereas switching after Day 7 preserved the 25-type outcome. Each prefix and continuation was simulated as one trajectory. [Cross-policy replays](../runtime/replays/stage35/frozen-details/)

## G. Performance and deadline handling

First-run corrected timings follow. The ALNS phase includes worker search, exact finalist validation and finalist forecasts. Seed lookahead includes the one-day seed search on Day 10. Replays give both repetitions and every phase per day.

| Experiment | Native planning | Seed lookahead | ALNS phase | Worker wall within ALNS | Recovery | Median day | Max day | ALNS iterations | Iterations/s in ALNS phase |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A | 17.236 s | 8.524 s | 7.578 s | 1.810 s | 1.134 s | 1.926 s | 2.281 s | 18,400 | 2,428 |
| B | 17.179 s | 8.432 s | 7.557 s | 1.772 s | 1.190 s | 1.892 s | 2.404 s | 18,400 | 2,435 |
| C | 19.077 s | 8.745 s | 9.036 s | 3.024 s | 1.296 s | 2.005 s | 2.829 s | 36,800 | 4,073 |
| D | 19.355 s | 8.447 s | 9.533 s | 3.460 s | 1.375 s | 2.053 s | 2.700 s | 36,800 | 3,860 |
| E | 17.822 s | 8.750 s | 7.919 s | 1.802 s | 1.153 s | 1.910 s | 2.389 s | 18,400 | 2,324 |
| F | 20.819 s | 8.181 s | 11.894 s | 6.091 s | 0.744 s | 2.151 s | 2.824 s | 73,600 | 6,188 |

| Base iterations | Changed ALNS proposals | Exact ALNS finalist checks | Worker best updates | Forecast winner updates | Recovery attempts | Exact recovery checks / winner updates |
|---:|---:|---:|---:|---:|---:|---|
| 400 | 13,326 | 160 | 510 | 23 | 33,661 | 17 / 2 |
| 800 | 26,417 | 160 | 552 | 15 | 70,756 | 24 / 2 |
| 1,600 | 53,841 | 160 | 705 | 31 | 54,268 | 9 / 0 |

All four workers reached their scaled iteration caps in the corrected matrix. Each ALNS day stopped at 16 forecasts with zero exact simulator rejections. The seed phase used its layout limits and completed the available horizon. Recovery either skipped full-coverage days, exhausted its pool, found an empty pool, or reached its 14-check cap. At A, the recovery tree-cache hit rate was 96.7%, alternative-cache hit rate 82.2%, and generation count 7,478 alternatives. The main ALNS tree-cache hit rate exceeded 99.99%. The earlier `Grid::fuel_routes` hotspot concerns cost per layout, while the reproduced regression concerns shortlist and terminal quality.

The final A runs took 16.614 and 19.391 seconds end to end offline. Their slowest planned day was 2.847 seconds, leaving 2.153 seconds inside the five-second native budget. Archived practice A measured solver wall time up to 3.085 seconds, state retrieval up to 7.242 seconds and acknowledgment up to 14.585 seconds from runner start. Overhead after the solver reached 10.570 seconds. The server's practice response-time score was 0.0.

Active mode applies the configured margin or the largest recent dispatch overhead plus 0.25 seconds, whichever is greater. The runner rechecks the day and remaining time before submission. Native workers and optional search phases share an absolute deadline and keep exact validated plans available at cancellation. Final simulation, serialization and thread joining can extend beyond a cooperative cutoff by their remaining work. Active network latency and scheduler delays are outside the offline timing measurements. A deliberately truncated multiworker regression test returned an exact valid plan and recorded worker deadline exits. [Per-day search metrics](../runtime/replays/stage35/corrected/) · [Archived dispatch timings](../runtime/replays/stage35/practice-A.json)

## H. Engineering summary and robustness

- **Checkpoint.** The tag `stage-3-recovery-32-313-389` is in a verified Git bundle and an independent checkout. The production worktree is based on the original commit. The executable was copied before edits. [Stage 3 Git bundle](../runtime/replays/stage35/stage3-checkpoint.bundle) · [Frozen Stage 3 executable](../runtime/replays/stage35/hexudon_solver.stage3)
- **Confirmed defects.** The inner ALNS merge could run a 17th forecast despite the 16-forecast limit. In frozen A this happened on Day 8. Recovery could select a legal route and retain the prior route's forecast in the public lookahead fields. On frozen A Day 2 those fields said `[31, 31]` while recovery had selected `[31, 32]`. A baseline rank could also pair a previously reported objective with the new forecast's readiness. The code now checks the cap before each finalist, compares complete ranks, and publishes the accepted forecast. [ALNS selection](../cpp/src/alns.hpp) · [Lookahead reporting](../cpp/src/lookahead.hpp) · [Recovery selection](../cpp/src/traffic.hpp)
- **Deadline and benchmark changes.** The planner shares a single planning deadline across the seed planner, ALNS and recovery. Worker metrics, forecast and recovery termination reasons, path-cache counts and immutable checkpoints are exposed for tests and offline replay. The existing internal ALNS JSON object supports fixed cooling for diagnostics. The offline driver reuses the frozen replay and independent traffic diagnostics. [Planning deadline](../cpp/src/planner.hpp) · [Path cache](../cpp/src/alns_routes.hpp) · [Native options](../cpp/src/bridge.hpp) · [Native dispatch](../cpp/src/main.cpp) · [Benchmark probe](../cpp/src/benchmark.hpp) · [Benchmark driver](stability.py)
- **Tests.** The frozen checkout passed **82/82**. The corrected worktree passed **87/87**, including five additions for settings propagation, forecast cap enforcement, fixed-cooling incumbent preservation, parallel deadline fallback and final recovery reporting. All full-match, fixed-state and cross-policy actions passed the C++ simulator. The A and D traces also matched the independent checks for fuel events, stock, brand counts and road occupancy. [Tests](../tests/test_cpp_solver.py) · [Replay artifact index](../runtime/replays/stage35/index.json)

Stage 2 was independently rebuilt from `6f78977` using the same release flags. Each board used its frozen roles and initial state with the same 5-second, 400-iteration, four-worker, seed-42 settings for the three versions. The primary board and secondary board 1 had two repetitions per version. Boards 2 and 3 had one each. The measured time is the whole offline run, with exact validation outside the timed subprocess.

| Board | Stage 2 score and wall time | Frozen recovery score and wall time | Corrected recovery score and wall time |
|---|---|---|---|
| Primary | 32 / 311 / 380 · 16.245, 15.910 s | 32 / 313 / 389 · 19.419, 20.197 s | 32 / 313 / 389 · 16.614, 19.391 s |
| Secondary 1 | 32 / 320 / 485 · 20.587, 20.605 s | 32 / 320 / 485 · 19.891, 20.193 s | 32 / 320 / 485 · 19.833, 19.959 s |
| Secondary 2 | 32 / 318 / 441 · 19.253 s | 32 / 318 / 441 · 18.491 s | 32 / 318 / 441 · 18.887 s |
| Secondary 3 | 32 / 318 / 375 · 20.247 s | 32 / 318 / 375 · 18.905 s | 32 / 318 / 375 · 19.916 s |

Every version returned the same actions on each secondary board, with zero ALNS simulator rejections. Next-day coverage error was 0.00, 0.22 and 0.33 brands respectively across versions. On the primary board, Stage 2 collected 28 and 29 on Days 7 and 8 and recovery collected 29 and 30. These results cover four single-team starts. The effect of opponent traffic and active round-trip delays remains unmeasured. Use the fixed-state and cross-policy comparisons to evaluate future changes to terminal fuel or traffic. [Stage 2 primary](../runtime/replays/stage35/stage2-primary/) · [Secondary 1](../runtime/replays/stage35/secondary-runs/) · [Secondary 2](../runtime/replays/stage35/secondary-2-runs/) · [Secondary 3](../runtime/replays/stage35/secondary-3-runs/)

On secondary board 1, both expanded-budget runs preserved all 320 daily types and lost five servings, scoring **32 / 320 / 480** at 20.041 and 19.625 seconds. The corrected `stage2` profile also reproduced every action of the rebuilt Stage 2 primary replay. The original and corrected `traffic` profiles on the primary board both produced **32 / 311 / 380** with identical actions at 23.546 and 23.608 seconds. [Expanded budget on secondary 1](../runtime/replays/stage35/secondary-runs/expanded/) · [Profile replay checks](../runtime/replays/stage35/profiles/)

Run the following commands with a fresh output directory to reproduce the matrix and state controls. Selecting the frozen executable for the matrix, fixed-state and cross-policy runs reproduces the original policy. The checkpoint probe is available in the corrected executable.

```sh
./run.sh --test
python3 -m benchmarks.stability matrix --binary build/hexudon_solver \
  --output runtime/replays/stage35-repeat
python3 -m benchmarks.stability fixed --binary build/hexudon_solver \
  --reference-dir runtime/replays/stage35-repeat \
  --output runtime/replays/stage35-repeat/frozen-details --continue-one-day
python3 -m benchmarks.stability cross --binary build/hexudon_solver \
  --reference-dir runtime/replays/stage35-repeat \
  --output runtime/replays/stage35-repeat/frozen-details
python3 -m benchmarks.stability checkpoints --binary build/hexudon_solver \
  --reference-dir runtime/replays/stage35-repeat \
  --output runtime/replays/stage35-repeat/analysis
```

## I. Recommended environment

**Best offline on the primary board** is **32 / 313 / 389**, shared by A, B and E. **Best verified practice** is A at **32 / 313 / 389**. **Recommended production configuration** is A on the corrected source. It reproduced the verified actions and has the shortest configured native ceiling among those tied scores. Use these search settings alongside the existing connection and role settings.

```dotenv
HEXUDON_SECONDS=5
HEXUDON_TRIALS=6
HEXUDON_SEED=42
HEXUDON_LOOKAHEAD=2
HEXUDON_TERMINAL_HEURISTIC=coverage
HEXUDON_ALNS_ITERATIONS=400
HEXUDON_ALNS_WORKERS=4
HEXUDON_TRAFFIC_PROFILE=recovery
HEXUDON_DEADLINE_MARGIN=2
```
