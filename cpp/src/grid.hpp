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
                       const std::vector<int> *road_usage = nullptr) const {
        const int N = int(neighbors.size());
        Routes result(N);
        if (available < 0 || limit <= 0)
            return result;

        const size_t F = size_t(available) + 1;
        const bool avoid_road = (game.day < game.days);

        auto run_1d = [&](int mode) {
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
                if (mode == 0) {
                    nk1 = nt;
                    nk2 = k2 + fuels[u] * 4 + rpen;
                } else if (mode == 1) {
                    nk1 = nfs;
                    nk2 = k2 + times[u] * 4 + rpen;
                } else {
                    nk1 = k1 + times[u] * 2 + fuels[u] * 2 + rpen;
                    nk2 = nt;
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
                if (dst == src || best_t[dst] >= INF)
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

        // Fast-Path 1D: binh xang du cho moi buoc di hoac bang 2D qua lon (>
        // 180k trang thai)
        if (available >= limit * 2 || size_t(N) * F > 180000ULL) {
            run_1d(0);
            run_1d(1);
            if (available < limit * 2)
                run_1d(2);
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

        // Exact 2D flat-array Dijkstra cho map binh xang nho/vua (<= 175 xang
        // tren 32x32)
        const size_t total = size_t(N) * F;
        std::vector<int> dist(total, INF);
        std::vector<int> rcnt(total, INF);
        std::vector<int> parent(total, -1);

        using Item = std::tuple<int, int, int>; // (time, road_penalty, idx)
        std::priority_queue<Item, std::vector<Item>, std::greater<Item>> q;
        int start_idx = int(size_t(src) * F + size_t(available));
        dist[start_idx] = 0;
        rcnt[start_idx] = 0;
        q.emplace(0, 0, start_idx);

        int processed = 0;
        while (!q.empty()) {
            if ((++processed & 255) == 0 && expired(end))
                break;
            auto [t, rc, idx] = q.top();
            q.pop();
            if (t > dist[idx] || (t == dist[idx] && rc > rcnt[idx]))
                continue;
            int u = int(size_t(idx) / F);
            int f = int(size_t(idx) % F);
            int nt = t + times[u];
            int ff = f - fuels[u];
            if (nt > limit || ff < 0)
                continue;
            int rpen = 0;
            if (avoid_road && game.terrain[u] == "road") {
                int used = (road_usage && u < int(road_usage->size()))
                               ? (*road_usage)[u]
                               : 0;
                rpen = (used > 0) ? 4 : 1;
            }
            int nrc = rc + rpen;
            for (int v : neighbors[u]) {
                int nidx = int(size_t(v) * F + size_t(ff));
                if (nt < dist[nidx] || (nt == dist[nidx] && nrc < rcnt[nidx])) {
                    dist[nidx] = nt;
                    rcnt[nidx] = nrc;
                    parent[nidx] = idx;
                    q.emplace(nt, nrc, nidx);
                }
            }
        }

        for (int dst = 0; dst < N; ++dst) {
            if (dst == src)
                continue;
            int best_t = INF;
            std::vector<std::pair<int, int>> pareto;
            for (int f = available; f >= 0; --f) {
                int t = dist[size_t(dst) * F + size_t(f)];
                if (t < best_t) {
                    best_t = t;
                    pareto.push_back({t, f});
                }
            }
            std::reverse(pareto.begin(), pareto.end());
            if (pareto.size() > 5) {
                auto last = pareto.back();
                pareto.resize(4);
                if (pareto.back() != last)
                    pareto.push_back(last);
            }
            for (auto [t, f] : pareto) {
                int cur = int(size_t(dst) * F + size_t(f));
                std::vector<int> nodes{dst};
                while (cur != start_idx) {
                    cur = parent[cur];
                    nodes.push_back(int(size_t(cur) / F));
                }
                std::reverse(nodes.begin(), nodes.end());
                result[dst].push_back({std::move(nodes), t, f});
            }
        }
        return result;
    }
};
} // namespace hexudon
