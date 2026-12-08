# HEXUDON Stage 3.8 engineering report

## Executive summary

The starting commit was `75315da50aff1dd1f66861b8fe69a68c972224c7` on `stage-3.7b-multiplayer`. The solver implementation commit used for final validation is `ea7786cb43e5a3e9691519b5a4fc25280fd314b4`, and the `stage-3.8` tag pins the final report and evidence checkpoint on the same branch. The implementation retains H0, evaluates three historical alternatives, adds optional position-aware demand, and supports robust finalist evaluation in the offline benchmark. [Stage 3.7B report](multiplayer-report.md) · [Stage 3.8 checkpoint index](../runtime/replays/stage38/checkpoint/index.json)

**Retain frozen Stage 3.7B Recovery for production.** With visible positions, P increased multiplayer jam recall from 27.27% to 79.55% at 90.91% precision. Underestimated departure duration fell from 137 to 68 steps, while 102 steps of overestimation raised the absolute error. P finished 6 wins and 6 losses against frozen Recovery in the qualification matrix. Robust selection improved one fixed-pool decision with mixed results in closed-loop matches.

The tightened build passed 163 tests. Frozen and experimental practice both scored **32 / 313 / 389** with all ten archived matrices. Qualification replayed 532 team-days with zero invalid submissions, offline missed deadlines, or fallbacks. The mean multiplayer planning time was 1.511 s for P and 1.542 s for frozen Recovery. Active visibility and response timing remain part of the separate organizer qualification.

## Architecture and information boundaries

For each road, the next-day aggregate is the sum of confirmed own occupancy from yesterday, estimated opposing occupancy from yesterday, exact own occupancy under the current candidate, and estimated fresh opponent stay steps. Day 1 carries zero. Day 2 constrains yesterday's aggregate directly. Later days constrain the two-day window and infer the portion that survives. Exact single-team transitions use the existing implementation with confirmed own history.

A road observed as smooth bounds the aggregate from zero through `busy × teams − 1`. Congestion bounds it from `busy × teams` through `jam × teams − 1`. A jam supplies a lower bound at `jam × teams`. Each range is intersected with physical agent-step limits, including board-wide daily caps. If own occupancy is confirmed, the residual can use only the opponents' available agent-steps. With incomplete own history the residual covers unobserved own stay as well. Zero and equal thresholds follow the same integer rules. [Forecast implementation](../cpp/src/traffic_prediction.hpp) · [Existing transition](../cpp/src/simulator.hpp)

| Point model | Inputs and estimate |
|---|---|
| H0 | Existing baseline uses the low category bound and attributes half of unexplained two-day stay to the newer day. Fresh opponent stay is zero. |
| H1 | Uses the feasible category interval. Positive categories use the midpoint, with jam excess limited to half a category width for the point estimate. Smooth roads with own use receive a quarter-interval point. Smooth roads without evidence receive zero. |
| H2 | Intersects H1 with the preceding observed category where the windows overlap. Attributes the unknown split in proportion to day length before clamping it to feasible bounds. |
| H3 | Adds a candidate-independent fresh prior to H2. It discounts prior demand by the available steps and multiplies it by one half on connected road corridors and one quarter elsewhere. |
| P | Uses H2 carry and replaces the fresh point with a bounded estimate from observed agents. H2 is the point fallback for unusable positions. |
| Symmetry control | Offline comparison only. Scales the candidate's own exact current stay by the number of opponents. |

P uses the current shared road durations to examine opening routes up to one third of the day, clamped to 6–24 steps and the day length. It reuses walks by origin, models up to 160 observed agents and performs at most 96 walks. A patrol's movement weight is spread over up to three nearby distinct brands. A patrol may stay at its origin with weight 0.10 on Day 1 or 0.20 on later days. With no opening target, the stay weight is at least 0.35 and remaining demand stays unallocated. Tanker destinations include nearby patrols and spots. Tanker stay weights are 0.65 without a reliable prior observation, 0.85 for the same start on consecutive days, and 0.30 after displacement. The wait at a reachable road rendezvous consumes its remaining hypothetical steps. Movement contributes the integer time spent at each departure cell. Unseen roster slots retain the historical allowance in the uncertainty band. These are bounded mixture weights used for estimation. [Opponent demand implementation](../cpp/src/traffic_prediction.hpp)

