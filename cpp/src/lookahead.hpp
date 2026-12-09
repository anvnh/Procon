#pragma once
#include "planner.hpp"
#include "traffic_prediction.hpp"

namespace hexudon {
enum class TerminalHeuristic { none, reserve, coverage };

struct LookaheadOptions {
    int depth = 1;
    TerminalHeuristic heuristic = TerminalHeuristic::coverage;
};

using Objective = std::array<int, 3>; // Global types, sum of daily types, servings.
using Readiness = std::array<double, 4>;

inline Objective day_objective(const Result &result) {
    return {int(result.global_types.size()), int(result.day_types.size()), result.servings};
}

inline Json::Array objective_json(Objective score) {
    return {score[0], score[1], score[2]};
}

inline Json::Array readiness_json(Readiness values) {
    return {values[0], values[1], values[2], values[3]};
}

inline Readiness terminal_readiness(const Game &next, TerminalHeuristic method,
                                    Deadline deadline) {
    if (method == TerminalHeuristic::none)
        return {};
    double fuel = 0, separation = 0, road_delay = 0;
    const int usable_limit = std::min(next.capacity, next.steps);
    std::vector<const Agent *> patrols, trucks;
    for (const auto &a : next.agents) {
        if (a.patrol) {
            fuel += std::min(usable_limit, a.fuel);
            for (const auto *other : patrols)
                separation += std::min(5, hex_distance(next.width, a.position, other->position));
            patrols.push_back(&a);
        } else {
            trucks.push_back(&a);
        }
        auto road = next.roads.find(a.position);
        if (road != next.roads.end())
            road_delay += road->second == "jam" ? 3 : road->second == "congested" ? 1 : 0;
    }
    if (method == TerminalHeuristic::reserve || patrols.empty())
        return {fuel, separation, -road_delay, 0};

    Grid grid(next);
    std::vector<int> refuel_time(next.terrain.size(), INF);
    for (const auto *truck : trucks) {
        if (expired(deadline))
            return {};
        auto distances = grid.walk(truck->position, next.steps, deadline).first;
        for (size_t i = 0; i < distances.size(); ++i)
            refuel_time[i] = std::min(refuel_time[i], distances[i]);
    }
    std::map<std::string, std::pair<int, int>> brands;
    for (const auto &s : next.spots) {
        auto entry = brands.try_emplace(s.chain, INF, 0).first;
        ++entry->second.second;
    }

    double unserved_fuel = 0;
    for (const auto *patrol : patrols) {
        if (expired(deadline))
            return {};
        const int wait = std::max(1, refuel_time[patrol->position]);
        const auto [times, parent] = grid.walk(patrol->position, next.steps, deadline);
        unserved_fuel += (usable_limit - std::min(usable_limit, patrol->fuel)) *
                         double(std::min(wait, next.steps)) / next.steps;
        for (const auto &s : next.spots) {
            if (times[s.cell] == INF)
                continue;
            int drive_fuel = 0;
            for (int cell = s.cell; cell != patrol->position; cell = parent[cell])
                drive_fuel += grid.fuels[parent[cell]];
            const int time = times[s.cell] + (drive_fuel > patrol->fuel ? wait : 0);
            if (drive_fuel <= next.capacity && time <= next.steps)
                brands.at(s.chain).first = std::min(brands.at(s.chain).first, time);
        }
    }
    double coverage = 0;
    const double opening = std::max(1.0, next.steps / 4.0);
    for (const auto &[brand, reach] : brands) {
        const auto [time, locations] = reach;
        if (time != INF)
            coverage += (next.global_types.count(brand) ? 1.0 : 2.0) *
                        (1.0 + 1.0 / locations) * opening / (opening + time);
    }
    // These values order terminal states after the simulated objective. The
    // short opening window makes initial travel matter more on short days.
    return {coverage, -unserved_fuel, separation, -road_delay};
}

struct Forecast {
    Game next;
    Objective objective;
    Readiness readiness;
    std::vector<int> daily_types;
};

inline bool preserves_coverage(const Result &candidate, const Result &reference) {
    return std::includes(candidate.global_types.begin(), candidate.global_types.end(),
                         reference.global_types.begin(), reference.global_types.end()) &&
           std::includes(candidate.day_types.begin(), candidate.day_types.end(),
                         reference.day_types.begin(), reference.day_types.end());
}

inline bool preserves_forecast_coverage(const Forecast &candidate, const Forecast &reference) {
    return candidate.daily_types.size() == reference.daily_types.size() &&
           candidate.objective[0] >= reference.objective[0] &&
           std::equal(candidate.daily_types.begin(), candidate.daily_types.end(),
                      reference.daily_types.begin(), std::greater_equal<int>{});
}

inline void write_forecast(Json::Object &details, Objective objective, Readiness readiness,
                           const std::vector<int> &daily_types) {
    Json::Array days;
    for (int count : daily_types)
        days.emplace_back(count);
    details["completed_depth"] = int(daily_types.size());
    details["forecast_daily_types"] = std::move(days);
    details["forecast_objective"] = objective_json(objective);
    details["forecast_readiness"] = readiness_json(readiness);
}

inline Objective cumulative_objective(const Result &last, const Forecast *prefix) {
    auto objective = day_objective(last);
    if (prefix) {
        objective[1] += prefix->objective[1];
        objective[2] += prefix->objective[2];
    }
    return objective;
}

inline Forecast extend_forecast(const Game &game, const Result &result,
                                 TerminalHeuristic heuristic,
                                 Deadline deadline,
                                 const Forecast *prefix = nullptr,
                                 const Game *successor = nullptr) {
    auto objective = cumulative_objective(result, prefix);
    auto daily_types = prefix ? prefix->daily_types : std::vector<int>{};
    daily_types.push_back(int(result.day_types.size()));
    if (game.day == game.days)
        return {Game{}, objective, {}, std::move(daily_types)};
    auto next = successor ? *successor : advance_day(game, result);
    auto readiness = terminal_readiness(next, heuristic, deadline);
    return {std::move(next), objective, readiness, std::move(daily_types)};
}

inline bool equivalent_terminal(const Forecast &a, const Forecast &b) {
    if (a.next.day != b.next.day || a.next.global_types != b.next.global_types ||
        a.next.roads != b.next.roads || a.next.road_history != b.next.road_history ||
        a.next.scenario_previous_fresh != b.next.scenario_previous_fresh)
        return false;
    for (size_t i = 0; i < a.next.agents.size(); ++i)
        if (a.next.agents[i].position != b.next.agents[i].position ||
            a.next.agents[i].fuel != b.next.agents[i].fuel)
            return false;
    return true;
}

inline bool better_forecast(const Forecast &a, const Forecast &b) {
    return std::tie(a.objective, a.readiness) > std::tie(b.objective, b.readiness);
}

inline bool same_finalist_terminal(const Result &a, const Result &b) {
    return a.global_types == b.global_types && a.day_types == b.day_types &&
        std::equal(a.agents.begin(), a.agents.end(), b.agents.begin(), b.agents.end(),
                   [](const Agent &left, const Agent &right) {
            return left.position == right.position && left.fuel == right.fuel;
        });
}

struct ForecastFinalist {
    DayPlan plan;
    std::pair<Objective, Readiness> rank;
};

class ForecastFinalists {
    static constexpr size_t limit = 6;
  public:
    std::vector<ForecastFinalist> entries;

