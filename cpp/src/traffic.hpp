#pragma once
#include "robust_forecast.hpp"
#include "adaptive_search.hpp"
#include "traffic_recovery.hpp"

namespace hexudon {

struct RouteCuts {
    std::vector<int> cells, times, wait, expense;
    std::vector<BoardMask> before, after;

    RouteCuts(const Game &game, const Grid &grid, size_t agent,
              const RouteActions &row, const RoadGuide &guide)
        : cells{game.agents[agent].position}, times{0}, wait{0}, expense{0},
          before(row.size() + 1), after(row.size() + 1) {
        for (auto action : row) {
            const int origin = cells.back();
            const int travel = action.move ? grid.times[origin] : action.value;
            cells.push_back(action.move ? action.value : origin);
            times.push_back(times.back() + travel);
            wait.push_back(wait.back() + (action.move ? 0 : travel));
            expense.push_back(expense.back() + guide.weights[origin]);
        }
        for (size_t i = 0; i < cells.size(); ++i) {
            if (i)
                before[i] = before[i - 1];
            int spot = game.spot_at[cells[i]];
            if (spot >= 0)
                before[i].set(spot);
        }
        for (size_t i = cells.size(); i > 0; --i) {
            if (i < cells.size())
                after[i - 1] = after[i];
            int spot = game.spot_at[cells[i - 1]];
            if (spot >= 0)
                after[i - 1].set(spot);
        }
    }
};

struct TrafficPlan {
    JointRoutes routes;
    Objective score;
    std::vector<int> road_use;
    int congestion;
    double terminal;
    size_t signature;
    const char *operator_name;
};

struct SpliceWindow {
    size_t agent, first, last;
    int via;
    bool release;
    int rank;
};

class TrafficSearch {
    const Game &game;
    const Grid &grid;
    const CoverageModel &coverage;
    const RoadGuide &guide;
    const TrafficOptions &options;
    TrafficSearchStats &stats;
    Deadline end;
    std::vector<TrafficPlan> finalists;
    std::vector<TrafficPlan> positioned;
    std::vector<std::pair<int, int>> priority_spots;

    double terminal_value(const JointRoutes &routes, int congestion) const {
        if (game.day == game.days)
            return 0;
        double value = -0.055 * congestion;
        const int reserve = std::min(game.capacity, game.steps * 2 / 3);
        for (const auto &route : routes.patrols) {
            if (!route)
                continue;
            int supply = game.width + game.height;
            for (int other : routes.tanker->end_cells)
                if (other >= 0)
                    supply = std::min(supply, hex_distance(game.width, route->position, other));
            value += std::min(route->fuel, reserve) * 0.5 -
                     std::max(0, reserve - route->fuel) * 0.045 * supply;
            if (game.terrain[route->position] == "road")
                value -= 5;
        }
        for (const auto &s : game.spots) {
            int closest = game.width + game.height;
            for (const auto &route : routes.patrols)
                if (route)
                    closest = std::min(closest, hex_distance(game.width, route->position, s.cell));
            value -= 0.4 * closest;
        }
        for (auto [cell, priority] : priority_spots) {
            double earliest = game.width + game.height;
            for (const auto &route : routes.patrols)
                if (route)
                    earliest = std::min(earliest, hex_distance(game.width, route->position, cell) +
                                                std::max(0, reserve / 2 - route->fuel) * 0.25);
            value -= 0.15 * priority * earliest;
        }
        return value;
    }

    static size_t signature(const JointRoutes &routes) {
        size_t hash = 0xcbf29ce484222325ULL;
        for (size_t i = 0; i < routes.patrols.size(); ++i) {
            const auto &row = routes.patrols[i] ? routes.patrols[i]->actions : routes.tanker->actions[i];
            for (auto action : row)
                hash = (hash ^ (unsigned(action.value) * 2U + action.move)) * 0x100000001b3ULL;
            hash *= 0x100000001b3ULL;
        }
        return hash;
    }

    TrafficPlan create(JointRoutes routes, std::vector<int> road_use, const char *operator_name) const {
        auto score = routes.objective(coverage);
        int congestion = guide.cost(road_use);
        double terminal = terminal_value(routes, congestion);
        size_t key = signature(routes);
        return {std::move(routes), score, std::move(road_use), congestion, terminal, key, operator_name};
    }

    void remember(const TrafficPlan &candidate) {
        auto key = [](const TrafficPlan &c) { return std::tie(c.score, c.terminal); };
        if (finalists.size() == 32 && key(candidate) <= key(finalists.back()))
            return;
        if (std::any_of(finalists.begin(), finalists.end(), [&](const TrafficPlan &c) {
                return c.signature == candidate.signature;
            }))
            return;
        auto position = std::find_if(finalists.begin(), finalists.end(),
                                     [&](const TrafficPlan &c) { return key(candidate) > key(c); });
        finalists.insert(position, candidate);
        if (finalists.size() > 32)
            finalists.pop_back();
    }

    void remember_position(const TrafficPlan &candidate) {
        auto key = [](const TrafficPlan &c) {
            return std::make_tuple(c.score[0], c.score[1], c.terminal, c.score[2]);
        };
        if (positioned.size() == 16 && key(candidate) <= key(positioned.back()))
            return;
        auto same_position = [&](const TrafficPlan &other) {
            for (size_t i = 0; i < candidate.routes.patrols.size(); ++i) {
                const auto &route = candidate.routes.patrols[i];
                if (route && route->position != other.routes.patrols[i]->position)
                    return false;
            }
            return candidate.routes.tanker->end_cells == other.routes.tanker->end_cells;
        };
        auto previous = std::find_if(positioned.begin(), positioned.end(), same_position);
        if (previous != positioned.end()) {
            if (key(candidate) <= key(*previous))
                return;
            positioned.erase(previous);
        }
        auto position = std::find_if(positioned.begin(), positioned.end(),
                                     [&](const TrafficPlan &c) { return key(candidate) > key(c); });
        positioned.insert(position, candidate);
        if (positioned.size() > 16)
            positioned.pop_back();
    }