The native model accepts missing, empty, full, and partial position-and-role observations. It discards malformed entries and keeps the authoritative participant count. It ignores undocumented fuel and other optional fields. Only a preceding-day snapshot can update tanker displacement or the historical road interval. Day 1 smoothness supplies no historical constraint. The benchmark passes these snapshots from its own previous observation. The Active runner receives the existing daily response and needs no extra request, history file, or environment setting. A run with incomplete history can use the available categories and own occupancy. The experimental predictor drops live opponent observations when constructing hypothetical successors and attenuates its predicted fresh demand on later hypothetical days. [Typed input](../cpp/src/model.hpp) · [Wire normalization](../cpp/src/bridge.hpp) · [Observation handoff](multiplayer.py)

### Integration, robustness and deadlines

The same forecast context supplies `advance_day`, beam search, terminal readiness, ALNS finalist comparison, targeted recovery, role and rollout projections, and the optional traffic path guide. The current grid still determines exact legality and fuel use. Single-team practice and the default production request preserve H0. The experimental request options are confined to the native benchmark API. [Lookahead and readiness](../cpp/src/lookahead.hpp) · [ALNS](../cpp/src/alns.hpp) · [Traffic recovery](../cpp/src/traffic.hpp) · [Path guide](../cpp/src/traffic_paths.hpp) · [Role forecasts](../cpp/src/roles.hpp)

R runs H2 with robust finalist selection. PR runs P with the same selection. The existing searches retain validated candidates from lookahead, ALNS, and recovery. The robust phase keeps the point winner, retains up to six candidates with distinct terminal states, and compares up to three finalists in total. Each competing finalist uses an identical four-layout successor sample for expected, optimistic, and pessimistic integer road snapshots. Snapshots that are identical reuse the exact evaluation. Perturbations reach the nearest applicable category boundary, admit at most six changed roads, and obey the per-road and cumulative physical limits for carry and fresh stay. Relevance comes from terminal positions, short opening routes, missed brands, and tanker approaches to low-fuel patrols. A change to fresh stay becomes hypothetical carry for one subsequent transition.

The rank compares the sum, downside, and expected value within each official objective in order. Match-wide coverage is considered first, cumulative daily coverage second, and servings third. Terminal readiness breaks ties. A challenger must also preserve the incumbent's current match-wide brands and its expected two-day coverage tuple. Each comparison requires complete depth-two evaluations for all considered finalists and all scenarios. Deadline expiry or a partial scenario set returns the exact point incumbent. The optional scenario phase uses time left under the existing monotonic cutoff. Eight milliseconds at most are reserved within the same ceiling for binding forecast telemetry to the final matrix. Search still uses seed 42, six trials, two-day lookahead, four workers, 400 base iterations, and existing short-day scaling. [Finalist retention](../cpp/src/lookahead.hpp) · [Scenario code](../cpp/src/robust_forecast.hpp) · [Shared cutoff and telemetry](../cpp/src/traffic.hpp)

### Telemetry and evaluation

The native planner reports its effective predictor and forecast for the selected official matrix before the opponent batch is resolved. Its fingerprint covers that matrix. Python attaches the SHA-256, and the arena checks the identity against the submitted matrix. Each comparable experimental forecast includes expected categories, carry, fresh opponent stay, and any completed scenario snapshots. The arena records an independent H0 reference for the same action matrix. Missing or mismatched telemetry is marked unavailable. Archived binaries have a separately labeled baseline-compatible estimate.

Ground truth remains the sum of exact resolved occupancy and the prior day's exact aggregate. The independent Python replay checks traffic, action legality, own stock, brands, servings, fuel, refueling, and terminal states. A report counts road samples equally by default. Frequent roads have at least two realized next-day departures across the roster. Departure-weighted metrics count the evaluated team's realized departures, and the opening-route metric uses shortest paths to brands missed on the successor day. Refueling accessibility measures how soon a tanker could reach a stationary patrol at its next-day start, with a one-step floor for co-location. Rank uses the three offline score components because official response-time data is unavailable. Wall-clock measurements are separate. [Arena evaluator](../cpp/arena/arena.hpp) · [Independent replay and metrics](multiplayer_metrics.py)

