#pragma once
#include "alns.hpp"

namespace hexudon {

// Measure the exact snapshots and their forecasts after the workers finish.
inline Json inspect_candidate(const Game &game, const Grid &grid, const Actions &actions,
                              int trials, int seed, double seconds, LookaheadOptions lookahead) {
    const auto result = simulate(game, grid, actions);
    auto detail = report(game, result, 0, 0).object();
    detail["exact_objective"] = objective_json(day_objective(result));
    detail["official_actions"] = serialize_official_actions(game, grid, actions);
    const auto deadline = Clock::now() + std::chrono::duration_cast<Clock::duration>(
        std::chrono::duration<double>(seconds));
    if (game.day < game.days) {
        const auto next = advance_day(game, result);
        detail["terminal_readiness"] = readiness_json(terminal_readiness(next, lookahead.heuristic, deadline));
        Json::Object roads;
        for (const auto &[cell, condition] : next.roads)
            roads[std::to_string(cell)] = condition;
        detail["next_road_conditions"] = std::move(roads);
    } else {
        detail["terminal_readiness"] = readiness_json({});
    }
    const int depth = std::min(game.days - game.day + 1, std::max(2, lookahead.depth));
    if (auto forecast = alns_forecast(game, result, depth, trials, seed, lookahead.heuristic, deadline))
        write_forecast(detail, forecast->objective, forecast->readiness, forecast->daily_types);
    return detail;
}

inline Json alns_probe(const Json &request, const Game &game, int trials, int seed,
                       double seconds, LookaheadOptions lookahead, const AlnsOptions &alns) {
    const auto duration = std::chrono::duration_cast<Clock::duration>(std::chrono::duration<double>(seconds));
    const auto tuned = alns_day_options(game, alns);
    std::vector<int> checkpoints;
    for (const auto &value : request.at("checkpoints").array()) {
        const int iteration = value.integer();
        if (iteration < 1 || iteration > tuned.iterations ||
            (!checkpoints.empty() && iteration <= checkpoints.back()))
            throw std::runtime_error("ALNS checkpoints must increase within the effective iteration limit");
        checkpoints.push_back(iteration);
    }
    Grid grid(game);
    Actions actions;
    if (request.contains("official_actions")) {
        actions = parse_official_actions(game, grid, request.at("official_actions"));
    } else {
        const auto start = Clock::now();
        auto warm = lookahead_plan(game, trials, seed, start, start + duration * 3 / 5, lookahead);
        actions = parse_actions(game, warm.at("actions"));
    }
    Json::Array workers;
    if (!checkpoints.empty()) {
        const CoverageModel model(game);
        const auto warm = joint_seed(game, grid, actions, model);
        if (!warm || warm->objective(model) != day_objective(simulate(game, grid, actions)))
            throw std::runtime_error("ALNS probe needs a valid, consistent warm plan");
        auto search = run_alns_workers(game, grid, model, tuned, *warm, seed,
                                       Clock::now() + duration, checkpoints);
        for (size_t worker = 0; worker < search.size(); ++worker) {
            const auto &work = search[worker];
            Json::Array samples;
            for (const auto &[iteration, entry] : work.checkpoints) {
                auto detail = inspect_candidate(game, grid, entry.routes.actions(),
                                                trials, seed, seconds, lookahead).object();
                detail["iteration"] = iteration;
                detail["incremental_objective"] = objective_json(entry.score);
                detail["worker_readiness"] = entry.ready;
                const auto &agents = detail.at("end_agents").array();
                const auto &exact = detail.at("exact_objective").array();
                bool consistent = std::equal(entry.score.begin(), entry.score.end(), exact.begin(),
                                             [](int value, const Json &item) { return value == item.integer(); });
                for (size_t id = 0; id < agents.size(); ++id) {
                    const auto &route = entry.routes.patrols[id];
                    const int position = route ? route->position : entry.routes.tanker->end_cells[id];
                    const int fuel = route ? route->fuel : -1;
                    consistent &= position == agents[id].at("position").integer() &&
                                  fuel == agents[id].at("fuel").integer();
                }
                detail["incremental_consistent"] = consistent;
                samples.emplace_back(std::move(detail));
            }
            auto finalists = [&](const std::vector<AlnsSearch::Candidate> &pool) {
                Json::Array rows;
                for (const auto &entry : pool)
                    rows.emplace_back(Json::Object{
                        {"incremental_objective", objective_json(entry.score)}, {"worker_readiness", entry.ready},
                        {"official_actions", serialize_official_actions(game, grid, entry.routes.actions())}});
                return rows;
            };
            workers.emplace_back(Json::Object{
                {"worker", int(worker)}, {"seed", double(alns_worker_seed(seed, int(worker)))},
                {"iterations", work.stats.iterations}, {"seconds", work.stats.worker_seconds},
                {"downhill_moves", work.stats.downhill_moves},
                {"termination", work.stats.iteration_limit_reached ? "iteration_limit" : "deadline"},
                {"checkpoints", std::move(samples)}, {"score_pool", finalists(work.scores)},
                {"terminal_pool", finalists(work.terminals)}});
        }
    }
    return Json::Object{
        {"effective_seed", seed}, {"iteration_limit_per_worker", tuned.iterations},
        {"cooling_iterations", tuned.cooling_iterations > 0 ? tuned.cooling_iterations : tuned.iterations},
        {"warm", inspect_candidate(game, grid, actions, trials, seed, seconds, lookahead)},
        {"workers", std::move(workers)}};
}
} // namespace hexudon
