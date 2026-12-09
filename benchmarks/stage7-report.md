# Stage 7 competitive qualification

Stage 7 qualifies the Stage 3.10 production tree at `a14a22f` using the local Technical Check archive and the exact offline arena. Scores are match-wide brands / cumulative daily brands / servings, in organizer priority order. All reported runtimes are local measurements. The organizer’s response-time tiebreaker is outside the arena’s measurements. [Results](stage7-results.json) · [Benchmark](stage7.py)

## Competition decision

Use the manual profiles below and keep Recovery B0 available for every family and for an unknown board. Deltas are against frozen Recovery B0 at seats 1 and 2. The coverage, runtime, and headroom columns describe the highest-scoring qualifying pair. [Complete arena evidence](stage7-results.json)

| Map family | Agents | Selection / daily (s) | Highest-scoring tested pair | Same-seat deltas (seat 1; seat 2) | Coverage regressions | Solver wall median / p95 (s) | Headroom at p95 / worst (s) | Competition profile | Fallback |
| --- | ---: | ---: | --- | --- | --- | ---: | ---: | --- | --- |
| Hard V1–V2 | 5 | 45 / 45 | ASE Balanced | 0 / 0 / +85; 0 / 0 / +41 | None | 16.15 / 21.49 | 23.51 / 22.13 | **ASE Balanced** | Recovery B0 |
| Hard V3 | 7 | 120 / 60 | Recovery Balanced | 0 / 0 / +63; 0 / 0 / +43 | None | 45.56 / 55.00 | 5.00 / 4.31 | **Recovery Light** | Recovery B0 |
| Medium V3 | 5 | 90 / 60 | ASE B0 | 0 / 0 / +3; 0 / 0 / +4 | None | 0.90 / 1.28 | 58.72 / 58.69 | **ASE B0** | Recovery B0 |
| Very Hard V1–V2 | 5 | 45 / 45 | ASE Light | 0 / +6 / −48; 0 / 0 / −3 | None | 13.86 / 14.87 | 30.13 / 29.99 | **ASE Light** | Recovery B0 |
| Medium V1–V2 | 4 | 45 / 45 | ASE B0 | 0 / 0 / +3; 0 / 0 / +8 | One daily brand at each seat, equal totals | 0.46 / 0.69 | 44.31 / 44.28 | **Recovery B0** | Recovery B0 |
| Easy V1–V2 | 7 | 30 / 30 | ASE Light | 0 / 0 / +24; 0 / 0 / +7 | None | 13.95 / 14.64 | 15.36 / 15.33 | **ASE Light** | Recovery B0 |

Hard V3 Recovery Light gained **61 and 42 servings** with full coverage. Its median and p95 were **15.01 / 15.02 s**, and its worst headroom was **44.98 s**. Balanced added only two and one servings over Light at the same seats, with **4.31 s** of worst headroom before Active validation and dispatch. The deadline tradeoff favors Light. On Medium V1–V2, Recovery B0 had a **0.37 / 0.55 s** median and p95 and **44.41 s** of worst headroom. The archived Medium coverage losses favor that profile despite ASE B0’s Stage 7 serving gains. [Paired matches](stage7-results.json) · [Archived Medium coverage](stage310-report.md)

## Search settings and time limits

| Setting | B0 | Light | Balanced | Maximum |
| --- | ---: | ---: | ---: | ---: |
| Configured seconds | 5 | 15 | 60 | 60 |
| Trials | 6 | 18 | 45 | 50 |
| Seed | 42 | 42 | 42 | 42 |
| Lookahead | 2 | 3 | 4 | 4 |
| Base ALNS iterations per worker | 400 | 8,000 | 15,000 | 100,000 |
| ALNS workers | 4 | 4 | 8 | 8 |

Every profile uses the `coverage` terminal heuristic, the `recovery` traffic profile, and the production day seed offset. Balanced extends the supplied Technical Check ENV13 recipe to a 60-second configured cap. Maximum extends the ENV17 recipe to the same configured cap. With a full countdown the 60-second profiles allow 27, 42, and 57 seconds of search in the 30, 45, and 60 second windows, respectively. The arena’s larger-budget screens use 42 and 57 seconds. The Technical Check uses the recorded effective allowances, 26.42–26.66 seconds, for these two profiles. [Profile requests and recorded timing](stage7-results.json)

