#pragma once
#include "alns_routes.hpp"
#include "lookahead.hpp"
#include <future>
#include <optional>

namespace hexudon {

enum class Destroy {
    random, worst_cost, shaw, cluster, segment, route, congestion, fuel,
    duplicate, rendezvous, count
};
enum class Repair {
    greedy, regret2, regret3, random_regret, coverage, fuel, cross_agent,
    rendezvous, count
};
enum class Local {
    two_opt, two_opt_star, relocate, swap, or_opt, cross_exchange, reassign, count
};
enum class ServingMove {
    insert, substitute, reorder, exchange, relocate, pair, suffix, rendezvous,
    reconstruct, compact, route_beam, coordinated, handoff, count
};
enum class AlnsOperators { core, full, routing, without_local };
enum class AlnsAcceptance { anneal, threshold, improving };

struct AlnsOptions {
    int iterations = 0;
    int workers = 1;
    int destruction = 24; // Maximum percentage of stops to remove.
    AlnsOperators operators = AlnsOperators::full;
    AlnsAcceptance acceptance = AlnsAcceptance::anneal;
    int cooling_iterations = 0; // Optional fixed schedule for offline comparisons.
};

inline AlnsOptions alns_day_options(const Game &game, AlnsOptions options) {
    if (!game.day_steps.empty()) {
        auto schedule = game.day_steps;
        auto median = schedule.begin() + schedule.size() / 2;
        std::nth_element(schedule.begin(), median, schedule.end());
        if (4LL * game.steps <= 3LL * *median) {
            options.iterations += options.iterations / 2;
            options.cooling_iterations += options.cooling_iterations / 2;
        }
    }
    return options;
}

inline unsigned alns_worker_seed(int seed, int worker) {
    return unsigned(seed) ^ (0x6e89U + unsigned(worker) * 0x9e3779b9U);
}

struct OperatorStats {
    int attempts = 0, accepted = 0, improved = 0, best = 0;
    double weight = 1;

    void record(bool kept, bool gain, bool record_best) {
        ++attempts;
        accepted += kept;
        improved += gain;
        best += record_best;
        const double reward = record_best ? 7 : gain ? 4 : kept ? 1.1 : 0.2;
        weight = 0.85 * weight + 0.15 * reward;
    }

    void merge(const OperatorStats &other) {
        attempts += other.attempts;
        accepted += other.accepted;
        improved += other.improved;
        best += other.best;
    }
};

template <typename Op> using OperatorTable = std::array<OperatorStats, size_t(Op::count)>;

template <typename Op> inline Op choose_operator(const OperatorTable<Op> &stats,
                                                  const std::vector<Op> &enabled,
                                                  std::mt19937 &random) {
    double total = 0;
    for (auto op : enabled)
        total += stats[size_t(op)].weight;
    double draw = random_unit(random) * total;
    for (auto op : enabled) {
        draw -= stats[size_t(op)].weight;
        if (draw <= 0)
            return op;
    }
    return enabled.back();
}

struct AlnsStats {
    OperatorTable<Destroy> destroy;
    OperatorTable<Repair> repair;
    OperatorTable<Local> local;
    int iterations = 0, accepted = 0, infeasible = 0;
    int forecasts = 0, forecast_rejected = 0, simulator_rejected = 0;
    int proposals = 0, downhill_moves = 0, incumbent_updates = 0, forecast_updates = 0;
    int validation_attempts = 0;
    long long path_queries = 0, path_hits = 0;
    double worker_seconds = 0, validation_seconds = 0;
    bool iteration_limit_reached = false;
    std::vector<int> worker_iterations;
    Json::Array worker_search;

    void merge(const AlnsStats &worker) {
        iterations += worker.iterations;
        accepted += worker.accepted;
        infeasible += worker.infeasible;
        proposals += worker.proposals;
        downhill_moves += worker.downhill_moves;
        incumbent_updates += worker.incumbent_updates;
        path_queries += worker.path_queries;
        path_hits += worker.path_hits;
        for (size_t i = 0; i < destroy.size(); ++i)
            destroy[i].merge(worker.destroy[i]);
        for (size_t i = 0; i < repair.size(); ++i)
            repair[i].merge(worker.repair[i]);
        for (size_t i = 0; i < local.size(); ++i)
            local[i].merge(worker.local[i]);
        worker_iterations.push_back(worker.iterations);
        worker_search.emplace_back(Json::Object{
            {"worker", int(worker_iterations.size()) - 1}, {"iterations", worker.iterations},
            {"seconds", worker.worker_seconds}, {"proposals", worker.proposals},
            {"downhill_moves", worker.downhill_moves},
            {"incumbent_updates", worker.incumbent_updates},
            {"path_queries", double(worker.path_queries)}, {"path_hits", double(worker.path_hits)},
            {"termination", worker.iteration_limit_reached ? "iteration_limit" : "deadline"}});
    }
};

inline int before_stop(const Game &g, size_t agent, const RouteOrder &order, size_t i) {
    return i == 0 ? g.agents[agent].position : order.stops[i - 1].cell;
}

inline int after_stop(const RouteOrder &order, size_t i) {
    return i < order.stops.size() ? order.stops[i].cell : order.finish_at;
}

inline int path_time(PathCache &paths, int from, int to) {
    return to < 0 ? 0 : paths.leg(from, to).time;
}

inline TankPtr sweep_tanker(const Game &game, const Grid &grid, const JointRoutes &routes,
                            PathCache &paths, std::mt19937 &random) {
    std::vector<size_t> trucks;
    for (size_t i = 0; i < routes.patrols.size(); ++i)
        if (!routes.patrols[i])
            trucks.push_back(i);
    if (trucks.empty())
        return {};
    size_t truck = trucks[random() % trucks.size()];
    int last_contact = 0;
    for (const auto &route : routes.patrols)
        if (route && !route->refuels.empty())
            last_contact = std::max(last_contact, route->refuels.back().time);
    const std::array<int, 5> cutoffs{0, game.steps / 3, game.steps / 2,
                                     std::min(last_contact, game.steps * 3 / 4), last_contact};
    const int cutoff = cutoffs[random() % cutoffs.size()];
    int time = 0, cell = game.agents[truck].position;
    RouteActions actions;
    for (auto command : routes.tanker->actions[truck]) {
        if (time >= cutoff)
            break;
        int duration = command.move ? grid.times[cell] : command.value;
        if (command.move) {
            actions.push_back(command);
            cell = command.value;
        } else {
            duration = std::min(duration, cutoff - time);
            actions.push_back({false, duration});
        }
        time += duration;
    }

    std::vector<bool> served(routes.patrols.size());
    std::vector<int> nodes;
    const auto mode = (random() & 1) ? PathMode::fastest : PathMode::quiet;
    while (time < game.steps) {
        size_t best = routes.patrols.size();
        int best_meet = 0;
        double gain = 0;
        for (size_t i = 0; i < routes.patrols.size(); ++i) {
            if (!routes.patrols[i] || served[i])
                continue;
            const auto &route = *routes.patrols[i];
            int arrival = time + paths.leg(cell, route.position, mode).time;
            int meet = std::max({1, route.last_move, arrival});
            if (meet > game.steps)
                continue;
            double payoff = (game.capacity - route.fuel) *
                            (0.7 + 0.6 * random_unit(random)) / (3.0 + meet - time);
            if (payoff > gain) {
                best = i;
                gain = payoff;
                best_meet = meet;
            }
        }
        if (best == routes.patrols.size())
            break;
        paths.path(cell, routes.patrols[best]->position, mode, nodes);
        for (int target : nodes)
            actions.push_back({true, target});
        time += paths.leg(cell, routes.patrols[best]->position, mode).time;
        cell = routes.patrols[best]->position;
        if (time < best_meet)
            actions.push_back({false, best_meet - time});
        time = best_meet;
        served[best] = true;
    }
    auto rows = routes.tanker->actions;
    rows[truck] = std::move(actions);
    return std::make_shared<TankSchedule>(game, grid, rows);
}

class AlnsSearch {
    const Game &game;
    const Grid &grid;
    const CoverageModel &model;
    const AlnsOptions &options;
    const Deadline deadline;
    PathCache paths;
    std::mt19937 random;
    std::vector<size_t> patrol_ids;

