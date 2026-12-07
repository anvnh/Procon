#pragma once
#include "traffic_paths.hpp"

namespace hexudon {

// A bounded resource-constrained subset search for one patrol. The surrounding
// team solution decides which original brands are mandatory and which missing
// brand to attempt. Other patrols and the tanker retain their real trajectories.
inline std::vector<RouteActions> reconstruct_tour(const Game &game, const Grid &grid,
    const TankSchedule &tanker, size_t agent, const std::vector<int> &mandatory,
    const PatrolRoute &previous, AlternativePaths &paths, Deadline end, TrafficSearchStats &stats) {
    if (mandatory.empty() || mandatory.size() > 12 || expired(end))
        return {};
    const unsigned required = (1U << mandatory.size()) - 1U;
    std::vector<int> stops = mandatory;
    for (auto refuel : previous.refuels) {
        if (stops.size() >= mandatory.size() + 2)
            break;
        if (refuel.after - refuel.before >= 8 &&
            std::find(stops.begin() + mandatory.size(), stops.end(), refuel.cell) == stops.end())
            stops.push_back(refuel.cell);
    }
    std::array<unsigned, 1024> spot_mask{};
    for (size_t i = 0; i < mandatory.size(); ++i)
        spot_mask[mandatory[i]] |= 1U << i;

    struct Label {
        PatrolClock clock;
        unsigned mask;
        int parent;
        const Alternative *path;
        int wait;
    };
    const auto &start = game.agents[agent];
    std::vector<Label> labels{{{start.position, start.fuel, 0},
                               spot_mask[start.position], -1, nullptr, 0}};
    std::vector<size_t> frontier{0}, complete;
    const size_t width = 112;

    auto promising = [&](size_t a, size_t b) {
        const auto &l = labels[a];
        const auto &r = labels[b];
        return std::make_tuple(std::bitset<16>(l.mask & required).count(),
                               -l.clock.time + l.clock.fuel / 3, l.clock.fuel) >
               std::make_tuple(std::bitset<16>(r.mask & required).count(),
                               -r.clock.time + r.clock.fuel / 3, r.clock.fuel);
    };

    for (size_t level = 0; level < stops.size() && !frontier.empty() && !expired(end); ++level) {
        std::vector<size_t> next;
        std::unordered_map<unsigned, std::array<size_t, 3>> states;
        for (auto index : frontier) {
            if (expired(end))
                break;
            const auto current = labels[index];
            for (size_t i = 0; i < stops.size() && !expired(end); ++i) {
                const unsigned bit = 1U << i;
                if (current.mask & bit)
                    continue;
                const int destination = stops[i];
                const auto &legs = paths.get(current.clock.position, destination, end);
                for (const auto &leg : legs) {
                    if (current.clock.time + leg.time > game.steps)
                        continue;
                    auto clock = current.clock;
                    unsigned mask = current.mask | bit;
                    for (int cell : leg.nodes) {
                        if (clock.fuel < grid.fuels[clock.position])
                            break;
                        move_patrol(clock, cell, game, grid, tanker);
                        mask |= spot_mask[cell];
                    }
                    if (clock.position != destination || clock.time != current.clock.time + leg.time)
                        continue;
                    const int arrival = clock.time;
                    if (i >= mandatory.size() && clock.fuel < game.capacity) {
                        const int meet = tanker.meeting_after(destination, clock.time + 1);
                        if (meet > game.steps)
                            continue;
                        wait_patrol(clock, meet, game, tanker);
                    }
                    ++stats.tour_labels;
                    // Keep a fast label, a fuel-rich label, and a compromise.
                    // Arrival-dependent refueling prevents full time/fuel
                    // dominance unless equivalent waiting is considered.
                    auto insert = labels.size();
                    labels.push_back({clock, mask, int(index), &leg, clock.time - arrival});
                    if ((mask & required) == required) {
                        complete.push_back(insert);
                        continue;
                    }
                    auto [state, added] = states.try_emplace((mask << 10) | unsigned(destination),
                                                            std::array<size_t, 3>{insert, insert, insert});
                    if (added)
                        continue;
                    auto &best = state->second;
                    if (std::make_pair(clock.time, -clock.fuel) <
                        std::make_pair(labels[best[0]].clock.time, -labels[best[0]].clock.fuel))
                        best[0] = insert;
                    if (std::make_pair(clock.fuel, -clock.time) >
                        std::make_pair(labels[best[1]].clock.fuel, -labels[best[1]].clock.time))
                        best[1] = insert;
                    if (promising(insert, best[2]))
                        best[2] = insert;
                }
            }
        }
        for (const auto &[key, ids] : states) {
            (void)key;
            next.insert(next.end(), ids.begin(), ids.end());
        }
        // Sort by label index first to make tie ordering independent of the
        // hash table's iteration order.
        std::sort(next.begin(), next.end());
        next.erase(std::unique(next.begin(), next.end()), next.end());
        if (next.size() > width) {
            std::partial_sort(next.begin(), next.begin() + width, next.end(), promising);
            next.resize(width);
        }
        frontier = std::move(next);
    }

    std::stable_sort(complete.begin(), complete.end(), promising);
    std::vector<RouteActions> routes;
    std::set<std::pair<int, int>> endpoints;
    for (size_t index : complete) {
        const auto &last = labels[index].clock;
        if (!endpoints.emplace(last.position, last.fuel / 5).second)
            continue;
        std::vector<Label> segments;
        for (int i = int(index); labels[i].parent >= 0; i = labels[i].parent)
            segments.push_back(labels[i]);
        RouteActions commands;
        for (auto it = segments.rbegin(); it != segments.rend(); ++it) {
            for (int cell : it->path->nodes)
                commands.push_back({true, cell});
            if (it->wait)
                commands.push_back({false, it->wait});
        }
        routes.push_back(commands);
        if (last.position != previous.position) {
            const auto &finish = paths.get(last.position, previous.position, end);
            for (const auto &leg : finish) {
                if (last.time + leg.time > game.steps || leg.fuel > last.fuel)
                    continue;
                for (int cell : leg.nodes)
                    commands.push_back({true, cell});
                routes.push_back(std::move(commands));
                break;
            }
        }
        if (routes.size() >= 8 || expired(end))
            break;
    }
    return routes;
}
} // namespace hexudon