    std::optional<TrafficPlan> splice(const TrafficPlan &base, const RouteCuts &cuts,
                                      const SpliceWindow &window, const Alternative &head,
                                      const Alternative &tail, bool keep_times, const char *operator_name) {
        const size_t agent = window.agent;
        const auto &old = base.routes.patrols[agent] ? base.routes.patrols[agent]->actions :
                                                     base.routes.tanker->actions[agent];
        const int original = cuts.times[window.last] - cuts.times[window.first];
        const int replacement = head.time + tail.time;
        const int padding = keep_times ? std::max(0, original - replacement) : 0;
        int extra = std::max(0, cuts.times.back() + replacement + padding - original - game.steps);
        if (extra > cuts.wait.back() - cuts.wait[window.last] + cuts.wait[window.first])
            return {};
        RouteActions route(old.begin(), old.begin() + window.first);
        const size_t cut = route.size();
        for (int cell : head.nodes)
            route.push_back({true, cell});
        for (int cell : tail.nodes)
            route.push_back({true, cell});
        if (padding) {
            // When possible, wait on the latest plain in the replacement.
            size_t wait_at = route.size();
            int cell = route.size() == cut ? cuts.cells[cut] : route.back().value;
            while (game.terrain[cell] == "road" && wait_at > cut) {
                --wait_at;
                cell = wait_at == cut ? cuts.cells[cut] : route[wait_at - 1].value;
            }
            route.insert(route.begin() + wait_at, {false, padding});
        }
        const size_t suffix = route.size();
        route.insert(route.end(), old.begin() + window.last, old.end());
        if (extra) {
            auto trim = [&](size_t first, size_t last) {
                for (size_t i = last; i > first && extra; --i) {
                    auto &action = route[i - 1];
                    if (!action.move) {
                        int removed = std::min(action.value, extra);
                        action.value -= removed;
                        extra -= removed;
                    }
                }
            };
            trim(suffix, route.size());
            trim(0, cut);
            route.erase(std::remove_if(route.begin(), route.end(), [](Command action) {
                return !action.move && action.value == 0;
            }), route.end());
        }
        if (extra)
            return {};
        ++stats.tested;
        auto joint = base.routes;
        if (game.agents[agent].patrol) {
            auto updated = trace_patrol(game, grid, agent, *joint.tanker, route);
            if (!updated)
                return {};
            updated->order = seed_order(game, *updated);
            joint.replace(agent, std::move(updated), coverage);
        } else {
            auto rows = joint.tanker->actions;
            rows[agent] = route;
            joint.tanker = std::make_shared<TankSchedule>(game, grid, rows);
            for (size_t id = 0; id < joint.patrols.size(); ++id) {
                if (!joint.patrols[id])
                    continue;
                const auto &prior = *joint.patrols[id];
                auto updated = trace_patrol(game, grid, id, *joint.tanker, prior.actions);
                if (!updated)
                    return {};
                updated->order = seed_order(game, *updated);
                joint.replace(id, std::move(updated), coverage);
            }
        }
        ++stats.feasible;
        auto road = base.road_use;
        for (auto [cell, stay] : route_occupancy(game, grid, agent, old))
            road[cell] -= stay;
        for (auto [cell, stay] : route_occupancy(game, grid, agent, route))
            road[cell] += stay;
        return create(std::move(joint), std::move(road), operator_name);
    }

    std::vector<SpliceWindow> spot_windows(const TrafficPlan &base, int target,
                                           const std::vector<RouteCuts> &rows) {
        std::vector<SpliceWindow> all;
        for (size_t id = 0; id < base.routes.patrols.size() && !expired(end); ++id) {
            if (!base.routes.patrols[id])
                continue;
            const auto &row = rows[id];
            BoardMask exclusive;
            for (const auto &hit : base.routes.patrols[id]->spots)
                if (base.routes.visitors[hit.spot] == 1 && base.routes.covered[coverage.brand[hit.spot]] == 1)
                    exclusive.set(hit.spot);
            std::vector<SpliceWindow> candidates;
            const auto &return_tree = paths.trees.tree(target, PathMode::fastest);
            for (size_t i = 0; i < row.cells.size() && !expired(end); ++i) {
                const int to_target = paths.trees.leg(row.cells[i], target).time;
                if (to_target > game.steps)
                    continue;
                for (size_t j = i; j < row.cells.size(); ++j) {
                    for (bool release : {false, true}) {
                        if (release && j + 1 != row.cells.size())
                            continue;
                        if (i == j && !release && row.cells[i] == target)
                            continue;
                        const int through = to_target + (release ? 0 : return_tree[row.cells[j]].time);
                        const int delta = through - (row.times[j] - row.times[i]);
                        const int transferable = row.wait[i] + row.wait.back() - row.wait[j] +
                                                 game.steps - row.times.back();
                        if (delta > transferable)
                            continue;
                        const auto kept = release ? row.before[i] : row.before[i] | row.after[j];
                        const int lost = int((exclusive & ~kept).count());
                        const int rank = 100 * lost + 4 * std::max(0, delta) + through +
                                         2 * int(release);
                        candidates.push_back({id, i, j, target, release, rank});
                    }
                }
            }
            auto width = std::min<size_t>(candidates.size(), 30);
            if (width) {
                std::partial_sort(candidates.begin(), candidates.begin() + width, candidates.end(),
                                  [](const SpliceWindow &a, const SpliceWindow &b) { return a.rank < b.rank; });
                all.insert(all.end(), candidates.begin(), candidates.begin() + width);
            }
        }
        std::stable_sort(all.begin(), all.end(),
                         [](const auto &a, const auto &b) { return a.rank < b.rank; });
        if (all.size() > 80)
            all.resize(80);
        return all;
    }