    struct Removal {
        size_t agent, index;
        int cell;
        double rank = 0;
    };
    struct Insertion {
        size_t agent, index;
        int spot;
        bool free_endpoint;
        double cost;
    };
    struct InsertionRequest {
        double priority;
        std::vector<Insertion> gaps;
    };

    bool replace(JointRoutes &routes, size_t id, RouteOrder order) {
        auto rebuilt = build_patrol(game, grid, id, *routes.tanker, order, paths);
        if (!rebuilt && order.preferred_path != PathMode::economical) {
            order.preferred_path = PathMode::economical;
            rebuilt = build_patrol(game, grid, id, *routes.tanker, std::move(order), paths);
        }
        if (!rebuilt)
            return false;
        routes.replace(id, std::move(rebuilt), model);
        return true;
    }

    bool reschedule(JointRoutes &routes) {
        auto tanker = sweep_tanker(game, grid, routes, paths, random);
        if (!tanker)
            return false;
        auto scheduled = routes;
        scheduled.tanker = std::move(tanker);
        for (size_t id : patrol_ids) {
            const auto &old = *routes.patrols[id];
            auto replay = trace_patrol(game, grid, id, *scheduled.tanker, old.actions);
            if (replay) {
                replay->order = old.order;
                for (auto &stop : replay->order.stops)
                    if (scheduled.tanker->visits[stop.cell].empty())
                        stop.rendezvous = false;
                scheduled.replace(id, std::move(replay), model);
            } else if (!replace(scheduled, id, old.order)) {
                return false;
            }
        }
        routes = std::move(scheduled);
        return true;
    }

    std::vector<size_t> destroy(JointRoutes &routes, Destroy method) {
        std::vector<Removal> stops;
        for (size_t id : patrol_ids) {
            const auto &order = routes.patrols[id]->order;
            for (size_t i = 0; i < order.stops.size(); ++i)
                if (method == Destroy::route ||
                    order.stops[i].rendezvous == (method == Destroy::rendezvous))
                    stops.push_back({id, i, order.stops[i].cell});
        }
        if (stops.empty()) {
            if (method == Destroy::rendezvous)
                reschedule(routes);
            return {};
        }
        const auto anchor = stops[random() % stops.size()];
        const int maximum = std::max(1, int(stops.size()) * options.destruction / 100);
        int count = 1 + int(random() % unsigned(maximum));
        for (auto &stop : stops) {
            const auto &route = *routes.patrols[stop.agent];
            const auto &order = route.order;
            const int spot = game.spot_at[stop.cell];
            int distance = hex_distance(game.width, anchor.cell, stop.cell);
            const double noise = random_unit(random);
            switch (method) {
            case Destroy::worst_cost:
            case Destroy::congestion: {
                int from = before_stop(game, stop.agent, order, stop.index);
                int to = after_stop(order, stop.index + 1);
                const auto &in = paths.leg(from, stop.cell);
                const auto out = to >= 0 ? paths.leg(stop.cell, to) : PathLabel{0, 0, 0, 0, -1};
                if (method == Destroy::congestion)
                    stop.rank = in.road + out.road + noise;
                else
                    stop.rank = in.time + out.time - path_time(paths, from, to) + noise;
                break;
            }
            case Destroy::shaw:
                stop.rank = -distance + (stop.agent == anchor.agent ? 4 : 0) + 4 * noise;
                if (spot >= 0 && game.spot_at[anchor.cell] >= 0 &&
                    model.brand[spot] == model.brand[game.spot_at[anchor.cell]])
                    stop.rank += 4;
                break;
            case Destroy::cluster:
                stop.rank = -distance + 0.75 * noise;
                break;
            case Destroy::segment:
            case Destroy::route:
                stop.rank = (stop.agent == anchor.agent ? INF / 2 : 0) -
                            std::abs(double(stop.index) - anchor.index) + noise;
                break;
            case Destroy::fuel:
                stop.rank = -route.fuel + 15 * noise;
                for (auto arrival : route.spots)
                    if (arrival.spot == spot)
                        stop.rank += game.capacity - arrival.fuel;
                break;
            case Destroy::duplicate:
                stop.rank = (spot >= 0 ? 8 * (routes.covered[model.brand[spot]] - 1) : 0) + noise;
                break;
            case Destroy::rendezvous:
            case Destroy::random:
            case Destroy::count:
                stop.rank = noise;
                break;
            }
        }
        std::sort(stops.begin(), stops.end(), [](const Removal &a, const Removal &b) {
            return a.rank > b.rank;
        });
        if (method == Destroy::route) {
            count = int(std::count_if(stops.begin(), stops.end(),
                                     [&](const Removal &r) { return r.agent == anchor.agent; }));
        } else if (method == Destroy::rendezvous) {
            count = 1;
        }
        stops.resize(count);
        std::sort(stops.begin(), stops.end(), [](const Removal &a, const Removal &b) {
            return std::tie(a.agent, a.index) > std::tie(b.agent, b.index);
        });
        std::vector<size_t> changed;
        for (size_t i = 0; i < stops.size() && !expired(deadline);) {
            size_t id = stops[i].agent;
            auto order = routes.patrols[id]->order;
            do {
                order.stops.erase(order.stops.begin() + stops[i].index);
                ++i;
            } while (i < stops.size() && stops[i].agent == id);
            if (random() % 4 == 0 || method == Destroy::route)
                order.finish_at = -1;
            if (method == Destroy::congestion || random() % 10 == 0)
                order.preferred_path = PathMode::quiet;
            if (replace(routes, id, std::move(order)))
                changed.push_back(id);
        }
        if (method == Destroy::rendezvous)
            reschedule(routes);
        return changed;
    }

