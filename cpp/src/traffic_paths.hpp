#pragma once
#include "alns_routes.hpp"
#include <unordered_map>

namespace hexudon {

enum class CongestionModel { none, linear, threshold, corridor };

struct TrafficOptions {
    bool enabled = false;
    bool recovery = true;
    bool reroute = true;
    bool alns = true;
    bool long_forecast = true;
    bool preposition = false;
    bool rebuild = false;
    bool joint_rebuild = false;
    bool refine_successor = false;
    bool focused_restarts = false;
    bool require_daily_gain = false;
    int front = 5;
    int coefficient = 3;
    int beam = 6;
    CongestionModel model = CongestionModel::corridor;
};

using Occupancy = std::vector<std::pair<int, int>>;

inline Occupancy route_occupancy(const Game &game, const Grid &grid, size_t agent,
                                 const RouteActions &actions) {
    std::array<int, 1024> stay{};
    int cell = game.agents[agent].position, time = 0;
    for (auto action : actions) {
        int duration = action.move ? grid.times[cell] : action.value;
        if (game.terrain[cell] == "road")
            stay[cell] += duration;
        time += duration;
        if (action.move)
            cell = action.value;
    }
    if (game.terrain[cell] == "road")
        stay[cell] += game.steps - time;
    Occupancy used;
    for (size_t i = 0; i < game.terrain.size(); ++i)
        if (stay[i])
            used.emplace_back(int(i), stay[i]);
    return used;
}

inline PathMode mode_for(int kind) {
    constexpr std::array modes{PathMode::fastest, PathMode::economical,
                               PathMode::balanced, PathMode::quiet};
    return modes[kind];
}

// A search-local demand estimate. The exact simulator decides whether its
// proposed reroutes actually help. Every weight is zero on the final day.
struct RoadGuide {
    const Game &game;
    const TrafficOptions &options;
    std::vector<int> weights, prior, warm, demand;
    int next_weight = 0, second_weight = 0;

    RoadGuide(const Game &game, const Grid &grid, const Result &seed,
              const TrafficOptions &options, Deadline end)
        : game(game), options(options), weights(game.terrain.size()),
          prior(game.terrain.size()), warm(seed.road_stay), demand(game.terrain.size(), 1) {
        if (game.day == game.days || options.model == CongestionModel::none)
            return;
        auto budget = [&](int offset) {
            if (game.day + offset > game.days)
                return 0;
            int steps = game.day_steps.empty() ? game.steps : game.day_steps[game.day - 1 + offset];
            return steps < game.steps * 0.8 ? 5 : 3;
        };
        next_weight = budget(1);
        second_weight = budget(2) * 2 / 3;
        if (!game.road_history[0].empty())
            prior = game.road_history[0];
        else if (game.day > 1)
            for (auto &[cell, status] : game.roads)
                prior[cell] = status == "jam" ? std::max(0, game.jam_threshold) :
                              status == "congested" ? std::max(0, game.busy_threshold) : 0;
        if (options.model == CongestionModel::corridor) {
            PathCache paths(grid);
            std::vector<int> cells;
            for (const auto &spot : game.spots)
                cells.push_back(spot.cell);
            // Sample short connecting legs rather than assuming traffic on
            // isolated roads is as expensive as traffic near future routes.
            auto add_demand = [&](int source) {
                std::vector<std::pair<int, int>> targets;
                for (int target : cells)
                    if (source != target)
                        targets.emplace_back(hex_distance(game.width, source, target), target);
                const auto count = std::min<size_t>(targets.size(), 3);
                std::partial_sort(targets.begin(), targets.begin() + count, targets.end());
                std::vector<int> nodes;
                for (size_t i = 0; i < count; ++i) {
                    paths.path(source, targets[i].second, PathMode::balanced, nodes);
                    for (int cell : nodes)
                        if (game.terrain[cell] == "road")
                            demand[cell] += 2;
                }
            };
            for (int cell : cells) {
                if (expired(end))
                    break;
                add_demand(cell);
            }
            for (const auto &agent : seed.agents)
                if (!expired(end))
                    add_demand(agent.position);
        }
        for (size_t cell = 0; cell < weights.size(); ++cell) {
            if (game.terrain[cell] != "road")
                continue;
            const int duration = grid.times[cell];
            const int other_use = warm[cell] / std::max<int>(2, game.agents.size());
            const int delta = impact(int(cell), other_use + duration) - impact(int(cell), other_use);
            weights[cell] = std::min(36, options.coefficient * delta / 5);
        }
    }

