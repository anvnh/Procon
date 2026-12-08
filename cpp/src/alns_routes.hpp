#pragma once
#include "planner.hpp"
#include <memory>
#include <optional>

namespace hexudon {

// Each tree is valid for the current day's traffic. Use path metrics for
// insertion bounds and only reconstruct cell paths for routes we try to drive.
enum class PathMode { fastest, economical, quiet, balanced };

struct PathLabel {
    int weight = INF, time = INF, fuel = INF, road = 0, parent = -1;
};

class PathCache {
    const Grid &grid;
    const std::vector<int> *road_cost;
    const bool track_queries;
    std::array<std::vector<std::vector<PathLabel>>, 4> trees;

public:
    long long queries = 0, hits = 0;
    double build_seconds = 0;

    explicit PathCache(const Grid &grid, const std::vector<int> *road_cost = nullptr,
                       bool track_queries = false)
        : grid(grid), road_cost(road_cost), track_queries(track_queries || road_cost) {
        for (auto &rows : trees)
            rows.resize(grid.neighbors.size());
    }

    const std::vector<PathLabel> &tree(int source, PathMode mode) {
        if (track_queries)
            ++queries;
        auto &labels = trees[int(mode)][source];
        if (!labels.empty()) {
            if (track_queries)
                ++hits;
            return labels;
        }
        const auto start = road_cost ? Clock::now() : Deadline{};

        labels.resize(grid.neighbors.size());
        labels[source] = {0, 0, 0, 0, -1};
        using Item = std::tuple<int, int, int, int>;
        std::priority_queue<Item, std::vector<Item>, std::greater<Item>> queue;
        queue.emplace(0, 0, 0, source);
        while (!queue.empty()) {
            auto [weight, time, fuel, cell] = queue.top();
            queue.pop();
            const auto &current = labels[cell];
            if (std::tie(weight, time, fuel) != std::tie(current.weight, current.time, current.fuel))
                continue;
            const bool road = grid.game.terrain[cell] == "road";
            int moves = grid.times[cell];
            int gas = grid.fuels[cell];
            int cost = mode == PathMode::economical ? gas : moves;
            if (mode == PathMode::quiet)
                cost = 4 * moves + (road_cost ? (*road_cost)[cell] : road ? 3 + moves : 0);
            else if (mode == PathMode::balanced)
                cost = 3 * moves + 2 * gas;
            PathLabel next{weight + cost, time + moves, fuel + gas,
                           current.road + (road ? moves : 0), cell};
            for (int neighbor : grid.neighbors[cell]) {
                auto &target = labels[neighbor];
                if (std::tie(next.weight, next.time, next.fuel) <
                    std::tie(target.weight, target.time, target.fuel)) {
                    target = next;
                    queue.emplace(next.weight, next.time, next.fuel, neighbor);
                }
            }
        }
        if (road_cost)
            build_seconds += std::chrono::duration<double>(Clock::now() - start).count();
        return labels;
    }

    const PathLabel &leg(int from, int to, PathMode mode = PathMode::fastest) {
        return tree(from, mode)[to];
    }

    void path(int from, int to, PathMode mode, std::vector<int> &nodes) {
        const auto &labels = tree(from, mode);
        nodes.clear();
        if (labels[to].time == INF)
            return;
        for (int cell = to; cell != from; cell = labels[cell].parent)
            nodes.push_back(cell);
        std::reverse(nodes.begin(), nodes.end());
    }
};

using RouteActions = std::vector<Command>;

// Aggregate contacts from all tankers at each step. A patrol can refill from
// any tanker in contact. Each tanker also keeps its actual action row and path.
struct TankSchedule {
    Actions actions;
    std::vector<BoardMask> contacts;
    std::vector<std::vector<int>> visits;
    std::vector<int> end_cells;
    int road_steps = 0;