The Active runner budgets from the current countdown after elapsed observation time. Its configured margin is 3 seconds. For daily actions the runner can increase the search reserve using recent acknowledgement overhead. The native process allowance is up to 0.25 seconds for exit and serialization, bounded by the observed deadline. Production rechecks the current day and time before dispatch. A cap-saturating offline result can leave little time for those checks. [Timing calculation](../cpp/src/runtime.hpp) · [Active runner](../hexudon/runner.py)

## Technical Check fixed starts

Days 3, 5, and 6 contained 75 of the 102 missing servings in the archived **25 / 150 / 582** ENV17 Recovery match. The screen used authoritative starts, road categories, and 24 participants. Every candidate retained all 25 brands on every evaluated start. Times are summed native subprocess wall seconds on the three focus days. [Frozen observations](fixtures/stage37c/technical-check.json) · [Fixed-state results](stage7-results.json)

| Policy | Profile | Day 3 | Day 5 | Day 6 | Focus servings / delta | Focus wall s | Six frozen starts |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| Archived ENV17 Recovery | Recorded | 88 | 87 | 92 | 267 / 0 | 33.92¹ | 25 / 150 / 582 |
| Recovery | B0 | 85 | 83 | 91 | 259 / −8 | 5.03 | — |
| ASE | B0 | 85 | 83 | 92 | 260 / −7 | 5.99 | — |
| Recovery | Light | 88 | 86 | 92 | 266 / −1 | 14.24 | — |
| ASE | Light | 88 | 86 | 92 | 266 / −1 | 15.62 | — |
| Recovery | Balanced | 88 | 87 | 92 | 267 / 0 | 23.50 | 25 / 150 / 580 |
| ASE | Balanced | 88 | 87 | 92 | 267 / 0 | 27.10 | 25 / 150 / 580 |
| Recovery | Maximum | 88 | 87 | 92 | 267 / 0 | 39.45 | — |
| ASE | Maximum | 88 | 87 | 92 | 267 / 0 | 48.77 | — |

¹ The archive entry sums the original runner’s solver wall time. The in-run Maximum Recovery control supplies the runtime comparison for expansion.

Both Balanced policies earned expansion by matching every focused serving count while cutting focus runtime by over 10% against the in-run Maximum Recovery control. Each lost one serving on Day 2 and one on Day 4. Both Maximum policies reproduced all three focused archived action matrices. The six-start sums describe each profile on the archive’s daily starts. The recorded **582** remains the Technical Check closed-loop reference. [Archived score and refuel audit](stage37c-results.json) · [Candidate results](stage7-results.json)

## Closed-loop arena

Each control match starts two frozen Stage 3.10 Recovery B0 leads from distinct positions. A candidate replaces one lead at a time. The other lead, seeded starts, role vectors, participant counts, invocation order, and supplemental policy recipes are fixed within a family. Supplemental seats use frozen Stage 2, Traffic, and Greedy with one-second budgets. The arena resolves each day simultaneously and advances the exact fuel, positions, coverage, and shared road history. Each seat plans from its own pre-resolution observation, with one solver subprocess running at a time. [Arena setup](stage7.py) · [Exact replay checks](multiplayer_metrics.py)

The first seat screens ASE B0 and Recovery Light on all six families. ASE Light also runs on the three highest-priority families and where ASE B0 improves the first seat. Hard V1–V2 and Hard V3 get an additional longer-budget screen on a control observation. A larger profile that preserves the reference brands and adds servings can earn a full match. Candidates earn a second seat by improving the first seat’s score with global and cumulative daily coverage held or improved. The screen moves to the next challenger when a second-seat score falls below its control. [Screen and seat evidence](stage7-results.json)