    std::vector<RouteCuts> cuts(const TrafficPlan &base) const {
        std::vector<RouteCuts> out;
        for (size_t id = 0; id < base.routes.patrols.size(); ++id) {
            const auto &patrol = base.routes.patrols[id];
            out.emplace_back(game, grid, id, patrol ? patrol->actions : base.routes.tanker->actions[id], guide);
        }
        return out;
    }

    template <typename Consume>
    void try_window(const TrafficPlan &base, const RouteCuts &row,
                    const SpliceWindow &choice, const char *operator_name, Consume consume) {
        if (expired(end))
            return;
        ++stats.windows;
        const auto &first = paths.get(row.cells[choice.first], choice.via, end);
        const int destination = choice.release ? choice.via : row.cells[choice.last];
        const auto &second = paths.get(choice.via, destination, end);
        for (const auto &head : first) {
            for (const auto &tail : second) {
                if (expired(end))
                    return;
                int original = row.times[choice.last] - row.times[choice.first];
                for (bool keep : {true, false}) {
                    if (!keep && head.time + tail.time >= original)
                        break;
                    auto changed = splice(base, row, choice, head, tail, keep, operator_name);
                    if (changed && changed->signature != base.signature)
                        consume(std::move(*changed));
                }
            }
        }
    }

public:
    AlternativePaths paths;

    TrafficSearch(const Game &game, const Grid &grid, const CoverageModel &coverage,
                  const RoadGuide &guide, const TrafficOptions &opts, const TankSchedule &tank,
                  TrafficSearchStats &stats, Deadline end)
        : game(game), grid(grid), coverage(coverage), guide(guide), options(opts), stats(stats), end(end),
          paths(game, grid, guide, tank, opts, stats) {}

    TrafficPlan initial(JointRoutes seed, const Result &result) const {
        return create(std::move(seed), result.road_stay, "stage2");
    }

    void add_alns(const JointRoutes &routes, const char *operator_name = "traffic_alns") {
        std::vector<int> stay(game.terrain.size());
        for (size_t id = 0; id < routes.patrols.size(); ++id) {
            const auto &patrol = routes.patrols[id];
            for (auto [cell, time] : route_occupancy(game, grid, id,
                                  patrol ? patrol->actions : routes.tanker->actions[id]))
                stay[cell] += time;
        }
        remember(create(routes, std::move(stay), operator_name));
    }

    void recover(const TrafficPlan &initial) {
        std::vector<TrafficPlan> beam{initial};
        const BoardMask seed_brands = initial.routes.brands & coverage.new_global;
        std::set<size_t> searched{initial.signature};
        for (int layer = 0; layer < 3 && !beam.empty() && !expired(end); ++layer) {
            std::vector<TrafficPlan> next;
            for (const auto &base : beam) {
                if (expired(end))
                    break;
                auto rows = cuts(base);
                for (size_t id = 0; id < game.spots.size() && !expired(end); ++id) {
                    int brand = coverage.brand[id];
                    if (!coverage.new_daily[brand] || base.routes.brands[brand])
                        continue;
                    int target = game.spots[id].cell;
                    for (auto window : spot_windows(base, target, rows)) {
                        try_window(base, rows[window.agent], window, "targeted_splice", [&](TrafficPlan candidate) {
                            if (!candidate.routes.brands[brand] ||
                                (seed_brands & ~candidate.routes.brands).any() ||
                                candidate.score[1] < initial.score[1] - 1)
                                return;
                            if (!searched.insert(candidate.signature).second)
                                return;
                            if (candidate.score[1] >= initial.score[1])
                                remember(candidate);
                            if (candidate.score[1] > base.score[1])
                                ++stats.recovered;
                            // Keep distinct coverage sets for ejection chains.
                            auto same = std::find_if(next.begin(), next.end(), [&](const TrafficPlan &other) {
                                return other.routes.brands == candidate.routes.brands;
                            });
                            if (same == next.end())
                                next.push_back(std::move(candidate));
                            else if (std::tie(candidate.score, candidate.terminal) >
                                     std::tie(same->score, same->terminal))
                                *same = std::move(candidate);
                        });
                    }
                }
            }
            std::stable_sort(next.begin(), next.end(), [](const TrafficPlan &a, const TrafficPlan &b) {
                return std::tie(a.score, a.terminal) > std::tie(b.score, b.terminal);
            });
            if (int(next.size()) > options.beam)
                next.erase(next.begin() + options.beam, next.end());
            beam = std::move(next);
        }
    }

    void rebuild_missing(const TrafficPlan &base, Deadline deadline) {
        std::vector<std::tuple<int, size_t, int>> requests;
        for (size_t id = 0; id < base.routes.patrols.size(); ++id) {
            const auto &route = base.routes.patrols[id];
            if (!route)
                continue;
            for (size_t i = 0; i < game.spots.size(); ++i) {
                if (base.routes.brands[coverage.brand[i]] || !coverage.new_daily[coverage.brand[i]])
                    continue;
                int target = game.spots[i].cell;
                int closest = hex_distance(game.width, target, game.agents[id].position);
                for (const auto &stop : route->spots)
                    closest = std::min(closest, hex_distance(game.width, target, game.spots[stop.spot].cell));
                requests.emplace_back(closest, id, target);
            }
        }
        std::sort(requests.begin(), requests.end());
        for (auto [distance, agent, target] : requests) {
            (void)distance;
            if (expired(deadline))
                break;
            const auto &old = *base.routes.patrols[agent];
            std::vector<int> mandatory{target};
            for (const auto &visit : old.spots)
                if (base.routes.covered[coverage.brand[visit.spot]] == 1 &&
                    base.routes.visitors[visit.spot] == 1)
                    mandatory.push_back(game.spots[visit.spot].cell);
            if (mandatory.size() > 12)
                continue;
            auto replacements = reconstruct_tour(game, grid, *base.routes.tanker, agent, mandatory,
                                                  old, paths, deadline, stats);
            for (auto &row : replacements) {
                ++stats.tested;
                auto edited = trace_patrol(game, grid, agent, *base.routes.tanker, row);
                if (!edited)
                    continue;
                ++stats.feasible;
                edited->order = seed_order(game, *edited);
                auto joint = base.routes;
                joint.replace(agent, std::move(edited), coverage);
                if (joint.objective(coverage)[1] <= base.score[1])
                    continue;
                auto road = base.road_use;
                for (auto [cell, stay] : route_occupancy(game, grid, agent, old.actions))
                    road[cell] -= stay;
                for (auto [cell, stay] : route_occupancy(game, grid, agent, row))
                    road[cell] += stay;
                ++stats.recovered;
                remember(create(std::move(joint), std::move(road), "subset_reconstruction"));
            }
        }
    }