    TankSchedule(const Game &g, const Grid &grid, const Actions &rows)
        : actions(g.agents.size()), contacts(g.steps + 1), visits(g.terrain.size()),
          end_cells(g.agents.size(), -1) {
        for (size_t i = 0; i < rows.size(); ++i) {
            if (g.agents[i].patrol)
                continue;
            int position = g.agents[i].position;
            int time = 0;
            actions[i] = rows[i];
            for (auto action : rows[i]) {
                int duration = action.move ? grid.times[position] : action.value;
                if (duration < 1 || duration > g.steps - time ||
                    (action.move &&
                     std::find(grid.neighbors[position].begin(), grid.neighbors[position].end(),
                               action.value) == grid.neighbors[position].end()))
                    throw std::runtime_error("Invalid ALNS tanker route");
                for (int t = 0; t < duration; ++t) {
                    contacts[time + t].set(position);
                    if (time + t > 0)
                        visits[position].push_back(time + t);
                }
                if (g.terrain[position] == "road")
                    road_steps += duration;
                time += duration;
                if (action.move)
                    position = action.value;
            }
            if (g.terrain[position] == "road")
                road_steps += g.steps - time;
            for (; time <= g.steps; ++time) {
                contacts[time].set(position);
                if (time > 0)
                    visits[position].push_back(time);
            }
            end_cells[i] = position;
        }
        // Time zero counts for collection at spots. Refueling starts at step one.
        for (auto &times : visits)
            std::sort(times.begin(), times.end());
    }