Final selection ranks tested pairs by their summed scores in organizer order. Eligible pairs preserve match-wide and cumulative daily coverage at each seat, improve the summed score, and leave more than the configured three-second margin before validation in every measured solve. A serving-only loss at one seat can be offset by a stronger paired score. Recovery B0 is the general fallback. A qualifying faster pair can fill that role for its measured family. [Decision logic](stage7.py)

Same-seat deltas compare each candidate with the control score at the same start. Head-to-head scores describe the candidate and the frozen Recovery opponent inside one match. The decision table pools subprocess wall times across the two qualifying seats and uses the inclusive p95. Headroom subtracts that wall time from the published daily window, before validation and network time. Coverage uses the two priority score components, with per-day brand regression details in the results. [Score and timing evidence](stage7-results.json)

- **Hard V1–V2.** ASE Balanced scored 492 and 456 servings with full coverage. On the first seat, ASE B0 gained 69 servings, Recovery Light gained 47, and ASE Light gained 46. On the frozen Day 7 start, Balanced ASE gained two servings over B0 ASE and Maximum ASE gained one. Balanced earned the match and kept more than 22 seconds of measured headroom at both seats. [Hard V1–V2 evidence](stage7-results.json)
- **Hard V3.** Balanced Recovery scored 913 and 908 servings. Light Recovery scored 911 and 907, and ASE Light scored 910 in its first-seat screen. All held full coverage. Balanced gained one serving over Light on the frozen Day 3 start, which earned it a full match. Maximum tied Light on that same start. [Hard V3 evidence](stage7-results.json)
- **Medium V3.** ASE B0 gained three and four servings with full coverage. Both Light policies lost servings at the first seat. [Medium V3 evidence](stage7-results.json)
- **Very Hard V1–V2.** ASE Light added six cumulative daily brands at the first seat and held the second seat’s coverage. Recovery Light added five and held the second seat’s coverage. Organizer score order favors the extra daily brand in the ASE pair. [Very Hard V1–V2 evidence](stage7-results.json)
- **Medium V1–V2.** ASE B0 led Stage 7 with equal aggregate coverage and serving gains at both seats. It dropped one daily brand on Day 7 at seat 1 and on Day 4 at seat 2, with coverage recovered on other days. Both Light policies lost one cumulative daily brand at the second seat. The archived Stage 3.10 paired results placed ASE B0 two and one daily brands behind Recovery with the stronger supplemental opponent mix. Use Recovery B0 on this coverage-sensitive family. [Stage 7 arena results](stage7-results.json) · [Archived Medium comparisons](stage310-report.md)
- **Easy V1–V2.** ASE Light scored 446 and 428 servings with full coverage from both starts. On the first seat, ASE B0 gained six and Recovery Light gained 15 servings. ASE Light’s slowest measured solve left 15.33 seconds in the 30-second window. [Easy V1–V2 evidence](stage7-results.json)

## Auto selector

The production gate tests an exact five-second effective budget, six trials, depth two, coverage, 400 base iterations, four workers, and Recovery traffic without a congestion model. It requires seed `42 + day − 1`, at least eight participants, exactly four patrols and one tanker, at least 24 brands, at least one-quarter road cells, fuel capacity at least the board width plus height, and a serving ceiling of at least three times the brand count. The selector uses Recovery outside this qualification. [Native selector](../cpp/src/solver_policy.hpp) · [Stage 3.10 seed controls](stage310-report.md)

The opening-state probes selected ASE only on Hard V1–V2 at B0. On the same board, Auto selected Recovery at Balanced, with an alternate seed, and after a short countdown reduced the effective B0 allowance to two seconds. Stage 7 supports manual settings for the measured families. Each arena family has one board fixture and one seed schedule. The Hard V1–V2 Balanced gain changes both policy and profile, and the Medium V1–V2 coverage result varies with opponent mix. Retain the existing Auto gate. [Dispatch probes](stage7-results.json) · [Archived seat and seed comparisons](stage310-report.md)

## Regression verification