## Forecast comparison

Fixed-observation replay evaluates 59,818 road forecasts across the 14 archived Stage 3.7B matches (95 match-days, 505 team-day transitions): 56,686 multiplayer road samples across 13 matches and 3,132 single-team road samples on Practice. Every point model preserved exact **100.00%** accuracy, 100.00% jam recall (417/417), 100.00% congested recall (563/563), and zero duration error on single-team Practice. [Forecast diagnostics](stage38-forecast-diagnostics.json)

| Model | MP accuracy | MP jam recall (cor/sup) | MP jam prec (false) | MP cong recall / prec | Frequent-road acc | Dep-weighted acc | Opening-route acc | Under / over dep steps | Carry MAE (nonzero) | Fresh MAE (nonzero) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `H0` | 97.67% | 27.27% (48/176) | 100.00% (0) | 19.17% / 71.65% | 97.77% | 98.00% | 98.34% | 137 / 0 | 1.020 (3.976) | 1.178 (4.629) |
| `H1` | 97.28% | 31.82% (56/176) | 100.00% (0) | 32.45% / 47.57% | 97.10% | 97.74% | 96.54% | 75 / 80 | 1.052 (3.486) | 1.178 (4.629) |
| `H2` | 97.36% | 27.84% (49/176) | 92.45% (4) | 37.87% / 49.82% | 97.00% | 97.49% | 96.74% | 80 / 100 | 0.985 (3.365) | 1.178 (4.629) |
| `H3` | 97.36% | 43.18% (76/176) | 90.48% (8) | 37.60% / 49.91% | 96.84% | 97.13% | 96.74% | 80 / 124 | 0.985 (3.365) | 1.251 (4.363) |
| `P` | 97.59% | **79.55%** (140/176) | 90.91% (14) | 42.07% / 55.35% | 97.04% | 97.62% | 96.78% | 68 / 102 | 0.985 (3.365) | **1.171** (3.922) |
| `symmetry-control` | 97.42% | 81.25% (143/176) | 80.34% (35) | 80.76% / 50.42% | 94.62% | 91.81% | 96.65% | 12 / 587 | 0.985 (3.365) | 0.716 (1.690) |

Across all 59,818 samples including single-team Practice, overall accuracy / jam recall was 97.79% / 78.41% (`H0`), 97.42% / 79.76% (`H1`), 97.50% / 78.58% (`H2`), 97.50% / 83.14% (`H3`), 97.72% / 93.93% (`P`), and 97.56% / 94.44% (`symmetry-control`). Carry signed error dropped from −51,894 (`H0`) and −15,941 (`H1`) to −10,388 (`H2`/`H3`/`P`); fresh signed error dropped from −66,753 (`H0`–`H2`) and −54,413 (`H3`) to −40,819 (`P`).

<details>
<summary>Multiplayer 3×3 confusion matrices (Actual rows × Predicted columns, 56,686 samples)</summary>

| Model | Actual | Pred smooth | Pred congested | Pred jam |
|---|---|---:|---:|---:|
| `H0` | Smooth | 55,032 | 2 | 0 |
| `H0` | Congested | 1,193 | 283 | 0 |
| `H0` | Jam | 18 | 110 | 48 |
| `H1` | Smooth | 54,608 | 426 | 0 |
| `H1` | Congested | 997 | 479 | 0 |
| `H1` | Jam | 18 | 102 | 56 |
| `H2` | Smooth | 54,580 | 454 | 0 |
| `H2` | Congested | 913 | 559 | 4 |
| `H2` | Jam | 18 | 109 | 49 |
| `H3` | Smooth | 54,559 | 475 | 0 |
| `H3` | Congested | 913 | 555 | 8 |
| `H3` | Jam | 18 | 82 | 76 |
| `P` | Smooth | 54,561 | 473 | 0 |
| `P` | Congested | 841 | 621 | 14 |
| `P` | Jam | 8 | 28 | 140 |
| `symmetry-control` | Smooth | 53,889 | 1,139 | 6 |
| `symmetry-control` | Congested | 255 | 1,192 | 29 |
| `symmetry-control` | Jam | 0 | 33 | 143 |

