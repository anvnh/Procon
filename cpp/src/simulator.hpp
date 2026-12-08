#pragma once
#include "grid.hpp"
#include <optional>

namespace hexudon {
struct Timeline {
    std::vector<int> positions, departures, arrivals;
};
struct InvalidActions : std::runtime_error {
    using std::runtime_error::runtime_error;
};
struct Result {
    std::vector<Agent> agents;
    std::set<std::string> global_types, day_types;
    int servings = 0;
    int road_steps = 0, road_hot_cells = 0;
    std::vector<int> road_stay, fuel_spent;
    std::vector<long long> fuel_received;
    Json::Array refuels;
    std::array<int, 3> score(const Game &g) const {
        int fresh = 0;
        for (const auto &t : global_types)
            if (!g.global_types.count(t))
                ++fresh;
        return {fresh, int(day_types.size()), servings};
    }

    std::tuple<int, int, double> strategic_score(const Game &g) const {
        int fresh = 0;
        for (const auto &t : global_types)
            if (!g.global_types.count(t))
                ++fresh;
        if (g.day == g.days)
            return {fresh, int(day_types.size()), servings};

        int safe_reserve =
            std::min(g.capacity, std::max(60, int(g.steps * 0.75)));
        double fuel_val = 0.0;
        for (const auto &a : agents) {
            if (!a.patrol)
                continue;
            int core_fuel = std::min(a.fuel, safe_reserve);
            int extra_fuel = std::max(0, a.fuel - safe_reserve);
            fuel_val += core_fuel * 42.0 + extra_fuel * 6.0;
            if (a.fuel < 40)
                fuel_val -= (40 - a.fuel) * 140.0;
            if (a.fuel < 15)
                fuel_val -= (15 - a.fuel) * 320.0;
        }
        double road_pen = 0.0;
        for (const auto &a : agents)
            if (g.terrain[a.position] == "road")
                road_pen += 8000.0;

        double spread_pen = 0.0;
        for (const auto &s : g.spots) {
            int best_d = INF;
            for (const auto &a : agents)
                if (a.patrol)
                    best_d = std::min(
                        best_d, hex_distance(g.width, a.position, s.cell));
            if (best_d < INF)
                spread_pen += best_d * 20.0;
        }

        double traffic_pen =
            double(road_steps) * 18.0 + double(road_hot_cells) * 180.0;

        return {fresh, 0, double(day_types.size()) * 32000.0 +
                              double(servings) * 220.0 + fuel_val - road_pen -
                              spread_pen - traffic_pen};
    }
};
inline Result simulate(const Game &g, const Grid &grid,
                       const Actions &actions) {
    if (actions.size() != g.agents.size())
        throw InvalidActions("Action count mismatch");
    std::vector<Timeline> lines;
    std::vector<int> fuel;
    for (size_t i = 0; i < g.agents.size(); ++i) {
        const auto &a = g.agents[i];
        int pos = a.position, t = 0;
        Timeline line;
        line.positions.push_back(pos);
        line.departures.assign(g.steps + 1, 0);
        line.arrivals.assign(g.steps + 1, -1);
        if (a.patrol)
            line.arrivals[0] = pos;
        for (auto command : actions[i]) {
            if (command.move) {
                int target = command.value, duration = grid.times[pos];
                if (std::find(grid.neighbors[pos].begin(),
                              grid.neighbors[pos].end(),
                              target) == grid.neighbors[pos].end() ||
                    duration > g.steps - t)
                    throw InvalidActions("Illegal move or day overrun");
                line.departures[t] = a.patrol ? grid.fuels[pos] : 0;
                for (int k = 1; k < duration; ++k)
                    line.positions.push_back(pos);
                t += duration;
                pos = target;
                line.positions.push_back(pos);
                line.arrivals[t] = pos;
            } else {
                if (command.value <= 0 || command.value > g.steps - t)
                    throw InvalidActions("Invalid wait");
                line.positions.insert(line.positions.end(), command.value, pos);
                t += command.value;
            }
        }
        line.positions.resize(g.steps + 1, pos);
        lines.push_back(std::move(line));
        fuel.push_back(a.patrol ? a.fuel : -1);
    }
    std::vector<int> stock;
    for (const auto &s : g.spots)
        stock.push_back(s.stock);
    std::vector<std::set<int>> visited(g.agents.size());
    std::vector<int> in_flight_cost(g.agents.size(), 0);
    Result result;
    result.global_types = g.global_types;
    result.day_types = g.day_types;
    result.fuel_spent.resize(g.agents.size());
    result.fuel_received.resize(g.agents.size());
    for (int t = 0; t <= g.steps; ++t) {
        for (size_t i = 0; i < g.agents.size(); ++i) {
            if (!g.agents[i].patrol)
                continue;
            int cell = lines[i].arrivals[t];
            if (cell < 0)
                continue;
            int s = g.spot_at[cell];
            if (s < 0 || !visited[i].insert(cell).second)
                continue;
            if (stock[s] > 0) {
                --stock[s];
                ++result.servings;
                result.global_types.insert(g.spots[s].chain);
                result.day_types.insert(g.spots[s].chain);
            }
        }
        if (t == g.steps)
            break;
        for (size_t i = 0; i < g.agents.size(); ++i) {
            int cost = lines[i].departures[t];
            if (cost) {
                if (fuel[i] < cost)
                    throw InvalidActions("Insufficient fuel");
                fuel[i] -= cost;
                result.fuel_spent[i] += cost;
                in_flight_cost[i] = cost;
            }
            if (lines[i].arrivals[t + 1] >= 0)
                in_flight_cost[i] = 0;
        }
        // Check co-location after this step's arrivals. A move that is still
        // in progress keeps its fuel committed when the tank is refilled.
        for (size_t i = 0; i < g.agents.size(); ++i) {
            if (!g.agents[i].patrol)
                continue;
            int cell = lines[i].positions[t + 1];
            int fill_level = g.capacity - in_flight_cost[i];
            for (size_t j = 0; j < g.agents.size(); ++j) {
                if (g.agents[j].patrol || lines[j].positions[t + 1] != cell)
                    continue;
                if (fuel[i] < fill_level) {
                    result.fuel_received[i] += fill_level - fuel[i];
                    fuel[i] = fill_level;
                    result.refuels.emplace_back(
                        Json::Array{t + 1, g.agents[i].id, g.agents[j].id, cell});
                }
                break;
            }
        }
    }
    result.agents = g.agents;
    for (size_t i = 0; i < g.agents.size(); ++i) {
        result.agents[i].position = lines[i].positions.back();
        result.agents[i].fuel = fuel[i];
    }

    result.road_stay.resize(g.terrain.size());
    for (size_t i = 0; i < g.agents.size(); ++i) {
        for (int t = 0; t < g.steps; ++t) {
            int cell = lines[i].positions[t];
            if (g.terrain[cell] == "road")
                ++result.road_stay[cell];
        }
    }
    for (int stay : result.road_stay) {
        if (stay > 0) {
            result.road_steps += stay;
            if (stay >= 2)
                ++result.road_hot_cells;
        }
    }

    return result;
}

inline std::optional<Result> simulate_layout(const Game &game, const Grid &grid,
                                             const Actions &actions) {
    try {
        return simulate(game, grid, actions);
    } catch (const InvalidActions &) {
        return std::nullopt;
    }
}

inline int road_status(const Game &game, long long total_stay) {
    if (total_stay >= 1LL * game.jam_threshold * game.teams)
        return 2;
    return total_stay >= 1LL * game.busy_threshold * game.teams ? 1 : 0;
}

// Estimate the previous day's contribution, in unnormalized agent-steps.
// Day 2 observes a single prior day. On later days the observation combines
// two days, and we attribute half the unaccounted volume to the newer day.
inline long long forecast_road_carry(const Game &game, int cell) {
    if (game.day == 1 || game.busy_threshold < 0)
        return 0;
    const bool known_recent = !game.road_history[0].empty();
    const int recent = known_recent ? game.road_history[0][cell] : 0;
    if (known_recent && game.teams == 1)
        return recent;
    const int older = game.road_history[1].empty() ? 0 : game.road_history[1][cell];
    const auto &status = game.roads.at(cell);
    const long long lower_bound = status == "jam" ? game.jam_threshold :
                                  status == "congested" ? game.busy_threshold : 0;
    const long long unobserved = std::max(0LL, lower_bound * game.teams - recent - older);
    return recent + (game.teams == 1 || game.day == 2 ? unobserved : (unobserved + 1) / 2);
}

inline Game successor_state(const Game &current, const Result &result) {
    Game next = current;
    next.agents = result.agents;
    next.global_types = result.global_types;
    next.day_types.clear();
    ++next.day;
    if (!next.day_steps.empty())
        next.steps = next.day_steps.at(next.day - 1);
    next.road_history = {result.road_stay, current.road_history[0]};
    next.opponents = {};
    next.previous_opponents = {};
    next.previous_roads.clear();
    next.scenario_previous_fresh.clear();
    return next;
}

inline Game advance_day_baseline(const Game &current, const Result &result) {
    auto next = successor_state(current, result);
    for (size_t cell = 0; cell < current.terrain.size(); ++cell) {
        if (current.terrain[cell] != "road")
            continue;
        auto &status = next.roads[int(cell)];
        if (status.empty() || current.day == 1)
            status = "smooth";
        if (current.busy_threshold < 0)
            continue;
        static constexpr const char *conditions[] = {"smooth", "congested", "jam"};
        const long long volume = forecast_road_carry(current, int(cell)) + result.road_stay[cell];
        status = conditions[road_status(current, volume)];
    }
    return next;
}

inline Json report(const Game &g, const Result &r, int tried, double elapsed) {
    auto score = r.score(g);
    Json::Array agents;
    for (const auto &a : r.agents)
        agents.emplace_back(
            Json::Object{{"id", a.id},
                         {"role", a.patrol ? "patrol" : "refuel"},
                         {"position", a.position},
                         {"fuel", a.fuel}});
    Json::Object road_stay, fuel_spent, fuel_received;
    for (size_t i = 0; i < r.road_stay.size(); ++i)
        if (r.road_stay[i] > 0)
            road_stay[std::to_string(i)] = r.road_stay[i];
    for (size_t i = 0; i < g.agents.size(); ++i) {
        if (!g.agents[i].patrol)
            continue;
        fuel_spent[g.agents[i].id] = r.fuel_spent[i];
        fuel_received[g.agents[i].id] = double(r.fuel_received[i]);
    }
    return Json::Object{{"day", g.day},
                        {"score", Json::Object{{"new_match_types", score[0]},
                                               {"day_types", score[1]},
                                               {"servings", score[2]}}},
                        {"match_types_after_day", strings(r.global_types)},
                        {"day_types", strings(r.day_types)},
                        {"end_agents", agents},
                        {"road_stay", road_stay},
                        {"fuel_spent", fuel_spent},
                        {"fuel_received", fuel_received},
                        {"refuels", r.refuels},
                        {"candidate_layouts_checked", tried},
                        {"optimizer_seconds", elapsed},
                        {"valid_locally", true},
                        {"validated_by", "cpp"},
                        {"solver", "cpp"}};
}
inline Actions parse_actions(const Game &g, const Json &j) {
    if (j.object().size() != g.agents.size())
        throw std::runtime_error("Action agent count mismatch");
    Actions actions;
    for (const auto &a : g.agents) {
        std::vector<Command> row;
        for (const auto &c : j.at(a.id).array()) {
            auto type = c.at("type").str();
            if (type == "move")
                row.push_back({true, c.at("to").integer()});
            else if (type == "wait")
                row.push_back({false, c.at("steps").integer()});
            else
                throw std::runtime_error("Unknown command type");
        }
        actions.push_back(std::move(row));
    }
    return actions;
}
inline Json serialize_actions(const Game &g, const Actions &actions) {
    Json::Object out;
    for (size_t i = 0; i < g.agents.size(); ++i) {
        Json::Array row;
        int pending_wait = 0;
        auto flush_wait = [&]() {
            if (pending_wait > 0) {
                row.emplace_back(
                    Json::Object{{"type", "wait"}, {"steps", pending_wait}});
                pending_wait = 0;
            }
        };
        for (auto c : actions[i]) {
            if (c.move) {
                flush_wait();
                row.emplace_back(
                    Json::Object{{"type", "move"}, {"to", c.value}});
            } else {
                if (c.value <= 0)
                    throw std::runtime_error("Invalid wait while serializing");
                pending_wait += c.value;
            }
        }
        flush_wait();
        out[g.agents[i].id] = row;
    }
    return out;
}

inline int direction_destination(const Game &g, int cell, int direction) {
    if (cell < 0 || cell >= g.width * g.height || direction < 0 ||
        direction > 5)
        throw std::runtime_error("Invalid official direction");
    static constexpr int even[6][2] = {{-1, 0}, {-1, 1}, {0, 1},
                                       {1, 1},  {1, 0},  {0, -1}};
    static constexpr int odd[6][2] = {{-1, -1}, {-1, 0}, {0, 1},
                                      {1, 0},   {1, -1}, {0, -1}};
    int row = cell / g.width, col = cell % g.width;
    const auto &offset = (row % 2 == 0 ? even : odd)[direction];
    row += offset[0];
    col += offset[1];
    if (row < 0 || row >= g.height || col < 0 || col >= g.width)
        throw std::runtime_error("Official direction leaves the map");
    return row * g.width + col;
}

inline int direction_code(const Game &g, int from, int to) {
    for (int direction = 0; direction < 6; ++direction)
        try {
            if (direction_destination(g, from, direction) == to)
                return direction;
        } catch (const std::runtime_error &) {
        }
    throw std::runtime_error("Cannot encode non-adjacent official move");
}

inline Json serialize_official_actions(const Game &g, const Grid &grid,
                                       const Actions &actions) {
    if (actions.size() != g.agents.size())
        throw std::runtime_error("Action count mismatch");
    Json::Array matrix;
    for (size_t i = 0; i < g.agents.size(); ++i) {
        int cell = g.agents[i].position, elapsed = 0;
        Json::Array row;
        for (auto command : actions[i]) {
            if (command.move) {
                row.emplace_back(direction_code(g, cell, command.value));
                elapsed += grid.times[cell];
                cell = command.value;
            } else {
                if (command.value <= 0)
                    throw std::runtime_error("Invalid wait");
                elapsed += command.value;
                if (!row.empty() && row.back().integer() < 0) {
                    int combined = row.back().integer() - command.value;
                    row.back() = Json(combined);
                } else
                    row.emplace_back(-command.value);
            }
        }
        if (elapsed > g.steps)
            throw std::runtime_error("Official actions exceed the day");
        if (elapsed < g.steps) {
            int wait = g.steps - elapsed;
            if (!row.empty() && row.back().integer() < 0)
                row.back() = Json(row.back().integer() - wait);
            else
                row.emplace_back(-wait);
        }
        matrix.emplace_back(std::move(row));
    }
    return matrix;
}

inline Actions parse_official_actions(const Game &g, const Grid &grid,
                                      const Json &matrix) {
    if (matrix.array().size() != g.agents.size())
        throw std::runtime_error("Official action agent count mismatch");
    Actions actions;
    for (size_t i = 0; i < g.agents.size(); ++i) {
        int cell = g.agents[i].position, elapsed = 0;
        std::vector<Command> row;
        for (const auto &item : matrix.array()[i].array()) {
            int value = item.integer();
            if (value < 0) {
                if (value < -g.steps)
                    throw std::runtime_error("Official wait exceeds the day");
                row.push_back({false, -value});
                elapsed -= value;
            } else {
                int target = direction_destination(g, cell, value);
                row.push_back({true, target});
                elapsed += grid.times[cell];
                cell = target;
            }
            if (elapsed > g.steps)
                throw std::runtime_error("Official actions exceed the day");
        }
        if (elapsed != g.steps)
            throw std::runtime_error(
                "Official actions must use exactly all steps");
        actions.push_back(std::move(row));
    }
    return actions;
}
} // namespace hexudon
