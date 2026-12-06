#pragma once
#include "model.hpp"
#include <functional>
#include <queue>
#include <tuple>

namespace hexudon {
constexpr int INF = 1000000000;
struct Route {
    std::vector<int> nodes;
    int time = 0, fuel = 0;
};
using Routes = std::vector<std::vector<Route>>;
struct Grid {
    const Game &game;
    std::vector<std::vector<int>> neighbors;
    std::vector<int> times, fuels;
    explicit Grid(const Game &g) : game(g) {
        int n = g.width * g.height;
        neighbors.resize(n);
        times.resize(n);
        fuels.resize(n);
        for (int u = 0; u < n; ++u) {
            int r = u / g.width, c = u % g.width, shift = r % 2 == 0 ? 1 : 0;
            std::array<std::pair<int, int>, 6> offsets{{{0, -1},
                                                        {0, 1},
                                                        {-1, shift - 1},
                                                        {-1, shift},
                                                        {1, shift - 1},
                                                        {1, shift}}};
            for (auto [dr, dc] : offsets) {
                int rr = r + dr, cc = c + dc;
                if (rr >= 0 && rr < g.height && cc >= 0 && cc < g.width &&
                    g.terrain[rr * g.width + cc] != "pond")
                    neighbors[u].push_back(rr * g.width + cc);
            }
            auto t = g.terrain[u];
            fuels[u] = t == "pond" ? 0 : (t == "plain" ? 1 : 2);
            if (t == "plain")
                times[u] = 2;
            else if (t == "mountain")
                times[u] = 3;
            else if (t == "pond")
                times[u] = INF;
            else {
                if (g.day > 1 && !g.roads.count(u))
                    throw std::runtime_error("Missing daily road condition");
                auto s = g.day == 1 ? "smooth" : g.roads.at(u);
                times[u] = s == "smooth" ? 1 : (s == "congested" ? 2 : 4);
            }
        }
    }

    std::pair<std::vector<int>, std::vector<int>>
    walk(int src, int limit, Deadline end = Deadline::max(),
         const std::vector<int> *road_usage = nullptr,
         bool prefer_clean = false) const {
        const int N = int(neighbors.size());
        std::vector<int> dist(N, INF), wdist(N, INF), parent(N, -1);
        using Item = std::tuple<int, int, int>; // (weighted_cost, real_time, u)
        std::priority_queue<Item, std::vector<Item>, std::greater<Item>> q;
        dist[src] = 0;
        wdist[src] = 0;
        q.emplace(0, 0, src);
        int processed = 0;
        const bool avoid = prefer_clean && (game.day < game.days);
        while (!q.empty()) {
            if ((++processed & 255) == 0 && expired(end))
                break;
            auto [w, t, u] = q.top();
            q.pop();
            if (w != wdist[u])
                continue;
            int next_t = t + times[u];
            if (next_t > limit)
                continue;
            int rpen = 0;
            if (avoid && game.terrain[u] == "road") {
                int used = (road_usage && u < int(road_usage->size()))
                               ? (*road_usage)[u]
                               : 0;
                rpen = (used > 0) ? 7 : 3;
            }
            int next_w = w + times[u] * 4 + rpen;
            for (int v : neighbors[u]) {
                if (next_w < wdist[v] ||
                    (next_w == wdist[v] && next_t < dist[v])) {
                    wdist[v] = next_w;
                    dist[v] = next_t;
                    parent[v] = u;
                    q.emplace(next_w, next_t, v);
                }
            }
        }
        return {dist, parent};
    }

