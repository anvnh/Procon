#pragma once
#include "json.hpp"
#include <algorithm>
#include <array>
#include <chrono>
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
    std::set<std::string> global_types, day_types;
    std::vector<int> spot_at;
};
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
