#pragma once
#include "greedy.hpp"
#include <iterator>
#include <numeric>

namespace hexudon::arena {

inline constexpr std::array<const char *, 3> road_names{"smooth", "congested", "jam"};

inline int road_code(const std::string &name) {
    if (name == "jam")
        return 2;
    return name == "congested" ? 1 : 0;
}

inline std::optional<std::map<int, std::string>> read_forecast_roads(
    const Json &value, const std::vector<int> &cells) {
    const auto *roads = std::get_if<Json::Object>(&value.value);
    if (!roads || roads->size() != cells.size())
        return {};
    std::map<int, std::string> decoded;
    for (int cell : cells) {
        auto key = roads->find(std::to_string(cell));
        if (key == roads->end())
            return {};
        const auto *name = std::get_if<std::string>(&key->second.value);
        if (!name || (*name != "smooth" && *name != "congested" && *name != "jam"))
            return {};
        decoded.emplace(cell, *name);
    }
    return decoded;
}

inline Json early_refueling(const Game &next, const Grid &grid) {
    std::vector<int> fastest(next.terrain.size(), INF);
    for (const auto &agent : next.agents) {
        if (agent.patrol)
            continue;
        auto steps = grid.walk(agent.position, next.steps).first;
        for (size_t cell = 0; cell < steps.size(); ++cell)
            fastest[cell] = std::min(fastest[cell], steps[cell]);
    }
    Json::Array patrols;
    const int opening = std::max(1, next.steps / 4);
    for (const auto &agent : next.agents) {
        if (!agent.patrol)
            continue;
        const int steps = std::max(1, fastest[agent.position]);
        patrols.emplace_back(Json::Object{{"id", agent.id}, {"fuel", agent.fuel},
            {"steps_to_tanker_at_patrol_start", steps <= next.steps ? Json(steps) : Json()},
            {"reachable_in_opening_quarter", steps <= opening}});
    }
    return patrols;
}

inline Json agents_json(const std::vector<Agent> &agents) {
    Json::Array rows;
    for (const auto &a : agents)
        rows.emplace_back(Json::Object{{"id", a.id}, {"position", a.position},
                                       {"role", a.patrol ? "patrol" : "refuel"}, {"fuel", a.fuel}});
    return rows;
}

inline Json motion(const Game &game, const Grid &actual, const Grid &smooth,
                   const Grid *predicted, const Actions &actions, const Result &result) {
    Json::Object road_departures, road_wait;
    std::vector<int> departures(game.terrain.size()), waits(game.terrain.size());
    int movement_steps = 0, waiting_steps = 0, smooth_delay = 0, smooth_fuel_delta = 0;
    int forecast_delay = 0, forecast_fuel_delta = 0;
    Json::Array detours;
    std::map<int, std::vector<int>> distances;
    auto travel_time = [&](int origin, int destination) {
        auto found = distances.find(origin);
        if (found == distances.end())
            found = distances.emplace(origin, actual.walk(origin, INF).first).first;
        return found->second[destination];
    };

    for (size_t i = 0; i < actions.size(); ++i) {
        const auto &agent = game.agents[i];
        int cell = agent.position, elapsed = 0;
        std::map<int, int> anchors{{0, cell}};
        for (const auto &action : actions[i]) {
            if (!action.move) {
                waits[cell] += action.value;
                waiting_steps += action.value;
                elapsed += action.value;
                continue;
            }
            ++departures[cell];
            elapsed += actual.times[cell];
            movement_steps += actual.times[cell];
            smooth_delay += actual.times[cell] - smooth.times[cell];
            if (agent.patrol)
                smooth_fuel_delta += actual.fuels[cell] - smooth.fuels[cell];
            if (predicted) {
                forecast_delay += actual.times[cell] - predicted->times[cell];
                if (agent.patrol)
                    forecast_fuel_delta += actual.fuels[cell] - predicted->fuels[cell];
            }
            cell = action.value;
            if (game.spot_at[cell] >= 0)
                anchors.emplace(elapsed, cell);
        }
        if (!agent.patrol)
            continue;
        anchors.emplace(game.steps, cell);
        for (const auto &item : result.refuels) {
            const auto &event = item.array();
            if (event[1].str() != agent.id)
                continue;
            const int step = event[0].integer(), meeting = event[3].integer();
            const int before = std::prev(anchors.upper_bound(step))->second;
            const int after = anchors.lower_bound(step)->second;
            detours.emplace_back(Json::Object{
                {"event", event}, {"anchors", Json::Array{before, after}},
                {"minimum_via_refuel_detour_steps", travel_time(before, meeting) +
                    travel_time(meeting, after) - travel_time(before, after)}});
        }
    }
    std::array<int, 3> usage{};
    for (const auto &[cell, status] : game.roads) {
        const auto key = std::to_string(cell);
        usage[road_code(status)] += result.road_stay[cell];
        if (departures[cell])
            road_departures[key] = departures[cell];
        if (waits[cell])
            road_wait[key] = waits[cell];
    }
    return Json::Object{
        {"movement_steps", movement_steps}, {"waiting_steps", waiting_steps},
        {"road_stay_by_condition", Json::Array{usage[0], usage[1], usage[2]}},
        {"road_departures", std::move(road_departures)}, {"road_wait_steps", std::move(road_wait)},
        {"additional_movement_steps_vs_smooth", smooth_delay},
        {"additional_fuel_vs_smooth_on_same_path", smooth_fuel_delta},
        {"additional_movement_steps_vs_forecast_on_same_path", predicted ? Json(forecast_delay) : Json()},
        {"additional_fuel_vs_forecast_on_same_path", predicted ? Json(forecast_fuel_delta) : Json()},
        {"refueling_detours", std::move(detours)}};
}

// Opening bounds for each missed brand. Feasible direct paths use starting
// fuel and no refuel. The shortest actual-road path is a relevance proxy.
inline Json::Object missing_brand_routes(const Game &game, const Grid &actual,
                                         const Grid &smooth, const Result &result) {
    struct Opening {
        int steps = INF, smooth_steps = INF, locations = 0;
        bool direct = false;
        Json::Array road_cells;
    };
    std::map<std::string, Opening> openings;
    std::vector<const Spot *> missing;
    std::vector<bool> targets(game.terrain.size());
    for (const auto &spot : game.spots) {
        if (result.day_types.count(spot.chain))
            continue;
        missing.push_back(&spot);
        targets[spot.cell] = true;
        ++openings[spot.chain].locations;
    }
    if (missing.empty())
        return {};
    for (const auto &agent : game.agents) {
        if (!agent.patrol)
            continue;
        const auto [steps, parent] = actual.walk(agent.position, INF);
        const auto smooth_steps = smooth.walk(agent.position, INF).first;
        const auto routes = actual.fuel_routes(agent.position, agent.fuel, game.steps,
                                               Deadline::max(), nullptr, &targets);
        for (const auto *spot : missing) {
            auto &opening = openings.at(spot->chain);
            const int destination = spot->cell;
            opening.smooth_steps = std::min(opening.smooth_steps, smooth_steps[destination]);
            opening.direct |= destination == agent.position || !routes[destination].empty();
            if (steps[destination] >= opening.steps)
                continue;
            opening.steps = steps[destination];
            opening.road_cells.clear();
            for (int cell = destination; cell != agent.position;) {
                cell = parent[cell];
                if (game.terrain[cell] == "road")
                    opening.road_cells.emplace_back(cell);
            }
            std::reverse(opening.road_cells.begin(), opening.road_cells.end());
        }
    }
    Json::Object routes;
    for (const auto &[brand, opening] : openings)
        routes[brand] = Json::Object{
            {"locations", opening.locations},
            {"minimum_opening_steps", opening.steps == INF ? Json() : Json(opening.steps)},
            {"minimum_smooth_opening_steps", opening.smooth_steps == INF ? Json() : Json(opening.smooth_steps)},
            {"direct_path_found_within_starting_fuel_and_steps", opening.direct},
            {"shortest_opening_road_cells", opening.road_cells}};
    return routes;
}

inline Json successor_probe(const Game &predicted, const Game &actual) {
    const Grid predicted_grid(predicted), actual_grid(actual);
    const auto forecast = greedy_plan(predicted, predicted_grid, Deadline::max()).result;
    const auto observed = predicted.roads == actual.roads ? forecast :
        greedy_plan(actual, actual_grid, Deadline::max()).result;
    auto spent = [](const Result &result) {
        return std::accumulate(result.fuel_spent.begin(), result.fuel_spent.end(), 0LL);
    };
    return Json::Object{{"predicted_roads_score", objective_json(day_objective(forecast))},
                        {"actual_roads_score", objective_json(day_objective(observed))},
                        {"predicted_roads_fuel_spent", double(spent(forecast))},
                        {"actual_roads_fuel_spent", double(spent(observed))}};
}

} // namespace hexudon::arena