    Route walk_route(int src, int dst, int limit, Deadline end,
                     const std::vector<int> *road_usage = nullptr,
                     bool prefer_clean = false) const {
        auto [dist, parent] = walk(src, limit, end, road_usage, prefer_clean);
        if (dist[dst] == INF && prefer_clean) {
            std::tie(dist, parent) = walk(src, limit, end, nullptr, false);
        }
        if (dist[dst] == INF)
            return {{src}, 0, 0};
        std::vector<int> nodes{dst};
        while (nodes.back() != src)
            nodes.push_back(parent[nodes.back()]);
        std::reverse(nodes.begin(), nodes.end());
        return {nodes, dist[dst], 0};
    }
    Routes fuel_routes(int src, int available, int limit, Deadline end,
                       const std::vector<int> *road_usage = nullptr,
                       const std::vector<bool> *targets = nullptr) const {
        const int N = int(neighbors.size());
        Routes result(N);
        if (available < 0 || limit <= 0 || expired(end))
            return result;

        const bool avoid_road = (game.day < game.days);

        auto run_1d = [&](bool prioritize_time) {
            std::vector<int> best_k1(N, INF), best_k2(N, INF), best_t(N, INF),
                best_fs(N, INF), parent(N, -1);
            using Item = std::tuple<int, int, int>;
            std::priority_queue<Item, std::vector<Item>, std::greater<Item>> q;
            best_k1[src] = 0;
            best_k2[src] = 0;
            best_t[src] = 0;
            best_fs[src] = 0;
            q.emplace(0, 0, src);

            int processed = 0;
            while (!q.empty()) {
                if ((++processed & 255) == 0 && expired(end))
                    break;
                auto [k1, k2, u] = q.top();
                q.pop();
                if (k1 > best_k1[u] || (k1 == best_k1[u] && k2 > best_k2[u]))
                    continue;
                int nt = best_t[u] + times[u];
                int nfs = best_fs[u] + fuels[u];
                if (nt > limit || nfs > available)
                    continue;
                int rpen = 0;
                if (avoid_road && game.terrain[u] == "road") {
                    int used = (road_usage && u < int(road_usage->size()))
                                   ? (*road_usage)[u]
                                   : 0;
                    rpen = (used > 0) ? 3 : 1;
                }
                int nk1, nk2;
                if (prioritize_time) {
                    nk1 = nt;
                    nk2 = k2 + fuels[u] * 4 + rpen;
                } else {
                    nk1 = nfs;
                    nk2 = k2 + times[u] * 4 + rpen;
                }
                for (int v : neighbors[u]) {
                    if (nk1 < best_k1[v] ||
                        (nk1 == best_k1[v] && nk2 < best_k2[v])) {
                        best_k1[v] = nk1;
                        best_k2[v] = nk2;
                        best_t[v] = nt;
                        best_fs[v] = nfs;
                        parent[v] = u;
                        q.emplace(nk1, nk2, v);
                    }
                }
            }
            for (int dst = 0; dst < N; ++dst) {
                if (dst == src || best_t[dst] >= INF ||
                    (targets && !(*targets)[dst]))
                    continue;
                int rem_f = available - best_fs[dst];
                std::vector<int> nodes{dst};
                int cur = dst;
                while (cur != src) {
                    cur = parent[cur];
                    nodes.push_back(cur);
                }
                std::reverse(nodes.begin(), nodes.end());
                result[dst].push_back({std::move(nodes), best_t[dst], rem_f});
            }
        };

        if (available >= 2LL * limit) {
            run_1d(true);
            run_1d(false);
            for (int dst = 0; dst < N; ++dst) {
                auto &opts = result[dst];
                if (opts.size() <= 1)
                    continue;
                std::sort(opts.begin(), opts.end(),
                          [](const Route &a, const Route &b) {
                              return a.time != b.time ? a.time < b.time
                                                      : a.fuel > b.fuel;
                          });
                std::vector<Route> pareto;
                int best_f = -1;
                for (auto &r : opts) {
                    if (r.fuel > best_f) {
                        best_f = r.fuel;
                        pareto.push_back(std::move(r));
                    }
                }
                opts = std::move(pareto);
            }
            return result;
        }

        struct Label {
            int time = INF, road_penalty = 0, parent = -1;
        };
        // Every move spends fuel, so a fuel layer is final before we expand it.
        // Removing any cycle improves both time and fuel, bounding useful paths.
        const int max_spent = std::min(available, 2 * (N - 1));
        std::vector<Label> labels(size_t(max_spent + 1) * N);
        std::vector<int> best_time(N, INF), road_penalty(N, 0);
        if (avoid_road)
            for (int u = 0; u < N; ++u)
                if (game.terrain[u] == "road")
                    road_penalty[u] = (road_usage && u < int(road_usage->size()) &&
                                       (*road_usage)[u] > 0) ? 4 : 1;
        labels[src].time = 0;
        int furthest_spent = 0;
        for (int spent = 0; spent <= furthest_spent && !expired(end); ++spent) {
            for (int u = 0; u < N; ++u) {
                int idx = spent * N + u;
                const auto &label = labels[idx];
                // An earlier layer already reached this cell with more fuel.
                if (label.time >= best_time[u])
                    continue;
                best_time[u] = label.time;
                int next_spent = spent + fuels[u];
                int next_time = label.time + times[u];
                if (next_spent > max_spent || next_time > limit)
                    continue;
                int next_penalty = label.road_penalty + road_penalty[u];
                auto cost = std::tie(next_time, next_penalty);
                for (int v : neighbors[u]) {
                    auto &next = labels[next_spent * N + v];
                    auto previous_cost = std::tie(next.time, next.road_penalty);
                    if (cost > previous_cost)
                        continue;
                    if (cost == previous_cost) {
                        // Match the priority order of predecessors in Dijkstra.
                        const auto &parent = labels[next.parent];
                        if (std::tie(label.time, label.road_penalty, u) >=
                            std::make_tuple(parent.time, parent.road_penalty,
                                            next.parent % N))
                            continue;
                    }
                    next = {next_time, next_penalty, idx};
                    furthest_spent = std::max(furthest_spent, next_spent);
                }
            }
        }

        for (int dst = 0; dst < N; ++dst) {
            if (dst == src || (targets && !(*targets)[dst]))
                continue;
            int best_t = INF;
            std::vector<std::pair<int, int>> pareto;
            for (int spent = 0; spent <= furthest_spent; ++spent) {
                int t = labels[spent * N + dst].time;
                if (t < best_t) {
                    best_t = t;
                    pareto.push_back({t, spent});
                }
            }
            std::reverse(pareto.begin(), pareto.end());
            if (pareto.size() > 5) {
                auto last = pareto.back();
                pareto.resize(4);
                pareto.push_back(last);
            }
            for (auto [t, spent] : pareto) {
                int cur = spent * N + dst;
                std::vector<int> nodes{dst};
                while (cur != src) {
                    cur = labels[cur].parent;
                    nodes.push_back(cur % N);
                }
                std::reverse(nodes.begin(), nodes.end());
                result[dst].push_back({std::move(nodes), t, available - spent});
            }
        }
        return result;
    }
};
} // namespace hexudon