    int meeting_after(int cell, int time) const {
        const auto &times = visits[cell];
        auto next = std::lower_bound(times.begin(), times.end(), time);
        return next == times.end() ? INF : *next;
    }
};

struct RouteStop {
    int cell;
    bool rendezvous = false;
};

struct RouteOrder {
    std::vector<RouteStop> stops;
    int finish_at = -1;
    PathMode preferred_path = PathMode::fastest;
};

struct SpotArrival {
    int spot, time, fuel;
};

struct FuelArrival {
    int cell, time, before, after;
};

struct PatrolRoute {
    RouteOrder order;
    RouteActions actions;
    std::vector<SpotArrival> spots;
    std::vector<FuelArrival> refuels;
    int position = -1, fuel = 0, last_move = 0, road_steps = 0;
};

using PatrolPtr = std::shared_ptr<const PatrolRoute>;
using TankPtr = std::shared_ptr<const TankSchedule>;

struct PatrolClock {
    int position, fuel, time = 0;
};

inline void move_patrol(PatrolClock &car, int target, const Game &g,
                        const Grid &grid, const TankSchedule &tank,
                        std::vector<FuelArrival> *events = nullptr) {
    const int depart = car.time;
    const int duration = grid.times[car.position];
    const int cost = grid.fuels[car.position];
    car.fuel -= cost;
    int contact = tank.meeting_after(car.position, depart + 1);
    if (contact < depart + duration && car.fuel < g.capacity - cost) {
        if (events)
            events->push_back({car.position, contact, car.fuel, g.capacity - cost});
        car.fuel = g.capacity - cost;
    }
    car.time += duration;
    car.position = target;
    if (tank.contacts[car.time][target] && car.fuel < g.capacity) {
        if (events)
            events->push_back({target, car.time, car.fuel, g.capacity});
        car.fuel = g.capacity;
    }
}

inline void wait_patrol(PatrolClock &car, int until, const Game &g,
                        const TankSchedule &tank, std::vector<FuelArrival> *events = nullptr) {
    if (car.fuel < g.capacity) {
        int contact = tank.meeting_after(car.position, car.time + 1);
        if (contact <= until) {
            if (events)
                events->push_back({car.position, contact, car.fuel, g.capacity});
            car.fuel = g.capacity;
        }
    }
    car.time = until;
}

inline std::shared_ptr<PatrolRoute> trace_patrol(const Game &g, const Grid &grid,
                                                size_t agent, const TankSchedule &tank,
                                                RouteActions actions) {
    PatrolClock car{g.agents[agent].position, g.agents[agent].fuel};
    auto route = std::make_shared<PatrolRoute>();
    BoardMask visited;
    auto collect = [&] {
        int spot = g.spot_at[car.position];
        if (spot >= 0 && !visited[spot]) {
            visited.set(spot);
            route->spots.push_back({spot, car.time, car.fuel});
        }
    };
    collect();
    for (auto command : actions) {
        const int duration = command.move ? grid.times[car.position] : command.value;
        if (duration > g.steps - car.time)
            return {};
        if (g.terrain[car.position] == "road")
            route->road_steps += duration;
        if (command.move) {
            if (car.fuel < grid.fuels[car.position])
                return {};
            move_patrol(car, command.value, g, grid, tank, &route->refuels);
            route->last_move = car.time;
            collect();
        } else {
            wait_patrol(car, car.time + duration, g, tank, &route->refuels);
        }
    }
    if (g.terrain[car.position] == "road")
        route->road_steps += g.steps - car.time;
    wait_patrol(car, g.steps, g, tank, &route->refuels);
    route->actions = std::move(actions);
    route->position = car.position;
    route->fuel = car.fuel;
    return route;
}

inline RouteOrder seed_order(const Game &g, const PatrolRoute &route) {
    std::vector<std::tuple<int, int, bool>> timed;
    for (auto spot : route.spots)
        if (spot.time > 0)
            timed.emplace_back(spot.time, g.spots[spot.spot].cell, false);
    for (auto event : route.refuels)
        if (event.after - event.before >= std::min(5, g.capacity) || event.before < 3)
            timed.emplace_back(event.time, event.cell, true);
    std::stable_sort(timed.begin(), timed.end());
    RouteOrder order;
    for (auto [time, cell, meet] : timed) {
        (void)time;
        if (!order.stops.empty() && order.stops.back().cell == cell)
            order.stops.back().rendezvous |= meet;
        else
            order.stops.push_back({cell, meet});
    }
    if (order.stops.empty() || order.stops.back().cell != route.position)
        order.finish_at = route.position;
    return order;
}

inline std::vector<int> route_bounds(const Game &g, size_t agent,
                                      const RouteOrder &order, PathCache &paths) {
    std::vector<int> bounds(order.stops.size() + 1, 0);
    if (order.finish_at >= 0) {
        int last = order.stops.empty() ? g.agents[agent].position : order.stops.back().cell;
        bounds.back() = paths.leg(last, order.finish_at).time;
    }
    for (size_t i = order.stops.size(); i > 0; --i) {
        int from = i == 1 ? g.agents[agent].position : order.stops[i - 2].cell;
        int travel = paths.leg(from, order.stops[i - 1].cell).time;
        bounds[i - 1] = std::min(INF, travel + bounds[i]);
    }
    return bounds;
}

inline PatrolPtr build_patrol(const Game &g, const Grid &grid, size_t agent,
                              const TankSchedule &tank, RouteOrder order, PathCache &paths) {
    const auto bounds = route_bounds(g, agent, order, paths);
    if (bounds.front() > g.steps)
        return {};

    const bool end_leg = order.finish_at >= 0 &&
        (order.stops.empty() || order.stops.back().cell != order.finish_at);
    const size_t legs = order.stops.size() + end_leg;
    PatrolClock car{g.agents[agent].position, g.agents[agent].fuel};
    RouteActions commands;
    std::vector<int> nodes;
    for (size_t i = 0; i < legs; ++i) {
        const RouteStop stop = i < order.stops.size() ? order.stops[i] :
                                                       RouteStop{order.finish_at, false};
        const int latest = g.steps - (i < order.stops.size() ? bounds[i + 1] : 0);
        auto first = order.preferred_path;
        const auto last = first == PathMode::quiet ? PathMode::economical : PathMode::quiet;
        if (first != PathMode::fastest && latest - car.time <=
                paths.leg(car.position, stop.cell).time + 1) {
            first = PathMode::fastest;
        }
        const auto second = first == PathMode::fastest ?
            (last == PathMode::economical ? PathMode::quiet : PathMode::economical) :
            PathMode::fastest;
        bool found = false;
        for (auto mode : {first, second, last}) {
            const auto &summary = paths.leg(car.position, stop.cell, mode);
            if (summary.time > latest - car.time)
                continue;
            paths.path(car.position, stop.cell, mode, nodes);
            PatrolClock arrival = car;
            bool reachable = true;
            for (int cell : nodes) {
                if (arrival.fuel < grid.fuels[arrival.position]) {
                    reachable = false;
                    break;
                }
                move_patrol(arrival, cell, g, grid, tank);
            }
            if (!reachable)
                continue;
            int leave = stop.rendezvous && arrival.fuel < g.capacity ?
                        tank.meeting_after(stop.cell, arrival.time + 1) : arrival.time;
            if (leave > latest)
                continue;
            for (int cell : nodes)
                commands.push_back({true, cell});
            if (leave > arrival.time) {
                commands.push_back({false, leave - arrival.time});
                wait_patrol(arrival, leave, g, tank);
            }
            car = arrival;
            found = true;
            break;
        }
        if (!found)
            return {};
    }
    auto route = trace_patrol(g, grid, agent, tank, std::move(commands));
    if (route)
        route->order = std::move(order);
    return route;
}

struct CoverageModel {
    const Game &game;
    std::vector<int> brand;
    BoardMask new_global, new_daily;

