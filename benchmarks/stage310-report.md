# Stage 3.10 competitive solver

Keep **Recovery** as the software default. At five seconds, **ASE** added 55 and 21 servings at the two paired Hard V1–V2 starts with exact coverage held. It also won on Very Hard V1–V2, Medium V3, Hard V3 and the Medium live variant. On Medium V1–V2 it lost two and one daily brands at the same starts across the seat exchange. The automatic policy permits ASE in a narrow Hard-like range and uses Recovery for Medium V1–V2. Predictive and Hybrid remain selectable experiments. [Machine-readable results](stage310-results.json)

## Active execution

`HEXUDON_SOLVER_POLICY` accepts `recovery`, `ase`, `predictive`, `hybrid` and `auto`. An absent policy selects Recovery. Unknown values are configuration errors. Python verifies experimental-policy support in the installed binary before fetching game state, then sends the selected setting through the normal Active planning call. The runner exact-simulates the native matrix again, checks its day and schema and uses the existing fresh-state, duplicate prevention and acknowledgement sequence before recording a submission. Explicit legacy traffic profiles still apply. With the traffic profile unset, Python runtime settings use the Recovery profile. [Configuration](../hexudon/config.py) · [Active runner](../hexudon/runner.py) · [Native dispatch](../cpp/src/main.cpp)

Predictive and Hybrid use the positions and roles in the daily response and the immediately preceding acknowledged observation when it is available. The runner reads its existing local day file on restart. It reuses only the checkpoint’s verified own-road occupancy and keeps the configured participant count. The normalizer passes opponent IDs, roster slots, positions and roles to the model. The model works without opponent fuel and uses H2 historical carry when positions are unusable. Single-team transitions and final days use the applicable H0 path. Prediction requires zero additional HTTP requests. [Observation normalization](../cpp/src/bridge.hpp) · [Forecast context](../cpp/src/traffic_prediction.hpp)

Daily reports identify `requested`, `selected`, `effective`, `plan_source`, the selection rationale and any fallback reason. Hybrid can return `bounded_recovery_incumbent` as an ordinary comparison result. The report gives the configured allowance and actual elapsed time of that incumbent. If experimental native execution or exact validation fails, the Active runner can retry Recovery within the original remaining solver allowance. The validated full-day wait remains available when search recovery fails or the allowance is too short. A deadline that has already expired prevents submission. [Runtime tests](../tests/test_stage310.py)

## Hybrid budget and acceptance

Hybrid gives Recovery three fifths of the shared native search interval. It warms the existing adaptive batches and serving refinement with the returned legal routes. The adaptive phase recomputes its point forecast under P or H2. It reuses the joint route model and existing operator path caches. The final comparison reserves up to one eighth of the interval, capped at one second, and can use time left from earlier phases. Short budgets under 120 ms use the ordinary Recovery path when the full portfolio would otherwise apply. [Policy implementation](../cpp/src/solver_policy.hpp)

Both finalist matrices undergo exact simulation. Their common comparison uses Stage 3.8 expected, optimistic and pessimistic road snapshots with the same predictor, sampling seeds and four-layout, two-day forecasts. The snapshots depend on each candidate’s own exact road stay. The challenger must preserve current brand sets and each scenario’s forecast coverage. The opening readiness checks consider access to brands, fuel and tanker reachability. Scenario ranking orders match-wide brands, cumulative daily brands and servings before positioning, reserve fuel and congestion preferences. Incomplete comparison keeps the incumbent. On the final day, ASE and Hybrid use exact immediate score, with terminal readiness omitted. The arena reports first-three-component ties and measures subprocess time separately from the organizer’s cumulative response-time tiebreaker. [Scenario model](../cpp/src/robust_forecast.hpp) · [Exact simulation](../cpp/src/simulator.hpp)

## Execution qualification

All 175 existing tests and 13 new tests passed. The new tests exercise real native dispatch and exact Active POST validation with a fake server, all five policy settings, short deadlines, common-scenario interruption, missing rosters, single-team and final-day dispatch, Recovery retry, validated wait and restart using old checkpoint fields. The archived matrices replayed deterministically to **32 / 313 / 389** over ten practice days and **25 / 150 / 582** over six Technical Check days with 47 refuels. The Technical Check JSON reproduced byte for byte. All 53 scripted synthetic days passed native and independent replay. [Tests](../tests/test_stage310.py) · [Technical Check archive](stage37c-results.json)