    void reassign_missing(const TrafficPlan &base, Deadline deadline) {
        std::vector<std::vector<int>> required(base.routes.patrols.size());
        for (size_t i = 0; i < required.size(); ++i)
            if (const auto &patrol = base.routes.patrols[i])
                for (auto visit : patrol->spots)
                    if (base.routes.covered[coverage.brand[visit.spot]] == 1 &&
                        base.routes.visitors[visit.spot] == 1)
                        required[i].push_back(game.spots[visit.spot].cell);

        struct Transfer {
            int cost, missing, exported;
            size_t first, other;
        };
        std::vector<Transfer> moves;
        auto gap_distance = [&](size_t car, int target) {
            int best = hex_distance(game.width, game.agents[car].position, target);
            for (int cell : required[car])
                best = std::min(best, hex_distance(game.width, cell, target));
            return best;
        };
        for (size_t spot = 0; spot < game.spots.size(); ++spot) {
            if (base.routes.brands[coverage.brand[spot]] || !coverage.new_daily[coverage.brand[spot]])
                continue;
            const int target = game.spots[spot].cell;
            for (size_t first = 0; first < required.size(); ++first)
                for (size_t other = 0; other < required.size(); ++other) {
                    if (first == other || !base.routes.patrols[other] ||
                        required[first].size() > 12 || required[other].size() >= 12)
                        continue;
                    for (int cell : required[first]) {
                        int cost = 2 * gap_distance(first, target) + gap_distance(other, cell) -
                                   int(required[first].size()) + int(required[other].size());
                        moves.push_back({cost, target, cell, first, other});
                    }
                }
        }
        std::stable_sort(moves.begin(), moves.end(), [](const Transfer &a, const Transfer &b) {
            return a.cost < b.cost;
        });
        for (size_t i = 0; i < std::min<size_t>(moves.size(), 28) && !expired(deadline); ++i) {
            const auto &transfer = moves[i];
            ++stats.joint_trials;
            auto left = required[transfer.first];
            *std::find(left.begin(), left.end(), transfer.exported) = transfer.missing;
            auto right = required[transfer.other];
            right.push_back(transfer.exported);
            const auto &old_left = *base.routes.patrols[transfer.first];
            const auto &old_right = *base.routes.patrols[transfer.other];
            auto first_routes = reconstruct_tour(game, grid, *base.routes.tanker, transfer.first,
                                                 left, old_left, paths, deadline, stats);
            if (first_routes.empty() || expired(deadline))
                continue;
            auto second_routes = reconstruct_tour(game, grid, *base.routes.tanker, transfer.other,
                                                  right, old_right, paths, deadline, stats);
            for (size_t a = 0; a < std::min<size_t>(first_routes.size(), 3) && !expired(deadline); ++a)
                for (size_t b = 0; b < std::min<size_t>(second_routes.size(), 3) && !expired(deadline); ++b) {
                    ++stats.tested;
                    auto one = trace_patrol(game, grid, transfer.first, *base.routes.tanker, first_routes[a]);
                    auto two = trace_patrol(game, grid, transfer.other, *base.routes.tanker, second_routes[b]);
                    if (!one || !two)
                        continue;
                    ++stats.feasible;
                    one->order = seed_order(game, *one);
                    two->order = seed_order(game, *two);
                    auto joint = base.routes;
                    joint.replace(transfer.first, std::move(one), coverage);
                    joint.replace(transfer.other, std::move(two), coverage);
                    if (joint.objective(coverage)[1] <= base.score[1])
                        continue;
                    ++stats.recovered;
                    add_alns(joint, "joint_subset_reassignment");
                }
        }
    }

    void reroute(const TrafficPlan &base) {
        auto rows = cuts(base);
        for (size_t id = 0; id < rows.size() && !expired(end); ++id) {
            const auto &row = rows[id];
            std::vector<SpliceWindow> windows;
            for (size_t i = 0; i + 2 < row.cells.size(); ++i)
                for (size_t j = i + 2; j < std::min(row.cells.size(), i + 12); ++j) {
                    int spent = row.times[j] - row.times[i];
                    int minimum = paths.trees.leg(row.cells[i], row.cells[j]).time;
                    int expense = row.expense[j] - row.expense[i];
                    if (spent >= minimum && (expense || spent > minimum) && row.cells[i] != row.cells[j])
                        windows.push_back({id, i, j, row.cells[j], false,
                                           -expense - 4 * (spent - minimum)});
                }
            size_t count = std::min<size_t>(windows.size(), 14);
            std::partial_sort(windows.begin(), windows.begin() + count, windows.end(),
                              [](const auto &a, const auto &b) { return a.rank < b.rank; });
            for (size_t i = 0; i < count && !expired(end); ++i)
                try_window(base, row, windows[i], "path_substitution", [&](TrafficPlan candidate) {
                    if (candidate.score >= base.score && (candidate.terminal > base.terminal ||
                                                         candidate.score > base.score)) {
                        ++stats.reroutes;
                        remember(candidate);
                    }
                });
        }
    }