    int time_for(long long volume) const {
        if (game.jam_threshold < 0)
            return 1;
        if (volume >= 1LL * game.jam_threshold * game.teams)
            return 4;
        return volume >= 1LL * game.busy_threshold * game.teams ? 2 : 1;
    }

    int impact(int cell, int stay) const {
        if (options.model == CongestionModel::none || next_weight == 0)
            return 0;
        if (options.model == CongestionModel::linear || game.jam_threshold < 0)
            return stay * (next_weight + second_weight);
        const int next = time_for(1LL * prior[cell] + stay) - time_for(prior[cell]);
        const int later = time_for(stay) - time_for(0);
        return std::min(demand[cell], 8) * (next_weight * next + second_weight * later);
    }

    int cost(const std::vector<int> &volume) const {
        int total = 0;
        for (size_t cell = 0; cell < volume.size(); ++cell)
            if (volume[cell])
                total += impact(int(cell), volume[cell]);
        return total;
    }
};

struct Alternative {
    std::vector<int> nodes;
    Occupancy roads;
    BoardMask spots;
    int time = 0, fuel = 0, congestion = 0;
    bool tanker_contact = false;
};

struct TrafficSearchStats {
    long long cache_calls = 0, cache_hits = 0, alternatives = 0, dominated = 0, capped = 0;
    long long windows = 0, tested = 0, feasible = 0, final_checks = 0, forecast_reject = 0;
    int recovered = 0, reroutes = 0, alns_iterations = 0;
    int focused_layouts = 0, joint_trials = 0;
    long long tour_labels = 0;
    double route_seconds = 0, forecast_seconds = 0, validation_seconds = 0, serialization_seconds = 0;
};

class AlternativePaths {
    const Game &game;
    const Grid &grid;
    const RoadGuide &guide;
    const TrafficOptions &options;
    TrafficSearchStats &stats;
    BoardMask tanker_cells;
    std::unordered_map<int, std::vector<Alternative>> cache;

    Alternative annotate(int origin, std::vector<int> nodes) const {
        Alternative route;
        route.nodes = std::move(nodes);
        int cell = origin;
        for (int next : route.nodes) {
            route.time += grid.times[cell];
            route.fuel += grid.fuels[cell];
            route.tanker_contact |= tanker_cells[cell] || tanker_cells[next];
            if (game.terrain[cell] == "road") {
                route.roads.emplace_back(cell, grid.times[cell]);
                route.congestion += guide.weights[cell];
            }
            if (game.spot_at[next] >= 0)
                route.spots.set(game.spot_at[next]);
            cell = next;
        }
        std::sort(route.roads.begin(), route.roads.end());
        return route;
    }

    // Equal transit time keeps the suffix synchronized. Different routes
    // through potential tanker contacts can have different fuel feasibility.
    static bool dominates(const Alternative &a, const Alternative &b) {
        return a.time == b.time && a.fuel <= b.fuel && !a.tanker_contact && !b.tanker_contact &&
               (b.spots & ~a.spots).none() &&
               std::includes(b.roads.begin(), b.roads.end(), a.roads.begin(), a.roads.end());
    }

public:
    PathCache trees;

