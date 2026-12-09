# Stage 3.9 adaptive search and serving refinement

**Retain frozen B0 Recovery for production.** ASE matched the Technical Check's **25 / 150 / 582** fixed-state score and won eight of twelve head-to-head arena matches. The paired Medium V1–V2 runs lost daily brand coverage at both comparable starts. That fails the coverage qualification gate despite serving gains on several hard boards. [Machine-readable results](stage39-results.json)

## Reference policies and evidence

B0 is the frozen Stage 3.7B Recovery executable at `25518d353fb1a41aa64839fc71c5f57bab5235c4`. It uses five solver seconds, six trials, lookahead two, 400 ALNS iterations, four workers and the coverage terminal heuristic. B1 is rebuilt at `a4e6de6476ea3ebb832db0519eccbf6c42430a7e` with the supplied ENV17 settings of 50 trials, lookahead four, 100,000 iterations and eight workers. Both use seed 42 with the existing day offset and the Recovery traffic profile. The archive records the nominal 30-second organizer window and the lower effective solver allowance for each day. The archived worker counts, lookahead logs and full-coverage exits agree with B1. The frozen rerun reproduced all six action matrices. This verifies behavior on the recorded fixture. [Technical Check replay](stage37c-report.md) · [Benchmark runner](stage39.py)

The real-world benchmark uses the sanitized archive's six separate starting positions, fuels, roles, stocks, road categories, step counts and match-wide brand histories. All 24 registered teams remain in road normalization, including 19 teams with zero action submissions. Every timed result is verified against the exact C++ simulator, the independent Python replay and the official request schema. Closing one fixed-state evaluation leaves the input for each other evaluation unchanged. The closed-loop arena advances all teams jointly using simulated policies and exact aggregated traffic. [Fixture](fixtures/stage37c/technical-check.json) · [Exact multiplayer arena](multiplayer-report.md)

## Implementation

- **Adaptive scheduling.** The checkpoint's first layout scan, worker cap and cooling curve run before optional work. The original reduction in the initial seed time and reserve for forecasts stay in place. Extra ALNS batches start from the latest exactly validated incumbent. Each has its own fixed cooling schedule and a bounded worker iteration count. Batches stop at the stock-and-visit ceiling, after two stagnant rounds, or as the estimated work and validation time approach the shared cutoff. The unchanged first search protects against the Stage 3.5 regression, where increasing the iteration cap changed annealing and lost a shorter search's useful finalist. [Stage 3.5 diagnosis](stage35-report.md) · [Adaptive scheduler](../cpp/src/adaptive_search.hpp)
- **Finalists.** The original score and readiness pools preserve high-serving and terminal-state candidates, with diversity keyed by endpoints, fuel buckets and road use. The first 16 forecast checks keep their existing order. The extension takes up to eight further checks once current coverage and serving scores pass cheap screens. Its stopping rule uses the longest completed forecast cost, a fixed safety allowance and a streak of evaluations without a new incumbent. Final-day depth-one scoring uses the existing immediate objective. The new search records each accepted exact score and its timestamp, and rejects incomplete or shallower forecast results. [ALNS shortlist and selection](../cpp/src/alns.hpp)
- **Serving refinement.** Distinct patrol visits and capped stock are accounted for in `JointRoutes`. Existing patrol rebuilds, path caches, incremental visitor counts and ALNS operators handle insertions, substitutions, reordering, transfers and exchanges. The suffix beam searches short subproblems at exact current road departure costs and uses simulated fuel and tanker availability to discard infeasible legs. Coordinated proposals rebuild a patrol against changed residual demand, then restore and rebuild its partner before checking the combined stock and coverage. A bounded handoff probe tests a movement-enabling contact on a recorded patrol's timed route while retaining the other patrol routes. The dedicated phase operates after Recovery and handles stocked spots even when Recovery has already returned `full_coverage`. [Serving operators](../cpp/src/serving_refinement.hpp) · [Route model](../cpp/src/alns_routes.hpp)
- **Acceptance and endgame.** The simulator must agree with the incremental score, and exact current match-wide and daily brand sets must contain those of the incumbent. On non-final days a same-depth forecast preserves each forecast daily count and the forecast objective. A next-start readiness check bounds estimated opening coverage deterioration to 2% and the increase in the inaccessible-fuel proxy to one unit. These checks use projected road conditions and can still admit a plan whose closed-loop coverage later drops. Final-day candidates use exact lexicographic score, with no terminal fuel or next-day positioning preferences. The endgame removes a planned terminal leg or a trailing rendezvous when evaluating appropriate suffix changes, and retains fuel contacts that enable legal movement. [Validation and publication](../cpp/src/adaptive_search.hpp) · [Forecast and readiness](../cpp/src/lookahead.hpp)

Experimental policy selection is available through an explicit native `benchmark_search` request. The Active runner, Python bridge settings, production defaults and Stage 3.8 defaults keep their existing behavior. The same monotonic deadline bounds all new work, with a small exit allowance for final serialization. Search returns the owned validated incumbent when interrupted. [Native dispatch](../cpp/src/main.cpp) · [Active runner](../hexudon/runner.py)