    void prepare(const TrafficPlan &base, std::vector<std::pair<int, int>> spots) {
        priority_spots = std::move(spots);
        auto rows = cuts(base);
        for (size_t id = 0; id < rows.size() && !expired(end); ++id) {
            if (!base.routes.patrols[id])
                continue;
            const auto &row = rows[id];
            for (size_t cut = row.cells.size(); cut > 0 && !expired(end); --cut) {
                size_t origin = cut - 1;
                const auto left = game.steps - row.times[origin];
                if (left < 1 || left > game.steps * 2 / 3)
                    continue;
                for (auto [target, priority] : priority_spots) {
                    (void)priority;
                    if (expired(end))
                        break;
                    SpliceWindow release{id, origin, row.cells.size() - 1, target, true, 0};
                    const auto &approaches = paths.get(row.cells[origin], target, end);
                    for (const auto &travel : approaches) {
                        auto partial = paths.approach(row.cells[origin], travel, left);
                        if (partial.nodes.empty() || partial.nodes.back() == row.cells.back())
                            continue;
                        auto plan = splice(base, row, release, partial, {}, false, "terminal_reposition");
                        if (plan && plan->score[0] == base.score[0] && plan->score[1] == base.score[1])
                            remember_position(*plan);
                    }
                }
            }
        }
    }