    void retain(const Actions &actions, const Result &result, const Forecast &forecast) {
        if (forecast.daily_types.size() != 2)
            return;
        const auto rank = std::make_pair(forecast.objective, forecast.readiness);
        if (entries.size() == limit && rank <= entries.back().rank)
            return;
        const auto same = std::find_if(entries.begin(), entries.end(), [&](const auto &candidate) {
            return same_finalist_terminal(result, candidate.plan.result);
        });
        if (same != entries.end()) {
            if (same->rank >= rank)
                return;
            entries.erase(same);
        }
        const auto position = std::find_if(entries.begin(), entries.end(), [&](const auto &candidate) {
            return rank > candidate.rank;
        });
        entries.insert(position, {{actions, result}, rank});
        if (entries.size() > limit)
            entries.pop_back();
    }
};

inline void retain_forecast(std::vector<Forecast> &beam, Forecast candidate,
                            size_t width) {
    auto duplicate = std::find_if(beam.begin(), beam.end(), [&](const Forecast &other) {
        return equivalent_terminal(candidate, other);
    });
    if (duplicate != beam.end()) {
        if (!better_forecast(candidate, *duplicate))
            return;
        beam.erase(duplicate);
    }
    auto position = std::find_if(beam.begin(), beam.end(), [&](const Forecast &other) {
        return better_forecast(candidate, other);
    });
    beam.insert(position, std::move(candidate));
    if (beam.size() > width)
        beam.pop_back();
}

inline void sample_day(const Game &game, const Grid &grid, int seed, int runs,
                        Deadline deadline, std::vector<DayPlan> &plans, int &tried) {
    auto layouts = hub_layouts(game, grid, 12, seed, deadline, true);
    auto anchors = compute_sector_anchors(game);
    for (int run = 0; run < runs && !expired(deadline); ++run) {
        unsigned run_seed = unsigned(seed) + 1021U * unsigned(run);
        auto actions = run_layout(game, grid, layouts[run % layouts.size()], anchors,
                                  int(run_seed & 0x7fffffffU), deadline);
        if (expired(deadline))
            break;
        auto result = simulate_layout(game, grid, actions);
        if (!result)
            continue;
        ++tried;
        if (!expired(deadline))
            plans.push_back({std::move(actions), std::move(*result)});
    }
}

struct RootPlan {
    size_t candidate;
    std::vector<Forecast> beam;
};

inline std::vector<bool> consecutive_short_days(const Game &game) {
    auto schedule = game.day_steps;
    if (schedule.empty())
        return std::vector<bool>(game.days, false);
    auto middle = schedule.begin() + schedule.size() / 2;
    std::nth_element(schedule.begin(), middle, schedule.end());
    const int median = *middle;
    std::vector<bool> priority(schedule.size());
    for (size_t i = 1; i < schedule.size(); ++i) {
        if (4LL * game.day_steps[i - 1] <= 3LL * median &&
            4LL * game.day_steps[i] <= 3LL * median)
            priority[i - 1] = priority[i] = true;
    }
    return priority;
}

inline Json lookahead_plan(const Game &game, int trials, int seed, Deadline start,
                           Deadline end, LookaheadOptions options, ForecastFinalists *finalists = nullptr) {
    const int horizon = std::min(options.depth, game.days - game.day + 1);
    if (horizon == 1)
        return plan_day(game, trials, seed, start, end);

    const auto candidates_end = start + (end - start) / 4;
    Grid grid(game);
    int tried = 0, forecast_tried = 0;
    std::vector<DayPlan> candidates;
    auto baseline = search_day(game, grid, trials, seed, candidates_end, tried, &candidates);
    candidates.insert(candidates.begin(), std::move(baseline));
    sample_day(game, grid, seed ^ 0x2e8f, std::clamp(trials, 3, 12) * 8,
               candidates_end, candidates, tried);
    const bool generation_timed_out = expired(candidates_end);
    const auto &baseline_brands = candidates.front().result.global_types;

    // Anchor comparisons to the strongest immediate candidate that retains
    // all of the baseline's global brands.
    std::vector<size_t> order;
    for (size_t i = 0; i < candidates.size(); ++i) {
        const auto &brands = candidates[i].result.global_types;
        if (std::includes(brands.begin(), brands.end(), baseline_brands.begin(), baseline_brands.end()))
            order.push_back(i);
    }
    std::stable_sort(order.begin(), order.end(), [&](size_t a, size_t b) {
        const auto &left = candidates[a].result;
        const auto &right = candidates[b].result;
        return std::make_tuple(day_objective(left), left.strategic_score(game)) >
               std::make_tuple(day_objective(right), right.strategic_score(game));
    });

    const auto short_days = consecutive_short_days(game);
    size_t chosen = order.front();
    const auto &immediate_brands = candidates[chosen].result.global_types;
    Objective chosen_objective = day_objective(candidates[chosen].result);
    Readiness chosen_readiness{};
    Objective reference_objective = chosen_objective;
    std::vector<int> chosen_days{chosen_objective[1]};
    std::vector<RootPlan> roots;
    std::vector<RootPlan> preparation;
    constexpr size_t immediate_width = 8;
    const size_t root_width = short_days[game.day] ? 22 : 18;
    for (size_t index : order) {
        if (expired(end))
            break;
        const auto &result = candidates[index].result;
        if (int(result.day_types.size()) < chosen_objective[1] - 2 ||
            !std::includes(result.global_types.begin(), result.global_types.end(),
                           immediate_brands.begin(), immediate_brands.end()))
            continue;
        auto forecasts = std::vector<Forecast>{
            extend_forecast(game, result, options.heuristic, end)};
        auto duplicate = [&](const RootPlan &root) {
            return equivalent_terminal(root.beam.front(), forecasts.front());
        };
        if (std::any_of(roots.begin(), roots.end(), duplicate) ||
            std::any_of(preparation.begin(), preparation.end(), duplicate))
            continue;
        auto &pool = roots.size() < immediate_width ? roots : preparation;
        pool.push_back({index, std::move(forecasts)});
    }
    std::stable_sort(preparation.begin(), preparation.end(), [](const RootPlan &a, const RootPlan &b) {
        return a.beam.front().readiness > b.beam.front().readiness;
    });
    for (auto &root : preparation) {
        if (roots.size() >= root_width)
            break;
        roots.push_back(std::move(root));
    }

    const int future_runs = std::clamp(trials * 2, 8, 18);
    const size_t evaluated_roots = roots.size();
    for (int depth = 2; depth <= horizon && !roots.empty() && !expired(end); ++depth) {
        size_t completed_roots = 0;
        bool compared_incumbent = false;
        const size_t width = depth < horizon ? 2 : 1;
        for (auto &root : roots) {
            std::vector<Forecast> next_beam;
            for (const auto &prefix : root.beam) {
                const auto &next = prefix.next;
                Grid projected(next);
                std::vector<DayPlan> plans;
                // Use a prefix of the same layout sample the next daily search
                // will explore when the forecast starting state is realized.
                unsigned forecast_seed = (unsigned(seed) + unsigned(depth - 1)) ^ 0x2e8fU;
                sample_day(next, projected, int(forecast_seed & 0x7fffffffU),
                           future_runs + (short_days[next.day - 1] ? 4 : 0),
                           end, plans, forecast_tried);
                std::stable_sort(plans.begin(), plans.end(), [](const DayPlan &a, const DayPlan &b) {
                    return day_objective(a.result) > day_objective(b.result);
                });
                for (const auto &plan : plans) {
                    if (expired(end) ||
                        (next_beam.size() == width &&
                         cumulative_objective(plan.result, &prefix) < next_beam.back().objective))
                        break;
                    auto candidate = extend_forecast(next, plan.result, options.heuristic,
                                                     end, &prefix);
                    retain_forecast(next_beam, std::move(candidate), width);
                }
                if (expired(end))
                    break;
            }
            if (expired(end) || next_beam.empty())
                break;
            if (finalists && depth == 2) {
                const auto &candidate = candidates[root.candidate];
                finalists->retain(candidate.actions, candidate.result, next_beam.front());
            }
            root.beam = std::move(next_beam);
            ++completed_roots;
            compared_incumbent |= root.candidate == chosen;
        }
        // Never compare forecasts with different numbers of simulated days.
        if (completed_roots == 0 || !compared_incumbent)
            break;
        reference_objective = roots.front().beam.front().objective;
        size_t best = 0;
        for (size_t i = 1; i < completed_roots; ++i) {
            const bool sacrifices_today = int(candidates[roots[i].candidate].result.day_types.size()) <
                                          int(candidates[order.front()].result.day_types.size());
            if (sacrifices_today && roots[i].beam.front().objective <= reference_objective)
                continue;
            if (better_forecast(roots[i].beam.front(), roots[best].beam.front()))
                best = i;
        }
        const auto &forecast = roots[best].beam.front();
        chosen = roots[best].candidate;
        chosen_objective = forecast.objective;
        chosen_days = forecast.daily_types;
        chosen_readiness = forecast.readiness;
        if (completed_roots < roots.size())
            break;
        const size_t surviving_roots = depth == 2 ? 8 : 5;
        if (depth < horizon && roots.size() > surviving_roots) {
            // Keep the immediate reference at index zero for strict comparisons.
            std::stable_sort(roots.begin() + 1, roots.end(), [](const RootPlan &a, const RootPlan &b) {
                return better_forecast(a.beam.front(), b.beam.front());
            });
            auto cutoff = roots.begin() + surviving_roots;
            auto incumbent = std::find_if(cutoff, roots.end(), [&](const RootPlan &root) {
                return root.candidate == chosen;
            });
            if (incumbent != roots.end())
                std::iter_swap(cutoff - 1, incumbent);
            roots.resize(surviving_roots);
        }
    }
    auto response = serialize_plan(game, grid, candidates[chosen], tried, start);
    auto &details = plan_report(response);
    Json::Object lookahead{
        {"requested_depth", options.depth}, {"generated_candidates", int(candidates.size())},
        {"current_candidates", int(evaluated_roots)}, {"forecast_layouts_checked", forecast_tried},
        {"generation_termination", generation_timed_out ? "deadline" : "layout_limits"},
        {"termination", expired(end) ? "deadline" :
            int(chosen_days.size()) == horizon ? "horizon_completed" : "incomplete_forecast"},
        {"immediate_reference_types", int(candidates[order.front()].result.day_types.size())},
        {"reference_objective", objective_json(reference_objective)}};
    write_forecast(lookahead, chosen_objective, chosen_readiness, chosen_days);
    details["lookahead"] = std::move(lookahead);
    return response;
}
} // namespace hexudon