The exact offline arena accepted and independently replayed all **1,214 team-days in 29 matches**. It recorded zero invalid submissions, offline deadline misses or unexpected execution fallbacks. History and acknowledgement behavior was exercised through the fake Active API. All qualification was local. [Execution counts and build hashes](stage310-results.json)

In isolated timed B0 planning on CPUs 8–11, both frozen Recovery and the production Recovery path regenerated all ten practice matrices and scored **32 / 313 / 389**. An earlier run pinned to the two siblings of one core shared that allocation with budget-scaling work. Frozen Recovery reproduced the matrices in that run and the current timed path scored **32 / 310 / 371** with one matching matrix. The latter had four lookahead deadline exits. This is a measured sensitivity to the run conditions and a reason to use the deterministic replay for exact regression checks. [Practice evidence](stage310-results.json)

## Technical Check fixed states

All focused runs used the six-day archive’s confirmed starts, own history and authoritative 24 participants, with only previous observations available to a predictor. The first screen used Days 6, 5 and 3. The four values for each policy show the three scores and their sum. All plans collected 25 daily brands on every start. Times are sums of the three subprocess wall times. [Fixed-state evidence](stage310-results.json)

| Policy | B0 servings on 6, 5, 3 | B0 wall s | ENV17 servings on 6, 5, 3 | ENV17 wall s |
| --- | ---: | ---: | ---: | ---: |
| R | 91, 83, 85 = 259 | 5.18 | 92, 87, 88 = 267 | 57.49 |
| A | 92, 83, 85 = 260 | 6.16 | 92, 87, 88 = 267 | 66.43 |
| P | 91, 83, 85 = 259 | 4.91 | 92, 87, 88 = 267 | 57.08 |
| H | 92, 83, 85 = 260 | 5.89 | 92, 87, 88 = 267 | 54.28 |
| AUTO | 91, 83, 85 = 259 | 5.12 | 92, 87, 88 = 267 | 58.48 |

At B0, the six-start expansion gave R **25 / 150 / 557** and A **25 / 150 / 563**. ASE accepted four improvements across Days 1, 2 and 6 for six total servings. The focused Hybrid gain was the final-day ASE path. The non-final Hybrid runs kept the bounded Recovery incumbent. The shorter search delivered the same focused ENV17 score, with a weaker Day 5 terminal state of 351 fuel units and one patrol below the static tanker-fuel bound versus Recovery’s 422 and zero. ENV17 Recovery reproduced all three focused archived matrices. These frozen starts measure daily potential and leave the recorded 582-serving result as the archive benchmark. [Fixed-state evidence](stage310-results.json)

On the three focused B0 starts, reported post-layout forecast and validation work totaled 2.02 s for R, 2.44 s for A, 1.90 s for P and 2.13 s for H. These totals sum the ALNS, Recovery, adaptive and comparison counters. The predictor’s initialization, projection and telemetry counters totaled 5.46 ms for P and 1.90 ms for H. Projection time can be part of the search counters. In closed-loop Hybrid screening, the 26 multiplayer portfolio days spent a median 0.412 s obtaining the bounded incumbent. The common comparison took 0.171 s in total, with a 0.038 s maximum. It promoted six challengers, rejected two and had no challenger on eighteen days. [Phase timing and terminal evidence](stage310-results.json)

## Closed-loop quality at B0

Each lead policy used six trials, seed 42 with day offsets, depth two, 400 base ALNS iterations, four workers and a five-second cap. Opponents used frozen Recovery, Stage 2 ALNS, Traffic and lookahead binaries and options. The Hard V1–V2 and Medium V1–V2 pairs used separate starting positions, swapped the candidate with lead Recovery and reversed invocation order. Scores are global brands / cumulative daily brands / servings. Runtime columns give candidate median and p95 subprocess seconds. [Arena evidence](stage310-results.json)

