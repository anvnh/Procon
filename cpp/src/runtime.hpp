#pragma once
#include "bridge.hpp"
#include "solver_policy.hpp"

namespace hexudon {
inline const Json &optional(const Json &j, const std::string &key) {
    static const Json null;
    auto object = std::get_if<Json::Object>(&j.value);
    if (!object)
        return null;
    auto it = object->find(key);
    return it == object->end() ? null : it->second;
}
inline std::string scalar_text(const Json &j) {
    if (auto value = std::get_if<std::string>(&j.value))
        return *value;
    return std::to_string(j.integer());
}
inline Json type_count(const Json &value) {
    if (auto items = std::get_if<Json::Array>(&value.value)) {
        std::set<std::string> unique;
        for (const auto &item : *items)
            unique.insert(scalar_text(item));
        return int(unique.size());
    }
    nonnegative(value, "type count");
    return value;
}
inline Json replay_summary(const Json &replay, int expected_days, const std::string &team_id) {
    const Json unavailable = Json::Object{{"maximum", Json()}, {"daily_results", Json()}};
    auto days = std::get_if<Json::Array>(&optional(replay, "days").value);
    if (!days)
        return unavailable;
    try {
        std::map<int, int> counts;
        for (const auto &day : *days) {
            int index = day.at("day").integer();
            if (index < 0 || index >= expected_days || counts.count(index))
                return unavailable;
            const Json *own = nullptr;
            for (const auto &team : day.at("teams").array())
                if (!is_null(optional(team, "team_id")) &&
                    scalar_text(team.at("team_id")) == team_id) {
                    own = &team;
                    break;
                }
            if (!own)
                return unavailable;
            counts[index] = type_count(own->at("types")).integer();
        }
        if (int(counts.size()) != expected_days)
            return unavailable;
        int maximum = 0;
        Json::Array daily;
        for (const auto &[day, count] : counts) {
            maximum = std::max(maximum, count);
            daily.emplace_back(Json::Object{{"day", day}, {"types", count}});
        }
        return Json::Object{{"maximum", maximum}, {"daily_results", daily}};
    } catch (const std::exception &) {
        return unavailable;
    }
}
inline Json collection_summary(const Json &request) {
    const auto &config = request.at("config");
    const auto &team = request.at("team");
    const auto &detail = optional(optional(request.at("result"), "detail"), request.at("team_id").str());
    const auto &types = is_null(optional(detail, "distinct_types"))
                            ? team.at("distinct_types") : detail.at("distinct_types");
    const auto &servings = is_null(optional(detail, "total_servings"))
                            ? team.at("total_servings") : detail.at("total_servings");
    nonnegative(servings, "total_servings");
    return Json::Object{
        {"types", type_count(types)}, {"servings", servings},
        {"bounds", collection_bounds(config, team)},
        {"replay", replay_summary(request.at("replay"), int(config.at("daySteps").array().size()),
                                  request.at("team_id").str())}};
}
inline double finite_number(const Json &j, const std::string &field) {
    auto value = std::get_if<double>(&j.value);
    if (!value || !std::isfinite(*value))
        throw std::runtime_error(field + " must be a finite number or null");
    return *value;
}
inline Json timing(const Json &request) {
    const auto &value = optional(request.at("state"), request.at("field").str());
    double now = finite_number(request.at("now"), "now");
    Json remaining;
    if (!is_null(value)) {
        remaining = finite_number(value, request.at("field").str()) -
                    (now - finite_number(request.at("observed_at"), "observed_at"));
    } else if (!is_null(optional(request, "ends_at"))) {
        const auto &clock = request.at("clock");
        // HTTP Date has one-second resolution. Use the upper end of that second.
        double server_now = is_null(optional(clock, "server_timestamp"))
                                ? finite_number(clock.at("wall_time"), "wall_time")
                                : finite_number(clock.at("server_timestamp"), "server_timestamp") + 1.0 +
                                  now - finite_number(clock.at("observed_at"), "clock.observed_at");
        remaining = finite_number(request.at("ends_at"), "endsAt") - server_now;
    }
    Json budget;
    bool open = false;
    if (!is_null(remaining)) {
        double margin = finite_number(request.at("margin"), "margin");
        double seconds = finite_number(request.at("seconds"), "seconds");
        budget = std::min(seconds, remaining.number() - margin);
        open = budget.number() > 0;
    }
    return Json::Object{{"remaining", remaining}, {"seconds", budget}, {"open", open}};
}
inline Json validate_runtime(const Json &request) {
    int trials, seed;
    double seconds;
    search_budget(request, trials, seed, seconds);
    if (finite_number(request.at("poll_seconds"), "poll_seconds") <= 0 ||
        finite_number(request.at("margin"), "deadline margin") < 0)
        throw std::runtime_error("poll interval must be positive and deadline margin nonnegative");
    Json::Object result{{"valid", true}};
    if (request.contains("solver_policy"))
        result["solver_policy"] = policy_name(parse_solver_policy(request.at("solver_policy")));
    return result;
}
inline Json retry_policy(const Json &request) {
    int failures = nonnegative(request.at("failures"), "failures");
    double poll = finite_number(request.at("poll_seconds"), "poll_seconds");
    double retry_after = is_null(request.at("retry_after")) ? 0 : finite_number(request.at("retry_after"), "retry_after");
    if (poll <= 0 || failures > 4)
        throw std::runtime_error("Invalid retry policy inputs");
    int next = failures + 1;
    return Json::Object{{"failures", next}, {"retry", failures < 4},
                        {"delay", std::min(30.0, std::max(poll * std::pow(2.0, next), retry_after))}};
}
inline Json neutral_agents(const Json &game, const Json &commands) {
    Json::Array agents;
    for (const auto &agent : game.at("agents").array()) {
        const auto &id = agent.at("id").str();
        commands.at(id).array();
        agents.emplace_back(Json::Object{{"id", id}, {"role", agent.at("role")},
            {"commands", commands.at(id)}, {"positions_by_step", Json::Array{}}});
    }
    return agents;
}
inline Json official_plan(const Game &game, const Json &plan, const Json &game_id) {
    Grid grid(game);
    const auto &matrix = plan.at("official_actions");
    const auto actions = parse_official_actions(game, grid, matrix);
    simulate(game, grid, actions);
    return Json::Object{{"game_id", game_id}, {"day", game.day - 1}, {"actions", matrix}};
}
} // namespace hexudon
