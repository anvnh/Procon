#pragma once
#include "diagnostics.hpp"
#include <limits>

namespace hexudon::arena {

using Score = std::array<long long, 3>;
using Volume = std::vector<long long>;

inline Json exact_count(long long n) {
    // JSON's numeric transport uses doubles. Keep even very large counts exact.
    constexpr long long max_safe_integer = 9007199254740991LL;
    return n <= max_safe_integer ? Json(double(n)) : Json(std::to_string(n));
}

struct Team {
    std::vector<Agent> agents;
    std::set<std::string> brands;
    std::array<std::vector<int>, 2> own_history;
    std::map<int, std::string> predicted_roads;
    Score score{};
};

struct Resolution {
    Actions actions;
    Result result;
    Json submitted;
    std::string status, detail;
};

inline Resolution resolve_plan(const Game &game, const Grid &grid, const Json *submission) {
    Resolution resolved;
    resolved.status = submission ? submission->at("status").str() : "missing_plan";
    if (resolved.status == "submitted") {
        resolved.submitted = submission->at("official_actions");
        try {
            resolved.actions = parse_official_actions(game, grid, resolved.submitted);
        } catch (const std::runtime_error &e) {
            resolved.status = "invalid_action";
            resolved.detail = e.what();
        } catch (const std::bad_variant_access &) {
            resolved.status = "invalid_action";
            resolved.detail = "Official action matrix has the wrong JSON type";
        }
        if (resolved.status == "submitted") {
            try {
                resolved.result = simulate(game, grid, resolved.actions);
                resolved.status = "accepted";
                return resolved;
            } catch (const InvalidActions &e) {
                resolved.status = "invalid_action";
                resolved.detail = e.what();
            }
        }
    } else if (resolved.status == "invalid_action") {
        if (submission->contains("official_actions"))
            resolved.submitted = submission->at("official_actions");
    } else if (resolved.status != "missing_plan" && resolved.status != "timeout" &&
               resolved.status != "solver_error" && resolved.status != "missed_deadline") {
        throw std::runtime_error("Unsupported submission status");
    }
    resolved.actions.assign(game.agents.size(), {{false, game.steps}});
    resolved.result = simulate(game, grid, resolved.actions);
    return resolved;
}

inline void check_terminal(const Game &game, const Result &result) {
    if (result.agents.size() != game.agents.size())
        throw std::logic_error("Simulator returned the wrong number of agents");
    for (size_t i = 0; i < game.agents.size(); ++i) {
        const auto &a = result.agents[i];
        if (a.id != game.agents[i].id || a.patrol != game.agents[i].patrol ||
            a.position < 0 || a.position >= int(game.terrain.size()) || game.terrain[a.position] == "pond" ||
            (a.patrol ? a.fuel < 0 || a.fuel > game.capacity : a.fuel != -1))
            throw std::logic_error("Simulator returned an invalid terminal state");
    }
}

class Arena {
    Game shared_;
    std::map<int, Team> teams_;
    std::vector<int> road_cells_;
    std::array<Volume, 2> exact_history_;
    bool visible_positions_;
    bool probe_successors_;
    Json::Object board_;

    Game local(const Team &team) const {
        Game game = shared_;
        game.agents = team.agents;
        game.global_types = team.brands;
        game.road_history = team.own_history;
        return game;
    }

    Json occupancy(const std::vector<int> &stay) const {
        Json::Object rows;
        if (!stay.empty())
            for (int cell : road_cells_)
                if (stay[cell])
                    rows[std::to_string(cell)] = stay[cell];
        return rows;
    }

    Json codes(const std::map<int, std::string> &roads) const {
        Json::Array out;
        for (int cell : road_cells_)
            out.emplace_back(road_code(roads.at(cell)));
        return out;
    }

    template <class Count>
    Json column(Count at) const {
        Json::Array out;
        for (int cell : road_cells_)
            out.push_back(exact_count(at(cell)));
        return out;
    }

