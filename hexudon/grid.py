"""Even-r hexagon map, departure-based movement and resource-constrained routing."""
from __future__ import annotations
from dataclasses import dataclass
import heapq
import time
from .model import Game


@dataclass(frozen=True)
class Route:
    nodes: tuple[int, ...]
    time: int
    fuel: int


class Grid:
    def __init__(self, game: Game):
        self.game = game
        self.w, self.h = game.width, game.height
        if game.day > 1:
            missing = [i for i, kind in enumerate(game.terrain)
                       if kind == 'road' and i not in game.road_conditions]
            if missing:
                raise ValueError('day >= 2 requires road_conditions for ALL road cells; '
                                 f'missing: {missing[:12]}')
        self.neighbors = [self._neighbors(i) for i in range(self.w * self.h)]
        self.times = [self._departure_time(i) for i in range(self.w * self.h)]
        self.fuels = [0 if t == 'pond' else (1 if t == 'plain' else 2)
                      for t in game.terrain]
        self._walk_cache: dict[int, tuple[list[int], dict[int, int]]] = {}

    def _neighbors(self, cell: int) -> tuple[int, ...]:
        r, c = divmod(cell, self.w)
        # Even-r horizontal offset: even-numbered rows shift right.
        diagonals = ((0, 1), (0, 1)) if r % 2 == 0 else ((-1, 0), (-1, 0))
        offsets = [(0, -1), (0, 1), (-1, diagonals[0][0]),
                   (-1, diagonals[0][1]), (1, diagonals[1][0]),
                   (1, diagonals[1][1])]
        out = []
        for dr, dc in offsets:
            rr, cc = r + dr, c + dc
            if 0 <= rr < self.h and 0 <= cc < self.w:
                node = rr * self.w + cc
                if self.game.terrain[node] != 'pond':
                    out.append(node)
        return tuple(out)

    def _departure_time(self, cell: int) -> int:
        terrain = self.game.terrain[cell]
        if terrain == 'plain':
            return 2
        if terrain == 'mountain':
            return 3
        if terrain == 'pond':
            return 10 ** 9
        status = 'smooth' if self.game.day == 1 else self.game.road_conditions[cell]
        return {'smooth': 1, 'congested': 2, 'jam': 4}[status]

    def walk(self, source: int, max_time: int = 10**9):
        """One-source shortest paths for the fuel-free refueler."""
        n = self.w * self.h
        dist = [10**9] * n
        dist[source] = 0
        parent: dict[int, int] = {}
        queue = [(0, source)]
        while queue:
            d, u = heapq.heappop(queue)
            if d != dist[u] or d > max_time:
                continue
            nd = d + self.times[u]
            for v in self.neighbors[u]:
                if nd < dist[v] and nd <= max_time:
                    dist[v] = nd
                    parent[v] = u
                    heapq.heappush(queue, (nd, v))
        return dist, parent

    def walk_route(self, src: int, dst: int, max_time: int = 10**9) -> Route | None:
        dist, par = self.walk(src, max_time)
        if dist[dst] == 10**9:
            return None
        path = [dst]
        while path[-1] != src:
            path.append(par[path[-1]])
        return Route(tuple(reversed(path)), dist[dst], 0)

    def fuel_routes(self, source: int, available: int, max_time: int,
                    deadline: float | None = None):
        """Pareto alternatives at each destination: (time, remaining_fuel, path).

        For efficiency retain the best-time route per remaining-fuel state.
        """
        start = (source, available)
        dist = {start: 0}
        parent: dict[tuple[int, int], tuple[int, int]] = {}
        pq = [(0, -available, source)]
        processed = 0
        while pq:
            if deadline is not None and processed % 256 == 0 and time.monotonic() > deadline:
                break
            processed += 1
            elapsed, neg_fuel, u = heapq.heappop(pq)
            fuel = -neg_fuel
            if dist.get((u, fuel)) != elapsed:
                continue
            new_t = elapsed + self.times[u]
            new_f = fuel - self.fuels[u]
            if new_f < 0 or new_t > max_time:
                continue
            for v in self.neighbors[u]:
                key = (v, new_f)
                if new_t < dist.get(key, 10**9):
                    dist[key] = new_t
                    parent[key] = (u, fuel)
                    heapq.heappush(pq, (new_t, -new_f, v))
        out: dict[int, list[Route]] = {}
        for (node, fuel), elapsed_time in dist.items():
            if node == source and elapsed_time == 0:
                continue
            out.setdefault(node, []).append((elapsed_time, fuel))
        result: dict[int, list[Route]] = {}
        for dest, possibilities in out.items():
            # Non-dominated in (lower time, higher remaining fuel).
            possibilities.sort(key=lambda x: (x[0], -x[1]))
            best_fuel = -1
            nondominated = []
            for t, f in possibilities:
                if f > best_fuel:
                    nondominated.append((t, f))
                    best_fuel = f
            selected = nondominated[:4]
            # Also preserve max-fuel route, even if it is slower.
            if nondominated[-1] not in selected:
                selected.append(nondominated[-1])
            result[dest] = []
            for t, f in selected:
                cur = (dest, f)
                nodes = [dest]
                while cur != start:
                    cur = parent[cur]
                    nodes.append(cur[0])
                result[dest].append(Route(tuple(reversed(nodes)), t, f))
        return result
