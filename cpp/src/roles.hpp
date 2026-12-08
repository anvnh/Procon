#pragma once
#include "traffic.hpp"

namespace hexudon {
// Evaluate short forecasts locally; the server only receives the chosen types.
inline Json select_roles(Game g, int trials, int seed, double seconds,
                         TrafficPredictor predictor = TrafficPredictor::baseline) {
    auto start = Clock::now();
    auto end = start + std::chrono::duration_cast<Clock::duration>(
                           std::chrono::duration<double>(seconds));
    configure_prediction(g, predictor, end);
    int n = int(g.agents.size());
    if (n < 2)
        throw std::runtime_error("Role selection needs at least two agents");
    std::vector<std::pair<int, int>> central;
    for (int i = 0; i < n; ++i) {
        int distance = 0;
        for (const auto &s : g.spots)
            distance += hex_distance(g.width, g.agents[i].position, s.cell);
        central.push_back({distance, i});
    }
    std::sort(central.begin(), central.end());
    std::vector<std::vector<int>> candidates;
    if (g.spots.empty() || double(g.capacity) >= double(g.days) * g.steps * 2)
        candidates.push_back({});
    if (!g.spots.empty()) {
        for (int i = 0; i < std::min(n, 3); ++i)
            candidates.push_back({central[i].second});
        if (n >= 5 && double(g.capacity) <= double(g.steps) * 2)
            for (int i = 0; i < std::min(n, 4); ++i)
                for (int j = i + 1; j < std::min(n, 4); ++j)
                    candidates.push_back(
                        {central[i].second, central[j].second});
    }
    Json::Array records, best_types;
    std::array<long long, 5> best_key{};
    bool have_best = false;
    for (size_t ix = 0; ix < candidates.size(); ++ix) {
        if (ix && expired(end))
            break;
        Game variant = g;
        Json::Array types, tankers;
        for (int i = 0; i < n; ++i) {
            bool tanker =
                std::find(candidates[ix].begin(), candidates[ix].end(), i) !=
                candidates[ix].end();
            variant.agents[i].patrol = !tanker;
            variant.agents[i].fuel = tanker ? -1 : g.capacity;
            types.emplace_back(tanker ? 1 : 0);
            if (tanker)
                tankers.emplace_back(g.agents[i].id);
        }
        Game projection = variant;
        int daily = 0, servings = 0, days = std::min(2, g.days - g.day + 1);
        bool completed = true;
        for (int offset = 0; offset < days; ++offset) {
            double remaining =
                std::chrono::duration<double>(end - Clock::now()).count();
            if (remaining <= 0) {
                completed = false;
                break;
            }
            double budget =
                remaining / ((candidates.size() - ix) * days - offset);
            auto response = plan_day(
                projection, trials,
                int(unsigned(seed) + unsigned(ix) + unsigned(offset) * 103U),
                budget);
            auto actions = parse_actions(projection, response.at("actions"));
            Grid grid(projection);
            auto sim = simulate(projection, grid, actions);
            daily += int(sim.day_types.size());
            servings += sim.servings;
            if (projection.day < projection.days)
                projection = advance_day(projection, sim);
            else {
                projection.agents = sim.agents;
                projection.global_types = sim.global_types;
            }
        }
        // Never compare a truncated forecast with completed two-day forecasts.
        if (!completed && have_best)
            break;
        int fresh = 0;
        long long fuel = 0;
        for (const auto &t : projection.global_types)
            if (!g.global_types.count(t))
                ++fresh;
        for (const auto &a : projection.agents)
            if (a.patrol)
                fuel += a.fuel;
        std::array<long long, 5> key{fresh, daily, servings,
                                     -int(candidates[ix].size()), fuel};
        records.emplace_back(Json::Object{
            {"tankers", tankers},
            {"two_day_projection_score", Json::Array{fresh, daily, servings}},
            {"forecast_complete", completed}});
        if (!have_best || key > best_key) {
            have_best = true;
            best_key = key;
            best_types = types;
        }
    }
    if (!have_best)
        throw std::runtime_error("Role selection produced no candidate");
    Json::Object selected;
    for (int i = 0; i < n; ++i)
        selected[g.agents[i].id] =
            best_types[i].integer() == 0 ? "patrol" : "refuel";
    return Json::Object{
        {"types", best_types},
        {"report",
         Json::Object{
             {"roles_fixed", false},
             {"solver", "cpp"},
             {"selected_roles", selected},
             {"candidates", records},
             {"selection_seconds",
              std::chrono::duration<double>(Clock::now() - start).count()}}}};
}

inline Json rollout(Game projection, int trials, int seed, double seconds,
                    LookaheadOptions options, const AlnsOptions &alns,
                    const TrafficOptions &traffic = {}, ForecastOptions forecast = {}) {
    const auto initial_types = projection.global_types;
    Json::Array reports;
    int daily_types = 0, servings = 0;
    for (int day = projection.day; day <= projection.days; ++day) {
        auto response = traffic_solve_day(projection, trials,
            int((unsigned(seed) + unsigned(day - 1)) & 0x7fffffffU), seconds, options, alns, traffic, forecast);
        auto actions = parse_actions(projection, response.at("actions"));
        Grid grid(projection);
        auto result = simulate(projection, grid, actions);
        auto daily = response.at("report").object();
        daily["steps"] = projection.steps;
        daily["official_actions"] = response.at("official_actions");
        Json::Object roads;
        for (const auto &[cell, status] : projection.roads)
            roads[std::to_string(cell)] = status;
        daily["road_conditions"] = roads;
        reports.emplace_back(std::move(daily));
        daily_types += int(result.day_types.size());
        servings += result.servings;
        if (day < projection.days)
            projection = advance_day(projection, result);
        else
            projection.global_types = result.global_types;
    }
    int fresh = 0;
    for (const auto &type : projection.global_types)
        if (!initial_types.count(type))
            ++fresh;
    Json::Object roads;
    for (const auto &[cell, condition] : projection.roads)
        roads[std::to_string(cell)] = condition;
    return Json::Object{
        {"warning", "Offline projection only: future opposition traffic is unknown"},
        {"new_match_types", fresh},
        {"sum_daily_types", daily_types},
        {"total_servings", servings},
        {"daily_reports", reports},
        {"projected_road_conditions", roads}};
}
} // namespace hexudon