    Json observation(int id, const Team &team) const {
        auto game = board_;
        Json::Object roads;
        for (const auto &[cell, condition] : shared_.roads)
            roads[std::to_string(cell)] = condition;
        Json::Array history;
        for (const auto &volume : team.own_history)
            if (!volume.empty())
                history.push_back(occupancy(volume));
        game["day"] = shared_.day;
        game["steps"] = shared_.steps;
        game["agents"] = agents_json(team.agents);
        game["road_conditions"] = std::move(roads);
        game["road_history"] = std::move(history);
        game["seen_global"] = strings(team.brands);
        game["collected_day_types"] = Json::Array{};
        if (visible_positions_) {
            Json::Array others;
            for (const auto &[other_id, other] : teams_) {
                if (other_id == id)
                    continue;
                Json::Array agents;
                for (const auto &agent : other.agents)
                    agents.emplace_back(Json::Object{{"kind", agent.patrol ? 0 : 1}, {"pos", agent.position}});
                others.emplace_back(Json::Object{{"id", other_id}, {"agents", std::move(agents)}});
            }
            game["others"] = std::move(others);
        }
        return game;
    }

    Json rankings() const {
        std::vector<std::pair<int, Score>> rows;
        for (const auto &[id, team] : teams_)
            rows.emplace_back(id, team.score);
        std::stable_sort(rows.begin(), rows.end(), [](const auto &a, const auto &b) {
            return a.second > b.second;
        });
        Json::Array out;
        for (size_t first = 0; first < rows.size();) {
            size_t past = first + 1;
            while (past < rows.size() && rows[past].second == rows[first].second)
                ++past;
            for (size_t i = first; i < past; ++i) {
                const auto &[id, score] = rows[i];
                out.emplace_back(Json::Object{{"team_id", id}, {"rank", int(first + 1)},
                    {"tie_size", int(past - first)}, {"score", Json::Array{
                        exact_count(score[0]), exact_count(score[1]), exact_count(score[2])}},
                    {"official_cumulative_response_time", Json()}});
            }
            first = past;
        }
        return out;
    }

  public:
    explicit Arena(const Json &request)
        : shared_(parse_game(request.at("game"), true)),
          visible_positions_(request.at("visibility").str() == "positions"),
          probe_successors_(std::get<bool>(request.at("probe_successors").value)) {
        const auto &seats = request.at("teams").array();
        const size_t agents = shared_.agents.size(), cells = shared_.terrain.size();
        if (shared_.day != 1 || shared_.day_steps.empty() || !shared_.global_types.empty() ||
            !shared_.day_types.empty() || shared_.busy_threshold < 0 || seats.size() != size_t(shared_.teams))
            throw std::runtime_error("An arena requires a complete fresh day-one board and matching team count");
        if (agents < 3 || agents > 8 || shared_.capacity < 1 || shared_.spots.empty())
            throw std::runtime_error("An arena requires 3..8 agents, fuel capacity and spot definitions");
        for (int steps : shared_.day_steps)
            if (steps > std::numeric_limits<int>::max() / int(agents))
                throw std::runtime_error("Daily steps exceed the single-team occupancy range");
        if (!visible_positions_ && request.at("visibility").str() != "own")
            throw std::runtime_error("Unsupported observation visibility");

        for (const auto &seat : seats) {
            const int id = seat.at("id").integer();
            const auto &positions = seat.at("positions").array(), &roles = seat.at("roles").array();
            if (positions.size() != agents || roles.size() != agents)
                throw std::runtime_error("Starting positions and roles must match the configured agent count");
            Team team;
            for (size_t i = 0; i < agents; ++i) {
                const int position = positions[i].integer(), role = roles[i].integer();
                if (position < 0 || position >= int(cells) || shared_.terrain[position] == "pond" ||
                    (role != 0 && role != 1))
                    throw std::runtime_error("Invalid team starting position or role");
                team.agents.push_back({shared_.agents[i].id, position, role == 0 ? shared_.capacity : -1, role == 0});
            }
            if (!teams_.emplace(id, std::move(team)).second)
                throw std::runtime_error("Duplicate team identity");
        }

        shared_.roads.clear();
        for (size_t cell = 0; cell < cells; ++cell) {
            if (shared_.terrain[cell] == "road") {
                road_cells_.push_back(int(cell));
                shared_.roads.emplace(int(cell), "smooth");
            }
        }
        for (auto &history : exact_history_)
            history.resize(cells);
        Json::Array spots;
        for (const auto &spot : shared_.spots)
            spots.emplace_back(Json::Object{{"cell", spot.cell}, {"chain", spot.chain}, {"stock", spot.stock}});
        for (const auto *key : {"width", "height", "fuel_capacity", "terrain", "days", "day_steps"})
            board_.emplace(key, request.at("game").at(key));
        board_["spots"] = std::move(spots);
        board_["traffic_thresholds"] = Json::Object{{"teams", shared_.teams},
            {"busy", shared_.busy_threshold}, {"jam", shared_.jam_threshold}};
        shared_.agents.clear();
    }