    std::vector<InsertionRequest> insertion_requests(const JointRoutes &routes, Repair method,
                                                      const JointRoutes &before, bool extra_servings,
                                                      int only_agent = -1) {
        std::vector<std::vector<Insertion>> candidates(game.spots.size());
        for (size_t id : patrol_ids) {
            if (expired(deadline))
                break;
            if (only_agent >= 0 && id != size_t(only_agent))
                continue;
            const auto &patrol = *routes.patrols[id];
            const auto &order = patrol.order;
            const int full_time = route_bounds(game, id, order, paths).front();
            int end_time = 0;
            if (order.finish_at >= 0)
                end_time = path_time(paths, before_stop(game, id, order, order.stops.size()),
                                     order.finish_at);
            BoardMask own;
            for (auto hit : patrol.spots)
                own.set(hit.spot);
            for (size_t spot = 0; spot < game.spots.size(); ++spot) {
                if ((spot & 15) == 0 && expired(deadline))
                    break;
                if (own[spot] || routes.visitors[spot] >= game.spots[spot].stock ||
                    (routes.brands[model.brand[spot]] && !extra_servings))
                    continue;
                auto &gaps = candidates[spot];
                const int cell = game.spots[spot].cell;
                double assignment = 0;
                if (method == Repair::cross_agent)
                    for (auto visit : before.patrols[id]->spots)
                        if (visit.spot == int(spot))
                            assignment = 3;
                for (size_t j = 0; j <= order.stops.size(); ++j) {
                    const int from = before_stop(game, id, order, j);
                    int to = after_stop(order, j);
                    const auto &in = paths.leg(from, cell);
                    if (in.time > game.steps)
                        continue;
                    for (bool free_end : {false, true}) {
                        if (free_end && (j != order.stops.size() || order.finish_at < 0))
                            continue;
                        const int target = free_end ? -1 : to;
                        const auto &out = target >= 0 ? paths.leg(cell, target) : in;
                        int extra = in.time + (target >= 0 ? out.time : 0) -
                                    path_time(paths, from, target);
                        if ((free_end ? full_time - end_time : full_time) + extra > game.steps)
                            continue;
                        double rank = extra + assignment + (free_end ? 1.2 : 0.0) + 0.015 * full_time;
                        if (method == Repair::fuel) {
                            const int fuel_delta = in.fuel + (target >= 0 ? out.fuel -
                                                    paths.leg(from, target).fuel : 0);
                            rank += 0.6 * fuel_delta + 12.0 / (5 + patrol.fuel);
                        }
                        if (method == Repair::coverage)
                            rank += 0.09 * (in.road + (target >= 0 ? out.road : 0));
                        gaps.push_back({id, j, int(spot), free_end, rank});
                    }
                }
            }
        }
        std::vector<InsertionRequest> requests;
        for (size_t i = 0; i < candidates.size(); ++i) {
            auto &gaps = candidates[i];
            if (gaps.empty())
                continue;
            std::stable_sort(gaps.begin(), gaps.end(), [](const Insertion &a, const Insertion &b) {
                return a.cost < b.cost;
            });
            const int brand = model.brand[i];
            const double novelty = routes.brands[brand] ? 0 :
                                   model.new_global[brand] ? 2000 :
                                   model.new_daily[brand] ? 1000 : 100;
            double priority = novelty - gaps.front().cost;
            if (method == Repair::regret2 || method == Repair::regret3 ||
                method == Repair::random_regret) {
                const size_t k = method == Repair::regret2 ? 2 : 3;
                for (size_t j = 1; j < k; ++j)
                    priority += j < gaps.size() ? gaps[j].cost - gaps.front().cost : 12;
                if (method == Repair::random_regret)
                    priority += 10 * random_unit(random);
            }
            if (gaps.size() > 7)
                gaps.resize(7);
            requests.push_back({priority, std::move(gaps)});
        }
        std::stable_sort(requests.begin(), requests.end(),
                         [](const InsertionRequest &a, const InsertionRequest &b) {
                             return a.priority > b.priority;
                         });
        return requests;
    }