</details>

Broken down by team count, `P` eliminated the baseline's scaling collapse in larger rosters while keeping zero false jams at 8 and 10 teams:

| Roster size | Samples | `H0` acc / jam recall (false) | `H2` acc / jam recall (false) | `H3` acc / jam recall (false) | `P` acc / jam recall (false) |
|---:|---:|---:|---:|---:|---:|
| 1 (`practice`) | 3,132 | 100.00% / 100.00% (0) | 100.00% / 100.00% (0) | 100.00% / 100.00% (0) | 100.00% / 100.00% (0) |
| 4 teams | 5,592 | 91.36% / 22.50% (0) | 91.68% / 23.75% (4) | 91.47% / 40.00% (8) | 92.29% / 55.00% (4) |
| 6 teams | 4,860 | 92.59% / 50.00% (0) | 90.62% / 50.00% (0) | 90.74% / 75.00% (0) | 91.01% / 100.00% (10) |
| 8 teams | 13,304 | 99.40% / 25.00% (0) | 98.98% / 25.00% (0) | 99.04% / 50.00% (0) | 99.28% / 100.00% (0) |
| 10 teams | 32,930 | 98.79% / 25.00% (0) | 98.66% / 25.00% (0) | 98.66% / 25.00% (0) | 98.79% / 100.00% (0) |

In closed-loop qualification matches, planner telemetry availability was **100%** (77/77 playable non-final transitions for `P` in `qualify` and 80/80 across `H`, `P`, `R`, `PR` in `focus`), every forecast passing SHA-256 and action-fingerprint verification. Across the 12 multiplayer qualification matches (6,820 road samples), `P`'s planner forecast achieved **96.26%** accuracy, **51.52%** jam recall (17/33) at **77.27%** jam precision (5 false jams), **38.52%** congested recall (104/270), 95.75% frequent-road accuracy, 96.23% departure-weighted accuracy, 91.49% opening-route accuracy, and 76 underestimated / 50 overestimated departure steps. On `P`'s exact submitted actions, the independent `H0` reference (`P.baseline_same_actions`) achieved 96.23% accuracy, 21.21% jam recall (7/33, 0 false jams), 15.19% congested recall, and 100 underestimated / 3 overestimated steps; `B0.baseline_same_actions` had 96.03% accuracy, 0.00% jam recall (0/33), and 111 / 2 step errors.

Forecast computation remained negligible relative to the 5 s planning budget: across 505 fixed probes, `P` averaged **0.295 ms** initialization (max 5.232 ms), **0.171 ms** opponent demand (max 3.561 ms), and **0.177 ms** telemetry (max 3.944 ms). In live multiplayer qualification (`80` team-days), `P` averaged **0.856 ms** total forecast overhead (max 10.643 ms).

## Fixed-state and counterfactual comparison

The targeted diagnostic roads from Stage 3.7B separate historical carry fixes (`H2`) from fresh opponent demand fixes (`P`) and illustrate remaining gaps:

| Match | Day / Road | Actual | `H0` pred (carry, fresh) | `H2` pred (carry, fresh) | `P` pred (carry, fresh) | `symmetry-control` | Truth (carry, fresh) |
|---|---|---|---:|---:|---:|---:|---|
| `corridor-self-play-4` | 1 / 27 | `jam` | `cong` (0, 0) | `cong` (0, 0) | **`jam`** (0, 17) | `jam` (0, 24) | (0, 24) |
| `corridor-self-play-10` | 1 / 27 | `jam` | `smooth` (0, 0) | `smooth` (0, 0) | **`jam`** (0, 50) | `jam` (0, 72) | (0, 72) |
| `corridor-self-play-10` | 2 / 27 | `jam` | `jam` (40, 0) | `jam` (55, 0) | **`jam`** (55, 97) | `jam` (55, 108) | (80, 108) |
| `corridor-self-play-10` | 4 / 27 | `jam` | `cong` (19, 0) | `cong` (25, 0) | **`jam`** (25, 67) | `jam` (25, 72) | (100, 72) |
| `corridor-mixed` | 1 / 31 | `cong` | `smooth` (0, 0) | `smooth` (0, 0) | **`cong`** (0, 6) | `smooth` (0, 0) | (0, 10) |
| `hard-v3` | 3 / 219 | `cong` | `smooth` (28, 0) | **`cong`** (64, 0) | **`cong`** (64, 7) | `cong` (64, 0) | (52, 0) |
| `easy-recovery-self-play` | 1 / 64 | `cong` | `smooth` (0, 0) | `smooth` (0, 0) | `smooth` (0, 0) | `cong` (0, 12) | (0, 12) |
| `easy-recovery-self-play` | 2 / 59 | `jam` | `smooth` (1, 0) | `smooth` (2, 0) | `smooth` (2, 0) | `cong` (2, 12) | (4, 12) |

