#include "roles.hpp"
#include <iostream>
#include <iterator>

int main() {
    using namespace hexudon;
    try {
        std::string input{std::istreambuf_iterator<char>(std::cin),
                          std::istreambuf_iterator<char>()};
        auto request = JsonParser(input).parse();
        auto operation = request.at("operation").str();
        if (operation == "fallback_roles") {
            int count = request.at("agent_count").integer();
            if (count < 3 || count > 8)
                throw std::runtime_error("Fallback role count must be 3..8");
            Json::Array types;
            for (int i = 0; i < count; ++i)
                types.emplace_back(i + 1 == count ? 1 : 0);
            std::cout << Json(Json::Object{{"types", types}}).dump() << '\n';
            return 0;
        }
        if (operation == "collection_bounds") {
            int days = request.at("days").integer();
            int patrols = request.at("patrols").integer();
            if (days < 1 || patrols < -1)
                throw std::runtime_error("Invalid collection bound inputs");
            std::set<std::string> brands;
            int spots = 0, per_day = 0;
            for (const auto &item : request.at("spots").array()) {
                auto brand = item.at("brand").str();
                int stock = item.at("stock").integer();
                if (brand.empty() || stock < 0)
                    throw std::runtime_error("Invalid collection bound spot");
                brands.insert(brand);
                ++spots;
                if (patrols >= 0)
                    per_day += std::min(stock, patrols);
            }
            Json upper;
            if (patrols >= 0)
                upper = Json(per_day * days);
            std::cout << Json(Json::Object{
                             {"max_types", int(brands.size())},
                             {"spot_count", spots},
                             {"upper_bound", upper}})
                             .dump()
                      << '\n';
            return 0;
        }
        auto game = parse_game(request.at("game"), operation == "roles");
        if (operation == "validate") {
            std::cout << Json(Json::Object{{"valid", true}}).dump() << '\n';
        } else if (operation == "plan" || operation == "roles" ||
                   operation == "rollout") {
            int trials = request.at("trials").integer(),
                seed = request.at("seed").integer();
            double seconds = request.at("seconds").number();
            if (trials < 1 || trials > 100000 || !std::isfinite(seconds) ||
                seconds <= 0 || seconds > 86400)
                throw std::runtime_error("Invalid search budget");
            Json response = operation == "roles"
                                ? select_roles(game, trials, seed, seconds)
                            : operation == "rollout"
                                ? rollout(game, trials, seed, seconds)
                                : plan_day(game, trials, seed, seconds);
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
            auto result = report(game, simulate(game, grid, actions), 0, 0).object();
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