    bool insert(JointRoutes &routes, const Insertion &gap, Repair method) {
        auto trial = routes;
        auto order = trial.patrols[gap.agent]->order;
        if (gap.free_endpoint)
            order.finish_at = -1;
        if (method == Repair::fuel)
            order.preferred_path = PathMode::economical;
        order.stops.insert(order.stops.begin() + gap.index, {game.spots[gap.spot].cell, false});
        if (!replace(trial, gap.agent, order)) {
            if (method != Repair::rendezvous)
                return false;
            int origin = before_stop(game, gap.agent, order, gap.index);
            const int dest = game.spots[gap.spot].cell;
            std::vector<std::pair<int, int>> stops;
            for (size_t cell = 0; cell < trial.tanker->visits.size(); ++cell) {
                if ((cell & 31) == 0 && expired(deadline))
                    return false;
                if (trial.tanker->visits[cell].empty())
                    continue;
                const int cost = path_time(paths, origin, int(cell)) +
                                 path_time(paths, int(cell), dest);
                if (cost <= game.steps)
                    stops.emplace_back(cost, int(cell));
            }
            std::sort(stops.begin(), stops.end());
            bool repaired = false;
            for (size_t i = 0; i < std::min<size_t>(5, stops.size()) && !expired(deadline); ++i) {
                order.stops.insert(order.stops.begin() + gap.index, {stops[i].second, true});
                repaired = replace(trial, gap.agent, order);
                order.stops.erase(order.stops.begin() + gap.index);
                if (repaired)
                    break;
            }
            if (!repaired)
                return false;
        }
        if (trial.objective(model) <= routes.objective(model))
            return false;
        routes = std::move(trial);
        return true;
    }

    bool repair(JointRoutes &routes, Repair method, const JointRoutes &before,
                int limit, bool extra_servings, int only_agent = -1) {
        bool improved = false;
        for (int iteration = 0; iteration < limit && !expired(deadline); ++iteration) {
            auto requests = insertion_requests(routes, method, before, extra_servings, only_agent);
            bool inserted = false;
            for (const auto &request : requests) {
                for (const auto &gap : request.gaps) {
                    if (expired(deadline))
                        return improved;
                    if (insert(routes, gap, method)) {
                        inserted = true;
                        break;
                    }
                }
                if (inserted)
                    break;
            }
            if (!inserted)
                break;
            improved = true;
        }
        return improved;
    }

    bool local_move(JointRoutes &routes, Local method) {
        const bool can_move_between = patrol_ids.size() > 1;
        const bool inter = method == Local::two_opt_star || method == Local::cross_exchange ||
                           method == Local::reassign;
        if (inter && !can_move_between)
            return false;
        size_t a = patrol_ids[random() % patrol_ids.size()];
        size_t b = a;
        if (inter || (can_move_between && (method == Local::relocate || method == Local::swap) &&
                      random() % 2 == 0)) {
            do {
                b = patrol_ids[random() % patrol_ids.size()];
            } while (a == b);
        }
        auto first = routes.patrols[a]->order;
        auto other = routes.patrols[b]->order;
        auto &left = first.stops;
        auto &right = (a == b ? first.stops : other.stops);
        if (left.empty())
            return false;
        size_t x = random() % left.size();
        size_t y = random() % (right.size() + 1);
        auto move_segment = [&](size_t n) {
            if (a == b && y >= x && y <= x + n)
                return false;
            std::vector<RouteStop> chain(left.begin() + x, left.begin() + x + n);
            left.erase(left.begin() + x, left.begin() + x + n);
            if (a == b && y > x)
                y -= n;
            right.insert(right.begin() + y, chain.begin(), chain.end());
            return true;
        };
        switch (method) {
        case Local::two_opt:
            if (y < x)
                std::swap(x, y);
            if (y - x < 2)
                return false;
            std::reverse(left.begin() + x, left.begin() + y);
            break;
        case Local::two_opt_star:
        case Local::cross_exchange: {
            const size_t n = method == Local::two_opt_star ? left.size() - x :
                             std::min<size_t>(1 + random() % 3, left.size() - x);
            const size_t m = method == Local::two_opt_star ? right.size() - y :
                             std::min<size_t>(1 + random() % 3, right.size() - y);
            std::vector<RouteStop> segment(left.begin() + x, left.begin() + x + n);
            left.erase(left.begin() + x, left.begin() + x + n);
            left.insert(left.begin() + x, right.begin() + y, right.begin() + y + m);
            right.erase(right.begin() + y, right.begin() + y + m);
            right.insert(right.begin() + y, segment.begin(), segment.end());
            break;
        }
        case Local::swap:
            if (y == right.size() || (a == b && x == y))
                return false;
            std::swap(left[x], right[y]);
            break;
        case Local::relocate:
        case Local::or_opt:
        case Local::reassign: {
            const size_t size = method == Local::relocate ? 1 : 2 + random() % 2;
            if (!move_segment(std::min(left.size() - x, size)))
                return false;
            break;
        }
        case Local::count:
            return false;
        }
        if (random() % 5 == 0)
            first.finish_at = -1;
        if (!replace(routes, a, std::move(first)))
            return false;
        return b == a || replace(routes, b, std::move(other));
    }

public:
    AlnsSearch(const Game &g, const Grid &grid, const CoverageModel &model,
               const AlnsOptions &options, Deadline end, unsigned seed,
               const std::vector<int> *road_cost = nullptr)
        : game(g), grid(grid), model(model), options(options), deadline(end),
          paths(grid, road_cost, true), random(seed) {
        for (size_t i = 0; i < game.agents.size(); ++i)
            if (game.agents[i].patrol)
                patrol_ids.push_back(i);
    }

    double readiness(const JointRoutes &routes) const {
        if (game.day == game.days)
            return 0;
        int next_steps = game.day_steps.empty() ? game.steps : game.day_steps[game.day];
        int reserve = std::min(game.capacity, next_steps * 2 / 3);
        double value = -0.07 * routes.tanker->road_steps;
        for (size_t id : patrol_ids) {
            const auto &route = *routes.patrols[id];
            int truck_distance = game.width + game.height;
            for (int cell : routes.tanker->end_cells)
                if (cell >= 0)
                    truck_distance = std::min(truck_distance, hex_distance(game.width, cell, route.position));
            value += std::min(reserve, route.fuel) * 0.35 -
                     std::max(0, reserve - route.fuel) * truck_distance * 0.035 -
                     0.07 * route.road_steps;
            if (game.terrain[route.position] == "road")
                value -= 8;
        }
        for (const auto &spot : game.spots) {
            int distance = INF;
            for (size_t id : patrol_ids)
                distance = std::min(distance, hex_distance(game.width, routes.patrols[id]->position, spot.cell));
            value -= 0.20 * distance;
        }
        return value;
    }

