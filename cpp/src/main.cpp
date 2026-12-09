#include "runtime.hpp"
#include "benchmark.hpp"
#include <iostream>
#include <iterator>

int main() {
    using namespace hexudon;
    try {
        std::string input{std::istreambuf_iterator<char>(std::cin),
                          std::istreambuf_iterator<char>()};
        auto request = JsonParser(input).parse();
        auto operation = request.at("operation").str();
        if (operation == "timing" || operation == "retry_policy" ||
            operation == "collection_summary" || operation == "official_plan" ||
            operation == "neutral_agents" || operation == "validate_runtime") {
            Json response = operation == "timing" ? timing(request)
                : operation == "retry_policy" ? retry_policy(request)
                : operation == "collection_summary" ? collection_summary(request)
                : operation == "official_plan" ? official_plan(parse_game(request.at("game")), request.at("plan"), request.at("game_id"))
                : operation == "neutral_agents" ? neutral_agents(request.at("game"), request.at("commands"))
                : validate_runtime(request);
            // These operations may return arrays; wrap them for the transport.
            std::cout << Json(Json::Object{{"result", response}}).dump() << '\n';
            return 0;
        }
        if (operation == "normalize_official") {
            std::cout << normalize_official(request.at("config"), request.at("day_data"),
                                            request.at("seen_global"), optional(request, "previous_day")).dump() << '\n';
            return 0;
        }
        if (operation == "prepare_game") {
            const auto &game = request.at("game");
            int trials, seed;
            double seconds;
            search_budget(request, trials, seed, seconds);
            bool unknown = has_unknown_roles(game);
            auto selection = unknown ? select_roles(parse_game(game, true), trials, seed, seconds)
                                     : fixed_roles(game);
            std::cout << Json(Json::Object{
                {"game", unknown ? apply_role_types(game, selection.at("types")) : game},
                {"role_selection", selection.at("report")}}).dump() << '\n';
            return 0;
        }
        if (operation == "choose_roles") {
            const auto &config = request.at("config");
            int count = int(config.at("agents").array().size());
            if (count < 3 || count > 8)
                throw std::runtime_error("Config must contain 3..8 initial agent positions");
            Json response;
            if (!is_null(request.at("types"))) {
                const auto &types = request.at("types").array();
                if (int(types.size()) != count)
                    throw std::runtime_error("HEXUDON_AGENT_TYPES count must equal the number of agents");
                for (const auto &kind : types)
                    if (kind.integer() != 0 && kind.integer() != 1)
                        throw std::runtime_error("Invalid native role type");
                response = Json::Object{{"types", types}, {"reason", "configured in .env/CLI"}};
            } else if (!is_null(optional(request, "role_input"))) {
                const auto &input = request.at("role_input");
                const auto game = parse_game(input, true);
                if (int(game.agents.size()) != count)
                    throw std::runtime_error("Role input agent count does not match the server config");
                int trials, seed;
                double seconds;
                search_budget(request, trials, seed, seconds);
                auto selected = has_unknown_roles(input) ? select_roles(game, trials, seed, seconds)
                                                        : fixed_roles(input);
                response = Json::Object{{"types", selected.at("types")},
                    {"reason", "selected from normalized input"}};
            } else if (board_withheld(config)) {
                response = Json::Object{{"types", fallback_roles(count)},
                    {"reason", "board withheld: C++ fallback uses one refuel car (last agent)"}};
            } else {
                int trials, seed;
                double seconds;
                search_budget(request, trials, seed, seconds);
                auto game = normalize_official(config, Json(), Json());
                auto selected = select_roles(parse_game(game, true), std::min(3, trials), seed, seconds);
                response = Json::Object{{"types", selected.at("types")},
                    {"reason", "selected by the C++ role planner"}};
            }
            std::cout << response.dump() << '\n';
            return 0;
        }
        auto game = parse_game(request.at("game"), operation == "roles");
        if (operation == "validate") {
            std::cout << Json(Json::Object{{"valid", true}}).dump() << '\n';
        } else if (operation == "traffic_forecast_probe" || operation == "traffic_finalist_probe" ||
                   operation == "hybrid_finalist_probe") {
            const auto start = Clock::now();
            int trials, seed;
            double seconds;
            search_budget(request, trials, seed, seconds);
            const auto end = start + std::chrono::duration_cast<Clock::duration>(
                std::chrono::duration<double>(seconds));
            const auto response = operation == "hybrid_finalist_probe" ? hybrid_finalist_probe(request, game, trials, seed, end) :
                operation == "traffic_forecast_probe" ? traffic_forecast_probe(request, game, end) :
                traffic_finalist_probe(request, game, trials, seed, end, benchmark_forecast_options(request));
            std::cout << response.dump() << '\n';
        } else if (operation == "plan" || operation == "roles" ||
                   operation == "rollout" || operation == "refine" ||
                   operation == "traffic_refine" || operation == "serving_refine" || operation == "alns_probe") {
            int trials, seed;
            double seconds;
            search_budget(request, trials, seed, seconds);
            LookaheadOptions lookahead;
            if (request.contains("lookahead"))
                lookahead.depth = request.at("lookahead").integer();
            if (lookahead.depth < 1 || lookahead.depth > 4)
                throw std::runtime_error("Lookahead depth must be between 1 and 4");
            if (request.contains("terminal_heuristic")) {
                auto mode = request.at("terminal_heuristic").str();
                if (mode == "none")
                    lookahead.heuristic = TerminalHeuristic::none;
                else if (mode == "reserve")
                    lookahead.heuristic = TerminalHeuristic::reserve;
                else if (mode != "coverage")
                    throw std::runtime_error("Unknown lookahead terminal heuristic");
            }
            const auto alns = alns_options(request);
            const auto traffic = traffic_options(request);
            if (operation == "plan" && request.contains("solver_policy")) {
                if (request.contains("benchmark_forecast") || request.contains("benchmark_search"))
                    throw std::runtime_error("solver_policy cannot be combined with benchmark flags");
                const auto policy = parse_solver_policy(request.at("solver_policy"));
                const auto plan = solve_policy_day(game, trials, seed, seconds, lookahead, alns, traffic, policy);
                std::cout << plan.dump() << '\n';
                return 0;
            }
            const auto predictor = benchmark_forecast_options(request);
            const auto adaptive = benchmark_search_options(request);
            Json response;
            if (operation == "alns_probe") {
                response = alns_probe(request, game, trials, seed, seconds, lookahead, alns);
            } else if (operation == "refine" || operation == "traffic_refine" || operation == "serving_refine") {
                const auto start = Clock::now();
                const auto end = start + std::chrono::duration_cast<Clock::duration>(
                    std::chrono::duration<double>(seconds));
                const auto search_end = traffic_search_deadline(start, end, predictor);
                configure_prediction(game, predictor.predictor, search_end);
                ForecastFinalists pool;
                auto *finalists = predictor.robust && game.prediction ? &pool : nullptr;
                Grid grid(game);
                auto actions = parse_official_actions(game, grid, request.at("official_actions"));
                DayPlan warm{actions, simulate(game, grid, actions)};
                auto initial = serialize_plan(game, grid, warm, 0, start);
                response = operation == "serving_refine" ? std::move(initial) : operation == "traffic_refine" ?
                    traffic_refine(game, std::move(initial), trials, seed, search_end, lookahead, alns, traffic, finalists) :
                    refine_day(game, std::move(initial), trials, seed, start, search_end, lookahead, alns,
                               finalists, adaptive.finalists);
                finalize_traffic_experiment(game, response, trials, seed, start, search_end, end,
                                            lookahead, predictor, pool);
                improve_plan(game, response, trials, seed, start, search_end, lookahead, alns, adaptive);
            } else {
                response = operation == "roles"
                                ? (has_unknown_roles(request.at("game"))
                                       ? select_roles(game, trials, seed, seconds, predictor.predictor)
                                       : fixed_roles(request.at("game")))
                            : operation == "rollout"
                                ? rollout(game, trials, seed, seconds, lookahead, alns, traffic, predictor)
                                : traffic_solve_day(game, trials, seed, seconds, lookahead, alns,
                                                    traffic, predictor, adaptive);
            }
            std::cout << response.dump() << '\n';
        } else if (operation == "simulate") {
            Grid grid(game);
            auto actions = parse_actions(game, request.at("actions"));
            std::cout
                << report(game, simulate(game, grid, actions), 0, 0).dump()
                << '\n';
        } else if (operation == "simulate_official") {
            Grid grid(game);
            auto actions =
                parse_official_actions(game, grid, request.at("official_actions"));
            const auto simulated = simulate(game, grid, actions);
            auto result = report(game, simulated, 0, 0).object();
            if (request.contains("traffic_details") && std::get<bool>(request.at("traffic_details").value)) {
                Json::Object by_agent;
                for (size_t i = 0; i < actions.size(); ++i) {
                    Json::Object cells;
                    for (auto [cell, steps] : route_occupancy(game, grid, i, actions[i]))
                        cells[std::to_string(cell)] = steps;
                    by_agent[game.agents[i].id] = std::move(cells);
                }
                result["road_stay_by_agent"] = std::move(by_agent);
                if (game.day < game.days) {
                    TrafficOptions options;
                    options.model = CongestionModel::threshold;
                    const RoadGuide guide(game, grid, simulated, options, Deadline::max());
                    Json::Object carry, conditions;
                    for (const auto &[cell, condition] : advance_day(game, simulated).roads) {
                        const auto key = std::to_string(cell);
                        carry[key] = double(guide.prior[cell]);
                        conditions[key] = condition;
                    }
                    result["forecast_road_carry"] = std::move(carry);
                    result["forecast_next_road_conditions"] = std::move(conditions);
                }
            }
            result["actions"] = serialize_actions(game, actions);
            result["official_actions"] =
                serialize_official_actions(game, grid, actions);
            std::cout << Json(result).dump() << '\n';
        } else
            throw std::runtime_error("Unknown solver operation");
        return 0;
    } catch (const std::exception &e) {
        std::cerr << "HEXUDON C++: " << e.what() << '\n';
        return 2;
    }
}