| Fixture and order | ASE | Frozen Recovery | Result | Median / p95 s |
| --- | ---: | ---: | --- | ---: |
| Medium V1–V2 | 20 / 125 / 169 | 20 / 132 / 169 | Loss | 0.49 / 0.67 |
| Medium V1–V2 swapped | 20 / 131 / 160 | 20 / 127 / 165 | Win | 0.55 / 0.72 |
| Hard V1–V2 | 24 / 192 / 471 | 24 / 192 / 437 | Win | 2.59 / 2.90 |
| Hard V1–V2 swapped | 24 / 192 / 458 | 24 / 192 / 416 | Win | 2.75 / 3.19 |
| Very Hard V1–V2 | 32 / 306 / 550 | 32 / 306 / 519 | Win | 4.72 / 4.86 |
| Medium V3 | 18 / 126 / 334 | 18 / 126 / 311 | Win | 0.96 / 1.37 |
| Hard V3 | 26 / 208 / 841 | 26 / 208 / 834 | Win | 5.01 / 5.01 |
| Easy V1–V2 | 16 / 96 / 421 | 16 / 96 / 431 | Loss | 4.66 / 4.95 |
| Medium live variant | 16 / 107 / 177 | 16 / 107 / 161 | Win | 0.47 / 0.72 |
| Forked Bridges | 11 / 51 / 63 | 11 / 51 / 63 | Tie | 0.05 / 0.08 |
| Forked Bridges swapped | 11 / 52 / 65 | 11 / 51 / 58 | Win | 0.05 / 0.05 |
| Staggered Ridge | 11 / 55 / 120 | 11 / 55 / 123 | Loss | 0.10 / 0.13 |
| Staggered Ridge swapped | 11 / 55 / 124 | 11 / 55 / 126 | Loss | 0.10 / 0.11 |

ASE finished **8–4–1** at B0. The Hard V1–V2 same-seat deltas were **0 / 0 / +55** and **0 / 0 / +21**. Medium V1–V2 deltas were **0 / −2 / +4** and **0 / −1 / −9**. The Easy loss repeats the downside on a different CPU allocation from Stage 3.9’s initial Easy win. [Stage 3.9 evidence](stage39-report.md) · [Stage 3.10 match rows](stage310-results.json)

| Screening fixture | Predictive and its frozen Recovery | Hybrid and its frozen Recovery |
| --- | --- | --- |
| Medium V1–V2 | 20 / 125 / 176 vs. 20 / 129 / 167 | 20 / 126 / 175 vs. 20 / 130 / 171 |
| Medium V1–V2 swapped | 20 / 131 / 166 vs. 20 / 127 / 167 | 20 / 131 / 165 vs. 20 / 126 / 179 |
| Medium V3 | — | 18 / 126 / 322 vs. 18 / 126 / 315 |
| Forked Bridges | 11 / 50 / 65 vs. 11 / 52 / 65 | 11 / 49 / 58 vs. 11 / 51 / 60 |
| Staggered Ridge | 11 / 55 / 123 vs. 11 / 55 / 124 | 11 / 55 / 126 vs. 11 / 55 / 124 |

Predictive finished **1–3–0**. It lost two daily brands at Medium’s first same seat and gained two at the second. Hybrid finished **3–2–0**. Its Medium same-seat deltas were **0 / 0 / −4** and **0 / +1 / −6**. It delivered less of a Medium V3 gain than ASE and lost two brands in the Forked Bridges head-to-head. Combined with the fixed-state screen, these results ended Hybrid tuning and wider qualification. [Predictive and Hybrid evidence](stage310-results.json)

### Why Medium V1–V2 is sensitive

The fixture has three patrols, 33 fuel capacity and 20 brands at 20 locations. Missing an opening route can cost an entire brand. In the second start, ASE’s Day 6 adaptive batch moved its plan from 20 brands / 23 servings to 20 / 29. It forecast 17 brands on Day 7 and actually collected 18. Recovery at that same start collected 19. Under either observed Day 7 road snapshot, an exact single-day search still got 18 from the ASE terminals and 19 from the Recovery terminals. The actual first refill moved from step 2 to step 25. The coverage gap followed the successor positions and fuel under both road snapshots. [Successor controls](stage310-results.json)

The first start had a different failure mode. Its Day 5 plan forecast 20 brands on Day 6, then the closed-loop planner delivered 17. A single-day search recovered all 20 in all four combinations of terminal state and road snapshot. The Day 5 plan recorded zero accepted post-Recovery adaptive batches. The evidence indicates an interaction between the successor search horizon and the earlier trajectory. Forecast preservation alone gives no guarantee about realized coverage. [Successor controls](stage310-results.json)