    Json state() const {
        if (shared_.day > shared_.days)
            return {};
        Json::Array observations;
        for (const auto &[id, team] : teams_)
            observations.emplace_back(Json::Object{{"team_id", id}, {"game", observation(id, team)}});
        return Json::Object{{"day", shared_.day}, {"steps", shared_.steps},
                            {"observations", std::move(observations)}};
    }

    Json resolve(const Json &request) {
        if (shared_.day > shared_.days || request.at("day").integer() != shared_.day)
            throw std::runtime_error("Resolution must match the current playable day");
        const auto &submissions = request.at("submissions").object();
        for (const auto &entry : submissions) {
            const auto &key = entry.first;
            const int id = std::stoi(key);
            if (!teams_.count(id) || std::to_string(id) != key)
                throw std::runtime_error("Submission refers to an unknown team");
        }

        const Grid grid(shared_);
        std::map<int, Resolution> resolved;
        Volume total(shared_.terrain.size());
        for (const auto &[id, team] : teams_) {
            const auto game = local(team);
            const auto submission = submissions.find(std::to_string(id));
            auto plan = resolve_plan(game, grid, submission == submissions.end() ? nullptr : &submission->second);
            check_terminal(game, plan.result);
            for (int cell : road_cells_)
                total[cell] += plan.result.road_stay[cell];
            resolved.emplace(id, std::move(plan));
        }

        auto next_roads = shared_.roads;
        for (auto &[cell, condition] : next_roads) {
            const auto volume = total[cell] + exact_history_[0][cell];
            condition = road_names[road_status(shared_, volume)];
        }
        const bool has_next = shared_.day < shared_.days;
        auto smooth = shared_;
        for (auto &[cell, condition] : smooth.roads)
            condition = "smooth";
        const Grid smooth_grid(smooth);
        Json::Array daily, traffic_teams;
        std::map<int, std::map<int, std::string>> forecasts;
        for (const auto &[id, team] : teams_) {
            const auto game = local(team);
            auto &plan = resolved.at(id);
            const auto &result = plan.result;
            auto checked = report(game, result, 0, 0).object();
            auto predicted_start = shared_;
            predicted_start.roads = team.predicted_roads;
            std::optional<Grid> predicted_grid;
            if (shared_.day > 1 && team.predicted_roads.size() == road_cells_.size())
                predicted_grid.emplace(predicted_start);
            auto details = motion(game, grid, smooth_grid, predicted_grid ? &*predicted_grid : nullptr,
                                  plan.actions, result);
            auto missing = missing_brand_routes(game, grid, smooth_grid, result);
            std::set<std::string> missing_brands;
            for (const auto &entry : missing)
                missing_brands.insert(entry.first);

            Json::Object traffic_row{
                {"team_id", id}, {"own_occupancy", column([&](int cell) { return result.road_stay[cell]; })},
                {"opponent_occupancy", column([&](int cell) { return total[cell] - result.road_stay[cell]; })},
                {"predicted_next_condition", Json()}, {"baseline_next_condition", Json()},
                {"forecast_source", "unavailable"}, {"planner_forecast", Json()}};
            Json probe, refueling;
            if (has_next) {
                auto forecast = advance_day_baseline(game, result);
                traffic_row["baseline_next_condition"] = codes(forecast.roads);
                const auto submission = submissions.find(std::to_string(id));
                const auto *identity = submission == submissions.end() ? nullptr :
                    std::get_if<std::string>(&optional_field(submission->second, "forecast_policy").value);
                const bool legacy = submission == submissions.end() ||
                    !submission->second.contains("forecast_policy") ||
                    (identity && *identity == "archived_baseline_compatible");
                auto reported = false;
                if (!legacy && plan.status == "accepted") {
                    const auto &telemetry = optional_field(submission->second, "forecast");
                    const auto *fingerprint = std::get_if<std::string>(
                        &optional_field(telemetry, "action_fingerprint").value);
                    const auto roads = read_forecast_roads(optional_field(telemetry, "roads"), road_cells_);
                    if (roads && fingerprint && *fingerprint == action_fingerprint(plan.submitted) &&
                        optional_integer(optional_field(telemetry, "day")) == game.day) {
                        forecast.roads = *roads;
                        traffic_row["forecast_source"] = "planner";
                        traffic_row["planner_forecast"] = telemetry;
                        reported = true;
                    }
                }
                if (legacy)
                    traffic_row["forecast_source"] = "archived_baseline_compatible";
                if (legacy || reported) {
                    traffic_row["predicted_next_condition"] = codes(forecast.roads);
                    forecasts.emplace(id, forecast.roads);
                }
                auto actual = forecast;
                actual.roads = next_roads;
                if (probe_successors_) {
                    if (legacy || reported)
                        probe = successor_probe(forecast, actual);
                    refueling = early_refueling(actual, Grid(actual));
                }
            }
            traffic_teams.emplace_back(std::move(traffic_row));
            daily.emplace_back(Json::Object{
                {"team_id", id}, {"status", plan.status}, {"detail", plan.detail},
                {"fallback", plan.status == "accepted" ? Json() : Json("full_day_wait")},
                {"submitted_actions", std::move(plan.submitted)},
                {"official_actions", serialize_official_actions(game, grid, plan.actions)},
                {"start_agents", agents_json(game.agents)}, {"checked", std::move(checked)},
                {"missing_brands", strings(missing_brands)}, {"opening_bounds", std::move(missing)},
                {"actual_next_early_refueling", std::move(refueling)},
                {"motion", std::move(details)}, {"successor_road_control", std::move(probe)}});
        }

        Json traffic = Json::Object{
            {"actual_condition", codes(shared_.roads)},
            {"previous_day_occupancy", column([&](int cell) { return exact_history_[0][cell]; })},
            {"preceding_two_day_occupancy", column([&](int cell) {
                return exact_history_[0][cell] + exact_history_[1][cell]; })},
            {"resolved_occupancy", column([&](int cell) { return total[cell]; })},
            {"actual_next_condition", has_next ? codes(next_roads) : Json()},
            {"teams", std::move(traffic_teams)}};
        const int day = shared_.day, steps = shared_.steps;
        // Commit all authoritative state only after every plan and diagnostic finished.
        for (auto &[id, team] : teams_) {
            auto &result = resolved.at(id).result;
            team.score[0] = result.global_types.size();
            team.score[1] += result.day_types.size();
            team.score[2] += result.servings;
            team.brands = std::move(result.global_types);
            team.agents = std::move(result.agents);
            team.own_history[1] = std::move(team.own_history[0]);
            team.own_history[0] = std::move(result.road_stay);
            auto forecast = forecasts.find(id);
            team.predicted_roads = forecast == forecasts.end() ? std::map<int, std::string>{} :
                                                                std::move(forecast->second);
        }
        exact_history_[1] = std::move(exact_history_[0]);
        exact_history_[0] = std::move(total);
        shared_.roads = std::move(next_roads);
        ++shared_.day;
        if (has_next)
            shared_.steps = shared_.day_steps[day];
        return Json::Object{{"day", day}, {"steps", steps}, {"teams", std::move(daily)},
                            {"traffic", std::move(traffic)}, {"next", state()},
                            {"rankings", has_next ? Json() : rankings()}};
    }
};

} // namespace hexudon::arena
