#include "../src/bridge.hpp"
#include "arena.hpp"
#include <iostream>

int main() {
    using namespace hexudon;
    try {
        std::string line;
        std::optional<arena::Arena> match;
        while (std::getline(std::cin, line)) {
            const auto request = JsonParser(line).parse();
            const auto operation = request.at("operation").str();
            Json response;
            if (operation == "start" && !match) {
                match.emplace(request);
                response = match->state();
            } else if (operation == "resolve" && match) {
                response = match->resolve(request);
            } else if (operation == "greedy" && !match) {
                const auto game = parse_game(request.at("game"));
                const Grid grid(game);
                int trials, seed;
                double seconds;
                search_budget(request, trials, seed, seconds);
                const auto start = Clock::now();
                const auto end = start + std::chrono::duration_cast<Clock::duration>(
                    std::chrono::duration<double>(seconds));
                auto planned = arena::greedy_plan(game, grid, end);
                response = serialize_plan(game, grid, planned, 0, start);
                plan_report(response)["layout_termination"] = expired(end) ? "deadline" : "greedy_exhausted";
                plan_report(response)["alns_termination"] = "disabled";
            } else {
                throw std::runtime_error("Invalid arena operation for the session");
            }
            std::cout << response.dump() << std::endl;
        }
        return 0;
    } catch (const std::exception &e) {
        std::cerr << "HEXUDON arena: " << e.what() << '\n';
        return 2;
    }
}
