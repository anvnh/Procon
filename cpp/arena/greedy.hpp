#pragma once
#include "../src/lookahead.hpp"

namespace hexudon::arena {

// Use the ordinary fuel-constrained routes. Tankers stay at their starts and
// patrol routing budgets starting fuel without relying on a planned rendezvous.
inline DayPlan greedy_plan(const Game &game, const Grid &grid, Deadline end) {
    DayPlan plan{Actions(game.agents.size()), {}};
    plan.result = simulate(game, grid, plan.actions);
    std::vector<bool> targets(game.terrain.size());
    for (const auto &spot : game.spots)
        targets[spot.cell] = true;

    for (size_t i = 0; i < game.agents.size() && !expired(end); ++i) {
        const auto &agent = game.agents[i];
        if (!agent.patrol)
            continue;
        int cell = agent.position, fuel = agent.fuel, remaining = game.steps;
        auto unvisited = targets;
        unvisited[cell] = false;
        while (remaining > 0 && fuel > 0 && !expired(end)) {
            const auto routes = grid.fuel_routes(cell, fuel, remaining, end, nullptr, &unvisited);
            using Candidate = std::tuple<bool, bool, int, int, int>;
            std::vector<Candidate> candidates;
            for (const auto &spot : game.spots) {
                const auto &options = routes[spot.cell];
                if (options.empty())
                    continue;
                const auto &route = options.front();
                candidates.emplace_back(plan.result.global_types.count(spot.chain) != 0,
                                        plan.result.day_types.count(spot.chain) != 0,
                                        route.time, -route.fuel, spot.cell);
            }
            std::sort(candidates.begin(), candidates.end());
            const auto before = day_objective(plan.result);
            const auto prefix = plan.actions[i].size();
            bool improved = false;
            for (const auto &candidate : candidates) {
                if (expired(end))
                    break;
                const auto &route = routes[std::get<4>(candidate)].front();
                for (size_t step = 1; step < route.nodes.size(); ++step)
                    plan.actions[i].push_back({true, route.nodes[step]});
                auto result = simulate(game, grid, plan.actions);
                if (day_objective(result) > before) {
                    plan.result = std::move(result);
                    cell = route.nodes.back();
                    fuel = route.fuel;
                    remaining -= route.time;
                    for (int visit : route.nodes)
                        unvisited[visit] = false;
                    improved = true;
                    break;
                }
                plan.actions[i].resize(prefix);
            }
            if (!improved)
                break;
        }
    }
    return plan;
}

} // namespace hexudon::arena