    struct Candidate {
        JointRoutes routes;
        Objective score;
        double ready;
        size_t signature;
        int serving_operator = -1;
    };

    struct Work {
        std::vector<Candidate> scores, terminals;
        AlnsStats stats;
        std::vector<std::pair<int, Candidate>> checkpoints;
    };

    void retain(Work &work, const JointRoutes &candidate, Objective score, double ready,
                int serving_operator = -1) {
        size_t signature = 0;
        auto add = [&](size_t value) {
            signature ^= value + 0x9e3779b97f4a7c15ULL + (signature << 6) + (signature >> 2);
        };
        for (size_t i = 0; i < candidate.patrols.size(); ++i) {
            if (candidate.patrols[i]) {
                const auto &route = *candidate.patrols[i];
                add(route.position);
                add(route.fuel / 3);
                add(route.road_steps);
            } else {
                add(candidate.tanker->end_cells[i]);
            }
        }
        auto push = [&](std::vector<Candidate> &pool, bool terminal_first) {
            auto key = [&](Objective s, double r) {
                return std::make_tuple(s[0], s[1], terminal_first ? r : s[2],
                                       terminal_first ? double(s[2]) : r);
            };
            auto rank = key(score, ready);
            if (pool.size() == 8 && rank <= key(pool.back().score, pool.back().ready))
                return;
            auto same = std::find_if(pool.begin(), pool.end(), [&](const Candidate &other) {
                return signature == other.signature;
            });
            if (same != pool.end()) {
                if (rank <= key(same->score, same->ready))
                    return;
                pool.erase(same);
            }
            auto at = std::find_if(pool.begin(), pool.end(), [&](const Candidate &other) {
                return rank > key(other.score, other.ready);
            });
            pool.insert(at, {candidate, score, ready, signature, serving_operator});
            if (pool.size() > 8)
                pool.pop_back();
        };
        push(work.scores, false);
        push(work.terminals, true);
    }

    Work run(const JointRoutes &seed, const std::vector<int> &checkpoints = {}) {
        const auto start = Clock::now();
        auto checkpoint = checkpoints.begin();
        Work work;
        if (patrol_ids.empty())
            return work;
        auto current = seed;
        auto current_score = seed.objective(model);
        auto seed_score = current_score;
        auto best_score = current_score;
        auto best = current;
        double current_ready = readiness(current);
        double best_ready = current_ready;
        const BoardMask seed_brands = seed.brands & model.new_global;

        std::vector<Destroy> destroy_ops{Destroy::random, Destroy::worst_cost, Destroy::shaw,
                                         Destroy::segment, Destroy::duplicate};
        std::vector<Repair> repair_ops{Repair::greedy, Repair::regret2, Repair::coverage,
                                      Repair::cross_agent};
        std::vector<Local> local_ops{Local::two_opt, Local::relocate, Local::swap,
                                    Local::reassign};
        if (options.operators != AlnsOperators::core) {
            destroy_ops.insert(destroy_ops.end(), {Destroy::cluster, Destroy::route,
                                                  Destroy::congestion, Destroy::fuel});
            repair_ops.insert(repair_ops.end(), {Repair::regret3, Repair::random_regret, Repair::fuel});
            local_ops.insert(local_ops.end(), {Local::two_opt_star, Local::or_opt, Local::cross_exchange});
        }
        if (options.operators == AlnsOperators::full ||
            options.operators == AlnsOperators::without_local) {
            destroy_ops.push_back(Destroy::rendezvous);
            repair_ops.push_back(Repair::rendezvous);
        }

        const int cooling_iterations = options.cooling_iterations > 0 ?
            options.cooling_iterations : options.iterations;
        for (int iteration = 0; iteration < options.iterations && !expired(deadline); ++iteration) {
            if (iteration > 0 && iteration % 60 == 0) {
                current = best;
                current_score = best_score;
                current_ready = best_ready;
            }
            auto trial = current;
            OperatorStats *operator_stats = nullptr;
            OperatorStats *repair_stats = nullptr;
            bool valid = true;
            const bool local = iteration > 0 && options.operators != AlnsOperators::without_local &&
                               random() % 4 == 0;
            auto method = iteration == 0 ? Repair::coverage :
                          choose_operator<Repair>(work.stats.repair, repair_ops, random);
            if (local) {
                auto op = choose_operator<Local>(work.stats.local, local_ops, random);
                operator_stats = &work.stats.local[size_t(op)];
                valid = local_move(trial, op);
                if (valid && trial.objective(model)[1] < current_score[1]) {
                    repair_stats = &work.stats.repair[size_t(method)];
                    repair(trial, method, current, 2, false);
                }
            } else {
                std::vector<size_t> changed;
                if (iteration > 0) {
                    auto op = choose_operator<Destroy>(work.stats.destroy, destroy_ops, random);
                    operator_stats = &work.stats.destroy[size_t(op)];
                    changed = destroy(trial, op);
                }
                repair_stats = &work.stats.repair[size_t(method)];
                int gap = std::max(0, current_score[1] - trial.objective(model)[1]);
                const int wanted = std::min(14, 3 + gap + int(changed.size()));
                repair(trial, method, current, wanted, iteration % 3 != 2);
                if (iteration == 0 || (method == Repair::rendezvous && random() % 3 == 0))
                    reschedule(trial);
            }
            if (expired(deadline))
                break;
            ++work.stats.iterations;
            if (!valid)
                ++work.stats.infeasible;
            auto score = valid ? trial.objective(model) : current_score;
            double ready = valid ? readiness(trial) : current_ready;
            const bool changed = valid && (trial.patrols != current.patrols || trial.tanker != current.tanker);
            work.stats.proposals += changed;
            const bool gain = changed && score > current_score;
            const bool preserves = changed && (seed_brands & ~trial.brands).none();
            const bool record = preserves && score > best_score;
            const double progress = std::min(1.0, double(iteration) / cooling_iterations);
            const double temperature = 0.65 * (1.0 - progress) + 0.04;
            double delta = 14.0 * (score[0] - current_score[0]) + (score[1] - current_score[1]) +
                           0.035 * (score[2] - current_score[2]) +
                           0.006 * (ready - current_ready);
            const bool diversify =
                options.acceptance == AlnsAcceptance::threshold ? delta >= -temperature :
                options.acceptance == AlnsAcceptance::anneal ?
                    (delta >= 0 || random_unit(random) < std::exp(delta / temperature)) : false;
            const bool accepted = changed && (gain || (score == current_score && ready > current_ready) || diversify);

            if (preserves && score[1] >= seed_score[1])
                retain(work, trial, score, ready);
            if (record || (preserves && score == best_score && ready > best_ready)) {
                best = trial;
                best_score = score;
                best_ready = ready;
                ++work.stats.incumbent_updates;
            }
            if (accepted) {
                work.stats.downhill_moves += score < current_score;
                current = std::move(trial);
                current_score = score;
                current_ready = ready;
                ++work.stats.accepted;
            }
            if (operator_stats)
                operator_stats->record(accepted, gain, record);
            if (repair_stats)
                repair_stats->record(accepted, gain, record);
            if (checkpoint != checkpoints.end() && work.stats.iterations == *checkpoint) {
                work.checkpoints.emplace_back(*checkpoint, Candidate{best, best_score, best_ready, 0});
                ++checkpoint;
            }
        }
        work.stats.iteration_limit_reached = work.stats.iterations == options.iterations;
        work.stats.path_queries = paths.queries;
        work.stats.path_hits = paths.hits;
        work.stats.worker_seconds = std::chrono::duration<double>(Clock::now() - start).count();
        return work;
    }

