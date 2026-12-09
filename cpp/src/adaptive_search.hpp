#pragma once
#include "serving_refinement.hpp"

namespace hexudon {

struct AdaptiveOptions {
    bool batches = false, finalists = false, serving = false, endgame = false;
};

class ValidatedImprovement {
    const Game &game;
    const Grid &grid;
    const LookaheadOptions lookahead;
    const int trials, seed, depth;
    const Deadline start, deadline;
    std::optional<Forecast> forecast;
    std::optional<Objective> prior_forecast;
    Readiness opening{};
    std::set<std::pair<size_t, Objective>> checked;

    std::optional<Forecast> evaluate(const Result &result) {
        const auto began = Clock::now();
        ++forecast_attempts;
        auto evaluated = alns_forecast(game, result, depth, trials, seed, lookahead.heuristic, deadline);
        const double elapsed = std::chrono::duration<double>(Clock::now() - began).count();
        forecast_cost = std::max(forecast_cost, elapsed);
        forecast_seconds += elapsed;
        incomplete_forecasts += !evaluated;
        return evaluated;
    }

public:
    DayPlan incumbent;
    Json::Array progression;
    double forecast_cost = 0, forecast_seconds = 0;
    int exact_checks = 0, simulator_rejections = 0, forecast_attempts = 0, incomplete_forecasts = 0;
    int coverage_rejections = 0, readiness_rejections = 0, forecast_rejections = 0;

    ValidatedImprovement(const Game &g, const Grid &map, const Json &plan, LookaheadOptions options,
                         int attempts, int initial_seed, Deadline began, Deadline end)
        : game(g), grid(map), lookahead(options), trials(attempts), seed(initial_seed),
          depth(std::min(g.days - g.day + 1, std::max(2, lookahead.depth))), start(began), deadline(end) {
        incumbent.actions = parse_actions(game, plan.at("actions"));
        incumbent.result = simulate(game, grid, incumbent.actions);
        const auto &report = plan.at("report");
        if (depth > 1 && report.contains("alns")) {
            const auto &alns = report.at("alns");
            const auto count = alns.at("forecasts").integer();
            if (count > 0)
                forecast_cost = alns.at("forecast_and_validation_seconds").number() / count;
        }
        for (const auto *key : {"lookahead", "traffic_search"}) {
            const auto &info = optional_field(report, key);
            const auto *completed = std::get_if<double>(&optional_field(info, "completed_depth").value);
            if (completed && *completed == depth) {
                const auto &score = info.at("forecast_objective").array();
                Objective value{score[0].integer(), score[1].integer(), score[2].integer()};
                prior_forecast = prior_forecast ? std::max(value, *prior_forecast) : value;
            }
        }
        record("baseline", {});
    }

    void record(const char *source, const std::optional<Forecast> &evaluated) {
        Json::Object entry{{"seconds", std::chrono::duration<double>(Clock::now() - start).count()},
                           {"source", source}, {"score", objective_json(day_objective(incumbent.result))}};
        if (evaluated)
            write_forecast(entry, evaluated->objective, evaluated->readiness, evaluated->daily_types);
        progression.emplace_back(std::move(entry));
    }

    double remaining() const {
        return std::chrono::duration<double>(deadline - Clock::now()).count();
    }

    double evaluation_reserve() const {
        return depth == 1 ? 0.003 : 0.025 + 1.2 * forecast_cost * (forecast ? 1 : 2);
    }

    bool consider(const AlnsSearch::Candidate &candidate, const char *source) {
        const bool improves = depth == 1 ? candidate.score > day_objective(incumbent.result) :
                                         candidate.score[2] > incumbent.result.servings;
        if (!improves || remaining() <= evaluation_reserve() ||
            !checked.emplace(candidate.signature, candidate.score).second)
            return false;
        ++exact_checks;
        auto actions = candidate.routes.actions();
        Result result;
        try {
            result = simulate(game, grid, actions);
        } catch (const InvalidActions &) {
            ++simulator_rejections;
            return false;
        }
        if (day_objective(result) != candidate.score || !preserves_coverage(result, incumbent.result)) {
            ++coverage_rejections;
            return false;
        }
        if (depth > 1) {
            if (!forecast) {
                forecast = evaluate(incumbent.result);
                if (!forecast)
                    return false;
                opening = terminal_readiness(advance_day(game, incumbent.result), lookahead.heuristic, deadline);
            }
            if (remaining() <= evaluation_reserve())
                return false;
            const Readiness next = terminal_readiness(advance_day(game, result), lookahead.heuristic, deadline);
            // Preserve opening coverage and bound the increase in fuel inaccessible to the tanker.
            if (next[0] < opening[0] * 0.98 || next[1] < opening[1] - 1.0) {
                ++readiness_rejections;
                return false;
            }
            auto estimated = evaluate(result);
            if (!estimated || !preserves_forecast_coverage(*estimated, *forecast) ||
                estimated->objective < forecast->objective ||
                (prior_forecast && estimated->objective < *prior_forecast)) {
                ++forecast_rejections;
                return false;
            }
            if (expired(deadline))
                return false;
            forecast = std::move(estimated);
            opening = next;
        } else if (expired(deadline)) {
            return false;
        }
        incumbent = {std::move(actions), std::move(result)};
        record(source, forecast);
        return true;
    }