## Technical Check fixed-state results

ASE reproduced **25 / 150 / 582** on the six recorded daily observations. All 150 daily brands were preserved and the serving total held at the archive's 582. This is a **fixed-state aggregate**. The 600-serving experimental target remains unmet. The frozen B1 rerun used the recorded effective solver window on each day. [Machine-readable evidence](stage39-results.json)

| Day | Effective budget s | Archived servings | Frozen B1 rerun | ASE servings | ASE brands | ASE wall s | Delta vs. B1 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 26.469 | 112 | 112 | 112 | 25 | 26.484 | 0 |
| 2 | 26.577 | 106 | 106 | 106 | 25 | 25.971 | 0 |
| 3 | 26.422 | 88 | 88 | 88 | 25 | 24.937 | 0 |
| 4 | 26.659 | 97 | 97 | 97 | 25 | 22.069 | 0 |
| 5 | 26.615 | 87 | 87 | 87 | 25 | 14.905 | 0 |
| 6 | 26.472 | 92 | 92 | 92 | 25 | 10.341 | 0 |
| Aggregate |  | **582** | **582** | **582** | **150** |  | **0** |

The focused ablations covered 75 of the 102 uncollected servings. Each variant kept all 25 brands per day. The additional worker-only (`J`) and finalist-only (`F`) controls both tied B1 on Days 5 and 3. F evaluated five additional forecasts on each day, and the full ASE run used up to eight further forecasts on Day 4. Extra workers and finalists increased compute on these starts with zero delivered serving gain. An archived-matrix warm probe also tied on Days 6, 5 and 3, including the handoff experiments. A development-only recombination of legal route pairs from up to 48 donor finalists found zero serving improvements and was removed. [Ablation results and operator telemetry](stage39-results.json)

| Variant | Adaptive batches | Adaptive finalists | Serving refinement | Final-day intensification | Day 6 | Day 5 | Day 3 |
| --- | --- | --- | --- | --- | ---: | ---: | ---: |
| B |  |  |  | Existing | 92 | 87 | 88 |
| A | Yes | Yes |  | Existing | 92 | 87 | 88 |
| S |  |  | Yes | Existing | 92 | 87 | 88 |
| AS | Yes | Yes | Yes | Existing | 92 | 87 | 88 |
| ASE | Yes | Yes | Yes | Yes | 92 | 87 | 88 |

The stable five-second request offers more room for refinement. Across the same six starts, B0, S and ASE scored **557**, **561** and **563** servings respectively, each with 25 / 150 coverage. S accepted two servings from a substitution on Day 1, a suffix change on Day 2 and a compaction on Day 6. ASE gained three servings on Day 1, two on Day 2 and one on Day 6. On Day 5, all 24 exact ASE checks rejected a candidate on the next-start readiness criterion. The evidence supports bounded additions to improve some lower-budget plans, with the stock headroom from B1 proving substantially harder to convert. [Stable-budget results](stage39-results.json)

## Budget scaling

The Day 6 scaling comparison keeps the ENV17 request and seed fixed while changing only the shared solver limit. Every measured plan served 92 portions and collected 25 brands. The five-second run completed the useful score work on this recorded start, despite later budgets allowing more iterations and additional exact candidates on other starts. Wall times reflect this host and subprocess overhead. [Scaling results](stage39-results.json)

| Day 6 solver budget s | Frozen B1 servings | ASE servings | Frozen B1 wall s | ASE wall s |
| ---: | ---: | ---: | ---: | ---: |
| 5 | 92 | 92 | 4.801 | 4.995 |
| 10 | 92 | 92 | 8.641 | 9.967 |
| 15 | 92 | 92 | 8.442 | 11.099 |
| 20 | 92 | 92 | 8.740 | 11.627 |
| 26.472 recorded | 92 | 92 | 6.974 | 10.341 |

## Closed-loop qualification

ASE and frozen Recovery each used the B0 request and a five-second solver limit. The remaining seats used frozen Stage 2 ALNS, Traffic, lookahead and Recovery policies. All four-, six-, eight- and ten-team matches used the arena's exact transitions. The Medium V1–V2 and held-out pairs exchanged the two policies' starts and reversed their invocation order. The arena checked **522 team-days** with **zero invalid submissions, missed offline deadlines or fallbacks**. It ranks the exact scoring tuple. The organizer's cumulative response time is a separate server tiebreaker. [Arena match evidence](stage39-results.json) · [Arena implementation](../cpp/arena/arena.hpp)