Both native binaries were rebuilt. All **188** existing tests passed. Exact replay reproduced Practice **32 / 313 / 389** and all ten archived matrices. The Technical Check audit reproduced **25 / 150 / 582**, all six matrices, and all **47** refueling events. Its audit JSON matched the committed Stage 3.7C output byte for byte. [Regression evidence](stage7-results.json)

In the separate timed Practice check, both frozen Stage 3.7B Recovery and production Recovery B0 regenerated all ten archived matrices and the same score. All **53** scripted synthetic days passed native and independent replay with their archived action hashes and case scores. Timed search reproducibility describes this host and run. An absolute search limit can change the explored prefix as CPU load changes. [Timed Practice and scripted results](stage7-results.json)

## Active execution and restart

All **2,098 team-days in 36 closed-loop matches** passed exact arena and independent Python replay. The measured counts were **0 invalid actions**, **0 missed offline deadlines**, and **0 arena fallback team-days**. The largest native tail beyond its effective request was 2.8 ms and the largest subprocess tail was 17.0 ms. Both fit the existing 250 ms process allowance. All 30 Technical Check candidate plans and the arena fixed-state probes also passed exact action and offline deadline checks. [Execution results](stage7-results.json)

The Ryzen 5 7530U host exposed all 12 logical CPUs. Timed workloads ran sequentially, with each solver using its configured ALNS worker count. Arena one-minute host load was 3.22 at the start and 2.47 at the end. The isolated timed Practice run reproduced both baseline executions, including their action hashes. [Host details](stage7-results.json)

Legacy selection validated both hidden and visible inputs for all six families using their published selection windows. The hidden configuration returned one tanker in the final slot, matching the arena. Visible selection moved the tanker on these fixtures and selected two tankers on Easy. The visible probes took at most 4.42 seconds. The arena results measure the hidden-board roster, so visible-board role changes add matchup uncertainty. The local countdown probes accepted a 0.30-second remaining solver allowance and closed the window once remaining time fell below the three-second reserve. [Role and countdown evidence](stage7-results.json)

The existing tests exercise each of the five policies through the Active POST path with mocked transport. They cover exact action validation, observed and shortened countdowns, native process timeouts, Recovery retry within the original allowance, validated wait, and restart after uncertain acknowledgement. The normal runner keeps the same checkpoint identity when the policy or search profile changes. Preserve the base URL, match ID, team ID, mode, and runtime directory on restart. [Active runtime tests](../tests/test_stage36_runtime.py) · [Policy and fallback tests](../tests/test_stage310.py)

Fill the team token, Active game ID, and team ID in the chosen environment file. Check inherited `HEXUDON_*` variables because shell values take precedence over dotenv. Apply the full search profile when switching to the fallback. For the competition, launch one runner using the selected file. With `.env` in the repository root, omit `--env-file`. [Shell precedence and checkpoint implementation](../hexudon/config.py) · [Active runner](../hexudon/runner.py)

```sh
./run.sh run-api --env-file /path/to/match.env --submit --confirm-active
```

## Complete competition environment files

Copy one block per match. An empty `HEXUDON_AGENT_TYPES` keeps Legacy selection. Fill the three team and match placeholders before starting the Active runner.

### ASE Balanced for Hard V1–V2

```dotenv
# Agent selection
HEXUDON_AGENT_TYPES=

# Solver policy
HEXUDON_SOLVER_POLICY=ase

# Search configuration
HEXUDON_SECONDS=60
HEXUDON_TRIALS=45
HEXUDON_SEED=42

# Multi-day lookahead
HEXUDON_LOOKAHEAD=4
HEXUDON_TERMINAL_HEURISTIC=coverage

# Global ALNS
HEXUDON_ALNS_ITERATIONS=15000
HEXUDON_ALNS_WORKERS=8

# Traffic-aware routing
HEXUDON_TRAFFIC_PROFILE=recovery

# Runtime configuration
HEXUDON_BASE_URL=https://hexudon.hairbui76.id.vn
HEXUDON_TOKEN=REPLACE_WITH_TEAM_TOKEN
HEXUDON_GAME_ID=REPLACE_WITH_ACTIVE_GAME_ID
HEXUDON_TEAM_ID=REPLACE_WITH_TEAM_ID
HEXUDON_MODE=active
HEXUDON_TIMEOUT=15
HEXUDON_POLL_SECONDS=0.5
HEXUDON_DEADLINE_MARGIN=3
HEXUDON_RUNTIME_DIR=runtime
```