In the same-terminal deterministic Greedy successor control (`505` transitions), `H0` matched exact actual-road Greedy scores on **482** transitions (`9` predicted better, `14` worse, daily-brand abs error `6`), `H1` on **473** (`16` better, `16` worse, error `17`), `H2`, `H3`, and `P` each on **473** (`19` better, `13` worse, error `17`), and `symmetry-control` on **459** (`31` better, `15` worse, error `24`).

In the paired candidate-pool benchmark (`10` fixed states across 7 matches, identical 3-candidate pools under identical budgets):

- Point selectors `H` and `P` chose the exact same candidate as frozen `B0` on **10 of 10** states (`0` changes, `10` ties).
- Robust selectors `R` and `PR` matched `B0` on 9 states and improved **1 of 10** (`corridor-self-play-10` Day 2 team 1): point selectors chose `traffic` (`[6, 8, 10]` achieved two-day score under actual roads), whereas `R` and `PR` promoted `lookahead` (`[7, 9, 9]`), winning on match-wide and daily distinct brands.
- The fault-injection control (`interrupt_scenarios_after: 1`) on `corridor-self-play-10` Day 1 halted cleanly (`termination: injected_interruption`, `interrupted: 1`) and returned the exact point incumbent (`[10, 14, 14]`).

## Competitive comparison

Fresh baseline reproduction (`250.115 s` total arena wall time) replayed all 14 Stage 3.7B matches and 592 team-days with `valid: true`; minor 5 s deadline timing differences on 10-team runs shifted baseline `smooth_to_congested` from 1,193 (`58,495/59,818` published) to 1,183 (`58,505/59,818`) while preserving exact fixed-observation reproduction. All 7 Stage 3.6 scripted fixtures (53 validated days) passed with identical scores (`16/96/435`, `20/127/167`, `24/192/427`, `32/310/549`, `18/126/318`, `26/208/854`, `16/107/153`), Practice reproduced `32 / 313 / 389` with `10/10` exact action matrices, and all three deadline probes (`1e-6 s`, `0.015 s`, `0.200 s`) returned legal plans within their cutoffs (`0.003 s`, `0.016 s`, `0.198 s` wall).

Qualification (`qualify`, `P` vs frozen `B0` across Practice + 12 multiplayer matches including 2 held-out boards in both seat orders, 532 team-days, 0 invalid, 0 missed deadlines, 0 fallbacks) finished **6 wins and 6 losses** head-to-head against frozen `B0`, **22W / 13L / 1T** against all strong opponents, and **26W / 0L** against `greedy`:

| Match | Group (visibility) | Teams | `P` seat / score / rank | `B0` seat / score / rank | Match winner / score |
|---|---|---:|---|---|---|
| `practice-stage38` | `A` (`own`) | 1 | 1 / `32 / 313 / 389` / 1 | — | `P` (`32 / 313 / 389`) |
| `very-hard-v12-P` | `qualification` (`positions`) | 10 | 1 / `32 / 305 / 562` / **1** | 2 / `32 / 305 / 555` / 2 | `P` (`32 / 305 / 562`) |
| `hard-v3-P` | `qualification` (`positions`) | 10 | 1 / `26 / 208 / 851` / 3 | 2 / `26 / 208 / 872` / **1** | `B0` (`26 / 208 / 872`) |
| `easy-v12-P` | `qualification` (`positions`) | 4 | 1 / `16 / 96 / 430` / 4 | 2 / `16 / 96 / 440` / **1** | `B0`/`stage2`/`traffic` (`16 / 96 / 440`) |
| `medium-P-first` | `medium-pair` (`positions`) | 6 | 1 / `20 / 127 / 174` / 4 | 2 / `20 / 131 / 170` / **1** | `B0` (`20 / 131 / 170`) |
| `medium-P-swap` | `medium-pair` (`positions`) | 6 | 2 / `20 / 131 / 165` / **1** | 1 / `20 / 124 / 176` / 4 | `P` (`20 / 131 / 165`) |
| `hard-v12-P` | `qualification` (`positions`) | 8 | 1 / `24 / 192 / 423` / **1** | 2 / `24 / 192 / 416` / 2 | `P` (`24 / 192 / 423`) |
| `medium-v3-P` | `qualification` (`own`) | 4 | 1 / `18 / 126 / 315` / 2 | 2 / `18 / 126 / 321` / **1** | `B0` (`18 / 126 / 321`) |
| `medium-v12-live-variant-P` | `qualification` (`positions`) | 6 | 1 / `16 / 108 / 159` / **1** | 2 / `16 / 108 / 153` / 2 | `P` (`16 / 108 / 159`) |
| `forked-bridges-P` | `held-out` (`positions`) | 4 | 1 / `11 / 51 / 64` / 2 | 2 / `11 / 52 / 65` / **1** | `B0` (`11 / 52 / 65`) |
| `forked-bridges-P-swap` | `held-out` (`positions`) | 4 | 2 / `11 / 52 / 64` / **1** | 1 / `11 / 51 / 65` / 2 | `P` (`11 / 52 / 64`) |
| `staggered-ridge-P` | `held-out` (`positions`) | 6 | 1 / `11 / 55 / 117` / 4 | 2 / `11 / 55 / 123` / 2 | `traffic` (`11 / 55 / 130`) |
| `staggered-ridge-P-swap` | `held-out` (`positions`) | 6 | 2 / `11 / 55 / 130` / **1** | 1 / `11 / 55 / 121` / 4 | `P`/`traffic` (`11 / 55 / 130`) |

Across those 12 multiplayer qualification matches, `P` took first place 6 times (`50.00%`) and top-3 9 times (`75.00%`), compared to `B0` at 5 firsts (`41.67%`) and 10 top-3 (`83.33%`). Against individual opponent policies, `P` went `5W/3L/1T` vs `traffic`, `3W/4L/0T` vs `stage2`, `8W/0L/0T` vs `lookahead`, and `26W/0L/0T` vs `greedy`. On route exposure and terminal readiness across the 12 matches, `P` incurred 117 additional movement steps relative to smooth roads (vs 130 for `B0`), 26 net additional steps relative to its own forecasts (vs 109 for `B0`), 0.147 depth-two daily-brand MAE across 68 forecasts (vs 0.132 for `B0`), and 157/270 early-quarter tanker reachability (2/5 zero-fuel patrols reachable, vs 163/270 and 4/5 for `B0`). Multiplayer planning wall times averaged **1.511 s** (max 5.033 s) for `P` and **1.542 s** (max 5.025 s) for `B0` (`1.906 s` mean, `2.434 s` max for `P` on Practice).

## Ablation

Sixteen focused matches (`focus`: 4- and 10-team corridors under `positions` and `own` visibility, plus `medium-v12` seat-swap pairs) isolated `H`, `P`, `R`, and `PR` against frozen `B0`:

| Variant | Fixed-state forecast effect (MP) | Fixed pool vs `B0` | Focus vs `B0` (vs strong) | Qualify vs `B0` (vs strong) | Mean wall (`focus` / `qualify`) | Robust overhead (mean / max) | Verdict |
|---|---|---|---|---|---|---|---|
| `H` (`H2`) | Carry MAE `1.020 -> 0.985`; fixes `hard-v3` D3R219; jam rec `27.84%` | 0W / 0L / 10T | `2W / 3L` (`6W / 12L`) | — | `0.241 s` / — | — | Reject: carry gain alone does not improve match play. |
| `P` (`H2 + pos`) | Jam rec `27.27% -> 79.55%` (`90.91%` prec); under steps `137 -> 68` | 0W / 0L / 10T | `2W / 3L` (`6W / 12L`) | `6W / 6L` (`22W / 13L / 1T`) | `0.215 s` / `1.511 s` | — | Reject for production: strong forecast gain yields only parity (`6W/6L`). |
| `R` (`H2 + rob`) | Same point forecast as `H2` (86.56% acc in focus) | `1W / 0L / 9T` | `1W / 2L` (`6W / 5L`) | — | `0.330 s` / — | `0.016 s` / `0.046 s` | Reject: fixes `medium-R-first` rank `4 -> 3` but loses `corridor-4` and `2` of `3` vs `B0`. |
| `PR` (`P + rob`) | Same point forecast as `P` (86.73% acc in focus) | `1W / 0L / 9T` | `1W / 2L` (`5W / 6L`) | — | `0.336 s` / — | `0.016 s` / `0.036 s` | Reject: `medium-PR-first` rank `4 -> 3` offset by `medium-PR-swap` Day 5 regression (`1 -> 2`). |

Under `own` visibility (`corridor-4-own-P` vs `corridor-4-own-H`), `P` reverted cleanly to `H2` and reproduced the exact `[12, 34, 35]` score. In `corridor-10`, both `P` (`positions`) and `H` (`own`) captured all `12` match-wide brands (`[12, 34, 34]`, rank 4), beating `B0` (`[11, 36, 40]`, rank 5), whereas in `corridor-4` all four variants (`H`, `P`, `R`, `PR`) scored `[12, 34, 35]` behind `B0` (`[12, 36, 39]`).

## Failure analysis

1. **Remaining missed jams (`36/176` fixed, `16/33` in `qualify`):** In `easy-recovery-self-play`, Day 1 road 64 (actual `congested`, 12 fresh steps) and Day 2 road 59 (actual `jam`, 4 carry + 12 fresh) still predicted `smooth` under `P` because opponent traffic came from mid-route patrol transits outside `P`'s top-3 opening brand walks and because Day 2 carry was capped at `2` vs `4`. In `qualify`, `easy-v12-P` accounted for 13 of `P`'s 16 missed multiplayer jams (`4` predicted smooth, `9` congested) across dense short-path exchanges.
2. **False jams and conservative overestimation:** `P` generated `14` fixed-state `congested -> jam` false alarms (`4` in 4-team, `10` in 6-team, `0` in 8/10-team) and `473` `smooth -> congested` errors (`H1`–`H3` midpoint carry plus opening-walk allocation), producing `102` overestimated departure steps fixed (`50` in `qualify`). That overestimation surfaced as negative `vs_forecast` departure-step gaps in `hard-v3-P` (`-8`), `forked-bridges-P` (`-5`), `medium-v12-live-variant-P` (`-4`), and `staggered-ridge-P/-swap` (`-2`/`-3`).
3. **Lower servings and closed-loop regressions despite higher forecast recall:** In `easy-v12-P` (`430` vs `440` servings) and `hard-v3-P` (`851` vs `872`), both `P` and `B0` tied on match-wide and cumulative daily brands (`16/96` and `26/208`), hit the 5 s ALNS deadline on Day 1 (`easy-v12-P`) and 6 of 8 days (`hard-v3-P`), and separated only on servings where `P` routed around predicted congestion. In `corridor-4`, `H2` carry estimation changed Day 2 routing (`8` vs `10` daily brands for `B0`) across all four experimental variants even under `own` visibility. In `medium-PR-swap` (where `R`/`PR` changed plans on 5 of 38 `focus` days), the Day 5 robust finalist swap dropped `PR` from `20/131/165` (`P`, 1st) to `20/128/161` (2nd) when worst-case scenario protection sacrificed realized servings and Day 6 trajectory.
4. **Seat asymmetry and decision-neutral accuracy:** Every paired seat-swap (`medium-P-first/swap`, `forked-bridges-P/swap`, `staggered-ridge-P/swap`) flipped `P` and `B0` rankings when seats 1 and 2 exchanged starting locations (`medium` Day 1: seat 1 always scored `13/13/15` while seat 2 scored `16/16/16`). Meanwhile, in `hard-v12-P` and `very-hard-v12-P`, higher jam/congestion recall left match-wide and daily coverage identical (`24/192` and `32/305`) and altered only `+7` servings, confirming that single-road forecast accuracy gains frequently map to unchanged coverage outcomes on sparse maps.
5. **Deadlines and fallback safety:** Across 532 `qualify` team-days and all `focus` matches there were zero invalid submissions, zero missed deadlines, and zero fallbacks; `P` recorded 7 ALNS deadline exits in `qualify` (vs 8 for `B0`), and robust finalist evaluation automatically yielded on deadline or completed within `46 ms`.