    void write_search(Json &plan, Json::Object diagnostics) {
        if (progression.size() > 1) {
            auto previous = plan.at("report").object();
            plan = serialize_plan(game, grid, incumbent, previous.at("candidate_layouts_checked").integer(), start);
            auto &report = plan_report(plan);
            for (const auto *key : {"lookahead", "alns", "traffic_search", "layout_termination",
                                    "alns_termination", "traffic_termination"}) {
                auto saved = previous.find(key);
                if (saved != previous.end())
                    report[key] = std::move(saved->second);
            }
            if (forecast) {
                if (!report.count("lookahead"))
                    report["lookahead"] = Json::Object{};
                for (const auto *key : {"lookahead", "traffic_search"}) {
                    auto details = report.find(key);
                    if (details != report.end())
                        write_forecast(std::get<Json::Object>(details->second.value), forecast->objective,
                                       forecast->readiness, forecast->daily_types);
                }
            }
        }
        diagnostics["exact_checks"] = exact_checks;
        diagnostics["simulator_rejections"] = simulator_rejections;
        diagnostics["coverage_rejections"] = coverage_rejections;
        diagnostics["forecast_rejections"] = forecast_rejections;
        diagnostics["readiness_rejections"] = readiness_rejections;
        diagnostics["forecast_attempts"] = forecast_attempts;
        diagnostics["forecast_seconds"] = forecast_seconds;
        diagnostics["incomplete_forecasts"] = incomplete_forecasts;
        diagnostics["incumbent_progression"] = std::move(progression);
        auto &report = plan_report(plan);
        report["adaptive_search"] = std::move(diagnostics);
        report["optimizer_seconds"] = std::chrono::duration<double>(Clock::now() - start).count();
    }
};

inline void improve_plan(const Game &game, Json &plan, int trials, int seed, Deadline start, Deadline end,
                         LookaheadOptions lookahead, AlnsOptions alns, AdaptiveOptions options) {
    if ((!options.batches && !options.serving && !(options.endgame && game.day == game.days)) ||
        game.spots.empty() || std::none_of(game.agents.begin(), game.agents.end(),
                                          [](const Agent &agent) { return agent.patrol; }))
        return;
    const auto began = Clock::now();
    if (end - began <= std::chrono::milliseconds(8)) {
        plan_report(plan)["adaptive_search"] = Json::Object{{"termination", "insufficient_time"}};
        return;
    }
    const Grid grid(game);
    const CoverageModel coverage(game);
    const auto deadline = end - std::chrono::milliseconds(4);
    ValidatedImprovement validated(game, grid, plan, lookahead, trials, seed, start, deadline);
    auto warm = joint_seed(game, grid, validated.incumbent.actions, coverage);
    if (!warm || warm->objective(coverage) != day_objective(validated.incumbent.result)) {
        plan_report(plan)["adaptive_search"] = Json::Object{{"termination", "warm_start_mismatch"}};
        return;
    }
    const auto opening_stock = residual_stock(*warm, game);
    const int ceiling = serving_ceiling(game);
    const int visits_needed = (int(game.day_types.size() + coverage.new_daily.count()) * 9 + 9) / 10;
    const int iterations = std::clamp(alns.iterations / 5, 240, 20000);
    alns.iterations = alns.cooling_iterations = iterations;
    alns.destruction = 14;
    ServingCounts counters;
    AlnsSearch serving(game, grid, coverage, alns, deadline, unsigned(seed) ^ 0x95d61U);
    std::mt19937 random(unsigned(seed) ^ 0x4fe161U);
    Json::Array batches;
    std::string reason = "batch_limit";
    enum class Phase { alns, serving, endgame };

    auto run_phase = [&](Phase phase, int limit, int attempts) {
        const char *name = phase == Phase::alns ? "alns" : phase == Phase::serving ? "serving" : "endgame";
        int stale = 0;
        for (int round = 0; round < limit; ++round) {
            if (warm->servings >= ceiling && warm->objective(coverage)[1] >= visits_needed) {
                reason = "serving_ceiling";
                break;
            }
            const double available = validated.remaining() - validated.evaluation_reserve();
            if (available < (phase == Phase::alns ? 0.035 : 0.008)) {
                reason = "insufficient_time";
                break;
            }
            if (stale >= 2) {
                reason = "stagnation";
                break;
            }
            const auto started = Clock::now();
            const auto checkpoint = started + std::chrono::duration_cast<Clock::duration>(
                std::chrono::duration<double>(phase == Phase::alns ? available * 0.64 : available * 0.55));
            std::vector<AlnsSearch::Candidate> scores, terminals;
            Json::Array workers;
            if (phase == Phase::alns) {
                const int batch_seed = int((unsigned(seed) + 0x5874dU * unsigned(round + 1)) & 0x7fffffffU);
                for (auto &worker : run_alns_workers(game, grid, coverage, alns, *warm, batch_seed, checkpoint)) {
                    workers.emplace_back(worker.stats.iterations);
                    std::move(worker.scores.begin(), worker.scores.end(), std::back_inserter(scores));
                    std::move(worker.terminals.begin(), worker.terminals.end(), std::back_inserter(terminals));
                }
            } else {
                auto work = serving_batch(serving, *warm, coverage, random, attempts, round,
                                          phase == Phase::endgame, checkpoint, counters);
                scores = std::move(work.scores);
                terminals = std::move(work.terminals);
            }
            std::stable_sort(scores.begin(), scores.end(), [](const auto &a, const auto &b) {
                return std::tie(a.score, a.ready) > std::tie(b.score, b.ready);
            });
            std::stable_sort(terminals.begin(), terminals.end(), [](const auto &a, const auto &b) {
                return std::tie(a.score[0], a.score[1], a.ready, a.score[2]) >
                       std::tie(b.score[0], b.score[1], b.ready, b.score[2]);
            });
            const int before = warm->servings;
            for (size_t finalist = 0; finalist < 8 && finalist < std::max(scores.size(), terminals.size()) &&
                    validated.remaining() > validated.evaluation_reserve(); ++finalist) {
                for (const auto *pool : {&scores, &terminals}) {
                    if (finalist >= pool->size() || !validated.consider((*pool)[finalist], name))
                        continue;
                    const auto &candidate = (*pool)[finalist];
                    if (candidate.serving_operator >= 0) {
                        auto &stats = counters[candidate.serving_operator];
                        ++stats.accepted;
                        stats.gain += candidate.score[2] - warm->servings;
                    }
                    warm = candidate.routes;
                }
            }
            const int gain = warm->servings - before;
            stale = gain ? 0 : stale + 1;
            batches.emplace_back(Json::Object{{"phase", name}, {"worker_iterations", std::move(workers)},
                {"score_pool", int(scores.size())}, {"terminal_pool", int(terminals.size())},
                {"gain", gain}, {"seconds", std::chrono::duration<double>(Clock::now() - started).count()}});
            reason = stale >= 2 ? "stagnation" : "batch_limit";
        }
    };

    if (options.batches)
        run_phase(Phase::alns, 3, 0);
    if (options.serving && warm->objective(coverage)[1] >= visits_needed)
        run_phase(Phase::serving, 3, 1400);
    if (options.endgame && game.day == game.days && warm->objective(coverage)[1] >= visits_needed)
        run_phase(Phase::endgame, 5, 3600);
    validated.write_search(plan, Json::Object{{"termination", reason}, {"serving_ceiling", ceiling},
        {"starting_stock", opening_stock}, {"remaining_stock", residual_stock(*warm, game)},
        {"worker_cooling_iterations", iterations}, {"batches", std::move(batches)},
        {"operators", serving_stats(counters)},
        {"seconds", std::chrono::duration<double>(Clock::now() - began).count()}});
}

} // namespace hexudon