### Recovery Light for Hard V3

```dotenv
# Agent selection
HEXUDON_AGENT_TYPES=

# Solver policy
HEXUDON_SOLVER_POLICY=recovery

# Search configuration
HEXUDON_SECONDS=15
HEXUDON_TRIALS=18
HEXUDON_SEED=42

# Multi-day lookahead
HEXUDON_LOOKAHEAD=3
HEXUDON_TERMINAL_HEURISTIC=coverage

# Global ALNS
HEXUDON_ALNS_ITERATIONS=8000
HEXUDON_ALNS_WORKERS=4

# Traffic-aware routing
HEXUDON_TRAFFIC_PROFILE=recovery

# Runtime configuration
HEXUDON_BASE_URL=https://hexudon.hairbui76.id.vn
HEXUDON_TOKEN=REPLACE_WITH_TEAM_TOKEN
HEXUDON_GAME_ID=REPLACE_WITH_ACTIVE_GAME_ID
HEXUDON_TEAM_ID=REPLACE_WITH_TEAM_ID
HEXUDON_MODE=active
HEXUDON_TIMEOUT=15
HEXUDON_POLL_SECONDS=0.5
HEXUDON_DEADLINE_MARGIN=3
HEXUDON_RUNTIME_DIR=runtime
```

### ASE B0 for Medium V3

```dotenv
# Agent selection
HEXUDON_AGENT_TYPES=

# Solver policy
HEXUDON_SOLVER_POLICY=ase

# Search configuration
HEXUDON_SECONDS=5
HEXUDON_TRIALS=6
HEXUDON_SEED=42

# Multi-day lookahead
HEXUDON_LOOKAHEAD=2
HEXUDON_TERMINAL_HEURISTIC=coverage

# Global ALNS
HEXUDON_ALNS_ITERATIONS=400
HEXUDON_ALNS_WORKERS=4

# Traffic-aware routing
HEXUDON_TRAFFIC_PROFILE=recovery

# Runtime configuration
HEXUDON_BASE_URL=https://hexudon.hairbui76.id.vn
HEXUDON_TOKEN=REPLACE_WITH_TEAM_TOKEN
HEXUDON_GAME_ID=REPLACE_WITH_ACTIVE_GAME_ID
HEXUDON_TEAM_ID=REPLACE_WITH_TEAM_ID
HEXUDON_MODE=active
HEXUDON_TIMEOUT=15
HEXUDON_POLL_SECONDS=0.5
HEXUDON_DEADLINE_MARGIN=3
HEXUDON_RUNTIME_DIR=runtime
```

### ASE Light for Very Hard V1–V2 and Easy V1–V2

```dotenv
# Agent selection
HEXUDON_AGENT_TYPES=

# Solver policy
HEXUDON_SOLVER_POLICY=ase

# Search configuration
HEXUDON_SECONDS=15
HEXUDON_TRIALS=18
HEXUDON_SEED=42

# Multi-day lookahead
HEXUDON_LOOKAHEAD=3
HEXUDON_TERMINAL_HEURISTIC=coverage

# Global ALNS
HEXUDON_ALNS_ITERATIONS=8000
HEXUDON_ALNS_WORKERS=4

# Traffic-aware routing
HEXUDON_TRAFFIC_PROFILE=recovery

# Runtime configuration
HEXUDON_BASE_URL=https://hexudon.hairbui76.id.vn
HEXUDON_TOKEN=REPLACE_WITH_TEAM_TOKEN
HEXUDON_GAME_ID=REPLACE_WITH_ACTIVE_GAME_ID
HEXUDON_TEAM_ID=REPLACE_WITH_TEAM_ID
HEXUDON_MODE=active
HEXUDON_TIMEOUT=15
HEXUDON_POLL_SECONDS=0.5
HEXUDON_DEADLINE_MARGIN=3
HEXUDON_RUNTIME_DIR=runtime
```