| Fixture | Teams | Frozen B0 | ASE | Result |
| --- | ---: | ---: | ---: | --- |
| Medium V1–V2 | 6 | 20 / 132 / 169 | 20 / 124 / 170 | Loss |
| Medium V1–V2, swapped | 6 | 20 / 127 / 165 | 20 / 131 / 160 | Win |
| Medium V1–V2 live variant | 6 | 16 / 107 / 161 | 16 / 107 / 177 | Win |
| Hard V1–V2 | 8 | 24 / 192 / 421 | 24 / 192 / 475 | Win |
| Very Hard V1–V2 | 10 | 32 / 305 / 504 | 32 / 305 / 551 | Win |
| Medium V3 | 4 | 18 / 126 / 311 | 18 / 126 / 334 | Win |
| Hard V3 | 10 | 26 / 208 / 836 | 26 / 208 / 843 | Win |
| Easy V1–V2 | 4 | 16 / 96 / 441 | 16 / 96 / 458 | Win |
| Forked Bridges | 4 | 11 / 51 / 63 | 11 / 51 / 63 | Tie |
| Forked Bridges, swapped | 4 | 11 / 51 / 58 | 11 / 52 / 65 | Win |
| Staggered Ridge | 6 | 11 / 55 / 123 | 11 / 55 / 120 | Loss |
| Staggered Ridge, swapped | 6 | 11 / 55 / 126 | 11 / 55 / 124 | Loss |

Comparing the same Medium V1–V2 seats across the paired runs, ASE collected 124 versus B0's 127 daily brands at one start and 131 versus B0's 132 at the other. The closed-loop trajectories include different terminal states and resulting shared roads. The brand regression blocks production promotion. Under a different local CPU allocation, Hard V3 still favored ASE with equal brand coverage and 848 versus 843 servings. Easy V1–V2 reversed to 421 versus 431 servings with equal brand coverage. [Closed-loop results](stage39-results.json)

## Regression evidence

All **175 tests** pass, including the 168 existing tests. Seven new tests cover stock saturation, repeated visits, incremental serving acceptance, two-patrol restructuring, fuel feasibility and exact validation, stable fallback at short time limits, final-day scoring and the fixed observation boundary. The frozen B0 practice replay regenerated all ten archived matrices and **32 / 313 / 389**. All 53 scripted synthetic days were exactly replayed and independently verified. The Hard V3 scripted rerun served 872 compared with the published 854, with the same 26 / 208 brand counts from a timed rerun. The other six scripted fixture scores matched publication. The Stage 3.7C replay regenerated the checked-in result byte for byte and recreated all 47 refueling events. [Tests](../tests/test_stage39.py) · [Stage 3.6 reference](stage36-report.md) · [Stage 3.7C reference](stage37c-results.json)

## Production settings

Keep the frozen B0 Recovery policy for all three organizer windows. Set the following explicitly when using that checkpoint. The measured B1 recipe is an offline high-budget comparison. Its recorded effective 26.4–26.7 seconds already reached the same fixed-state score as ASE, and the shorter Day 6 probes found the same serving count. The longer organizer windows provide more submission margin with B0. [Frozen settings and measured windows](stage39-results.json)

| Organizer window | Stable production choice | Experimental offline comparison |
| ---: | --- | --- |
| 30 s | B0, 5 s solver limit | B1 and ASE at each recorded ENV17 effective allowance |
| 45 s | B0, 5 s solver limit | Use the same measured allowances for direct comparison |
| 60 s | B0, 5 s solver limit | Use the same measured allowances for direct comparison |

```dotenv
HEXUDON_SECONDS=5
HEXUDON_TRIALS=6
HEXUDON_SEED=42
HEXUDON_LOOKAHEAD=2
HEXUDON_TERMINAL_HEURISTIC=coverage
HEXUDON_ALNS_ITERATIONS=400
HEXUDON_ALNS_WORKERS=4
HEXUDON_TRAFFIC_PROFILE=recovery
```

## Reproduction

Run from the repository root. The benchmark rebuilds the frozen policies from their recorded Git source objects. Exact matrix and score checks are independent of timings. Timed search can take different branches on a different machine or under CPU contention. [Offline benchmark](stage39.py)

```sh
sh cpp/build.sh --if-needed
sh cpp/build.sh --arena --if-needed
python3 -m unittest discover -s tests
python3 -m benchmarks.stage37c --output runtime/stage39/replayed.json
cmp benchmarks/stage37c-results.json runtime/stage39/replayed.json
python3 -m benchmarks.stage39 fixed --variants B ASE \
  --output runtime/stage39/all-recorded-windows.json
python3 -m benchmarks.stage39 fixed --days 6 5 3 --variants B F J A S AS ASE \
  --output runtime/stage39/focused.json
python3 -m benchmarks.stage39 fixed --variants B0 S ASE --reference B0 \
  --output runtime/stage39/stable.json
python3 -m benchmarks.stage39 fixed --days 6 --variants B ASE --budgets 5 10 15 20 \
  --output runtime/stage39/scaling.json
python3 -m benchmarks.stage39 qualify --qualifier ASE --jobs 2 \
  --output runtime/stage39/closed-loop.json
python3 -m benchmarks.stage36 --binary runtime/stage39/frozen-b0/build/hexudon_solver \
  --output runtime/stage39/scripted-rerun
```
