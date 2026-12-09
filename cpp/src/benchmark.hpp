#pragma once
#include "alns.hpp"
#include "solver_policy.hpp"

namespace hexudon {

inline Json traffic_forecast_probe(const Json &request, const Game &game, Deadline end) {
    const Grid grid(game);
    const auto &matrix = request.at("official_actions");
    const auto result = simulate(game, grid, parse_official_actions(game, grid, matrix));
    const auto &scenario_flag = optional_field(request, "scenario_snapshots");
    const auto enabled = std::get_if<bool>(&scenario_flag.value);
    Json::Object forecasts;
    for (const auto &name : request.at("predictors").array()) {
        if (expired(end))
            break;
        auto local = game;
        const auto model = parse_predictor(name.str());
        configure_prediction(local, model, end);
        if (expired(end))
            break;
        auto telemetry = traffic_forecast_report(local, result, matrix, model).object();
        if (enabled && *enabled && local.prediction && !expired(end)) {
            const auto next = advance_day(local, result);
            const auto relevance = successor_road_relevance(next, result, Grid(next), end);
            auto optimistic = perturb_traffic(local, result, next, relevance, TrafficScenario::optimistic, end);
            auto pessimistic = perturb_traffic(local, result, next, relevance, TrafficScenario::pessimistic, end);
            if (!expired(end))
                telemetry["scenarios"] = Json::Object{
                    {"optimistic", scenario_roads(optimistic)}, {"pessimistic", scenario_roads(pessimistic)}};
        }
        forecasts[name.str()] = std::move(telemetry);
    }
    return forecasts;
}

inline Json traffic_finalist_probe(const Json &request, Game &game, int trials, int seed,
                                   Deadline end, ForecastOptions options) {
    const auto &matrices = request.at("candidate_pool").array();
    if (matrices.empty() || matrices.size() > 6 || game.day == game.days)
        throw std::runtime_error("A fixed pool needs 1..6 matrices and a successor day");
    configure_prediction(game, options.predictor, end);
    const Grid grid(game);
    std::vector<DayPlan> plans;
    ForecastFinalists finalists;
    Json::Array point_scores;
    size_t chosen = 0;
    std::optional<Forecast> reference;
    for (size_t i = 0; i < matrices.size(); ++i) {
        auto actions = parse_official_actions(game, grid, matrices[i]);
        auto result = simulate(game, grid, actions);
        const bool preserves_brands = plans.empty() ||
            std::includes(result.global_types.begin(), result.global_types.end(),
                          plans.front().result.global_types.begin(), plans.front().result.global_types.end());
        auto evaluated = preserves_brands && !expired(end) ?
            alns_forecast(game, result, 2, trials, seed, TerminalHeuristic::coverage, end) : std::nullopt;
        Json point;
        if (evaluated) {
            Json::Object score;
            write_forecast(score, evaluated->objective, evaluated->readiness, evaluated->daily_types);
            point = std::move(score);
            finalists.retain(actions, result, *evaluated);
            if (i == 0 || (reference && better_forecast(*evaluated, *reference))) {
                chosen = i;
                reference = std::move(evaluated);
            }
        }
        point_scores.push_back(std::move(point));
        plans.push_back({std::move(actions), std::move(result)});
    }
    const auto &incumbent = plans[chosen];
    const DayPlan *selected = &incumbent;
    Json scenarios, robust;
    if (options.robust) {
        const auto fault = optional_integer(optional_field(request, "interrupt_scenarios_after"));
        auto decision = robust_select(game, incumbent, finalists, end, [&](const Result &today, const Game &next) {
            return alns_forecast(game, today, 2, trials, seed, TerminalHeuristic::coverage, end, &next, 4);
        }, fault);
        selected = decision.winner;
        scenarios = std::move(decision.scenarios);
        robust = std::move(decision.detail);
    }
    const auto matrix = serialize_official_actions(game, grid, selected->actions);
    auto forecast = traffic_forecast_report(game, selected->result, matrix, options.predictor).object();
    forecast["scenarios"] = std::move(scenarios);
    return Json::Object{{"point_index", int(chosen)}, {"point_scores", std::move(point_scores)},
        {"official_actions", matrix}, {"traffic_prediction", std::move(forecast)}, {"robust_search", std::move(robust)}};
}

inline Json hybrid_finalist_probe(const Json &request, Game &game, int trials, int seed, Deadline end) {
    const auto &matrices = request.at("candidate_pool").array();
    if (matrices.size() != 2 || game.day == game.days || game.teams <= 1 || game.busy_threshold < 0)
        throw std::runtime_error("A hybrid comparison needs two matrices and a multiplayer successor day");
    const Grid grid(game);
    const auto incumbent = simulate(game, grid, parse_official_actions(game, grid, matrices[0]));
    const auto challenger = simulate(game, grid, parse_official_actions(game, grid, matrices[1]));
    configure_prediction(game, TrafficPredictor::positions, end);
    Json::Object comparison{{"termination", "comparison_deadline"}};
    const bool promoted = game.prediction &&
        compare_hybrid_candidates(game, incumbent, challenger, trials, seed, end, comparison);
    return Json::Object{{"official_actions", matrices[promoted ? 1 : 0]}, {"promoted", promoted},
                        {"comparison", std::move(comparison)}};
}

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
