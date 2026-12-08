#pragma once
#include "json.hpp"
#include <algorithm>
#include <array>
#include <chrono>
#include <memory>
#include <set>

namespace hexudon {
using Clock = std::chrono::steady_clock;
using Deadline = Clock::time_point;
inline bool expired(Deadline end) { return Clock::now() >= end; }
struct Spot {
    int cell;
    std::string chain;
    int stock;
};
struct Agent {
    std::string id;
    int position, fuel;
    bool patrol;
};
struct Command {
    bool move;
    int value;
}; // destination or wait duration
using Actions = std::vector<std::vector<Command>>; // original agent order
struct OpponentAgent {
    int slot, position;
    bool patrol;
};
struct OpponentObservation {
    using Rosters = std::map<int, std::vector<OpponentAgent>>;
    std::shared_ptr<const Rosters> roster;
    std::string status = "missing";

    const Rosters &teams() const {
        static const Rosters empty;
        return roster ? *roster : empty;
    }
};
struct TrafficPrediction;
struct Game {
    int width, height, capacity, steps, day, days;
    std::vector<std::string> terrain;
    std::vector<Spot> spots;
    std::vector<Agent> agents;
    std::map<int, std::string> roads;
    std::vector<int> day_steps;
    int teams = 1, busy_threshold = -1, jam_threshold = -1;
    // Own-team road occupancy, newest day first. An empty entry is unknown.
    std::array<std::vector<int>, 2> road_history;
    OpponentObservation opponents, previous_opponents;
    std::map<int, std::string> previous_roads;
    std::shared_ptr<const TrafficPrediction> prediction;
    // Scenario-only corrections to predicted (not observed) prior opponent stay.
    std::map<int, long long> scenario_previous_fresh;
    std::set<std::string> global_types, day_types;
    std::vector<int> spot_at;
};

inline const Json &optional_field(const Json &json, const char *key) {
    static const Json missing;
    const auto *object = std::get_if<Json::Object>(&json.value);
    if (!object)
        return missing;
    auto found = object->find(key);
    return found == object->end() ? missing : found->second;
}

inline int optional_integer(const Json &value, int fallback = -1) {
    const auto *number = std::get_if<double>(&value.value);
    if (!number || !std::isfinite(*number) || *number < 0 ||
        *number > 2147483647.0 || *number != std::floor(*number))
        return fallback;
    return int(*number);
}

inline OpponentObservation parse_opponents(const Json &json, const Game &game, bool present) {
    OpponentObservation observation;
    if (!present)
        return observation;
    const auto *rows = std::get_if<Json::Array>(&json.value);
    if (!rows || rows->size() >= size_t(game.teams)) {
        observation.status = "invalid_roster";
        return observation;
    }
    if (rows->empty()) {
        observation.status = "empty";
        return observation;
    }
    constexpr size_t roster_limit = 256;
    const size_t count = std::min(rows->size(), roster_limit);
    bool malformed = false, complete = count == size_t(game.teams - 1);
    auto parsed = std::make_shared<OpponentObservation::Rosters>();
    std::set<int> seen;
    for (size_t row_index = 0; row_index < count; ++row_index) {
        const auto &row = (*rows)[row_index];
        const int id = optional_integer(optional_field(row, "id"));
        const auto *agents = std::get_if<Json::Array>(&optional_field(row, "agents").value);
        if (id < 0 || !agents || agents->size() > game.agents.size() || !seen.insert(id).second) {
            malformed = true;
            continue;
        }
        std::vector<OpponentAgent> accepted;
        for (size_t i = 0; i < agents->size(); ++i) {
            const auto &item = (*agents)[i];
            int cell = optional_integer(optional_field(item, "pos"));
            const int kind = optional_integer(optional_field(item, "kind"));
            if (cell < 0 || cell >= int(game.terrain.size()) || game.terrain[cell] == "pond" ||
                (kind != 0 && kind != 1)) {
                malformed = true;
                continue;
            }
            accepted.push_back({int(i), cell, kind == 0});
        }
        complete &= accepted.size() == game.agents.size();
        if (!accepted.empty())
            parsed->emplace(id, std::move(accepted));
    }
    observation.roster = std::move(parsed);
    observation.status = malformed ? "invalid_entries" : complete ? "full" : "partial";
    return observation;
}

inline void parse_observation_history(const Json &json, Game &game) {
    const auto &past_opponents = optional_field(json, "opponent_history");
    if (game.day > 1 && optional_integer(optional_field(past_opponents, "day")) == game.day - 1)
        game.previous_opponents = parse_opponents(optional_field(past_opponents, "others"), game, true);
    else if (json.contains("opponent_history"))
        game.previous_opponents.status = "invalid_history_day";

    const auto &past_roads = optional_field(json, "road_observation_history");
    if (game.day <= 2 || optional_integer(optional_field(past_roads, "day")) != game.day - 1)
        return; // Day 1 smoothness describes no occupancy window.
    const auto *roads = std::get_if<Json::Object>(&optional_field(past_roads, "conditions").value);
    if (!roads || roads->size() > game.terrain.size())
        return;
    for (size_t cell = 0; cell < game.terrain.size(); ++cell) {
        if (game.terrain[cell] != "road")
            continue;
        const auto found = roads->find(std::to_string(cell));
        if (found == roads->end())
            continue;
        const auto *name = std::get_if<std::string>(&found->second.value);
        if (name && (*name == "smooth" || *name == "congested" || *name == "jam"))
            game.previous_roads.emplace(int(cell), *name);
    }
}

inline Game parse_game(const Json &j, bool selecting_roles = false) {
    Game g;
    g.width = j.at("width").integer();
    g.height = j.at("height").integer();
    g.capacity = j.at("fuel_capacity").integer();
    g.steps = j.at("steps").integer();
    g.day = j.at("day").integer();
    g.days = j.at("days").integer();
    if (g.width < 8 || g.width > 32 || g.height < 8 || g.height > 32 ||
        g.capacity < 0 || g.steps < 1 || g.day < 1 || g.day > g.days)
        throw std::runtime_error("Invalid game dimensions/resources");
    for (const auto &t : j.at("terrain").array()) {
        auto s = t.str();
        if (s != "plain" && s != "road" && s != "mountain" && s != "pond")
            throw std::runtime_error("Unknown terrain");
        g.terrain.push_back(s);
    }
    int n = g.width * g.height;
    if (int(g.terrain.size()) != n)
        throw std::runtime_error("Invalid terrain size");
    g.spot_at.assign(n, -1);
    for (const auto &s : j.at("spots").array()) {
        Spot spot{s.at("cell").integer(), s.at("chain").str(),
                  s.at("stock").integer()};
        if (spot.cell < 0 || spot.cell >= n ||
            g.terrain[spot.cell] != "plain" || spot.stock < 1 ||
            g.spot_at[spot.cell] >= 0)
            throw std::runtime_error("Invalid spot");
        g.spot_at[spot.cell] = int(g.spots.size());
        g.spots.push_back(spot);
    }
    std::set<std::string> ids;
    for (const auto &a : j.at("agents").array()) {
        auto role = a.at("role").str();
        if (role != "patrol" && role != "refuel" &&
            !(selecting_roles && role == "unknown"))
            throw std::runtime_error("Agent roles must be selected first");
        Agent agent{a.at("id").str(), a.at("position").integer(),
                    a.at("fuel").integer(), role == "patrol"};
        if (!ids.insert(agent.id).second || agent.position < 0 ||
            agent.position >= n || g.terrain[agent.position] == "pond" ||
            (agent.patrol && (agent.fuel < 0 || agent.fuel > g.capacity)))
            throw std::runtime_error("Invalid agent");
        g.agents.push_back(agent);
    }
    const Json empty_object = Json::Object{}, empty_array = Json::Array{};
    if (j.contains("day_steps")) {
        for (const auto &entry : j.at("day_steps").array()) {
            int steps = entry.integer();
            if (steps < 1)
                throw std::runtime_error("Invalid daily step budget");
            g.day_steps.push_back(steps);
        }
        if (int(g.day_steps.size()) != g.days || g.day_steps[g.day - 1] != g.steps)
            throw std::runtime_error("Daily step schedule does not match the current day");
    }
    if (j.contains("traffic_thresholds")) {
        const auto &traffic = j.at("traffic_thresholds");
        g.teams = traffic.at("teams").integer();
        g.busy_threshold = traffic.at("busy").integer();
        g.jam_threshold = traffic.at("jam").integer();
        if (g.teams < 1 || g.busy_threshold < 0 || g.jam_threshold < g.busy_threshold)
            throw std::runtime_error("Invalid road traffic thresholds");
    }
    if (j.contains("road_history")) {
        const auto &history = j.at("road_history").array();
        if (history.size() > size_t(std::min(2, g.day - 1)))
            throw std::runtime_error("Invalid number of road history days");
        for (size_t i = 0; i < history.size(); ++i) {
            if (std::holds_alternative<std::nullptr_t>(history[i].value))
                continue;
            auto &volume = g.road_history[i];
            volume.assign(n, 0);
            for (const auto &[key, value] : history[i].object()) {
                size_t used;
                int cell = std::stoi(key, &used);
                int steps = value.integer();
                if (used != key.size() || cell < 0 || cell >= n ||
                    g.terrain[cell] != "road" || steps < 0)
                    throw std::runtime_error("Invalid road occupancy");
                volume[cell] = steps;
            }
        }
    }
    for (const auto &[key, value] :
         (j.contains("road_conditions") ? j.at("road_conditions") : empty_object).object()) {
        size_t used;
        int cell = std::stoi(key, &used);
        auto s = value.str();
        if (used != key.size() || cell < 0 || cell >= n ||
            g.terrain[cell] != "road" ||
            (s != "smooth" && s != "congested" && s != "jam"))
            throw std::runtime_error("Invalid traffic");
        g.roads[cell] = s;
    }
    for (const auto &x : (j.contains("seen_global") ? j.at("seen_global") : empty_array).array())
        g.global_types.insert(x.str());
    for (const auto &x : (j.contains("collected_day_types") ? j.at("collected_day_types") : empty_array).array())
        g.day_types.insert(x.str());
    g.opponents = parse_opponents(optional_field(j, "others"), g, j.contains("others"));
    parse_observation_history(j, g);
    return g;
}
inline int hex_distance(int w, int a, int b) {
    int ar = a / w, br = b / w, aq = a % w - (ar + (ar & 1)) / 2,
        bq = b % w - (br + (br & 1)) / 2;
    return std::max(
        {std::abs(aq - bq), std::abs(ar - br), std::abs(aq + ar - bq - br)});
}
inline Json strings(const std::set<std::string> &xs) {
    Json::Array out;
    for (const auto &s : xs)
        out.emplace_back(s);
    return out;
}
} // namespace hexudon