### Recovery B0 for Medium V1–V2 and all fallbacks

```dotenv
# Agent selection
HEXUDON_AGENT_TYPES=

# Solver policy
HEXUDON_SOLVER_POLICY=recovery

# Search configuration
HEXUDON_SECONDS=5
HEXUDON_TRIALS=6
HEXUDON_SEED=42

# Multi-day lookahead
HEXUDON_LOOKAHEAD=2
HEXUDON_TERMINAL_HEURISTIC=coverage

# Global ALNS
HEXUDON_ALNS_ITERATIONS=400
HEXUDON_ALNS_WORKERS=4

# Traffic-aware routing
HEXUDON_TRAFFIC_PROFILE=recovery

# Runtime configuration
HEXUDON_BASE_URL=https://hexudon.hairbui76.id.vn
HEXUDON_TOKEN=REPLACE_WITH_TEAM_TOKEN
HEXUDON_GAME_ID=REPLACE_WITH_ACTIVE_GAME_ID
HEXUDON_TEAM_ID=REPLACE_WITH_TEAM_ID
HEXUDON_MODE=active
HEXUDON_TIMEOUT=15
HEXUDON_POLL_SECONDS=0.5
HEXUDON_DEADLINE_MARGIN=3
HEXUDON_RUNTIME_DIR=runtime
```

### Recovery Balanced for Hard V3 highest-scoring tested pair

```dotenv
# Agent selection
HEXUDON_AGENT_TYPES=

# Solver policy
HEXUDON_SOLVER_POLICY=recovery

# Search configuration
HEXUDON_SECONDS=60
HEXUDON_TRIALS=45
HEXUDON_SEED=42

# Multi-day lookahead
HEXUDON_LOOKAHEAD=4
HEXUDON_TERMINAL_HEURISTIC=coverage

# Global ALNS
HEXUDON_ALNS_ITERATIONS=15000
HEXUDON_ALNS_WORKERS=8

# Traffic-aware routing
HEXUDON_TRAFFIC_PROFILE=recovery

# Runtime configuration
HEXUDON_BASE_URL=https://hexudon.hairbui76.id.vn
HEXUDON_TOKEN=REPLACE_WITH_TEAM_TOKEN
HEXUDON_GAME_ID=REPLACE_WITH_ACTIVE_GAME_ID
HEXUDON_TEAM_ID=REPLACE_WITH_TEAM_ID
HEXUDON_MODE=active
HEXUDON_TIMEOUT=15
HEXUDON_POLL_SECONDS=0.5
HEXUDON_DEADLINE_MARGIN=3
HEXUDON_RUNTIME_DIR=runtime
```

## Reproduction

Run the local qualification from the repository root with one benchmark workload at a time.

```sh
out=runtime/stage7
mkdir -p "$out"
sh cpp/build.sh
sh cpp/build.sh --arena
python3 -m unittest discover -s tests -v > "$out/tests.log" 2>&1
python3 -m benchmarks.stage36 --output "$out/scripted"
python3 -m benchmarks.stage310 regress --scripted "$out/scripted" --output "$out/regressions.json"
python3 -m benchmarks.stage37c --output "$out/technical-replay.json"
cmp benchmarks/stage37c-results.json "$out/technical-replay.json"
python3 -m benchmarks.stage310 practice --work "$out/frozen" --output "$out/practice-timed.json"
python3 -m benchmarks.stage7 fixed --output "$out/fixed.json"
python3 -m benchmarks.stage7 arena --work "$out" --output "$out/arena.json"
python3 -m benchmarks.stage7 confirm --work "$out" --arena-results "$out/arena.json" \
  --family hard-v3 --policy recovery --profile Light
python3 -m benchmarks.stage7 readiness --arena-results "$out/arena.json" --output "$out/readiness.json"
python3 -m benchmarks.stage7 collect --work "$out" --output benchmarks/stage7-results.json
```
