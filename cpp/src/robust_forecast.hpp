#pragma once
#include "lookahead.hpp"

namespace hexudon {

struct ScenarioSnapshot {
    Game game;
    Json::Array adjustments;
};

inline std::vector<int> successor_road_relevance(const Game &next, const Result &today,
                                                 const Grid &grid, Deadline end) {
    std::vector<int> score(next.terrain.size());
    const auto mark = [&](int source, int target, const std::vector<int> &parent, int weight) {
        for (int cell = target; cell != source;) {
            cell = parent[cell];
            if (next.terrain[cell] == "road")
                score[cell] += weight;
        }
    };
    for (const auto &agent : next.agents) {
        if (expired(end))
            break;
        for (int cell : next.prediction->roads) {
            const int distance = hex_distance(next.width, cell, agent.position);
            score[cell] += std::max(0, 4 - distance);
        }
        const auto [times, parent] = grid.walk(agent.position, next.steps, end);
        if (agent.patrol) {
            const Spot *closest = nullptr, *hard_brand = nullptr;
            for (const auto &spot : next.spots) {
                if (times[spot.cell] > next.steps || spot.cell == agent.position)
                    continue;
                if (!closest || times[spot.cell] < times[closest->cell])
                    closest = &spot;
                if (!today.day_types.count(spot.chain) &&
                    (!hard_brand || times[spot.cell] < times[hard_brand->cell]))
                    hard_brand = &spot;
            }
            if (closest)
                mark(agent.position, closest->cell, parent, 4);
            if (hard_brand)
                mark(agent.position, hard_brand->cell, parent, 5);
        } else {
            const Agent *low_fuel = nullptr;
            for (const auto &patrol : next.agents) {
                if (!patrol.patrol || patrol.fuel >= std::min(next.capacity, next.steps) / 2 ||
                    times[patrol.position] > next.steps)
                    continue;
                if (!low_fuel || times[patrol.position] < times[low_fuel->position])
                    low_fuel = &patrol;
            }
            if (low_fuel)
                mark(agent.position, low_fuel->position, parent, 5);
        }
    }
    return score;
}

inline ScenarioSnapshot perturb_traffic(const Game &game, const Result &result,
    const Game &expected, const std::vector<int> &relevance, TrafficScenario scenario, Deadline end) {
    ScenarioSnapshot snapshot{expected, {}};
    if (!game.prediction)
        return snapshot;
    const bool higher = scenario == TrafficScenario::pessimistic;
    const auto busy = 1LL * game.busy_threshold * game.teams;
    const auto jam = 1LL * game.jam_threshold * game.teams;
    const auto max_delta = std::max(1LL, (jam - busy + 1) / 2);
    long long carry_left = excess_stay_limit(game, game.day - 1, game.road_history[0]);
    long long fresh_left = team_stay_limit(game, game.day) * (game.teams - 1);
    struct Change {
        int cell, priority;
        long long delta;
    };
    std::vector<Change> proposals;
    for (int cell : game.prediction->roads) {
        if (expired(end))
            return snapshot;
        const auto carry = forecast_excess_carry(game, cell);
        const auto fresh = projected_demand(game, cell, game.day);
        carry_left -= carry.point;
        fresh_left -= fresh.point;
        if (!relevance[cell])
            continue;
        const auto point = known_stay(game.road_history[0], cell) +
                           result.road_stay[cell] + carry.point + fresh.point;
        const int category = road_status(game, point);
        if ((higher && category == 2) || (!higher && category == 0))
            continue;
        const auto boundary = higher ? (category == 0 ? busy : jam) :
                              (category == 2 && busy < jam ? jam : busy) - 1;
        const auto delta = higher ? boundary - point : point - boundary;
        if (delta <= 0 || delta > max_delta)
            continue;
        const auto available = higher ? (carry.high - carry.point) + (fresh.high - fresh.point) :
                                        (carry.point - carry.low) + (fresh.point - fresh.low);
        if (delta <= available)
            proposals.push_back({cell, relevance[cell] + game.prediction->estimates[cell].corridor, delta});
    }
    std::sort(proposals.begin(), proposals.end(), [](const Change &a, const Change &b) {
        return std::make_tuple(-a.priority, a.delta, a.cell) < std::make_tuple(-b.priority, b.delta, b.cell);
    });
    constexpr size_t max_changed_roads = 6;
    for (const auto &change : proposals) {
        if (snapshot.adjustments.size() == max_changed_roads || expired(end))
            break;
        const auto carry = forecast_excess_carry(game, change.cell);
        const auto fresh = projected_demand(game, change.cell, game.day);
        const auto take_fresh = std::min(change.delta, higher ?
            std::max(0LL, std::min(fresh.high - fresh.point, fresh_left)) : fresh.point - fresh.low);
        const auto take_carry = change.delta - take_fresh;
        const auto available_carry = higher ? std::max(0LL, std::min(carry.high - carry.point, carry_left)) :
                                              carry.point - carry.low;
        if (take_carry > available_carry)
            continue;
        carry_left -= higher ? take_carry : -take_carry;
        fresh_left -= higher ? take_fresh : -take_fresh;
        const auto adjusted_carry = carry.point + (higher ? take_carry : -take_carry);
        const auto adjusted_fresh = fresh.point + (higher ? take_fresh : -take_fresh);
        const auto known = known_stay(game.road_history[0], change.cell);
        constexpr std::array names{"smooth", "congested", "jam"};
        snapshot.game.roads[change.cell] = names[road_status(
            game, known + result.road_stay[change.cell] + adjusted_carry + adjusted_fresh)];
        if (adjusted_fresh != fresh.point)
            snapshot.game.scenario_previous_fresh[change.cell] = adjusted_fresh;
        snapshot.adjustments.emplace_back(Json::Object{
            {"cell", change.cell}, {"carry", double(known + adjusted_carry)}, {"fresh", double(adjusted_fresh)},
        });
    }
    return snapshot;
}

struct ScenarioScore {
    Objective objective{};
    Readiness readiness{};
    std::vector<int> daily;
};

inline auto robust_rank(const std::array<ScenarioScore, 3> &scores) {
    // Within each official criterion, compare the equal-scenario mean first,
    // then the downside and the point estimate. Readiness breaks exact ties.
    std::array<long long, 9> rank{};
    for (int i = 0; i < 3; ++i) {
        const auto expected = scores[0].objective[i], optimistic = scores[1].objective[i];
        const auto pessimistic = scores[2].objective[i];
        rank[i * 3] = 1LL * expected + optimistic + pessimistic;
        rank[i * 3 + 1] = std::min({expected, optimistic, pessimistic});
        rank[i * 3 + 2] = expected;
    }
    Readiness readiness{};
    for (const auto &score : scores)
        for (size_t i = 0; i < readiness.size(); ++i)
            readiness[i] += score.readiness[i];
    return std::make_pair(rank, readiness);
}

struct RobustDecision {
    const DayPlan *winner;
    Json::Object detail;
    Json scenarios;
};

inline Json::Object scenario_roads(const ScenarioSnapshot &snapshot) {
    Json::Object roads;
    for (const auto &[cell, name] : snapshot.game.roads)
        roads[std::to_string(cell)] = name;
    return {{"roads", std::move(roads)}, {"adjustments", snapshot.adjustments}};
}

inline Json scenario_json(const ScenarioSnapshot &snapshot, const ScenarioScore &score) {
    Json::Object summary;
    auto value = scenario_roads(snapshot);
    write_forecast(summary, score.objective, score.readiness, score.daily);
    value["score"] = std::move(summary);
    return value;
}

template <class Evaluate>
inline RobustDecision robust_select(const Game &game, const DayPlan &incumbent,
    const ForecastFinalists &pool, Deadline end, Evaluate evaluate, int interrupt_after = -1) {
    const auto start = Clock::now();
    std::vector<const DayPlan *> finalists{&incumbent};
    constexpr size_t max_finalists = 3;
    for (const auto &entry : pool.entries) {
        if (finalists.size() == max_finalists)
            break;
        const auto &candidate = entry.plan.result;
        if (std::includes(candidate.global_types.begin(), candidate.global_types.end(),
                          incumbent.result.global_types.begin(), incumbent.result.global_types.end()) &&
            std::none_of(finalists.begin(), finalists.end(), [&](const auto *other) {
                return same_finalist_terminal(other->result, candidate);
            }))
            finalists.push_back(&entry.plan);
    }
    RobustDecision decision{&incumbent, {}, Json()};
    int fully_checked = 0, simulations = 0, reused = 0, interrupted = 0, changed_snapshots = 0;
    int point_best = 0;
    const char *reason = !game.prediction ? "no_multiplayer_prediction" :
                         finalists.size() < 2 ? "no_diverse_finalists" : "complete";
    std::vector<std::array<ScenarioScore, 3>> scores;
    std::vector<std::array<ScenarioSnapshot, 3>> snapshots;
    if (game.prediction && finalists.size() >= 2) {
        for (const auto *finalist : finalists) {
            if (expired(end)) {
                reason = "deadline";
                break;
            }
            ScenarioSnapshot expected{advance_day(game, finalist->result), {}};
            const auto relevant = successor_road_relevance(expected.game, finalist->result,
                                                            Grid(expected.game), end);
            auto optimistic = perturb_traffic(game, finalist->result, expected.game, relevant,
                                               TrafficScenario::optimistic, end);
            auto pessimistic = perturb_traffic(game, finalist->result, expected.game, relevant,
                                                TrafficScenario::pessimistic, end);
            changed_snapshots += int(!optimistic.adjustments.empty()) + int(!pessimistic.adjustments.empty());
            std::array<ScenarioSnapshot, 3> states{std::move(expected), std::move(optimistic),
                                                   std::move(pessimistic)};
            std::array<ScenarioScore, 3> observed;
            for (size_t i = 0; i < states.size(); ++i) {
                if (expired(end) || simulations == interrupt_after) {
                    reason = expired(end) ? "deadline" : "injected_interruption";
                    break;
                }
                if (i && states[i].adjustments.empty()) {
                    observed[i] = observed[0];
                    ++reused;
                    continue;
                }
                auto forecast = evaluate(finalist->result, states[i].game);
                ++simulations;
                if (!forecast || forecast->daily_types.size() != 2) {
                    reason = expired(end) ? "deadline" : "incomplete_scenario";
                    break;
                }
                observed[i] = {forecast->objective, forecast->readiness, std::move(forecast->daily_types)};
            }
            if (observed.back().daily.size() != 2) {
                ++interrupted;
                break;
            }
            ++fully_checked;
            if (!scores.empty() &&
                std::tie(observed[0].objective, observed[0].readiness) >
                std::tie(scores[point_best][0].objective, scores[point_best][0].readiness))
                point_best = fully_checked - 1;
            scores.push_back(std::move(observed));
            snapshots.push_back(std::move(states));
        }
    }

    size_t best = 0;
    if (fully_checked == int(finalists.size()) && !expired(end)) {
        if (changed_snapshots == 0)
            reason = "no_scenario_changes";
        for (size_t i = 1; i < scores.size() && changed_snapshots; ++i) {
            const auto &point = scores[i][0].objective;
            const auto &reference = scores[0][0].objective;
            if (std::tie(point[0], point[1]) < std::tie(reference[0], reference[1]))
                continue;
            if (robust_rank(scores[i]) > robust_rank(scores[best]))
                best = i;
        }
        decision.winner = finalists[best];
        const auto &selected = scores[best];
        const auto &selected_states = snapshots[best];
        auto expected = scenario_json(selected_states[0], selected[0]);
        decision.detail["selected_expected"] = expected.at("score");
        decision.scenarios = Json::Object{
            {"optimistic", scenario_json(selected_states[1], selected[1])},
            {"pessimistic", scenario_json(selected_states[2], selected[2])}};
    } else if (expired(end) && game.prediction && finalists.size() >= 2) {
        reason = "deadline";
    }
    decision.detail["termination"] = reason;
    decision.detail["changed_plan"] = best != 0;
    decision.detail["pool_size"] = int(pool.entries.size());
    decision.detail["considered"] = int(finalists.size());
    decision.detail["fully_evaluated"] = fully_checked;
    decision.detail["interrupted"] = interrupted;
    decision.detail["scenario_simulations"] = simulations;
    decision.detail["identical_snapshot_reuses"] = reused;
    decision.detail["changed_snapshots"] = changed_snapshots;
    decision.detail["point_mini_sampler_index"] = fully_checked ? Json(point_best) : Json();
    decision.detail["selected_finalist_index"] = int(best);
    decision.detail["seconds"] = std::chrono::duration<double>(Clock::now() - start).count();
    return decision;
}

} // namespace hexudon