## Configuration scaling

ENV17 uses 50 trials, depth four, 100,000 base iterations and eight workers. The fixed-state limits were the actual archived allowances, 26.422–26.615 s on the three screened days. The ENV13 comparison uses the locally retained six-trial, depth-three, 400-iteration, four-worker recipe under the same allowances. The retained file gives the parameters but carries no ENV13 label. Both scaled arena tests gave the lead policies a matched 26.5 s cap and kept the other seats at B0. [Settings and measured runtimes](stage310-results.json)

| Medium V3 | Recovery | ASE | Serving delta | ASE median / p95 s |
| --- | ---: | ---: | ---: | ---: |
| B0 | 18 / 126 / 311 | 18 / 126 / 334 | +23 | 0.96 / 1.37 |
| ENV13 | 18 / 126 / 305 | 18 / 126 / 322 | +17 | 2.00 / 3.27 |
| ENV17 | 18 / 126 / 310 | 18 / 126 / 322 | +12 | 17.89 / 25.89 |

ASE kept a serving edge at all three Medium V3 settings. Its five-second configuration also had the strongest score in these runs. On the focused Technical Check starts ENV13 matched the B0 scores and ENV17 tied across all five policies. These comparisons support using B0 for the competition profiles. [Scaling evidence](stage310-results.json)

## Automatic selection and sensitivity

Auto selects ASE under the full five-second B0 recipe with seed 42 and the production day offset, with at least eight participants, four patrols and one tanker, at least 24 brands, roads covering at least a quarter of the board, capacity of at least width plus height and serving stock for at least three visits per brand in aggregate. These conditions capture large serving headroom and the tested role and fuel regime. The selector uses Recovery elsewhere. Its high-coverage-risk rationale identifies near-single-location brands with three or fewer patrols and fuel capacity below the board span. [Selector](../cpp/src/solver_policy.hpp)

On Hard V1–V2, Auto at seed 42 selected ASE throughout and repeated **24 / 192 / 471** against **24 / 192 / 437** on CPUs 0–3. All eight candidate matrices matched the earlier ASE run on CPUs 4–7. In the Medium V1–V2 pair Auto chose Recovery on all 14 candidate-days and matched the frozen scores at both comparable seats. It abstains in the Very Hard, Medium V3 and Hard V3 cases where explicit ASE had measured wins. The gate favors evidence from paired starts over those opportunities. [Automatic selection evidence](stage310-results.json)

The prototype selected ASE at seed 271 and lost **24 / 192 / 455** to **24 / 192 / 467**. The swapped explicit ASE control won **24 / 192 / 481** to **24 / 192 / 457**. Coverage was equal throughout, and the serving deltas at the same starts fell from +55 / +21 to −2 / +14. The original selector overgeneralized the serving gain across seeds. The shipping gate uses Recovery outside the measured seed-42 schedule. Explicit ASE remains available at any configured seed. [Seed comparison](stage310-results.json)

## Production configurations

Use this common B0 configuration for 30, 45 and 60 second windows. Keep the match connection fields and any organizer-required role assignment in the team's existing `.env`. Set the policy from the table. The five-second cap leaves nominal margins of 25, 40 and 55 seconds before observation and network costs. The runner also derives a per-day cap from the actual remaining time and its configured three-second margin. [Environment example](../.env.example)

```dotenv
# Retain the team values for HEXUDON_BASE_URL, HEXUDON_TOKEN, HEXUDON_GAME_ID,
# HEXUDON_TEAM_ID and any explicit HEXUDON_AGENT_TYPES assignment.
HEXUDON_MODE=active
HEXUDON_SOLVER=cpp
HEXUDON_CPP_BINARY=build/hexudon_solver
HEXUDON_TRAFFIC_PROFILE=recovery
HEXUDON_SOLVER_POLICY=recovery
HEXUDON_SECONDS=5
HEXUDON_TRIALS=6
HEXUDON_SEED=42
HEXUDON_LOOKAHEAD=2
HEXUDON_TERMINAL_HEURISTIC=coverage
HEXUDON_ALNS_ITERATIONS=400
HEXUDON_ALNS_WORKERS=4
HEXUDON_TIMEOUT=15
HEXUDON_POLL_SECONDS=0.3
HEXUDON_DEADLINE_MARGIN=3
HEXUDON_RUNTIME_DIR=runtime
```

