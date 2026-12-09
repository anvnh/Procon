#pragma once
#include "simulator.hpp"
#include <cstdint>
#include <limits>

namespace hexudon {

enum class TrafficPredictor { baseline, interval, persistence, demand, positions };
enum class TrafficScenario { expected, optimistic, pessimistic };

inline const char *predictor_name(TrafficPredictor predictor) {
    constexpr std::array names{"H0", "H1", "H2", "H3", "P"};
    return names[size_t(predictor)];
}

inline TrafficPredictor parse_predictor(const std::string &name) {
    for (auto model : {TrafficPredictor::baseline, TrafficPredictor::interval,
                       TrafficPredictor::persistence, TrafficPredictor::demand,
                       TrafficPredictor::positions})
        if (name == predictor_name(model))
            return model;
    throw std::runtime_error("Unknown benchmark traffic predictor");
}

struct ForecastOptions {
    TrafficPredictor predictor = TrafficPredictor::baseline;
    bool telemetry = false;
    bool robust = false;
};

struct OccupancyBand {
    long long low = 0, point = 0, high = 0;
};

struct RoadEstimate {
    OccupancyBand carry_excess, fresh;
    int corridor = 0;
};

struct PredictionTimings {
    double initialization_seconds = 0, opponent_seconds = 0;
    double projection_seconds = 0;
    int projections = 0;
};

struct TrafficPrediction {
    TrafficPredictor predictor = TrafficPredictor::baseline;
    int day = 0, steps = 0;
    std::vector<int> roads;
    std::vector<RoadEstimate> estimates;
    int modeled_opponents = 0;
    mutable PredictionTimings timing;
};

inline int steps_on(const Game &game, int day) {
    return day <= 0 ? 0 : game.day_steps.empty() ? game.steps : game.day_steps.at(day - 1);
}

inline long long team_stay_limit(const Game &game, int day) {
    // Own-team road counts use int in the exact simulator.
    return std::min<long long>(std::numeric_limits<int>::max(),
                               1LL * int(game.agents.size()) * steps_on(game, day));
}

inline long long known_stay(const std::vector<int> &day, int cell) {
    return day.empty() ? 0 : day[cell];
}

inline long long excess_stay_limit(const Game &game, int day, const std::vector<int> &own) {
    return team_stay_limit(game, day) * (game.teams - int(!own.empty()));
}

inline OccupancyBand category_volume(const Game &game, const std::string &category,
                                     long long capacity) {
    const long long busy = 1LL * game.busy_threshold * game.teams;
    const long long jam = 1LL * game.jam_threshold * game.teams;
    const auto low = category == "jam" ? jam : category == "congested" ? busy : 0LL;
    const auto high = category == "jam" ? capacity :
                      std::min(capacity, (category == "congested" ? jam : busy) - 1);
    return {low, low, high};
}

inline OccupancyBand historical_excess(const Game &game, int cell, bool temporal) {
    if (game.day == 1)
        return {};
    const auto recent_own = known_stay(game.road_history[0], cell);
    const auto older_own = known_stay(game.road_history[1], cell);
    const auto recent_cap = excess_stay_limit(game, game.day - 1, game.road_history[0]);
    auto older_cap = excess_stay_limit(game, game.day - 2, game.road_history[1]);
    const auto &status = game.roads.at(cell);
    const auto volume = category_volume(game, status, recent_cap + older_cap + recent_own + older_own);
    const auto lower = std::max(0LL, volume.low - recent_own - older_own);
    const auto upper = std::min(recent_cap + older_cap, volume.high - recent_own - older_own);
    if (lower > upper)
        return {}; // For example, an inconsistent optional history after a restart.

    long long older_min = 0;
    if (temporal) {
        auto previous = game.previous_roads.find(cell);
        if (previous != game.previous_roads.end()) {
            const auto expired_capacity = team_stay_limit(game, game.day - 3) * game.teams;
            const auto previous_volume = category_volume(game, previous->second,
                                                         older_cap + older_own + expired_capacity);
            const auto min_from_previous = std::max(0LL, previous_volume.low - expired_capacity - older_own);
            const auto cap_from_previous = std::min(older_cap, previous_volume.high - older_own);
            if (min_from_previous <= cap_from_previous && min_from_previous <= upper &&
                lower <= recent_cap + cap_from_previous) {
                older_min = min_from_previous;
                older_cap = cap_from_previous;
            }
        }
    }

    const auto recent_lo = std::max(0LL, lower - older_cap);
    const auto recent_hi = std::min(recent_cap, upper - older_min);
    if (recent_lo > recent_hi)
        return {};

    // A smooth road with no known use has no positive point mass. A jam's
    // physical ceiling is only a bound, so use half of one category width.
    const auto width = 1LL * std::max(1, game.jam_threshold - game.busy_threshold) * game.teams;
    const auto observed = status == "jam" ? lower + std::min(upper - lower, width) / 2 :
                          status == "congested" ? lower + (upper - lower) / 2 :
                          (recent_own || older_own) ? lower + (upper - lower) / 4 : lower;
    const auto old_lo = std::max(older_min, observed - recent_cap);
    const auto old_hi = std::min(older_cap, observed);
    auto sample = observed;
    if (old_lo <= old_hi) {
        const auto recent_steps = steps_on(game, game.day - 1);
        const auto older_steps = steps_on(game, game.day - 2);
        const double older_share = temporal ? older_steps / double(1LL * older_steps + recent_steps) : 0.5;
        const auto old_point = std::clamp(std::llround(observed * older_share), old_lo, old_hi);
        sample -= old_point;
    }
    return {recent_lo, std::clamp(sample, recent_lo, recent_hi), recent_hi};
}

// Preserve the daily occupancy budget across the board as well as per road.
// Scaling is only needed for incompatible/very weak categorical evidence.
inline void cap_point_estimates(const std::vector<int> &roads, std::vector<RoadEstimate> &estimates,
                                OccupancyBand RoadEstimate::*field, long long cap) {
    long double sum = 0, minimum = 0;
    for (int road : roads) {
        const auto &band = estimates[road].*field;
        sum += band.point;
        minimum += band.low;
    }
    if (sum <= cap)
        return;
    const bool feasible_min = minimum <= cap;
    const auto scale = feasible_min ? (cap - minimum) / (sum - minimum) : cap / sum;
    for (int road : roads) {
        auto &band = estimates[road].*field;
        if (feasible_min)
            band.point = band.low + static_cast<long long>((band.point - band.low) * scale);
        else {
            band.point = static_cast<long long>(band.point * scale);
            band.low = std::min(band.low, band.point);
        }
    }
}

inline bool was_stationary(const Game &game, int team, const OpponentAgent &agent,
                           const std::vector<OpponentAgent> &roster, bool &matched) {
    const auto &previous_teams = game.previous_opponents.teams();
    const auto previous = previous_teams.find(team);
    // Slot identity has meaning only when both observations cover this roster.
    if (roster.size() != game.agents.size() || previous == previous_teams.end() ||
        previous->second.size() != roster.size())
        return false;
    const auto &last = previous->second.at(agent.slot);
    matched = last.patrol == agent.patrol;
    return matched && last.position == agent.position;
}

inline void estimate_visible_demand(const Game &game, const Grid &grid,
                                    TrafficPrediction &context, long long cap, Deadline end) {
    if (game.opponents.teams().empty()) {
        context.predictor = TrafficPredictor::persistence;
        return;
    }
    const auto start = Clock::now();
    // Opening routes only. Larger rosters use the historical fallback for
    // agents that would need a new walk after the two hard work limits.
    constexpr int max_walks = 96, max_agents = 160, max_destinations = 3;
    const int opening = std::min(game.steps, std::clamp(game.steps / 3, 6, 24));
    using Walk = std::pair<std::vector<int>, std::vector<int>>;
    std::map<int, Walk> walks;
    std::vector<double> expected(game.terrain.size()), uncertainty(game.terrain.size());
    for (const auto &[team, roster] : game.opponents.teams()) {
        if (expired(end) || context.modeled_opponents >= max_agents)
            break;
        for (const auto &agent : roster) {
            if (expired(end) || context.modeled_opponents >= max_agents)
                break;
            const int origin = agent.position;
            auto walk = walks.find(origin);
            if (walk == walks.end()) {
                if (int(walks.size()) == max_walks)
                    continue;
                walk = walks.emplace(origin, grid.walk(origin, opening, end)).first;
            }
            const auto &[times, parent] = walk->second;
            std::vector<std::pair<int, int>> destinations;
            for (const auto &spot : game.spots)
                if (spot.cell != origin && times[spot.cell] <= opening)
                    destinations.emplace_back(times[spot.cell] + (agent.patrol ? 0 : 2), spot.cell);
            if (!agent.patrol)
                for (const auto &patrol : roster)
                    if (patrol.patrol && patrol.position != origin && times[patrol.position] <= opening)
                        destinations.emplace_back(times[patrol.position], patrol.position);
            std::sort(destinations.begin(), destinations.end());

            std::vector<int> targets;
            std::set<std::string> brands;
            for (const auto &[time, target] : destinations) {
                (void)time;
                if (std::find(targets.begin(), targets.end(), target) != targets.end())
                    continue;
                const auto spot = game.spot_at[target];
                if (agent.patrol && !brands.insert(game.spots[spot].chain).second)
                    continue;
                targets.push_back(target);
                if (int(targets.size()) == max_destinations)
                    break;
            }

            // A patrol can be delayed by an unknown fuel/rendezvous state.
            // Tankers have a larger wait component, updated by displacement.
            bool matched = false;
            const bool stationary = !agent.patrol && was_stationary(game, team, agent, roster, matched);
            double wait = agent.patrol ? (game.day == 1 ? 0.10 : 0.20) :
                          !matched ? 0.65 : stationary ? 0.85 : 0.30;
            if (targets.empty())
                wait = std::max(wait, agent.patrol ? 0.35 : 0.70);
            if (game.terrain[origin] == "road") {
                expected[origin] += game.steps * wait;
                uncertainty[origin] += game.steps * (1.0 - wait) * (agent.patrol ? 0.25 : 0.5);
            }
            const auto count = int(targets.size());
            for (int i = 0; i < count; ++i) {
                const int target = targets[i];
                const double probability = (1.0 - wait) * (count - i) / (count * (count + 1) / 2);
                for (int cell = target; cell != origin;) {
                    cell = parent[cell];
                    if (game.terrain[cell] == "road") {
                        expected[cell] += probability * grid.times[cell];
                        uncertainty[cell] += probability * grid.times[cell];
                    }
                }
                if (!agent.patrol && game.terrain[target] == "road") {
                    const auto dwell = probability * (game.steps - times[target]);
                    expected[target] += dwell;
                    uncertainty[target] += dwell;
                }
            }
            ++context.modeled_opponents;
        }
    }
    if (!context.modeled_opponents)
        context.predictor = TrafficPredictor::persistence;
    const auto total_agents = 1LL * (game.teams - 1) * int(game.agents.size());
    const double unseen = total_agents ? 1.0 - context.modeled_opponents / double(total_agents) : 0.0;
    for (int cell : context.roads) {
        auto &fresh = context.estimates[cell].fresh;
        // H2 gives the unobserved roster zero point demand. Its historical
        // upper allowance is shared with unseen or unmodeled roster slots.
        fresh.point = std::min(cap, std::llround(expected[cell]));
        fresh.low = fresh.point / 2;
        fresh.high = std::min(cap, std::max(fresh.point,
            std::llround(fresh.high * unseen + expected[cell] + uncertainty[cell])));
    }
    context.timing.opponent_seconds = std::chrono::duration<double>(Clock::now() - start).count();
}

inline void configure_prediction(Game &game, TrafficPredictor predictor, Deadline end) {
    if (game.prediction || predictor == TrafficPredictor::baseline || game.teams == 1 ||
        game.busy_threshold < 0 || game.day == game.days || expired(end))
        return;
    const auto start = Clock::now();
    const Grid grid(game);
    auto context = std::make_shared<TrafficPrediction>();
    context->predictor = predictor;
    context->day = game.day;
    context->steps = game.steps;
    context->estimates.resize(game.terrain.size());

    const auto fresh_cap = team_stay_limit(game, game.day) * (game.teams - 1);
    const auto carry_cap = excess_stay_limit(game, game.day - 1, game.road_history[0]);
    for (size_t cell = 0; cell < game.terrain.size(); ++cell) {
        if (expired(end))
            return;
        if (game.terrain[cell] != "road")
            continue;
        context->roads.push_back(int(cell));
        auto &road = context->estimates[cell];
        road.carry_excess = historical_excess(game, int(cell), predictor != TrafficPredictor::interval);
        road.carry_excess.high = std::min(road.carry_excess.high, carry_cap);
        road.carry_excess.point = std::min(road.carry_excess.point, road.carry_excess.high);
        road.carry_excess.low = std::min(road.carry_excess.low, road.carry_excess.point);
        road.corridor = int(std::count_if(grid.neighbors[cell].begin(), grid.neighbors[cell].end(),
                                       [&](int n) { return game.terrain[n] == "road"; }));
        const auto previous_steps = steps_on(game, game.day - 1);
        const auto duration_scale = previous_steps ? std::min(1.0, game.steps / double(previous_steps)) : 0.0;
        // Persistence is discounted once for unknown route choice, and again
        // on isolated roads. This prior depends only on the frozen observation.
        const auto recurring = std::llround(road.carry_excess.point * duration_scale *
                                            (road.corridor >= 2 ? 0.5 : 0.25));
        if (predictor == TrafficPredictor::demand)
            road.fresh.point = std::min(fresh_cap, recurring);
        const auto local_use = known_stay(game.road_history[0], int(cell));
        const auto width = 1LL * std::max(1, game.jam_threshold - game.busy_threshold) * game.teams;
        road.fresh.high = std::min(fresh_cap, std::max(road.fresh.point, recurring +
            std::min(width, local_use + (road.corridor >= 2 ? std::max(1LL, width / 4) : 0LL))));
    }
    cap_point_estimates(context->roads, context->estimates, &RoadEstimate::carry_excess, carry_cap);
    if (predictor == TrafficPredictor::positions)
        estimate_visible_demand(game, grid, *context, fresh_cap, end);
    if (expired(end))
        return;
    cap_point_estimates(context->roads, context->estimates, &RoadEstimate::fresh, fresh_cap);
    context->timing.initialization_seconds = std::chrono::duration<double>(Clock::now() - start).count();
    game.prediction = std::move(context);
}

inline OccupancyBand projected_demand(const Game &game, int cell, int day) {
    const auto &context = *game.prediction;
    const auto &base = context.estimates[cell].fresh;
    const int offset = day - context.day;
    if (offset == 0)
        return base;
    // A hypothetical day receives attenuated demand, never stale positions.
    const auto steps = steps_on(game, day);
    const auto scale = std::ldexp(std::min(1.0, steps / double(context.steps)), -std::min(offset, 60));
    return {0, static_cast<long long>(base.point * scale), static_cast<long long>(base.high * scale)};
}

inline OccupancyBand forecast_excess_carry(const Game &game, int cell) {
    if (game.day == game.prediction->day)
        return game.prediction->estimates[cell].carry_excess;
    auto adjusted = game.scenario_previous_fresh.find(cell);
    if (adjusted != game.scenario_previous_fresh.end())
        return {adjusted->second, adjusted->second, adjusted->second};
    return projected_demand(game, cell, game.day - 1);
}

inline long long predicted_carry(const Game &game, int cell) {
    return game.prediction ? known_stay(game.road_history[0], cell) + forecast_excess_carry(game, cell).point :
                             forecast_road_carry(game, cell);
}

inline long long predicted_fresh(const Game &game, int cell) {
    return game.prediction ? projected_demand(game, cell, game.day).point : 0;
}

inline Game advance_day(const Game &current, const Result &result) {
    if (!current.prediction)
        return advance_day_baseline(current, result);
    const auto start = Clock::now();
    auto next = successor_state(current, result);
    static constexpr const char *conditions[] = {"smooth", "congested", "jam"};
    for (int cell : current.prediction->roads) {
        const auto volume = predicted_carry(current, cell) + result.road_stay[cell] +
                            predicted_fresh(current, cell);
        next.roads[cell] = conditions[road_status(current, volume)];
    }
    auto &timing = current.prediction->timing;
    ++timing.projections;
    timing.projection_seconds += std::chrono::duration<double>(Clock::now() - start).count();
    return next;
}

// FNV-1a on the canonical official matrix, including the implicit trailing
// waits encoded by the native serializer. The Python evaluator also logs SHA-256.
inline std::string action_fingerprint(const Json &matrix) {
    std::uint64_t hash = 14695981039346656037ULL;
    for (unsigned char byte : matrix.dump()) {
        hash ^= byte;
        hash *= 1099511628211ULL;
    }
    return std::to_string(hash);
}

inline TrafficPredictor effective_predictor(const Game &game) {
    return game.prediction ? game.prediction->predictor : TrafficPredictor::baseline;
}

inline const char *predictor_fallback_reason(const Game &game, TrafficPredictor requested) {
    const auto active = effective_predictor(game);
    if (active == requested)
        return nullptr;
    if (game.day == game.days)
        return "final_day";
    if (game.teams == 1)
        return "single_team_transition";
    if (game.busy_threshold < 0)
        return "no_traffic_thresholds";
    if (active == TrafficPredictor::persistence)
        return "no_usable_opponent_positions";
    if (std::find(game.terrain.begin(), game.terrain.end(), "road") == game.terrain.end())
        return "no_roads";
    return "prediction_unavailable";
}

inline Json traffic_forecast_report(const Game &game, const Result &result, const Json &matrix,
                                    TrafficPredictor requested) {
    const auto active = effective_predictor(game);
    const auto timing = game.prediction ? game.prediction->timing : PredictionTimings{};
    const auto start = Clock::now();
    Json::Object output{
        {"day", game.day}, {"action_fingerprint", action_fingerprint(matrix)},
        {"requested_predictor", predictor_name(requested)}, {"predictor", predictor_name(active)},
        {"opponent_observation", game.opponents.status},
        {"previous_opponent_observation", game.previous_opponents.status},
        {"modeled_opponent_agents", game.prediction ? game.prediction->modeled_opponents : 0},
        {"previous_road_observation_count", int(game.previous_roads.size())},
        {"own_previous_occupancy_known", game.day == 1 || !game.road_history[0].empty()},
        {"initialization_seconds", timing.initialization_seconds}, {"opponent_seconds", timing.opponent_seconds},
        {"projection_seconds", timing.projection_seconds}, {"projections", timing.projections},
        {"roads", Json()}, {"carry", Json()}, {"fresh", Json()}};
    if (const auto *reason = predictor_fallback_reason(game, requested))
        output["fallback_reason"] = reason;
    if (game.day < game.days) {
        const auto next = advance_day(game, result);
        Json::Object roads, carry, fresh, carry_bounds, fresh_bounds, own_current;
        for (const auto &[cell, condition] : next.roads) {
            const auto key = std::to_string(cell);
            roads[key] = condition;
            carry[key] = double(predicted_carry(game, cell));
            fresh[key] = double(predicted_fresh(game, cell));
            own_current[key] = result.road_stay[cell];
            if (game.prediction) {
                const auto previous = forecast_excess_carry(game, cell);
                const auto other = projected_demand(game, cell, game.day);
                auto own = known_stay(game.road_history[0], cell);
                carry_bounds[key] = Json::Array{double(previous.low + own), double(previous.high + own)};
                fresh_bounds[key] = Json::Array{double(other.low), double(other.high)};
            }
        }
        output["roads"] = std::move(roads);
        output["carry"] = std::move(carry);
        output["fresh"] = std::move(fresh);
        output["own_current"] = std::move(own_current);
        output["carry_bounds"] = std::move(carry_bounds);
        output["fresh_bounds"] = std::move(fresh_bounds);
    }
    output["telemetry_seconds"] = std::chrono::duration<double>(Clock::now() - start).count();
    return output;
}

} // namespace hexudon