    explicit CoverageModel(const Game &g) : game(g) {
        std::map<std::string, int> ids;
        for (const auto &spot : g.spots) {
            int id = ids.try_emplace(spot.chain, int(ids.size())).first->second;
            brand.push_back(id);
            new_global[id] = !g.global_types.count(spot.chain);
            new_daily[id] = !g.day_types.count(spot.chain);
        }
    }
};

struct JointRoutes {
    TankPtr tanker;
    std::vector<PatrolPtr> patrols;
    std::vector<int> visitors, covered;
    BoardMask brands;
    int servings = 0;

    JointRoutes(TankPtr truck, const Game &g)
        : tanker(std::move(truck)), patrols(g.agents.size()),
          visitors(g.spots.size()), covered(g.spots.size()) {}

    void count(const PatrolPtr &route, const CoverageModel &model, int delta) {
        if (!route)
            return;
        for (auto arrival : route->spots) {
            const int spot = arrival.spot;
            const int stock = model.game.spots[spot].stock;
            const int before = visitors[spot];
            visitors[spot] += delta;
            servings += std::min(stock, visitors[spot]) - std::min(stock, before);
            if (before == 0 || visitors[spot] == 0) {
                const int id = model.brand[spot];
                covered[id] += delta;
                brands[id] = covered[id] > 0;
            }
        }
    }

    void replace(size_t agent, PatrolPtr route, const CoverageModel &model) {
        count(patrols[agent], model, -1);
        patrols[agent] = std::move(route);
        count(patrols[agent], model, 1);
    }

    std::array<int, 3> objective(const CoverageModel &model) const {
        return {int(model.game.global_types.size() + (brands & model.new_global).count()),
                int(model.game.day_types.size() + (brands & model.new_daily).count()), servings};
    }

    Actions actions() const {
        auto plan = tanker->actions;
        for (size_t i = 0; i < patrols.size(); ++i)
            if (patrols[i])
                plan[i] = patrols[i]->actions;
        return plan;
    }
};

inline std::optional<JointRoutes> joint_seed(const Game &g, const Grid &grid,
                                            const Actions &actions, const CoverageModel &model) {
    JointRoutes joint(std::make_shared<TankSchedule>(g, grid, actions), g);
    for (size_t i = 0; i < g.agents.size(); ++i) {
        if (!g.agents[i].patrol)
            continue;
        auto route = trace_patrol(g, grid, i, *joint.tanker, actions[i]);
        if (!route)
            return {};
        route->order = seed_order(g, *route);
        joint.replace(i, std::move(route), model);
    }
    return joint;
}
} // namespace hexudon