    AlternativePaths(const Game &game, const Grid &grid, const RoadGuide &guide,
                     const TankSchedule &tanker, const TrafficOptions &options, TrafficSearchStats &stats)
        : game(game), grid(grid), guide(guide), options(options), stats(stats), trees(grid, &guide.weights) {
        for (auto &cells : tanker.contacts)
            tanker_cells |= cells;
    }

    Alternative approach(int from, const Alternative &route, int steps) const {
        std::vector<int> nodes;
        size_t safe = 0;
        int cell = from;
        for (int next : route.nodes) {
            steps -= grid.times[cell];
            if (steps < 0)
                break;
            nodes.push_back(next);
            cell = next;
            if (game.terrain[cell] != "road")
                safe = nodes.size();
        }
        nodes.resize(safe);
        return annotate(from, std::move(nodes));
    }

    const std::vector<Alternative> &get(int from, int to, Deadline end) {
        ++stats.cache_calls;
        auto [entry, fresh] = cache.try_emplace(from * 1024 + to);
        auto &front = entry->second;
        if (!fresh) {
            ++stats.cache_hits;
            return front;
        }
        if (from == to) {
            front.push_back({});
            return front;
        }
        if (trees.leg(from, to).time >= INF)
            return front;

        auto add = [&](std::vector<int> nodes) {
            if (nodes.empty() || nodes.back() != to)
                return;
            auto route = annotate(from, std::move(nodes));
            if (std::any_of(front.begin(), front.end(), [&](const Alternative &old) {
                    return old.nodes == route.nodes || dominates(old, route);
                })) {
                ++stats.dominated;
                return;
            }
            auto earlier = front.size();
            front.erase(std::remove_if(front.begin(), front.end(), [&](const Alternative &old) {
                return dominates(route, old);
            }), front.end());
            stats.dominated += earlier - front.size();
            ++stats.alternatives;
            front.push_back(std::move(route));
        };

        int modes = options.front <= 2 ? options.front :
                    options.model == CongestionModel::none ? 3 : 4;
        for (int i = 0; i < modes && !expired(end); ++i) {
            std::vector<int> nodes;
            trees.path(from, to, mode_for(i), nodes);
            add(std::move(nodes));
        }
        // Sample incidental-spot waypoints only for bounded detours. Several
        // scalarizations and a waypoint beam approximate the full Pareto set.
        if (options.front >= 4 && !expired(end)) {
            std::vector<std::pair<int, int>> detours;
            const int best = trees.leg(from, to).time;
            for (const auto &spot : game.spots) {
                if (spot.cell == to || spot.cell == from)
                    continue;
                const int bound = hex_distance(game.width, from, spot.cell) +
                                  hex_distance(game.width, spot.cell, to);
                if (bound <= best + 4)
                    detours.emplace_back(bound, spot.cell);
            }
            const size_t count = std::min<size_t>(detours.size(), 5);
            std::partial_sort(detours.begin(), detours.begin() + count, detours.end());
            for (size_t i = 0; i < count && !expired(end); ++i) {
                const int via = detours[i].second;
                if (trees.leg(from, via).time + trees.leg(via, to).time > best + 5)
                    continue;
                std::vector<int> nodes, tail;
                trees.path(from, via, PathMode::fastest, nodes);
                trees.path(via, to, PathMode::fastest, tail);
                nodes.insert(nodes.end(), tail.begin(), tail.end());
                add(std::move(nodes));
            }
        }
        if (int(front.size()) > options.front) {
            // Keep both extreme paths, then favor incidental coverage and
            // lower congestion within the small retained frontier.
            std::stable_sort(front.begin() + 2, front.end(), [](const Alternative &a, const Alternative &b) {
                return std::make_tuple(a.spots.count(), -a.congestion, -a.time, -a.fuel) >
                       std::make_tuple(b.spots.count(), -b.congestion, -b.time, -b.fuel);
            });
            stats.capped += front.size() - options.front;
            front.resize(options.front);
        }
        return front;
    }
};
} // namespace hexudon