## Stage 3.9 recommendations

1. **Calibrate overestimation by roster density before routing integration:** `P` had zero false jams at 8–10 teams but `14` false jams at 4–6 teams and `102` fixed (`50` live) overestimated steps. Attenuate `H2` carry midpoints and `P` multi-target opening weights on small-roster maps rather than tuning per-road heuristics against unweighted accuracy.
2. **Integrate scenario bounds directly into search/recovery rather than post-hoc top-3 pool reranking:** Post-hoc robust selection changed only 1/10 fixed pools and caused the `medium-PR-swap` Day 5 regression because asymmetric pessimistic penalties outweighed expected servings. Apply uncertainty penalties inside `TrafficSearch` / ALNS candidate scoring while keeping a stricter dominance margin over the point winner.
3. **Control seat-start variance and verify live Active payloads:** Because `'spread'` starts dominated `medium-v12`, `forked-bridges`, and `staggered-ridge` rank swings, retain dual-seat swaps as a mandatory gate and confirm `others` field availability, fuel presence, and response-time tiebreaking against an authorized Active endpoint before any Stage 3.8+ deployment.

## Reproduction

Run from the repository root with a C++17 compiler, Python 3.12 or newer, and the project's existing Python dependencies. Set `out` to a new directory. The baseline compile below uses the exact Stage 3.7B validation source. Its published solver hash is `997803846282bcc1854c80b8bb00deeaf313ee21e7a665fbd8f3c21207cdfec4`. The Stage 2 override is checked against the published archived hash. A build with a different toolchain can rebuild the frozen sources by omitting binary overrides in the Stage 3.8 commands. Runtime-sensitive actions in other fixtures can vary with scheduling.

```sh
out=runtime/replays/stage38-reproduced
mkdir -p "$out/frozen"
git archive 25518d353fb1a41aa64839fc71c5f57bab5235c4 | tar -x -C "$out/frozen"
sh "$out/frozen/cpp/build.sh"
sh "$out/frozen/cpp/build.sh" --arena
python3 -m benchmarks.multiplayer --output "$out/baseline" \
  --binary "$out/frozen/build/hexudon_solver" --arena-binary "$out/frozen/build/hexudon_arena"

sh cpp/build.sh
sh cpp/build.sh --arena
python3 -m unittest discover -s tests > "$out/tests.log" 2>&1
python3 -m benchmarks.stage38 fixed --output "$out/fixed"
for phase in paired focus qualify; do
  python3 -m benchmarks.stage38 "$phase" --qualifier P --output "$out/$phase" \
    --frozen "$out/frozen/build/hexudon_solver" --stage2-binary "$out/baseline/stage2/hexudon_solver"
done
python3 -m benchmarks.stage36 --output "$out/scripted"
python3 -m benchmarks.stage38 deadlines --output "$out/deadlines"
python3 -m benchmarks.stage38 summaries --evidence "$out" --output "$out/summary" \
  --implementation-commit ea7786cb43e5a3e9691519b5a4fc25280fd314b4
```

The full commands retain action matrices and per-road data in the output directory. The checked-in summaries contain the complete fixed-state confusion matrices, paired counterfactuals, visibility ablation, reported-forecast availability, and competitive standings. [Forecast diagnostics](stage38-forecast-diagnostics.json) · [Competitive results](stage38-results.json) · [Benchmark driver](stage38.py) · [Regression tests](../tests/test_stage38.py)