    std::vector<TrafficPlan> candidates() {
        if (positioned.empty())
            return std::move(finalists);
        std::vector<TrafficPlan> output;
        for (size_t i = 0; i < std::max(finalists.size(), positioned.size()); ++i) {
            if (i < positioned.size())
                output.push_back(std::move(positioned[i]));
            if (i < finalists.size())
                output.push_back(std::move(finalists[i]));
        }
        return output;
    }
};

inline Json traffic_stats_json(const TrafficSearchStats &stats, double seconds) {
    return Json::Object{
        {"seconds", seconds}, {"windows", double(stats.windows)}, {"tested", double(stats.tested)},
        {"feasible", double(stats.feasible)}, {"cache_calls", double(stats.cache_calls)},
        {"cache_hits", double(stats.cache_hits)}, {"alternatives", double(stats.alternatives)},
        {"dominated", double(stats.dominated)}, {"capped", double(stats.capped)},
        {"pathfinding_seconds", stats.route_seconds}, {"forecast_seconds", stats.forecast_seconds},
        {"validation_seconds", stats.validation_seconds}, {"serialization_seconds", stats.serialization_seconds},
        {"final_checks", double(stats.final_checks)}, {"forecast_reject", double(stats.forecast_reject)},
        {"recovered_proposals", stats.recovered}, {"reroute_proposals", stats.reroutes},
        {"tour_labels", double(stats.tour_labels)},
        {"focused_layouts", stats.focused_layouts},
        {"joint_trials", stats.joint_trials},
        {"alns_iterations", stats.alns_iterations}};
}

inline bool short_budget(const Game &game, int offset, int percentage = 75) {
    if (offset + game.day > game.days || game.day_steps.empty())
        return false;
    auto schedule = game.day_steps;
    auto middle = schedule.begin() + schedule.size() / 2;
    std::nth_element(schedule.begin(), middle, schedule.end());
    return 100LL * game.day_steps[game.day - 1 + offset] <= 1LL * percentage * *middle;
}

inline std::vector<std::pair<int, int>> priority_spots_for_next_day(const Game &game,
    const Result &seed_plan, int seed, Deadline deadline) {
    auto next = advance_day(game, seed_plan);
    Grid grid(next);
    std::vector<DayPlan> plans;
    int tried = 0;
    const auto next_seed = int(((unsigned(seed) + 1U) ^ 0x2e8fU) & 0x7fffffffU);
    try {
        sample_day(next, grid, next_seed, 8, deadline, plans, tried);
    } catch (const std::runtime_error &) {
        return {};
    }
    auto key = [](const DayPlan &a, const DayPlan &b) {
        return day_objective(a.result) > day_objective(b.result);
    };
    std::stable_sort(plans.begin(), plans.end(), key);
    std::vector<std::pair<int, int>> targets;
    for (const auto &spot : game.spots) {
        int missed = 0;
        for (size_t i = 0; i < std::min<size_t>(4, plans.size()); ++i)
            missed += !plans[i].result.day_types.count(spot.chain);
        if (missed > 0)
            targets.emplace_back(spot.cell, missed);
    }
    std::stable_sort(targets.begin(), targets.end(),
                     [](auto a, auto b) { return a.second > b.second; });
    if (targets.size() > 8)
        targets.resize(8);
    return targets;
}

inline std::optional<Forecast> refine_next_day(const Game &game, const Result &current,
    int trials, int seed, TerminalHeuristic heuristic, Deadline deadline) {
    auto prefix = extend_forecast(game, current, heuristic, deadline);
    const auto &next = prefix.next;
    Grid grid(next);
    int tried = 0;
    const auto next_seed = int(((unsigned(seed) + 1U) ^ 0x2e8fU) & 0x7fffffffU);
    std::vector<DayPlan> plans;
    try {
        sample_day(next, grid, next_seed, std::clamp(trials * 3, 12, 20), deadline, plans, tried);
    } catch (const std::runtime_error &) {
        return {};
    }
    if (plans.empty() || expired(deadline))
        return {};
    auto best = std::max_element(plans.begin(), plans.end(), [](const DayPlan &a, const DayPlan &b) {
        return day_objective(a.result) < day_objective(b.result);
    });
    Forecast answer = extend_forecast(next, best->result, heuristic, deadline, &prefix);
    const CoverageModel model(next);
    auto warm = joint_seed(next, grid, best->actions, model);
    if (!warm || warm->objective(model) != day_objective(best->result))
        return answer;
    AlnsOptions short_search;
    short_search.iterations = 180;
    AlnsSearch solver(next, grid, model, short_search, deadline,
                      unsigned(next_seed) ^ 0x515093U);
    auto proposals = solver.run(*warm);
    for (const auto &entry : proposals.scores) {
        if (expired(deadline))
            break;
        Result result;
        try {
            result = simulate(next, grid, entry.routes.actions());
        } catch (const std::runtime_error &) {
            continue;
        }
        if (day_objective(result) != entry.score)
            continue;
        auto forecast = extend_forecast(next, result, heuristic, deadline, &prefix);
        if (better_forecast(forecast, answer))
            answer = std::move(forecast);
    }
    return expired(deadline) ? std::nullopt : std::optional<Forecast>(std::move(answer));
}

inline void focused_repair(const Game &game, const Grid &grid, const Result &seed,
    const CoverageModel &coverage, const RoadGuide &guide, int seed_rng, Deadline deadline,
    TrafficSearchStats &stats, TrafficSearch &search) {
    std::set<std::string> targets;
    for (const auto &spot : game.spots)
        if (!seed.day_types.count(spot.chain))
            targets.insert(spot.chain);
    if (targets.empty())
        return;
    auto layouts = hub_layouts(game, grid, 10, seed_rng ^ 0x517f29, deadline, true);
    auto anchors = compute_sector_anchors(game);
    std::vector<DayPlan> plans;
    unsigned index = 0;
    for (const auto &brand : targets) {
        for (size_t i = 0; i < layouts.size() && !expired(deadline); ++i) {
            auto routes = run_layout(game, grid, layouts[i], anchors,
                int((unsigned(seed_rng) + 0x9c31U + 1021U * index++) & 0x7fffffffU), deadline, &brand);
            try {
                auto result = simulate(game, grid, routes);
                ++stats.focused_layouts;
                if (result.day_types.count(brand) && result.day_types.size() + 2 >= seed.day_types.size())
                    plans.push_back({std::move(routes), std::move(result)});
            } catch (const std::runtime_error &) {
                continue;
            }
        }
        if (expired(deadline))
            break;
    }
    std::stable_sort(plans.begin(), plans.end(), [](const auto &a, const auto &b) {
        return day_objective(a.result) > day_objective(b.result);
    });
    AlnsOptions options;
    options.iterations = 160;
    for (size_t i = 0; i < std::min<size_t>(plans.size(), 5) && !expired(deadline); ++i) {
        const auto &plan = plans[i];
        auto warm = joint_seed(game, grid, plan.actions, coverage);
        if (!warm)
            continue;
        if (plan.result.day_types.size() >= seed.day_types.size())
            search.add_alns(*warm, "focused_layout");
        AlnsSearch local(game, grid, coverage, options, deadline,
                         unsigned(seed_rng) ^ (0xc525dU + unsigned(i) * 0x9e3779b9U), &guide.weights);
        auto proposals = local.run(*warm);
        stats.alns_iterations += proposals.stats.iterations;
        for (const auto &candidate : proposals.scores)
            if (candidate.score[1] >= int(seed.day_types.size()))
                search.add_alns(candidate.routes, "focused_alns");
    }
}

inline Json traffic_refine(const Game &game, Json initial, int trials, int seed,
                            Deadline end, LookaheadOptions lookahead,
                            const AlnsOptions &alns, const TrafficOptions &opts,
                            ForecastFinalists *finalists = nullptr) {
    const auto start = Clock::now();
    if (!opts.enabled || end - start < std::chrono::milliseconds(20)) {
        plan_report(initial)["traffic_termination"] = opts.enabled ? "insufficient_time" : "disabled";
        return initial;
    }
    const auto &saved = initial.at("report");
    Grid grid(game);
    auto actions = parse_actions(game, initial.at("actions"));
    auto baseline = simulate(game, grid, actions);
    auto base_score = day_objective(baseline);
    const CoverageModel coverage(game);
    auto warm = joint_seed(game, grid, actions, coverage);
    if (!warm || warm->objective(coverage) != base_score) {
        plan_report(initial)["traffic_termination"] = "warm_start_mismatch";
        return initial;
    }
    auto have_all_brands = (coverage.new_daily & ~warm->brands).none();
    const bool prepare_short = short_budget(game, 1) || short_budget(game, 2);
    const bool move_endpoints = opts.preposition && short_budget(game, 1, 90);
    if (have_all_brands && !move_endpoints && (!opts.reroute || !prepare_short)) {
        plan_report(initial)["traffic_termination"] = "full_coverage";
        return initial;
    }

    TrafficSearchStats stats;
    const auto generation_end = start + (end - start) / 2;
    const auto recovery_end = opts.alns ? start + (generation_end - start) * 3 / 4 : generation_end;
    const RoadGuide guide(game, grid, baseline, opts, recovery_end);
    TrafficSearch search(game, grid, coverage, guide, opts, *warm->tanker, stats, recovery_end);
    auto entry = search.initial(std::move(*warm), baseline);
    if (move_endpoints)
        search.prepare(entry, priority_spots_for_next_day(game, baseline, seed, recovery_end));
    if (opts.reroute && (prepare_short || !opts.recovery))
        search.reroute(entry);
    if (opts.rebuild && !have_all_brands) {
        const auto begin = Clock::now();
        search.rebuild_missing(entry, begin + (recovery_end - begin) / 2);
    }
    if (opts.joint_rebuild && !have_all_brands) {
        const auto begin = Clock::now();
        search.reassign_missing(entry, begin + (recovery_end - begin) / 2);
    }
    if (opts.focused_restarts && !have_all_brands) {
        const auto begin = Clock::now();
        focused_repair(game, grid, baseline, coverage, guide, seed,
                       begin + (recovery_end - begin) * 2 / 3, stats, search);
    }
    if (opts.recovery && !have_all_brands && !expired(recovery_end))
        search.recover(entry);
    const bool recovery_timed_out = expired(recovery_end);
    if (opts.alns && !expired(generation_end)) {
        AlnsOptions local = alns;
        local.iterations = have_all_brands ? 60 : 145;
        AlnsSearch search_routes(game, grid, coverage, local, generation_end,
                                 unsigned(seed) ^ 0x298f51U, &guide.weights);
        auto proposals = search_routes.run(entry.routes);
        stats.alns_iterations += proposals.stats.iterations;
        for (const auto *pool : {&proposals.scores, &proposals.terminals})
            for (const auto &plan : *pool)
                search.add_alns(plan.routes);
    }
    const bool generation_timed_out = expired(generation_end);
    stats.route_seconds = search.paths.trees.build_seconds;
    auto candidates = search.candidates();

    int depth = std::min(game.days - game.day + 1, std::max(2, lookahead.depth));
    if (opts.long_forecast && prepare_short)
        depth = std::min(3, game.days - game.day + 1);
    const auto missing = (coverage.new_daily & ~entry.routes.brands).count();
    const bool roomy_successor = game.day < game.days && !game.day_steps.empty() &&
                                 4LL * game.day_steps[game.day] >= 5LL * game.steps;
    const bool repair_next = opts.refine_successor &&
        ((opts.preposition && short_budget(game, 1)) || (missing >= 2 && roomy_successor));
    if (repair_next)
        depth = 2;
    auto evaluate = [&](const Result &candidate) {
        if (repair_next)
            return refine_next_day(game, candidate, trials, seed, lookahead.heuristic, end);
        return alns_forecast(game, candidate, depth, trials, seed, lookahead.heuristic, end);
    };
    auto forecast_start = Clock::now();
    auto best = candidates.empty() ? std::nullopt : evaluate(baseline);
    Objective forecast_reference = best ? best->objective : base_score;
    if (best && saved.contains("alns")) {
        const auto &previous = saved.at("alns");
        if (previous.at("forecast_depth").integer() == depth) {
            const auto &score = previous.at("selected_forecast").array();
            forecast_reference = std::max(forecast_reference,
                                           Objective{score[0].integer(), score[1].integer(), score[2].integer()});
        }
    }
    stats.forecast_seconds = std::chrono::duration<double>(Clock::now() - forecast_start).count();

    std::optional<DayPlan> winner;
    const char *selected_operator = "stage2";
    std::map<std::string, int> evaluated_operators, improved_operators;
    std::set<std::tuple<std::vector<int>, std::vector<int>, int>> terminals;
    int validation_attempts = 0, validated_candidates = 0, incumbent_updates = 0;
    for (size_t i = 0; i < candidates.size() && best && !expired(end) && stats.final_checks < 14; ++i) {
        const auto &candidate = candidates[i];
        if (candidate.score[0] < base_score[0] || candidate.score[1] < base_score[1])
            continue;
        if (opts.require_daily_gain && candidate.score[0] == base_score[0] &&
            candidate.score[1] == base_score[1])
            continue;
        std::vector<int> positions, fuel;
        for (size_t id = 0; id < candidate.routes.patrols.size(); ++id) {
            const auto &route = candidate.routes.patrols[id];
            positions.push_back(route ? route->position : candidate.routes.tanker->end_cells[id]);
            fuel.push_back(route ? route->fuel / 4 : 0);
        }
        // Forecast a limited number of near-duplicate endpoints. The path
        // frontier itself preserves distinct coverage and road footprints.
        if (!terminals.emplace(std::move(positions), std::move(fuel), candidate.congestion / 10).second)
            continue;
        auto candidate_actions = candidate.routes.actions();
        auto validate = Clock::now();
        std::optional<Result> result;
        ++validation_attempts;
        try {
            result = simulate(game, grid, candidate_actions);
        } catch (const std::runtime_error &) {
            // Keep the exact incumbent when validation fails.
        }
        stats.validation_seconds += std::chrono::duration<double>(Clock::now() - validate).count();
        if (!result)
            continue;
        ++stats.final_checks;
        ++evaluated_operators[candidate.operator_name];
        if (day_objective(*result) != candidate.score || result->road_stay != candidate.road_use ||
            !std::includes(result->global_types.begin(), result->global_types.end(),
                           baseline.global_types.begin(), baseline.global_types.end()))
            continue;
        ++validated_candidates;
        forecast_start = Clock::now();
        auto forecast = evaluate(*result);
        stats.forecast_seconds += std::chrono::duration<double>(Clock::now() - forecast_start).count();
        if (finalists && forecast)
            finalists->retain(candidate_actions, *result, *forecast);
        // All candidates in this submission have the same response time.
        // Congestion and terminal estimates only choose which to simulate.
        if (!forecast || forecast->objective <= std::max(forecast_reference, best->objective)) {
            ++stats.forecast_reject;
            continue;
        }
        best = std::move(forecast);
        winner = DayPlan{std::move(candidate_actions), std::move(*result)};
        selected_operator = candidate.operator_name;
        ++incumbent_updates;
        ++improved_operators[selected_operator];
    }

    auto output = initial.object();
    if (winner) {
        auto serialize_start = Clock::now();
        output["actions"] = serialize_actions(game, winner->actions);
        output["official_actions"] = serialize_official_actions(game, grid, winner->actions);
        stats.serialization_seconds = std::chrono::duration<double>(Clock::now() - serialize_start).count();
        auto details = report(game, winner->result, saved.at("candidate_layouts_checked").integer(),
                              saved.at("optimizer_seconds").number()).object();
        for (const auto *key : {"lookahead", "alns", "layout_termination", "alns_termination"})
            if (saved.contains(key))
                details[key] = saved.at(key);
        if (details.count("lookahead")) {
            auto forecast = details["lookahead"].object();
            write_forecast(forecast, best->objective, best->readiness, best->daily_types);
            details["lookahead"] = std::move(forecast);
        }
        output["report"] = std::move(details);
    }
    auto &details = std::get<Json::Object>(output.at("report").value);
    const double elapsed = std::chrono::duration<double>(Clock::now() - start).count();
    details["optimizer_seconds"] = saved.at("optimizer_seconds").number() + elapsed;
    auto traffic = traffic_stats_json(stats, elapsed).object();
    traffic["seed_lookahead_alns_seconds"] = saved.at("optimizer_seconds");
    const double warm_alns = saved.contains("alns") ? saved.at("alns").at("seconds").number() : 0;
    traffic["seed_alns_seconds"] = warm_alns;
    traffic["seed_lookahead_seconds"] = std::max(0.0, saved.at("optimizer_seconds").number() - warm_alns);
    traffic["tree_queries"] = double(search.paths.trees.queries);
    traffic["tree_cache_hits"] = double(search.paths.trees.hits);
    traffic["changed_plan"] = winner.has_value();
    traffic["seed_score"] = objective_json(base_score);
    traffic["forecast_baseline"] = objective_json(forecast_reference);
    traffic["forecast_selected"] = objective_json(best ? std::max(forecast_reference, best->objective)
                                                       : forecast_reference);
    traffic["forecast_depth"] = best ? depth : 0;
    if (winner)
        write_forecast(traffic, best->objective, best->readiness, best->daily_types);
    traffic["selected_operator"] = selected_operator;
    traffic["candidate_pool_size"] = int(candidates.size());
    traffic["validation_attempts"] = validation_attempts;
    traffic["validated_candidates"] = validated_candidates;
    traffic["incumbent_updates"] = incumbent_updates;
    traffic["recovery_termination"] = recovery_timed_out ? "deadline" : "search_limits";
    traffic["generation_termination"] = generation_timed_out ? "deadline" : "search_limits";
    traffic["termination"] = expired(end) ? "deadline" :
        stats.final_checks >= 14 ? "forecast_limit" :
        !best ? (candidates.empty() ? "no_candidates" : "no_completed_baseline_forecast") :
        "candidate_pool_exhausted";
    Json::Object operator_counts;
    for (const auto &[name, checks] : evaluated_operators)
        operator_counts[name] = Json::Object{{"evaluated", checks},
                                            {"improved_incumbent", improved_operators[name]}};
    traffic["operators"] = std::move(operator_counts);
    details["traffic_search"] = std::move(traffic);
    return output;
}

inline void finalize_traffic_experiment(const Game &game, Json &plan, int trials, int seed,
                                        Deadline start, Deadline search_end, Deadline end,
                                        LookaheadOptions lookahead, const ForecastOptions &forecast,
                                        const ForecastFinalists &pool) {
    if (!forecast.telemetry || expired(end))
        return;
    const Grid grid(game);
    const auto actions = parse_actions(game, plan.at("actions"));
    const DayPlan incumbent{actions, simulate(game, grid, actions)};
    const DayPlan *selected = &incumbent;
    Json scenarios;
    if (forecast.robust) {
        constexpr int runs_per_scenario = 4;
        const auto point_fingerprint = action_fingerprint(plan.at("official_actions"));
        auto decision = robust_select(game, incumbent, pool, search_end, [&](const Result &today, const Game &next) {
            return alns_forecast(game, today, 2, trials, seed, lookahead.heuristic, search_end,
                                 &next, runs_per_scenario);
        });
        selected = decision.winner;
        scenarios = std::move(decision.scenarios);
        if (selected != &incumbent) {
            auto details = plan.at("report").object();
            plan = serialize_plan(game, grid, *selected,
                                  details.at("candidate_layouts_checked").integer(), start);
            auto &report = plan_report(plan);
            for (const auto *key : {"lookahead", "alns", "traffic_search", "layout_termination",
                                    "alns_termination", "traffic_termination"}) {
                auto saved = details.find(key);
                if (saved != details.end())
                    report[key] = std::move(saved->second);
            }
        }
        decision.detail["point_action_fingerprint"] = point_fingerprint;
        decision.detail["selected_action_fingerprint"] = action_fingerprint(plan.at("official_actions"));
        plan_report(plan)["robust_search"] = std::move(decision.detail);
    }
    if (!expired(end)) {
        auto telemetry = traffic_forecast_report(game, selected->result, plan.at("official_actions"),
                                                 forecast.predictor).object();
        if (!std::holds_alternative<std::nullptr_t>(scenarios.value))
            telemetry["scenarios"] = std::move(scenarios);
        plan_report(plan)["traffic_prediction"] = std::move(telemetry);
    }
    plan_report(plan)["optimizer_seconds"] = std::chrono::duration<double>(Clock::now() - start).count();
}

inline Deadline traffic_search_deadline(Deadline start, Deadline end, ForecastOptions forecast) {
    // A small slice of the same budget for binding telemetry to the final matrix.
    return forecast.telemetry ? end - std::min(Clock::duration(std::chrono::milliseconds(8)),
                                               (end - start) / 16) : end;
}

inline Json traffic_solve_until(Game &game, int trials, int seed, Deadline start, Deadline end,
                               LookaheadOptions lookahead, const AlnsOptions &alns,
                               const TrafficOptions &traffic, ForecastOptions forecast = {},
                               AdaptiveOptions adaptive = {}) {
    const auto search_end = traffic_search_deadline(start, end, forecast);
    configure_prediction(game, forecast.predictor, search_end);
    ForecastFinalists pool;
    auto *finalists = forecast.robust && game.prediction && game.day < game.days ? &pool : nullptr;
    // Give the checkpoint solver the identical budget and spend only its
    // remaining time on Stage 3.
    auto warm = solve_day(game, trials, seed, start, search_end, lookahead, alns, finalists, adaptive.finalists);
    auto plan = traffic_refine(game, std::move(warm), trials, seed, search_end, lookahead, alns, traffic, finalists);
    finalize_traffic_experiment(game, plan, trials, seed, start, search_end, end, lookahead, forecast, pool);
    improve_plan(game, plan, trials, seed, start, search_end, lookahead, alns, adaptive);
    return plan;
}
inline Json traffic_solve_day(Game &game, int trials, int seed, double seconds,
                               LookaheadOptions lookahead, const AlnsOptions &alns,
                               const TrafficOptions &traffic, ForecastOptions forecast = {},
                               AdaptiveOptions adaptive = {}) {
    const auto start = Clock::now();
    const auto end = start + std::chrono::duration_cast<Clock::duration>(std::chrono::duration<double>(seconds));
    return traffic_solve_until(game, trials, seed, start, end, lookahead, alns, traffic, forecast, adaptive);
}
} // namespace hexudon