    bool serving_move(JointRoutes &trial, ServingMove method, bool endgame);
    bool serving_suffix(JointRoutes &trial, size_t agent, int cutoff, int width, Deadline end);
    bool serving_handoff(JointRoutes &trial, size_t patrol, int target_step, Deadline end);
};

inline std::vector<AlnsSearch::Work> run_alns_workers(
    const Game &game, const Grid &grid, const CoverageModel &model, const AlnsOptions &options,
    const JointRoutes &warm, int seed, Deadline end, const std::vector<int> &checkpoints = {}) {
    auto run = [&](int worker) {
        AlnsSearch search(game, grid, model, options, end, alns_worker_seed(seed, worker));
        return search.run(warm, checkpoints);
    };
    std::vector<std::future<AlnsSearch::Work>> workers;
    for (int worker = 1; worker < options.workers && !expired(end); ++worker) {
        try {
            workers.push_back(std::async(std::launch::async, run, worker));
        } catch (const std::system_error &) {
            break;
        }
    }
    std::vector<AlnsSearch::Work> result;
    result.reserve(workers.size() + 1);
    result.push_back(run(0));
    for (auto &thread : workers)
        result.push_back(thread.get());
    return result;
}

inline Json stats_report(const AlnsStats &stats, double elapsed) {
    auto table = [](const auto &operators, const auto &names) {
        Json::Object rows;
        for (size_t i = 0; i < operators.size(); ++i) {
            const auto &op = operators[i];
            rows[names[i]] = Json::Object{{"attempts", op.attempts}, {"accepted", op.accepted},
                                         {"improvements", op.improved}, {"new_bests", op.best}};
        }
        return Json(std::move(rows));
    };
    constexpr std::array destroy_names{"random", "worst_cost", "shaw", "cluster", "segment",
                                        "route", "congestion", "fuel", "duplicate", "rendezvous"};
    constexpr std::array repair_names{"greedy", "regret2", "regret3", "randomized_regret",
                                       "coverage", "fuel", "cross_agent", "rendezvous"};
    constexpr std::array local_names{"two_opt", "two_opt_star", "relocate", "swap",
                                      "or_opt", "cross_exchange", "reassign"};
    Json::Array workers;
    for (int count : stats.worker_iterations)
        workers.emplace_back(count);
    return Json::Object{
        {"iterations", stats.iterations}, {"accepted", stats.accepted},
        {"rejected", stats.iterations - stats.accepted}, {"infeasible", stats.infeasible},
        {"forecasts", stats.forecasts}, {"forecast_rejected", stats.forecast_rejected},
        {"simulator_rejected", stats.simulator_rejected}, {"seconds", elapsed},
        {"worker_iterations", workers},
        {"proposals", stats.proposals}, {"worker_incumbent_updates", stats.incumbent_updates},
        {"downhill_moves", stats.downhill_moves},
        {"forecast_incumbent_updates", stats.forecast_updates},
        {"validation_attempts", stats.validation_attempts},
        {"validated_candidates", stats.forecasts}, {"validation_seconds", stats.validation_seconds},
        {"path_queries", double(stats.path_queries)}, {"path_hits", double(stats.path_hits)},
        {"worker_search", stats.worker_search},
        {"operators", Json::Object{{"destroy", table(stats.destroy, destroy_names)},
                                  {"repair", table(stats.repair, repair_names)},
                                  {"local", table(stats.local, local_names)}}}};
}
inline std::optional<Forecast> alns_forecast(const Game &g, const Result &result,
                                             int depth, int trials, int seed,
                                             TerminalHeuristic heuristic, Deadline end,
                                             const Game *successor = nullptr, int sample_limit = 0) {
    auto short_days = consecutive_short_days(g);
    std::vector<Forecast> beam{extend_forecast(g, result, heuristic, end, nullptr, successor)};
    for (int offset = 1; offset < depth && !expired(end); ++offset) {
        std::vector<Forecast> next_beam;
        const size_t width = offset + 1 == depth ? 1 : 2;
        for (const auto &prefix : beam) {
            const auto &next = prefix.next;
            Grid grid(next);
            int tried = 0;
            std::vector<DayPlan> plans;
            int forecast_seed = int(((unsigned(seed) + unsigned(offset)) ^ 0x2e8fU) & 0x7fffffffU);
            try {
                const int runs = sample_limit ? sample_limit :
                    std::clamp(trials * 2, 8, 18) + (short_days[next.day - 1] ? 4 : 0);
                sample_day(next, grid, forecast_seed, runs, end, plans, tried);
            } catch (const std::runtime_error &) {
                return {};
            }
            if (expired(end))
                return {};
            std::stable_sort(plans.begin(), plans.end(), [](const DayPlan &a, const DayPlan &b) {
                return day_objective(a.result) > day_objective(b.result);
            });
            for (const auto &plan : plans) {
                if (expired(end))
                    return {};
                if (next_beam.size() == width &&
                    cumulative_objective(plan.result, &prefix) < next_beam.back().objective)
                    break;
                retain_forecast(next_beam, extend_forecast(next, plan.result, heuristic, end, &prefix), width);
            }
        }
        if (next_beam.empty())
            return {};
        beam = std::move(next_beam);
    }
    if (expired(end) || int(beam.front().daily_types.size()) != depth)
        return {};
    return std::move(beam.front());
}

inline Json refine_day(const Game &game, Json initial, int trials, int seed,
                       Deadline start, Deadline end, LookaheadOptions lookahead,
                       const AlnsOptions &options, ForecastFinalists *finalists = nullptr,
                       bool adaptive_finalists = false) {
    const auto refinement_start = Clock::now();
    if (end - refinement_start < std::chrono::milliseconds(3)) {
        plan_report(initial)["alns_termination"] = "insufficient_time";
        return initial;
    }
    if (options.iterations <= 0 || game.spots.empty() ||
        std::none_of(game.agents.begin(), game.agents.end(), [](const Agent &a) { return a.patrol; })) {
        plan_report(initial)["alns_termination"] = options.iterations <= 0 ? "disabled" : "no_patrol_or_spots";
        return initial;
    }
    const auto &initial_report = initial.at("report");
    Grid grid(game);
    auto actions = parse_actions(game, initial.at("actions"));
    DayPlan incumbent{std::move(actions), {}};
    incumbent.result = simulate(game, grid, incumbent.actions);
    const auto start_score = day_objective(incumbent.result);
    const auto seed_brands = incumbent.result.global_types;
    const auto model = CoverageModel(game);
    const auto warm = joint_seed(game, grid, incumbent.actions, model);
    if (!warm || warm->objective(model) != start_score) {
        plan_report(initial)["alns_termination"] = "warm_start_mismatch";
        return initial;
    }

    int depth = std::min(game.days - game.day + 1, std::max(2, lookahead.depth));
    if (initial_report.contains("lookahead")) {
        const auto &reference = initial_report.at("lookahead");
        const int completed = reference.at("completed_depth").integer();
        if (completed >= 2)
            depth = completed;
    }

    const auto reserve = depth == 1 ? (end - refinement_start) / 20 : (end - refinement_start) * 2 / 5;
    const auto search_end = end - reserve;
    const AlnsOptions tuned = alns_day_options(game, options);
    AlnsStats stats;
    const auto worker_start = Clock::now();
    auto workers = run_alns_workers(game, grid, model, tuned, *warm, seed, search_end);
    const double search_seconds = std::chrono::duration<double>(Clock::now() - worker_start).count();
    auto combined = std::move(workers.front());
    stats.merge(combined.stats);
    for (size_t i = 1; i < workers.size(); ++i) {
        auto &work = workers[i];
        stats.merge(work.stats);
        std::move(work.scores.begin(), work.scores.end(), std::back_inserter(combined.scores));
        std::move(work.terminals.begin(), work.terminals.end(), std::back_inserter(combined.terminals));
    }
    std::stable_sort(combined.scores.begin(), combined.scores.end(), [](const auto &a, const auto &b) {
        return std::tie(a.score, a.ready) > std::tie(b.score, b.ready);
    });
    std::stable_sort(combined.terminals.begin(), combined.terminals.end(), [](const auto &a, const auto &b) {
        return std::tie(a.score[0], a.score[1], a.ready, a.score[2]) >
               std::tie(b.score[0], b.score[1], b.ready, b.score[2]);
    });

    const auto forecast_start = Clock::now();
    auto incumbent_forecast = combined.scores.empty() ? std::nullopt :
        alns_forecast(game, incumbent.result, depth, trials, seed, lookahead.heuristic, end);
    auto selected_rank = incumbent_forecast ?
        std::make_pair(incumbent_forecast->objective, incumbent_forecast->readiness) :
        std::make_pair(start_score, Readiness{});
    if (incumbent_forecast && initial_report.contains("lookahead")) {
        const auto &reference = initial_report.at("lookahead");
        if (reference.at("completed_depth").integer() == depth) {
            const auto &key = reference.at("forecast_objective").array();
            Objective original{key[0].integer(), key[1].integer(), key[2].integer()};
            const auto &values = reference.at("forecast_readiness").array();
            Readiness readiness{values[0].number(), values[1].number(),
                                values[2].number(), values[3].number()};
            selected_rank = std::max(selected_rank, std::make_pair(original, readiness));
        }
    }
    const auto baseline_forecast = selected_rank.first;

    bool changed = false;
    std::set<size_t> checked;
    constexpr int forecast_limit = 16;
    constexpr int extra_limit = 8;
    int last_update = forecast_limit;
    double longest_forecast = 0;
    Json::Array progression;
    auto can_forecast = [&] {
        if (stats.forecasts < forecast_limit)
            return !expired(end);
        if (!adaptive_finalists || depth == 1 || stats.forecasts >= forecast_limit + extra_limit ||
            stats.forecasts - last_update >= 5)
            return false;
        const auto remaining = std::chrono::duration<double>(end - Clock::now()).count();
        return remaining > 1.25 * longest_forecast + 0.05;
    };
    for (size_t i = 0; incumbent_forecast && can_forecast() &&
                       i < std::max(combined.scores.size(), combined.terminals.size()); ++i) {
        for (const auto *pool : {&combined.scores, &combined.terminals}) {
            if (!can_forecast())
                break;
            if (i >= pool->size())
                continue;
            const auto &entry = (*pool)[i];
            if (!checked.insert(entry.signature).second)
                continue;
            const bool extra = stats.forecasts >= forecast_limit;
            if (extra && entry.score < day_objective(incumbent.result))
                continue;
            if (game.day == game.days && entry.score <= start_score)
                continue;
            auto moves = entry.routes.actions();
            Result result;
            const auto validation_start = Clock::now();
            ++stats.validation_attempts;
            try {
                result = simulate(game, grid, moves);
            } catch (const std::runtime_error &) {
                ++stats.simulator_rejected;
                stats.validation_seconds += std::chrono::duration<double>(Clock::now() - validation_start).count();
                continue;
            }
            stats.validation_seconds += std::chrono::duration<double>(Clock::now() - validation_start).count();
            if (day_objective(result) != entry.score ||
                !std::includes(result.global_types.begin(), result.global_types.end(),
                               seed_brands.begin(), seed_brands.end())) {
                ++stats.simulator_rejected;
                continue;
            }
            if (extra && !preserves_coverage(result, incumbent.result))
                continue;
            ++stats.forecasts;
            const auto evaluation_start = adaptive_finalists ? Clock::now() : Deadline{};
            auto evaluated = alns_forecast(game, result, depth, trials, seed, lookahead.heuristic, end);
            if (adaptive_finalists)
                longest_forecast = std::max(longest_forecast,
                    std::chrono::duration<double>(Clock::now() - evaluation_start).count());
            if (finalists && evaluated)
                finalists->retain(moves, result, *evaluated);
            if (!evaluated || (extra && !preserves_forecast_coverage(*evaluated, *incumbent_forecast)) ||
                std::tie(evaluated->objective, evaluated->readiness) <=
                              std::tie(selected_rank.first, selected_rank.second)) {
                ++stats.forecast_rejected;
                continue;
            }
            incumbent = {std::move(moves), std::move(result)};
            selected_rank = {evaluated->objective, evaluated->readiness};
            incumbent_forecast = std::move(evaluated);
            changed = true;
            ++stats.forecast_updates;
            if (adaptive_finalists) {
                last_update = std::max(forecast_limit, stats.forecasts);
                progression.emplace_back(Json::Object{{"seconds", std::chrono::duration<double>(Clock::now() - start).count()},
                    {"source", extra ? "additional_finalist" : "baseline_finalist"},
                    {"score", objective_json(day_objective(incumbent.result))},
                    {"forecast", objective_json(selected_rank.first)}});
            }
        }
    }
    const double forecast_seconds = std::chrono::duration<double>(Clock::now() - forecast_start).count();
    const char *termination = expired(end) ? "deadline" :
        stats.forecasts >= forecast_limit ? "forecast_limit" :
        !incumbent_forecast ? "no_completed_baseline_forecast" : "candidate_pool_exhausted";
    auto result = changed ? serialize_plan(game, grid, incumbent,
                        initial_report.at("candidate_layouts_checked").integer(), start) : std::move(initial);
    auto &output_report = plan_report(result);
    if (changed && initial_report.contains("layout_termination"))
        output_report["layout_termination"] = initial_report.at("layout_termination");
    if (changed && output_report.find("lookahead") == output_report.end() &&
        initial_report.contains("lookahead")) {
        auto details = initial_report.at("lookahead").object();
        write_forecast(details, incumbent_forecast->objective, incumbent_forecast->readiness,
                       incumbent_forecast->daily_types);
        output_report["lookahead"] = std::move(details);
    }
    auto alns = stats_report(stats, std::chrono::duration<double>(Clock::now() - refinement_start).count()).object();
    alns["initial_score"] = objective_json(start_score);
    alns["objective"] = objective_json(day_objective(incumbent.result));
    alns["baseline_forecast"] = objective_json(baseline_forecast);
    alns["selected_forecast"] = objective_json(selected_rank.first);
    alns["forecast_depth"] = incumbent_forecast ? depth : 0;
    alns["changed_plan"] = changed;
    alns["termination"] = termination;
    alns["iteration_limit_per_worker"] = tuned.iterations;
    alns["cooling_iterations"] = tuned.cooling_iterations > 0 ? tuned.cooling_iterations : tuned.iterations;
    alns["worker_search_seconds"] = search_seconds;
    alns["forecast_and_validation_seconds"] = forecast_seconds;
    alns["score_pool_size"] = int(combined.scores.size());
    alns["terminal_pool_size"] = int(combined.terminals.size());
    if (adaptive_finalists) {
        alns["additional_forecasts"] = std::max(0, stats.forecasts - forecast_limit);
        alns["adaptive_forecast_cap"] = depth == 1 ? forecast_limit : forecast_limit + extra_limit;
        alns["incumbent_progression"] = std::move(progression);
    }
    output_report["optimizer_seconds"] = std::chrono::duration<double>(Clock::now() - start).count();
    output_report["alns"] = std::move(alns);
    return result;
}

inline Json solve_day(const Game &game, int trials, int seed, Deadline start, Deadline end,
                      LookaheadOptions lookahead, const AlnsOptions &alns,
                      ForecastFinalists *finalists = nullptr, bool adaptive_finalists = false) {
    if (!alns.iterations) {
        auto plan = lookahead_plan(game, trials, seed, start, end, lookahead, finalists);
        plan_report(plan)["alns_termination"] = "disabled";
        return plan;
    }
    const auto seed_end = start + (end - start) * 3 / 5;
    auto seed_plan = lookahead_plan(game, trials, seed, start, seed_end, lookahead, finalists);
    return refine_day(game, std::move(seed_plan), trials, seed, start, end, lookahead, alns,
                      finalists, adaptive_finalists);
}
} // namespace hexudon
