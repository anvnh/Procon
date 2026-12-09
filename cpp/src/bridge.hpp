#pragma once
#include "roles.hpp"

namespace hexudon {
inline bool is_null(const Json &j) {
    return std::holds_alternative<std::nullptr_t>(j.value);
}
inline int nonnegative(const Json &j, const std::string &name, int minimum = 0) {
    int value = j.integer();
    if (value < minimum)
        throw std::runtime_error(name + " is below its minimum");
    return value;
}
inline std::string enum_name(const Json &j, const std::vector<std::string> &names) {
    int value = j.integer();
    if (value < 0 || value >= int(names.size()))
        throw std::runtime_error("Unknown official enum value");
    return names[value];
}
inline bool board_withheld(const Json &config) {
    return (config.contains("board_withheld") &&
            std::get<bool>(config.at("board_withheld").value)) ||
           !config.contains("map") || is_null(config.at("map")) ||
           !config.at("map").contains("cells") ||
           config.at("map").at("cells").array().empty();
}
inline Json::Object observed_roads(const Json &day) {
    Json::Object roads;
    if (day.contains("traffics"))
        for (const auto &item : day.at("traffics").array()) {
            auto key = std::to_string(nonnegative(item.at("pos"), "traffic.pos"));
            if (roads.count(key))
                throw std::runtime_error("Duplicate traffic cell");
            roads[key] = enum_name(item.at("status"), {"smooth", "congested", "jam"});
        }
    return roads;
}
inline Json observed_opponents(const Json &day, size_t agent_count, int teams) {
    // Null entries preserve slots. Only the documented observation fields reach the solver.
    const auto *rows = std::get_if<Json::Array>(&optional_field(day, "others").value);
    if (!rows || rows->size() >= size_t(teams))
        return Json();
    Json::Array others;
    for (const auto &row : *rows) {
        const auto *roster = std::get_if<Json::Array>(&optional_field(row, "agents").value);
        Json observed_agents;
        if (roster && roster->size() <= agent_count) {
            Json::Array sanitized;
            for (const auto &agent : *roster)
                sanitized.emplace_back(Json::Object{
                    {"pos", optional_integer(optional_field(agent, "pos"))},
                    {"kind", optional_integer(optional_field(agent, "kind"))}});
            observed_agents = std::move(sanitized);
        }
        others.emplace_back(Json::Object{
            {"id", optional_integer(optional_field(row, "id"))}, {"agents", std::move(observed_agents)}});
    }
    return others;
}
inline Json normalize_official(const Json &config, const Json &day,
                               const Json &history, const Json &previous_day = Json()) {
    if (board_withheld(config))
        throw std::runtime_error("The server has not published the board yet");
    const auto &board = config.at("map");
    int width = nonnegative(board.at("width"), "width", 8);
    int height = nonnegative(board.at("height"), "height", 8);
    const auto &rows = board.at("cells").array();
    if (int(rows.size()) != height)
        throw std::runtime_error("map.cells must be a height x width matrix");
    Json::Array terrain;
    for (const auto &row : rows) {
        if (int(row.array().size()) != width)
            throw std::runtime_error("map.cells must be a height x width matrix");
        for (const auto &cell : row.array())
            terrain.emplace_back(enum_name(cell, {"plain", "road", "mountain", "pond"}));
    }
    const auto &schedule = config.at("daySteps").array();
    if (schedule.empty())
        throw std::runtime_error("daySteps must be a nonempty list");
    for (const auto &step : schedule)
        nonnegative(step, "daySteps entry", 1);
    int index = is_null(day) ? 0 : nonnegative(day.at("day"), "day");
    if (index >= int(schedule.size()))
        throw std::runtime_error("API day is outside daySteps");
    if (index > 0 && is_null(history))
        throw std::runtime_error("Day 2+ requires server-confirmed distinct_types history");
    int capacity = nonnegative(config.at("fuelLimits"), "fuelLimits", 1);
    const auto &starts = config.at("agents").array();
    if (starts.size() < 3 || starts.size() > 8)
        throw std::runtime_error("config.agents must contain 3..8 initial positions");
    Json::Array spots, agents;
    Json::Object roads;
    for (const auto &spot : config.at("spots").array())
        spots.emplace_back(Json::Object{
            {"cell", nonnegative(spot.at("pos"), "spot.pos")},
            {"chain", std::to_string(nonnegative(spot.at("brand"), "spot.brand"))},
            {"stock", nonnegative(spot.at("stocks"), "spot.stocks", 1)}});
    if (is_null(day)) {
        for (size_t i = 0; i < starts.size(); ++i)
            agents.emplace_back(Json::Object{
                {"id", std::to_string(i)},
                {"position", nonnegative(starts[i], "agent start")},
                {"fuel", capacity}, {"role", "unknown"}});
    } else {
        const auto &items = day.at("agents").array();
        if (items.size() != starts.size())
            throw std::runtime_error("Day agent count does not match config agent order");
        for (size_t i = 0; i < items.size(); ++i) {
            const auto &item = items[i];
            auto role = enum_name(item.at("kind"), {"patrol", "refuel"});
            agents.emplace_back(Json::Object{
                {"id", std::to_string(i)},
                {"position", nonnegative(item.at("pos"), "agent.pos")},
                {"fuel", role == "patrol" ? nonnegative(item.at("fuel"), "agent.fuel") : -1},
                {"role", role}});
        }
        roads = observed_roads(day);
    }
    std::set<std::string> seen;
    if (!is_null(history))
        for (const auto &item : history.array())
            seen.insert(std::holds_alternative<std::string>(item.value) ? item.str() :
                        std::to_string(nonnegative(item, "distinct type")));
    Json::Object game{
        {"width", width}, {"height", height}, {"terrain", terrain},
        {"spots", spots}, {"agents", agents}, {"fuel_capacity", capacity},
        {"steps", schedule[index]}, {"day", index + 1}, {"days", int(schedule.size())},
        {"day_steps", schedule},
        {"road_conditions", roads}, {"seen_global", strings(seen)},
        {"collected_day_types", Json::Array{}}};
    const int teams = nonnegative(config.at("players"), "players", 1);
    const int busy = nonnegative(config.at("busyThreshold"), "busyThreshold");
    const int jam = nonnegative(config.at("jammedThreshold"), "jammedThreshold", busy);
    game["traffic_thresholds"] = Json::Object{{"busy", busy}, {"jam", jam}, {"teams", teams}};
    if (!is_null(day) && day.contains("others"))
        game["others"] = observed_opponents(day, starts.size(), teams);
    if (index > 0 && optional_integer(optional_field(previous_day, "day")) == index - 1) {
        if (previous_day.contains("others"))
            game["opponent_history"] = Json::Object{
                {"day", index}, {"others", observed_opponents(previous_day, starts.size(), teams)}};
        try {
            if (previous_day.contains("traffics"))
                game["road_observation_history"] = Json::Object{
                    {"day", index}, {"conditions", observed_roads(previous_day)}};
        } catch (const std::exception &) {
            // An unusable saved road observation cannot block the current day.
        }
    }
    return game;
}
inline bool has_unknown_roles(const Json &game) {
    for (const auto &agent : game.at("agents").array())
        if (agent.at("role").str() == "unknown")
            return true;
    return false;
}
inline Json apply_role_types(const Json &game, const Json &types) {
    auto selected = game.object();
    auto agents = game.at("agents").array();
    if (agents.size() != types.array().size())
        throw std::runtime_error("Agent type count must equal agent count");
    for (size_t i = 0; i < agents.size(); ++i) {
        int kind = types.array()[i].integer();
        if (kind != 0 && kind != 1)
            throw std::runtime_error("Invalid native role type");
        auto agent = agents[i].object();
        agent["role"] = kind == 0 ? "patrol" : "refuel";
        agent["fuel"] = kind == 0 ? game.at("fuel_capacity") : Json(-1);
        agents[i] = agent;
    }
    selected["agents"] = agents;
    parse_game(selected);
    return selected;
}
inline Json fixed_roles(const Json &game) {
    parse_game(game);
    Json::Array types;
    for (const auto &agent : game.at("agents").array())
        types.emplace_back(agent.at("role").str() == "patrol" ? 0 : 1);
    return Json::Object{{"types", types}, {"report", Json::Object{{"roles_fixed", true}}}};
}
inline Json fallback_roles(int count) {
    if (count < 3 || count > 8)
        throw std::runtime_error("Fallback role count must be 3..8");
    Json::Array types;
    for (int i = 0; i < count; ++i)
        types.emplace_back(i + 1 == count ? 1 : 0);
    return types;
}
inline Json collection_bounds(const Json &config, const Json &team) {
    int days = int(config.at("daySteps").array().size());
    const auto &starts = config.at("agents").array();
    if (days < 1)
        throw std::runtime_error("Invalid collection bound days");
    int patrols = 0;
    bool known = team.contains("agents") &&
                 std::holds_alternative<Json::Array>(team.at("agents").value) &&
                 team.at("agents").array().size() == starts.size();
    if (known)
        for (const auto &agent : team.at("agents").array()) {
            if (!std::holds_alternative<Json::Object>(agent.value) ||
                (!agent.contains("type") && !agent.contains("kind"))) {
                known = false;
                break;
            }
            const auto &role = agent.at(agent.contains("type") ? "type" : "kind");
            auto name = std::get_if<std::string>(&role.value);
            auto number = std::get_if<double>(&role.value);
            if ((name && *name == "patrol") || (number && *number == 0))
                ++patrols;
            else if (!((name && *name == "refuel") || (number && *number == 1))) {
                known = false;
                break;
            }
        }
    std::set<std::string> brands;
    int spots = 0;
    double per_day = 0;
    for (const auto &spot : config.at("spots").array()) {
        const auto &brand = spot.at("brand");
        auto name = std::get_if<std::string>(&brand.value);
        auto key = name ? *name : std::to_string(brand.integer());
        int stock = nonnegative(spot.at("stocks"), "spot.stocks");
        if (key.empty())
            throw std::runtime_error("Invalid collection bound brand");
        brands.insert(key);
        ++spots;
        if (known)
            per_day += std::min(stock, patrols);
    }
    return Json::Object{{"max_types", int(brands.size())}, {"spot_count", spots},
                        {"upper_bound", known ? Json(per_day * days) : Json()}};
}
inline void search_budget(const Json &request, int &trials, int &seed, double &seconds) {
    trials = request.at("trials").integer();
    double raw_seed = request.at("seed").number();
    if (!std::isfinite(raw_seed) || raw_seed != std::floor(raw_seed))
        throw std::runtime_error("Seed must be a finite integer");
    double offset = request.contains("seed_offset") ? request.at("seed_offset").integer() : 0;
    double normalized = std::fmod(raw_seed + offset, 2147483648.0);
    seed = int(normalized < 0 ? normalized + 2147483648.0 : normalized);
    seconds = request.at("seconds").number();
    if (trials < 1 || trials > 100000 || !std::isfinite(seconds) || seconds <= 0 || seconds > 86400)
        throw std::runtime_error("Invalid search budget");
}

inline AlnsOptions alns_options(const Json &request) {
    AlnsOptions options;
    if (!request.contains("alns"))
        return options;
    const auto &json = request.at("alns");
    if (json.contains("iterations"))
        options.iterations = json.at("iterations").integer();
    if (json.contains("workers"))
        options.workers = json.at("workers").integer();
    if (json.contains("destruction"))
        options.destruction = json.at("destruction").integer();
    if (json.contains("cooling_iterations"))
        options.cooling_iterations = json.at("cooling_iterations").integer();
    if (options.iterations < 0 || options.iterations > 100000 ||
        options.cooling_iterations < 0 || options.cooling_iterations > 100000 ||
        options.workers < 1 || options.workers > 8 ||
        options.destruction < 1 || options.destruction > 100)
        throw std::runtime_error("Invalid ALNS iteration, worker or destruction limit");
    if (json.contains("operators")) {
        const auto name = json.at("operators").str();
        if (name == "core")
            options.operators = AlnsOperators::core;
        else if (name == "routing")
            options.operators = AlnsOperators::routing;
        else if (name == "without_local")
            options.operators = AlnsOperators::without_local;
        else if (name != "full")
            throw std::runtime_error("Unknown ALNS operator set");
    }
    if (json.contains("acceptance")) {
        const auto name = json.at("acceptance").str();
        if (name == "threshold")
            options.acceptance = AlnsAcceptance::threshold;
        else if (name == "improving")
            options.acceptance = AlnsAcceptance::improving;
        else if (name != "anneal")
            throw std::runtime_error("Unknown ALNS acceptance schedule");
    }
    return options;
}

inline AdaptiveOptions benchmark_search_options(const Json &request) {
    if (!request.contains("benchmark_search"))
        return {};
    const auto &settings = request.at("benchmark_search").object();
    AdaptiveOptions options;
    for (const auto &[key, value] : settings) {
        const bool enabled = std::get<bool>(value.value);
        if (key == "batches")
            options.batches = enabled;
        else if (key == "finalists")
            options.finalists = enabled;
        else if (key == "serving")
            options.serving = enabled;
        else if (key == "endgame")
            options.endgame = enabled;
        else
            throw std::runtime_error("Unknown benchmark search option");
    }
    return options;
}

inline TrafficOptions traffic_options(const Json &request) {
    TrafficOptions options;
    if (!request.contains("traffic"))
        return options;
    const auto &settings = request.at("traffic");
    if (settings.contains("profile")) {
        const auto profile = settings.at("profile").str();
        if (profile == "recovery") {
            options.enabled = true;
            options.model = CongestionModel::none;
            options.alns = options.reroute = options.long_forecast = false;
        } else if (profile == "traffic") {
            options.enabled = true;
        } else if (profile != "stage2") {
            throw std::runtime_error("Unknown traffic search profile");
        }
    }
    auto toggle = [&](const char *key, bool &value) {
        if (settings.contains(key))
            value = std::get<bool>(settings.at(key).value);
    };
    toggle("enabled", options.enabled);
    toggle("recovery", options.recovery);
    toggle("reroute", options.reroute);
    toggle("alns", options.alns);
    toggle("long_forecast", options.long_forecast);
    toggle("preposition", options.preposition);
    toggle("rebuild", options.rebuild);
    toggle("joint_rebuild", options.joint_rebuild);
    toggle("refine_successor", options.refine_successor);
    toggle("focused_restarts", options.focused_restarts);
    toggle("require_daily_gain", options.require_daily_gain);
    if (settings.contains("front"))
        options.front = settings.at("front").integer();
    if (settings.contains("coefficient"))
        options.coefficient = settings.at("coefficient").integer();
    if (settings.contains("beam"))
        options.beam = settings.at("beam").integer();
    if (options.front < 2 || options.front > 8 || options.coefficient < 0 ||
        options.coefficient > 12 || options.beam < 1 || options.beam > 16)
        throw std::runtime_error("Invalid traffic search configuration");
    if (settings.contains("model")) {
        const auto name = settings.at("model").str();
        if (name == "none")
            options.model = CongestionModel::none;
        else if (name == "linear")
            options.model = CongestionModel::linear;
        else if (name == "threshold")
            options.model = CongestionModel::threshold;
        else if (name != "corridor")
            throw std::runtime_error("Unknown congestion model");
    }
    return options;
}

inline ForecastOptions benchmark_forecast_options(const Json &request) {
    ForecastOptions options;
    if (request.contains("benchmark_forecast")) {
        const auto &settings = request.at("benchmark_forecast");
        options.predictor = parse_predictor(settings.at("predictor").str());
        options.telemetry = true;
        if (settings.contains("robust"))
            options.robust = std::get<bool>(settings.at("robust").value);
    }
    return options;
}
} // namespace hexudon
