#pragma once
#include "simulator.hpp"
#include <numeric>
#include <random>

namespace hexudon {
struct Hub {
    int agent, cell, arrive;
    std::vector<int> path;
};
struct PatrolState {
    int agent, pos, fuel, t = 0;
    int must_stay_until = 0;
    std::set<int> seen;
    std::vector<Command> commands;
};
struct Proposal {
    int agent = -1, hub_idx = -1, wait = 0, elapsed = 0, fuel = 0;
    std::vector<Route> legs;
    std::vector<int> visits;
    double utility = -1e100;
};
inline double random_unit(std::mt19937 &rng) {
    return std::generate_canonical<double, 53>(rng);
}
inline void append_moves(std::vector<Command> &out, const Route &route) {
    for (size_t i = 1; i < route.nodes.size(); ++i)
        out.push_back({true, route.nodes[i]});
}
inline void record_road_usage(const Game &g, const Grid &grid,
                              const Route &route,
                              std::vector<int> &daily_road_use) {
    for (size_t i = 0; i + 1 < route.nodes.size(); ++i) {
        int u = route.nodes[i];
        if (g.terrain[u] == "road")
            daily_road_use[u] += grid.times[u];
    }
}

inline void append_safe_end_wait(const Game &g, const Grid &grid,
                                 std::vector<Command> &cmds, int &pos,
                                 int &fuel, int &t, int must_stay_until,
                                 bool is_patrol) {
    if (must_stay_until > t) {
        int w = std::min(must_stay_until, g.steps) - t;
        if (w > 0) {
            cmds.push_back({false, w});
            t += w;
        }
    }
    if (t >= g.steps)
        return;
    if (g.day < g.days && g.terrain[pos] == "road") {
        int dt = grid.times[pos];
        int df = is_patrol ? grid.fuels[pos] : 0;
        if (t + dt <= g.steps && (!is_patrol || fuel >= df)) {
            int best_v = -1;
            for (int v : grid.neighbors[pos]) {
                if (g.terrain[v] == "plain") {
                    best_v = v;
                    break;
                }
                if (g.terrain[v] == "mountain" && best_v < 0)
                    best_v = v;
            }
            if (best_v >= 0) {
                cmds.push_back({true, best_v});
                pos = best_v;
                t += dt;
                if (is_patrol)
                    fuel -= df;
            }
        }
    }
    if (t < g.steps) {
        cmds.push_back({false, g.steps - t});
        t = g.steps;
    }
}

inline std::vector<int> compute_sector_anchors(const Game &g) {
    std::vector<int> patrol_ids;
    for (size_t i = 0; i < g.agents.size(); ++i)
        if (g.agents[i].patrol)
            patrol_ids.push_back(int(i));
    int P = int(patrol_ids.size());
    std::vector<int> anchors(g.agents.size(), -1);
    if (P == 0 || g.spots.empty())
        return anchors;

    std::vector<int> seeds;
    seeds.push_back(g.spots[0].cell);
    while (int(seeds.size()) < P && seeds.size() < g.spots.size()) {
        int best_cell = -1, best_d = -1;
        for (const auto &s : g.spots) {
            int d = INF;
            for (int sc : seeds)
                d = std::min(d, hex_distance(g.width, s.cell, sc));
            if (d > best_d) {
                best_d = d;
                best_cell = s.cell;
            }
        }
        if (best_cell < 0)
            break;
        seeds.push_back(best_cell);
    }

    std::vector<int> perm(seeds.size());
    std::iota(perm.begin(), perm.end(), 0);
    std::vector<int> best_perm = perm;
    if (seeds.size() <= 7) {
        int best_cost = INF;
        do {
            int cost = 0;
            for (size_t k = 0; k < seeds.size(); ++k)
                cost += hex_distance(g.width, g.agents[patrol_ids[k]].position,
                                     seeds[perm[k]]);
            if (cost < best_cost) {
                best_cost = cost;
                best_perm = perm;
            }
        } while (std::next_permutation(perm.begin(), perm.end()));
    }
    for (size_t k = 0; k < seeds.size(); ++k)
        anchors[patrol_ids[k]] = seeds[best_perm[k]];
    return anchors;
}

inline std::vector<int> hub_candidates(const Game &g, const Grid &grid,
                                       const Agent &truck, std::mt19937 &rng,
                                       Deadline end) {
    auto dist = grid.walk(truck.position, g.steps, end, nullptr, true).first;
    std::set<int> cells{truck.position};
    std::map<std::string, std::vector<int>> chains;
    for (const auto &s : g.spots) {
        cells.insert(s.cell);
        for (int x : grid.neighbors[s.cell])
            if (g.terrain[x] != "road")
                cells.insert(x);
        chains[s.chain].push_back(s.cell);
    }
    for (const auto &a : g.agents)
        if (a.patrol)
            cells.insert(a.position);

    std::vector<std::pair<double, int>> ranked;
    for (int cell : cells) {
        if (expired(end))
            break;
        if (dist[cell] > g.steps - 1)
            continue;
        double coverage = 0;
        for (const auto &[chain, spots] : chains) {
            int d = INF;
            for (int x : spots)
                d = std::min(d, hex_distance(g.width, cell, x));
            coverage += (g.global_types.count(chain) ? 1.0 : 3.0) /
                        std::pow(1.0 + d, 1.15);
        }
        for (const auto &a : g.agents)
            if (a.patrol && a.fuel < g.capacity * 0.6)
                coverage +=
                    (a.fuel < 10 ? 30.0
                                 : (a.fuel < g.capacity * 0.25 ? 12.0 : 5.0)) /
                    (1.0 + hex_distance(g.width, cell, a.position));
        double road_pen =
            (g.day < g.days && g.terrain[cell] == "road") ? 50.0 : 0.0;
        ranked.push_back(
            {coverage - 0.09 * dist[cell] - road_pen + random_unit(rng) * 0.01,
             cell});
    }
    std::sort(ranked.rbegin(), ranked.rend());
    std::vector<int> out{truck.position};
    for (auto [score, x] : ranked) {
        (void)score;
        if (x != truck.position)
            out.push_back(x);
        if (out.size() >= 14)
            break;
    }
    return out;
}

inline std::vector<std::vector<Hub>> hub_layouts(const Game &g,
                                                 const Grid &grid, int trials,
                                                 int seed, Deadline end) {
    std::mt19937 rng(seed);
    std::vector<int> trucks;
    std::vector<std::vector<int>> candidates;
    for (size_t i = 0; i < g.agents.size(); ++i)
        if (!g.agents[i].patrol) {
            trucks.push_back(int(i));
            candidates.push_back(
                hub_candidates(g, grid, g.agents[i], rng, end));
        }
    if (trucks.empty())
        return {{}};
    std::vector<std::vector<Hub>> layouts;
    std::set<std::vector<int>> seen;
    int target_layouts = std::max(trials, 10);
    for (int trial = 0; trial < target_layouts * 4 + 4; ++trial) {
        if (trial > 0 && expired(end))
            break;
        std::vector<Hub> hubs;
        std::vector<int> occupied;
        for (size_t i = 0; i < trucks.size(); ++i) {
            auto opts = candidates[i];
            int cell;
            if (trial == 0)
                cell = opts[std::min<size_t>(1, opts.size() - 1)];
            else if (trial == 1)
                cell = opts[0];
            else {
                if (opts.size() > 10)
                    opts.resize(10);
                auto distance = [&](int x) {
                    int d = 100;
                    for (int prev : occupied)
                        d = std::min(d, hex_distance(g.width, x, prev));
                    return d;
                };
                std::stable_sort(opts.begin(), opts.end(), [&](int a, int b) {
                    return distance(a) > distance(b);
                });
                cell = opts[rng() % std::min<size_t>(6, opts.size())];
            }
            auto route =
                grid.walk_route(g.agents[trucks[i]].position, cell,
                                std::max(0, g.steps - 1), end, nullptr, true);
            hubs.push_back(
                {trucks[i], route.nodes.back(), route.time, route.nodes});
            occupied.push_back(route.nodes.back());
        }
        if (seen.insert(occupied).second)
            layouts.push_back(std::move(hubs));
        if (int(layouts.size()) >= target_layouts)
            break;
    }
    return layouts;
}

inline Proposal
candidate(const Game &g, const PatrolState &state, const Routes &routes,
          const std::vector<Hub> &hubs, const std::vector<Routes> &full,
          const std::vector<int> &stock, const std::set<std::string> &global,
          const std::set<std::string> &day, const std::vector<int> &anchors,
          const std::vector<int> &daily_road_use, std::mt19937 &rng,
          Deadline end) {
    Proposal best;
    if (state.t >= g.steps)
        return best;

    const int safe_reserve =
        std::min(int(g.capacity * 0.65), std::max(55, int(g.steps * 0.65)));
    const bool large_tank = (g.capacity >= 250);
    const int my_anchor = anchors[state.agent];

    auto consider = [&](std::vector<Route> legs, int hub_idx, int wait,
                        int fuel) {
        int elapsed = wait;
        int fresh_road_exits = 0;
        int hot_road_exits = 0;
        for (const auto &leg : legs) {
            elapsed += leg.time;
            if (g.day < g.days) {
                for (size_t k = 0; k + 1 < leg.nodes.size(); ++k) {
                    int u = leg.nodes[k];
                    if (g.terrain[u] == "road") {
                        if (daily_road_use[u] > 0)
                            ++hot_road_exits;
                        else
                            ++fresh_road_exits;
                    }
                }
            }
        }
        if (elapsed < 1 || elapsed > g.steps - state.t)
            return;

        std::set<int> visited = state.seen;
        std::set<std::string> fresh_global, fresh_day;
        std::vector<int> visits;
        int servings = 0;
        for (const auto &leg : legs)
            for (size_t k = 1; k < leg.nodes.size(); ++k) {
                int cell = leg.nodes[k], spot = g.spot_at[cell];
                if (spot < 0 || !visited.insert(cell).second)
                    continue;
                visits.push_back(cell);
                if (stock[spot] <= 0)
                    continue;
                ++servings;
                auto chain = g.spots[spot].chain;
                if (!global.count(chain))
                    fresh_global.insert(chain);
                if (!day.count(chain))
                    fresh_day.insert(chain);
            }
        if (!servings)
            return;

        int fuel_spent =
            (legs.size() == 1)
                ? (state.fuel - fuel)
                : ((state.fuel - legs[0].fuel) + (g.capacity - fuel));
        // Chi han che an suat trung khi xang con lai duoi muc du tru an toan
        if (g.day < g.days && fresh_global.empty() && fresh_day.empty()) {
            if (fuel < safe_reserve && (fuel_spent > 2 || elapsed > 4))
                return;
        }

        double base = 1000000.0 * fresh_global.size() +
                      20000.0 * fresh_day.size() + 120.0 * servings;
        if (hub_idx >= 0 && state.fuel < g.capacity / 2)
            base *= 1.15;

        double sector_mult = 1.0;
        if (my_anchor >= 0 && !visits.empty() && !fresh_day.empty()) {
            int dst_cell = legs.back().nodes.back();
            int d_my = hex_distance(g.width, dst_cell, my_anchor);
            int d_other = INF;
            for (size_t k = 0; k < anchors.size(); ++k)
                if (int(k) != state.agent && anchors[k] >= 0)
                    d_other = std::min(
                        d_other, hex_distance(g.width, dst_cell, anchors[k]));
            if (d_my <= d_other)
                sector_mult = 1.22;
            else if (d_my > d_other + 6)
                sector_mult = 0.84;
        }

        double risk =
            (fuel == 0 && state.t + elapsed < g.steps - 1) ? 0.72 : 1.0;
        double penalty = fuel < std::min(6, g.capacity) ? 0.65 : 1.0;
        double fuel_w = (large_tank && fuel > safe_reserve) ? 0.05 : 0.35;
        double fresh_rw = large_tank ? 0.15 : 0.30;
        double hot_rw = large_tank ? 0.45 : 1.15;
        double eff_cost =
            elapsed + (g.day < g.days ? fuel_w * std::max(0, fuel_spent) +
                                            fresh_rw * fresh_road_exits +
                                            hot_rw * hot_road_exits
                                      : 0.0);
        double utility = base * sector_mult / std::pow(1.0 + eff_cost, 0.85) *
                         risk * penalty * (0.91 + 0.18 * random_unit(rng));
        if (utility > best.utility)
            best = {state.agent,     hub_idx,           wait,   elapsed, fuel,
                    std::move(legs), std::move(visits), utility};
    };

    for (size_t s = 0; s < g.spots.size(); ++s) {
        if (expired(end))
            break;
        int cell = g.spots[s].cell;
        if (stock[s] <= 0 || state.seen.count(cell))
            continue;
        for (const auto &route : routes[cell])
            consider({route}, -1, 0, route.fuel);
        for (size_t h = 0; h < hubs.size(); ++h) {
            std::vector<Route> to;
            if (state.pos == hubs[h].cell)
                to.push_back(Route{{state.pos}, 0, state.fuel});
            else
                to = routes[hubs[h].cell];
            const auto &onward = full[h][cell];
            for (size_t a = 0; a < std::min<size_t>(3, to.size()); ++a) {
                int arrival = state.t + to[a].time;
                if (arrival >= g.steps)
                    continue;
                int wait = std::max(1, hubs[h].arrive - arrival + 1);
                for (size_t b = 0; b < std::min<size_t>(3, onward.size()); ++b)
                    consider({to[a], onward[b]}, int(h), wait, onward[b].fuel);
            }
        }
    }
    return best;
}

inline Actions run_layout(const Game &g, const Grid &grid,
                          const std::vector<Hub> &hubs,
                          const std::vector<int> &anchors, int seed,
                          Deadline end) {
    std::mt19937 rng(seed);
    Actions commands(g.agents.size());
    std::vector<PatrolState> states;
    std::vector<int> daily_road_use(g.terrain.size(), 0);

    std::vector<int> stock;
    for (const auto &s : g.spots)
        stock.push_back(s.stock);
    auto global = g.global_types, day = g.day_types;

    for (size_t i = 0; i < g.agents.size(); ++i) {
        if (!g.agents[i].patrol)
            continue;
        PatrolState st{int(i), g.agents[i].position, g.agents[i].fuel, 0, 0, {},
                       {}};
        int s = g.spot_at[st.pos];
        if (s >= 0) {
            st.seen.insert(st.pos);
            if (stock[s] > 0) {
                --stock[s];
                global.insert(g.spots[s].chain);
                day.insert(g.spots[s].chain);
            }
        }
        states.push_back(std::move(st));
    }

    std::vector<Routes> full;
    for (const auto &h : hubs)
        full.push_back(grid.fuel_routes(h.cell, g.capacity, g.steps, end));
    std::vector<int> hub_last_t(hubs.size(), -1);

    // Cache fuel_routes theo tung xe tuan tra -> chi tinh lai cho xe vua di
    // chuyen (~4x faster)
    std::vector<Routes> patrol_routes(states.size());
    std::vector<bool> route_dirty(states.size(), true);

    int decisions = std::max(
        20, int(g.spots.size() * std::max<size_t>(1, states.size())) + 16);
    for (int iter = 0; iter < decisions && !expired(end); ++iter) {
        Proposal best;
        int chosen = -1;
        for (size_t i = 0; i < states.size(); ++i) {
            if (expired(end))
                break;
            if (states[i].t >= g.steps)
                continue;
            if (route_dirty[i]) {
                patrol_routes[i] = grid.fuel_routes(
                    states[i].pos, states[i].fuel, g.steps - states[i].t, end,
                    &daily_road_use);
                route_dirty[i] = false;
            }
            auto p =
                candidate(g, states[i], patrol_routes[i], hubs, full, stock,
                          global, day, anchors, daily_road_use, rng, end);
            if (p.utility > best.utility) {
                best = std::move(p);
                chosen = int(i);
            }
        }
        if (chosen < 0)
            break;
        auto &state = states[chosen];
        append_moves(state.commands, best.legs[0]);
        record_road_usage(g, grid, best.legs[0], daily_road_use);
        if (best.legs.size() > 1) {
            int finish_refuel_t = state.t + best.legs[0].time + best.wait;
            if (best.hub_idx >= 0)
                hub_last_t[best.hub_idx] =
                    std::max(hub_last_t[best.hub_idx], finish_refuel_t);
            state.commands.push_back({false, best.wait});
            append_moves(state.commands, best.legs[1]);
            record_road_usage(g, grid, best.legs[1], daily_road_use);
        }
        state.t += best.elapsed;
        state.pos = best.legs.back().nodes.back();
        state.fuel = best.fuel;
        route_dirty[chosen] = true;
        for (int cell : best.visits) {
            state.seen.insert(cell);
            int s = g.spot_at[cell];
            if (stock[s] > 0) {
                --stock[s];
                global.insert(g.spots[s].chain);
                day.insert(g.spots[s].chain);
            }
        }
        if (std::none_of(stock.begin(), stock.end(),
                         [](int n) { return n > 0; }))
            break;
    }

    std::vector<bool> refueled_eod(states.size(), false);
    for (size_t h = 0; h < hubs.size(); ++h) {
        int truck_agent = hubs[h].agent;
        std::vector<Command> t_cmds;
        int t_pos = g.agents[truck_agent].position;
        int t_time = 0;

        if (hub_last_t[h] > 0) {
            Route hub_r{hubs[h].path, hubs[h].arrive, 0};
            append_moves(t_cmds, hub_r);
            record_road_usage(g, grid, hub_r, daily_road_use);
            int wait_hub = hub_last_t[h] - hubs[h].arrive;
            if (wait_hub > 0)
                t_cmds.push_back({false, wait_hub});
            t_pos = hubs[h].cell;
            t_time = hub_last_t[h];
        }
        bool run_sweep = (t_time <= g.steps - 1 && !expired(end)) &&
                         (g.day < g.days || t_time <= g.steps - 15);
        if (run_sweep) {
            std::vector<int> need;
            for (size_t i = 0; i < states.size(); ++i) {
                if (refueled_eod[i] || states[i].t > g.steps - 1)
                    continue;
                if (g.day == g.days) {
                    if (states[i].fuel < 25 && states[i].t <= g.steps - 15)
                        need.push_back(int(i));
                } else if (states[i].fuel < g.capacity - 10) {
                    need.push_back(int(i));
                }
            }

            if (!need.empty()) {
                std::sort(need.begin(), need.end(), [&](int a, int b) {
                    return states[a].fuel < states[b].fuel;
                });
                if (need.size() > 6)
                    need.resize(6);

                int M = int(need.size());
                std::vector<int> src_nodes(M + 1);
                src_nodes[0] = t_pos;
                for (int i = 0; i < M; ++i)
                    src_nodes[i + 1] = states[need[i]].pos;

                std::vector<std::vector<int>> dmat(
                    M + 1, std::vector<int>(M + 1, INF));
                for (int i = 0; i <= M; ++i) {
                    auto [dist, _] = grid.walk(src_nodes[i], g.steps - 1, end,
                                               &daily_road_use, true);
                    for (int j = 0; j <= M; ++j)
                        dmat[i][j] = dist[src_nodes[j]];
                }

                std::vector<int> perm(M);
                std::iota(perm.begin(), perm.end(), 0);
                double best_gain = -1.0;
                int best_end_t = INF;
                std::vector<int> best_seq;
                int low_thresh =
                    std::min(g.capacity / 2, std::max(40, g.steps / 2));

                do {
                    int cur_idx = 0, cur_t = t_time;
                    double gain = 0.0;
                    std::vector<int> seq;
                    for (int k : perm) {
                        int d = dmat[cur_idx][k + 1];
                        if (d >= INF)
                            continue;
                        int arr = cur_t + d;
                        int meet_t = std::max(arr, states[need[k]].t);
                        if (meet_t <= g.steps - 1) {
                            int f = states[need[k]].fuel;
                            gain += (g.capacity - f) +
                                    (f < low_thresh ? (low_thresh - f) * 5.0
                                                    : 0.0) +
                                    (f < 15 ? (15 - f) * 18.0 : 0.0) +
                                    (f < 8 ? 5000.0 : 0.0);
                            cur_idx = k + 1;
                            cur_t = meet_t + 1;
                            seq.push_back(k);
                        }
                    }
                    if (!seq.empty() && (gain > best_gain + 1e-6 ||
                                         (std::abs(gain - best_gain) <= 1e-6 &&
                                          cur_t < best_end_t))) {
                        best_gain = gain;
                        best_end_t = cur_t;
                        best_seq = std::move(seq);
                    }
                } while (std::next_permutation(perm.begin(), perm.end()));

                for (int k : best_seq) {
                    auto &ps = states[need[k]];
                    if (t_pos != ps.pos) {
                        int rem = g.steps - 1 - t_time;
                        if (rem < 0)
                            break;
                        auto r = grid.walk_route(t_pos, ps.pos, rem, end,
                                                 &daily_road_use, true);
                        if (r.nodes.back() != ps.pos ||
                            t_time + r.time > g.steps - 1)
                            continue;
                        append_moves(t_cmds, r);
                        record_road_usage(g, grid, r, daily_road_use);
                        t_time += r.time;
                        t_pos = ps.pos;
                    }
                    int meet_t = std::max(t_time, ps.t);
                    if (meet_t > g.steps - 1)
                        continue;
                    int wait_len = meet_t + 1 - t_time;
                    t_cmds.push_back({false, wait_len});
                    t_time = meet_t + 1;
                    ps.must_stay_until =
                        std::max(ps.must_stay_until, meet_t + 1);
                    ps.fuel = g.capacity;
                    refueled_eod[need[k]] = true;
                }

                if (t_time <= g.steps - 1 && !expired(end)) {
                    int needy = -1;
                    for (size_t i = 0; i < states.size(); ++i)
                        if (!refueled_eod[i] && states[i].fuel < 35 &&
                            states[i].t <= g.steps - 1) {
                            if (needy < 0 ||
                                states[i].fuel < states[needy].fuel)
                                needy = int(i);
                        }
                    if (needy >= 0) {
                        auto &ps = states[needy];
                        auto [dist_t, _] =
                            grid.walk(t_pos, g.steps - 1 - t_time, end,
                                      &daily_road_use, true);
                        auto r_p = grid.fuel_routes(ps.pos, ps.fuel,
                                                    g.steps - 1 - ps.t, end,
                                                    &daily_road_use);
                        int best_m = -1, best_mt = INF;
                        Route best_rp;
                        for (int m = 0; m < int(g.terrain.size()); ++m) {
                            if (g.terrain[m] == "road" || dist_t[m] >= INF)
                                continue;
                            if (m == ps.pos) {
                                int mt = std::max(t_time + dist_t[m], ps.t);
                                if (mt <= g.steps - 1 && mt < best_mt) {
                                    best_mt = mt;
                                    best_m = m;
                                    best_rp = {{ps.pos}, 0, ps.fuel};
                                }
                            } else if (!r_p[m].empty()) {
                                int mt = std::max(t_time + dist_t[m],
                                                  ps.t + r_p[m][0].time);
                                if (mt <= g.steps - 1 && mt < best_mt) {
                                    best_mt = mt;
                                    best_m = m;
                                    best_rp = r_p[m][0];
                                }
                            }
                        }
                        if (best_m >= 0) {
                            bool ok = true;
                            if (t_pos != best_m) {
                                auto rt = grid.walk_route(
                                    t_pos, best_m, g.steps - 1 - t_time, end,
                                    &daily_road_use, true);
                                if (rt.nodes.back() != best_m ||
                                    t_time + rt.time > g.steps - 1) {
                                    ok = false;
                                } else {
                                    append_moves(t_cmds, rt);
                                    record_road_usage(g, grid, rt,
                                                      daily_road_use);
                                    t_time += rt.time;
                                    t_pos = best_m;
                                }
                            }
                            if (ok) {
                                if (ps.pos != best_m) {
                                    append_moves(ps.commands, best_rp);
                                    record_road_usage(g, grid, best_rp,
                                                      daily_road_use);
                                    ps.t += best_rp.time;
                                    ps.pos = best_m;
                                    ps.fuel = best_rp.fuel;
                                }
                                int meet_t = std::max(t_time, ps.t);
                                t_cmds.push_back({false, meet_t + 1 - t_time});
                                t_time = meet_t + 1;
                                ps.must_stay_until =
                                    std::max(ps.must_stay_until, meet_t + 1);
                                ps.fuel = g.capacity;
                                refueled_eod[needy] = true;
                            }
                        }
                    }
                }
            }
        }

        int dummy_fuel = 0;
        append_safe_end_wait(g, grid, t_cmds, t_pos, dummy_fuel, t_time, 0,
                             false);
        commands[truck_agent] = std::move(t_cmds);
    }

    // Second Wave: xe vua duoc bom day 100 ma con du >= 12 steps -> chay tiep
    std::vector<Hub> no_hubs;
    std::vector<Routes> no_full;
    std::vector<int> wave_idx;
    for (size_t i = 0; i < states.size(); ++i) {
        if (refueled_eod[i] && states[i].must_stay_until <= g.steps - 12) {
            int w = states[i].must_stay_until - states[i].t;
            if (w > 0) {
                states[i].commands.push_back({false, w});
                states[i].t += w;
            }
            route_dirty[i] = true;
            wave_idx.push_back(int(i));
        }
    }
    if (!wave_idx.empty() && !expired(end)) {
        for (int iter = 0; iter < 48 && !expired(end); ++iter) {
            Proposal best;
            int chosen = -1;
            for (int idx : wave_idx) {
                if (expired(end))
                    break;
                if (states[idx].t >= g.steps)
                    continue;
                if (route_dirty[idx]) {
                    patrol_routes[idx] = grid.fuel_routes(
                        states[idx].pos, states[idx].fuel,
                        g.steps - states[idx].t, end, &daily_road_use);
                    route_dirty[idx] = false;
                }
                auto p = candidate(g, states[idx], patrol_routes[idx], no_hubs,
                                   no_full, stock, global, day, anchors,
                                   daily_road_use, rng, end);
                if (p.utility > best.utility) {
                    best = std::move(p);
                    chosen = idx;
                }
            }
            if (chosen < 0)
                break;
            auto &st = states[chosen];
            append_moves(st.commands, best.legs[0]);
            record_road_usage(g, grid, best.legs[0], daily_road_use);
            st.t += best.elapsed;
            st.pos = best.legs.back().nodes.back();
            st.fuel = best.fuel;
            route_dirty[chosen] = true;
            for (int cell : best.visits) {
                st.seen.insert(cell);
                int s = g.spot_at[cell];
                if (stock[s] > 0) {
                    --stock[s];
                    global.insert(g.spots[s].chain);
                    day.insert(g.spots[s].chain);
                }
            }
        }
    }

    for (auto &s : states) {
        append_safe_end_wait(g, grid, s.commands, s.pos, s.fuel, s.t,
                             s.must_stay_until, true);
        commands[s.agent] = std::move(s.commands);
    }
    return commands;
}

inline Json plan_day(const Game &g, int trials, int seed, double seconds) {
    auto start = Clock::now();
    auto end = start + std::chrono::duration_cast<Clock::duration>(
                           std::chrono::duration<double>(seconds));
    Grid grid(g);
    auto anchors = compute_sector_anchors(g);

    Actions best(g.agents.size(), {{false, g.steps}});
    auto best_sim = simulate(g, grid, best);
    double best_score = best_sim.strategic_score(g);
    int tried = 0;

    auto layouts = hub_layouts(g, grid, trials, seed, end);
    int total_runs = std::max(int(layouts.size()) * 3, trials * 4);
    for (int r = 0; r < total_runs; ++r) {
        if (r > 0 && expired(end))
            break;
        const auto &layout = layouts[r % layouts.size()];
        auto actions =
            run_layout(g, grid, layout, anchors,
                       int(unsigned(seed) + unsigned(r) * 1021U), end);
        auto sim = simulate(g, grid, actions);
        double sc = sim.strategic_score(g);
        ++tried;
        if (sc > best_score) {
            best_score = sc;
            best = std::move(actions);
            best_sim = std::move(sim);
        }
    }
    return Json::Object{
        {"actions", serialize_actions(g, best)},
        {"official_actions", serialize_official_actions(g, grid, best)},
        {"report",
         report(g, best_sim, tried,
                std::chrono::duration<double>(Clock::now() - start).count())}};
}
} // namespace hexudon