| Profile | 30 s policy | 45 s policy | 60 s policy | Qualification |
| --- | --- | --- | --- | --- |
| Safe fallback | `recovery` | `recovery` | `recovery` | Offline qualified across the tested families |
| Competitive default | `recovery` | `recovery` | `recovery` | Offline qualified for an unknown board |
| Aggressive ASE | `ase` | `ase` | `ase` | Conditional on matched Hard-like conditions or explicit risk acceptance on the other winning maps |
| Predictive | `predictive` | `predictive` | `predictive` | Experimental |
| Hybrid | `hybrid` | `hybrid` | `hybrid` | Experimental |
| Automatic | `auto` | `auto` | `auto` | Conditional on the measured Hard-like range and B0 recipe |

Set `HEXUDON_SOLVER_POLICY=ase` for a deliberate switch on Hard V1–V2. Very Hard V1–V2, Medium V3 and Hard V3 support a measured manual ASE option with less seat or seed evidence. The Medium live variant has one directly measured win. Keep Recovery for Medium V1–V2, Easy and an unknown board. The shell environment takes precedence over `.env` and can switch the profile for a restart. The restart uses the same match directory and acknowledges each day once. [Runner](../hexudon/runner.py) · [Qualification](stage310-results.json)

## Reproduction

Run these commands from the repository root. Benchmarks use local fixtures, frozen source revisions and the offline arena. Exact replays are deterministic. Timed searches can explore a different prefix as CPU conditions change. [Benchmark entry point](stage310.py)

```sh
sh cpp/build.sh --if-needed
sh cpp/build.sh --arena --if-needed
python3 -m unittest discover -s tests
out=runtime/stage310-repro
mkdir -p "$out"

python3 -m benchmarks.stage37c --output "$out/technical-check.json"
cmp benchmarks/stage37c-results.json "$out/technical-check.json"
python3 -m benchmarks.stage36 --output "$out/scripted"
python3 -m benchmarks.stage310 regress --scripted "$out/scripted" --output "$out/regressions.json"
python3 -m benchmarks.stage310 practice --output "$out/practice-isolated.json"

python3 -m benchmarks.stage310 fixed --profiles B0 ENV17 --output "$out/screen.json"
python3 -m benchmarks.stage310 fixed --profiles B0 --days 1 2 4 \
  --policies recovery ase --output "$out/fixed-b0-expansion.json"
python3 -m benchmarks.stage310 fixed --profiles ENV13 \
  --policies recovery ase --output "$out/fixed-env13.json"

python3 -m benchmarks.stage310 qualify --policy ase --matches \
  medium-v12 medium-v12-swap hard-v12 hard-v12-swap medium-v3 --output "$out/ase-primary.json"
python3 -m benchmarks.stage310 qualify --policy ase --matches \
  very-hard-v12 easy-v12 medium-v12-live-variant forked-bridges forked-bridges-swap \
  staggered-ridge staggered-ridge-swap hard-v3 --output "$out/ase-tail.json"
python3 -m benchmarks.stage310 qualify --policy predictive --matches \
  medium-v12 medium-v12-swap forked-bridges staggered-ridge --output "$out/predictive-screen.json"
python3 -m benchmarks.stage310 qualify --policy hybrid --matches \
  medium-v12 medium-v12-swap medium-v3 forked-bridges staggered-ridge --output "$out/hybrid-screen.json"
python3 -m benchmarks.stage310 medium --paired "$out/ase-primary" --output "$out/medium-successors.json"

python3 -m benchmarks.stage310 qualify --profile ENV13 --policy ase --matches medium-v3 --output "$out/scale-env13.json"
python3 -m benchmarks.stage310 qualify --profile ENV17 --policy ase --matches medium-v3 --output "$out/scale-env17.json"
python3 -m benchmarks.stage310 qualify --policy auto --matches hard-v12 medium-v12 medium-v12-swap --output "$out/auto-b0.json"
python3 -m benchmarks.stage310 qualify --policy ase --seed 271 --matches \
  hard-v12 hard-v12-swap --output "$out/ase-seed271.json"
```
