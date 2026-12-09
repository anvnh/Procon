#pragma once
#include "alns.hpp"

namespace hexudon {

struct ServingStats {
    int attempts = 0, feasible = 0, shortlisted = 0, accepted = 0, gain = 0;
    double seconds = 0;
};
using ServingCounts = std::array<ServingStats, size_t(ServingMove::count)>;

inline int serving_ceiling(const Game &game) {
    const int patrols = std::count_if(game.agents.begin(), game.agents.end(),
                                       [](const Agent &agent) { return agent.patrol; });
    int total = 0;
    for (const auto &spot : game.spots)
        total += std::min(spot.stock, patrols);
    return total;
}

inline bool AlnsSearch::serving_move(JointRoutes &trial, ServingMove method, bool endgame) {
    const size_t id = patrol_ids[random() % patrol_ids.size()];
    const auto before = trial;
    auto order = before.patrols[id]->order;
    const bool final = game.day == game.days;
    if (method == ServingMove::insert)
        return repair(trial, Repair::greedy, before, 1, true, int(id));

    if (method >= ServingMove::reorder && method <= ServingMove::pair) {
        const bool paired = method == ServingMove::pair;
        const Local op = method == ServingMove::reorder ? Local::two_opt :
                         method == ServingMove::relocate ? Local::relocate :
                         (random() & 1) ? Local::two_opt_star : Local::cross_exchange;
        if (!local_move(trial, op))
            return false;
        for (size_t car : patrol_ids) {
            if (expired(deadline))
                return false;
            if (trial.patrols[car] != before.patrols[car])
                repair(trial, Repair::greedy, before, paired ? 2 : 1, true, int(car));
        }
        return true;
    }

    if (method == ServingMove::rendezvous) {
        if (before.patrols[id]->refuels.empty())
            return false;
        // Rank insertions using the real arrival-time fuel model and leave the tanker route fixed.
        return repair(trial, Repair::fuel, before, 1, true, int(id));
    }

    if (method == ServingMove::substitute || method == ServingMove::compact) {
        double best = -1e30;
        auto cut = order.stops.end();
        for (size_t i = 0; i < order.stops.size(); ++i) {
            const auto &stop = order.stops[i];
            const int spot = game.spot_at[stop.cell];
            if (stop.rendezvous || spot < 0 ||
                (before.covered[model.brand[spot]] == 1 && before.visitors[spot] == 1))
                continue;
            const bool supplies_serving = before.visitors[spot] <= game.spots[spot].stock;
            if (method == ServingMove::compact && supplies_serving)
                continue;
            const int from = before_stop(game, id, order, i), to = after_stop(order, i + 1);
            const int detour = path_time(paths, from, stop.cell) + path_time(paths, stop.cell, to) -
                               path_time(paths, from, to);
            const double rank = detour - 3 * supplies_serving + 5 * random_unit(random);
            if (rank > best) {
                best = rank;
                cut = order.stops.begin() + i;
            }
        }
        if (cut == order.stops.end())
            return false;
        order.stops.erase(cut);
    } else if (method == ServingMove::suffix) {
        if (order.stops.empty())
            return false;
        // Reorder a short suffix. Keep the timed meetings that still enable its moves.
        const auto count = std::min<size_t>(2 + random() % 4, order.stops.size());
        std::shuffle(order.stops.end() - count, order.stops.end(), random);
    } else {
        order.preferred_path = PathMode(random() % 4);
    }

    if (final && (endgame || method == ServingMove::suffix)) {
        order.finish_at = -1;
        while (!order.stops.empty() && order.stops.back().rendezvous) {
            auto &last = order.stops.back();
            if (game.spot_at[last.cell] >= 0) {
                last.rendezvous = false;
                break;
            }
            order.stops.pop_back();
        }
    }
    if (!replace(trial, id, std::move(order)))
        return false;
    repair(trial, Repair::greedy, before, 2, true, int(id));
    return true;
}

struct ServingLabel {
    PatrolClock clock;
    RouteActions actions;
    BoardMask seen, brands;
    int servings = 0;
    double priority = 0;
};

inline bool AlnsSearch::serving_suffix(JointRoutes &trial, size_t id, int cutoff,
                                        int width, Deadline end) {
    const auto original = trial.patrols[id];
    auto others = trial;
    others.replace(id, {}, model);
    const auto required = trial.brands & ~others.brands & (model.new_daily | model.new_global);
    const auto &tank = *trial.tanker;
    const int destination = game.day < game.days ? original->position : -1;
    const int original_servings = trial.servings - others.servings;
    auto collect = [&](ServingLabel &label) {
        const int spot = game.spot_at[label.clock.position];
        if (spot >= 0 && !label.seen[spot]) {
            label.seen.set(spot);
            label.brands.set(model.brand[spot]);
            label.servings += others.visitors[spot] < game.spots[spot].stock;
        }
    };

    ServingLabel prefix{};
    prefix.clock = {game.agents[id].position, game.agents[id].fuel};
    collect(prefix);
    for (auto command : original->actions) {
        if (prefix.clock.time >= cutoff)
            break;
        if (command.move) {
            move_patrol(prefix.clock, command.value, game, grid, tank);
            collect(prefix);
        } else {
            command.value = std::min(command.value, cutoff - prefix.clock.time);
            wait_patrol(prefix.clock, prefix.clock.time + command.value, game, tank);
        }
        prefix.actions.push_back(command);
    }

    std::vector<int> useful, meetings;
    for (size_t spot = 0; spot < game.spots.size(); ++spot)
        if (!prefix.seen[spot] && (required[model.brand[spot]] || others.visitors[spot] < game.spots[spot].stock))
            useful.push_back(int(spot));
    if (prefix.servings + int(useful.size()) <= original_servings)
        return false;
    for (size_t cell = 0; cell < tank.visits.size(); ++cell)
        if (!tank.visits[cell].empty() && tank.visits[cell].back() > prefix.clock.time)
            meetings.push_back(int(cell));

    std::vector<int> nodes;
    auto drive = [&](ServingLabel &label, int target, PathMode mode) {
        const auto &leg = paths.leg(label.clock.position, target, mode);
        if (leg.time > game.steps - label.clock.time - path_time(paths, target, destination))
            return false;
        paths.path(label.clock.position, target, mode, nodes);
        for (int cell : nodes) {
            if (label.clock.fuel < grid.fuels[label.clock.position])
                return false;
            move_patrol(label.clock, cell, game, grid, tank);
            label.actions.push_back({true, cell});
            collect(label);
        }
        return true;
    };
    auto rank = [&](ServingLabel &label) {
        const int slack = game.steps - label.clock.time - path_time(paths, label.clock.position, destination);
        label.priority = 2.5 * (label.brands & required).count() + label.servings +
                         0.19 * slack + 0.015 * std::min(label.clock.fuel, 2 * slack + 3);
    };
    auto finish_key = [&](const ServingLabel &label) {
        return std::make_tuple(label.servings, destination >= 0 ? label.clock.fuel : 0, -label.clock.time);
    };

    std::optional<ServingLabel> best;
    std::vector<ServingLabel> beam{std::move(prefix)};
    for (size_t depth = 0; depth <= useful.size() + 3 && !beam.empty() && !expired(end); ++depth) {
        std::vector<ServingLabel> next;
        for (const auto &state : beam) {
            if (expired(end))
                break;
            if ((required & ~state.brands).none() && state.servings >= original_servings) {
                auto complete = state;
                if ((destination < 0 || drive(complete, destination, PathMode::fastest)) &&
                    complete.servings > original_servings && (!best || finish_key(complete) > finish_key(*best)))
                    best = std::move(complete);
            }
            for (int spot : useful) {
                if (expired(end))
                    break;
                if (state.seen[spot])
                    continue;
                const int target = game.spots[spot].cell;
                const auto &fast = paths.leg(state.clock.position, target);
                for (auto mode : {PathMode::fastest, PathMode::economical}) {
                    if (mode == PathMode::economical && paths.leg(state.clock.position, target, mode).fuel >= fast.fuel)
                        continue;
                    auto trial = state;
                    if (drive(trial, target, mode)) {
                        rank(trial);
                        next.push_back(std::move(trial));
                    }
                }
            }
            if (state.clock.fuel >= std::min(game.capacity * 2 / 3, game.steps - state.clock.time))
                continue;
            for (int cell : meetings) {
                if (expired(end))
                    break;
                const int arrival = state.clock.time + paths.leg(state.clock.position, cell).time;
                const int meeting = tank.meeting_after(cell, std::max(1, arrival));
                if (meeting + path_time(paths, cell, destination) >= game.steps - 1 || meeting - arrival > 4)
                    continue;
                auto trial = state;
                if (!drive(trial, cell, PathMode::fastest))
                    continue;
                if (meeting > trial.clock.time) {
                    trial.actions.push_back({false, meeting - trial.clock.time});
                    wait_patrol(trial.clock, meeting, game, tank);
                }
                if (trial.clock.fuel > state.clock.fuel && trial.clock.time > state.clock.time) {
                    rank(trial);
                    next.push_back(std::move(trial));
                }
            }
        }
        std::stable_sort(next.begin(), next.end(), [](const auto &a, const auto &b) { return a.priority > b.priority; });
        beam.clear();
        std::set<std::tuple<int, int, int, size_t>> seen;
        for (auto &label : next) {
            const auto shape = std::make_tuple(label.clock.position, label.clock.time / 2, label.clock.fuel / 4,
                                               std::hash<BoardMask>{}(label.seen));
            if (seen.insert(shape).second)
                beam.push_back(std::move(label));
            if (beam.size() >= size_t(width) || expired(end))
                break;
        }
    }
    if (!best)
        return false;
    auto rebuilt = trace_patrol(game, grid, id, tank, std::move(best->actions));
    if (!rebuilt)
        return false;
    rebuilt->order = seed_order(game, *rebuilt);
    trial.replace(id, std::move(rebuilt), model);
    return true;
}

inline bool AlnsSearch::serving_handoff(JointRoutes &trial, size_t patrol, int target_step, Deadline end) {
    const auto &old_tank = *trial.tanker;
    PatrolClock receiver{game.agents[patrol].position, game.agents[patrol].fuel};
    for (auto action : trial.patrols[patrol]->actions) {
        if (receiver.time >= target_step)
            break;
        if (action.move)
            move_patrol(receiver, action.value, game, grid, old_tank);
        else
            wait_patrol(receiver, receiver.time + action.value, game, old_tank);
    }
    if (receiver.time < target_step || receiver.time >= game.steps - 3 ||
        receiver.fuel >= game.capacity - 4)
        return false;

    for (size_t truck = 0; truck < game.agents.size() && !expired(end); ++truck) {
        if (game.agents[truck].patrol)
            continue;
        for (const int cutoff : {receiver.time / 2, receiver.time / 3, 0}) {
            if (expired(end))
                return false;
            auto actions = old_tank.actions;
            auto &row = actions[truck];
            row.clear();
            int cell = game.agents[truck].position;
            int time = 0;
            for (auto action : old_tank.actions[truck]) {
                if (time >= cutoff)
                    break;
                const int duration = action.move ? grid.times[cell] : std::min(action.value, cutoff - time);
                time += duration;
                if (action.move)
                    cell = action.value;
                else
                    action.value = duration;
                row.push_back(action);
            }
            const int drive = path_time(paths, cell, receiver.position);
            const int goal = game.day < game.days ? old_tank.end_cells[truck] : receiver.position;
            if (time + drive > receiver.time || receiver.time + path_time(paths, receiver.position, goal) > game.steps)
                continue;
            std::vector<int> nodes;
            paths.path(cell, receiver.position, PathMode::fastest, nodes);
            for (int node : nodes)
                row.push_back({true, node});
            if (time + drive < receiver.time)
                row.push_back({false, receiver.time - time - drive});
            paths.path(receiver.position, goal, PathMode::fastest, nodes);
            for (int node : nodes)
                row.push_back({true, node});

            auto candidate = trial;
            candidate.tanker = std::make_shared<TankSchedule>(game, grid, actions);
            bool legal = true;
            for (size_t id : patrol_ids) {
                auto route = trace_patrol(game, grid, id, *candidate.tanker, trial.patrols[id]->actions);
                if (!route) {
                    legal = false;
                    break;
                }
                route->order = seed_order(game, *route);
                candidate.replace(id, std::move(route), model);
            }
            if (legal && serving_suffix(candidate, patrol, receiver.time, 88, end)) {
                trial = std::move(candidate);
                return true;
            }
        }
    }
    return false;
}

inline AlnsSearch::Work serving_batch(AlnsSearch &search, const JointRoutes &seed,
                                      const CoverageModel &coverage, std::mt19937 &random,
                                      int attempts, int round, bool endgame, Deadline end, ServingCounts &counts) {
    AlnsSearch::Work work;
    auto walk = seed;
    auto best = seed;
    const auto required = seed.brands & (coverage.new_daily | coverage.new_global);
    const auto ceiling = serving_ceiling(coverage.game);
    const auto beam_id = int(ServingMove::route_beam);
    auto &beam_stats = counts[beam_id];
    auto shortlist = [&](JointRoutes candidate, int source) {
        if (candidate.servings <= seed.servings || (required & ~candidate.brands).any())
            return;
        search.retain(work, candidate, candidate.objective(coverage), search.readiness(candidate), source);
        ++counts[source].shortlisted;
        if (best.servings < candidate.servings)
            best = std::move(candidate);
    };
    for (size_t id = 0; id < seed.patrols.size() && !expired(end); ++id) {
        if (!seed.patrols[id])
            continue;
        auto candidate = seed;
        const int cutoff = coverage.game.steps * ((int(id) + round) % 4) / 5;
        const auto started = Clock::now();
        ++beam_stats.attempts;
        const auto slice = std::min(end, started + std::chrono::milliseconds(endgame ? 150 : 95));
        const bool feasible = search.serving_suffix(candidate, id, cutoff, endgame ? 112 : 64, slice);
        beam_stats.seconds += std::chrono::duration<double>(Clock::now() - started).count();
        beam_stats.feasible += feasible;
        if (feasible)
            shortlist(std::move(candidate), beam_id);
    }

    // Removing the partner from the demand calculation opens route alternatives
    // that a one-patrol improvement cannot see. Restore and rebuild both routes
    // before applying the original stock and brand requirements to the pair.
    const int pair_id = int(ServingMove::coordinated);
    auto &pair_stats = counts[pair_id];
    std::vector<std::tuple<int, size_t, size_t>> pairs;
    for (size_t a = 0; a < seed.patrols.size(); ++a) {
        if (!seed.patrols[a])
            continue;
        BoardMask shared;
        for (const auto &visit : seed.patrols[a]->spots)
            shared.set(visit.spot);
        for (size_t b = a + 1; b < seed.patrols.size(); ++b) {
            if (!seed.patrols[b])
                continue;
            int overlap = 0;
            for (const auto &visit : seed.patrols[b]->spots)
                overlap += shared[visit.spot];
            if (overlap > 0)
                pairs.emplace_back(-overlap, a, b);
        }
    }
    std::sort(pairs.begin(), pairs.end());
    const size_t limit = std::min(pairs.size(), endgame ? size_t(18) : size_t(9));
    for (size_t i = 0; i < limit && !expired(end); ++i) {
        auto [overlap, first, second] = pairs[(i + size_t(round) * 3) % pairs.size()];
        (void)overlap;
        if (round % 2)
            std::swap(first, second);
        auto candidate = seed;
        const auto started = Clock::now();
        const auto slice = std::min(end, started + std::chrono::milliseconds(endgame ? 80 : 60));
        const int cutoff = coverage.game.steps * (round % 3) / 5;
        ++pair_stats.attempts;
        auto partner = candidate.patrols[second];
        candidate.replace(second, {}, coverage);
        if (search.serving_suffix(candidate, first, cutoff, endgame ? 96 : 52, slice)) {
            candidate.replace(second, std::move(partner), coverage);
            search.serving_suffix(candidate, second, cutoff, endgame ? 96 : 52, slice);
            ++pair_stats.feasible;
            shortlist(std::move(candidate), pair_id);
        }
        pair_stats.seconds += std::chrono::duration<double>(Clock::now() - started).count();
    }

    const int handoff_id = int(ServingMove::handoff);
    auto &handoff_stats = counts[handoff_id];
    for (size_t id = 0; id < seed.patrols.size() && !expired(end); ++id) {
        if (!seed.patrols[id])
            continue;
        auto candidate = seed;
        const auto started = Clock::now();
        const auto slice = std::min(end, started + std::chrono::milliseconds(100));
        const int meet = coverage.game.steps * (3 + (int(id) + round) % 4) / 9;
        ++handoff_stats.attempts;
        const bool feasible = search.serving_handoff(candidate, id, meet, slice);
        handoff_stats.seconds += std::chrono::duration<double>(Clock::now() - started).count();
        handoff_stats.feasible += feasible;
        if (feasible)
            shortlist(std::move(candidate), handoff_id);
    }
    walk = best;
    int stale = 0;
    for (int attempt = 0; attempt < attempts && !expired(end) && best.servings < ceiling; ++attempt) {
        const auto index = random() % beam_id;
        auto &counter = counts[index];
        auto candidate = walk;
        const auto started = Clock::now();
        ++counter.attempts;
        const bool feasible = search.serving_move(candidate, ServingMove(index), endgame);
        counter.seconds += std::chrono::duration<double>(Clock::now() - started).count();
        counter.feasible += feasible;
        ++stale;
        if (feasible && (required & ~candidate.brands).none()) {
            if (candidate.servings > seed.servings) {
                search.retain(work, candidate, candidate.objective(coverage), search.readiness(candidate), int(index));
                ++counter.shortlisted;
            }
            if (candidate.servings > best.servings) {
                best = candidate;
                stale = 0;
            }
            if (candidate.servings >= walk.servings ||
                (candidate.servings >= best.servings - (endgame ? 3 : 2) && random() % 8 == 0))
                walk = std::move(candidate);
        }
        if (stale >= 64) {
            walk = best;
            stale = 0;
        }
    }
    return work;
}

inline Json serving_stats(const ServingCounts &counts) {
    constexpr std::array names{"insert", "substitute", "reorder", "exchange", "relocate", "pair",
                               "suffix", "rendezvous", "reconstruct", "compact", "route_beam", "coordinated", "handoff"};
    Json::Object output;
    for (size_t i = 0; i < counts.size(); ++i) {
        const auto &row = counts[i];
        output[names[i]] = Json::Object{{"attempts", row.attempts}, {"feasible", row.feasible},
            {"shortlist_proposals", row.shortlisted}, {"accepted", row.accepted},
            {"serving_gain", row.gain}, {"seconds", row.seconds}};
    }
    return output;
}

inline Json residual_stock(const JointRoutes &routes, const Game &game) {
    const int patrols = std::count_if(game.agents.begin(), game.agents.end(),
                                       [](const Agent &agent) { return agent.patrol; });
    Json::Array stock;
    for (size_t spot = 0; spot < game.spots.size(); ++spot) {
        const int available = game.spots[spot].stock;
        const int visitors = routes.visitors[spot];
        stock.emplace_back(Json::Object{{"cell", game.spots[spot].cell}, {"stock", available},
            {"distinct_patrol_visitors", visitors}, {"served", std::min(available, visitors)},
            {"remaining_obtainable", std::max(0, std::min(available, patrols) - visitors)},
            {"patrols_without_visit", patrols - visitors}});
    }
    return stock;
}

} // namespace hexudon
