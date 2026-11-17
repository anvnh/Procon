"""Normalized HEXUDON ruleset. The on-the-wire server JSON is kept separate."""
from __future__ import annotations
from dataclasses import dataclass, field, replace
from typing import Any

TERRAINS = {'plain', 'mountain', 'road', 'pond'}
ROAD_STATES = {'smooth', 'congested', 'jam'}


@dataclass(frozen=True)
class Spot:
    cell: int
    chain: str
    stock: int


@dataclass(frozen=True)
class Agent:
    id: str
    position: int
    fuel: int
    role: str  # patrol/refuel/unknown


@dataclass
class Game:
    width: int
    height: int
    terrain: list[str]
    spots: list[Spot]
    agents: list[Agent]
    fuel_capacity: int
    steps: int
    day: int = 1
    days: int = 7
    road_conditions: dict[int, str] = field(default_factory=dict)
    seen_global: set[str] = field(default_factory=set)
    collected_day_types: set[str] = field(default_factory=set)
    # For a fresh day, none of the spots has been visited yet.

    def __post_init__(self):
        if not (8 <= self.width <= 32 and 8 <= self.height <= 32):
            raise ValueError('map width/height must be between 8 and 32')
        if len(self.terrain) != self.width * self.height:
            raise ValueError('terrain array must have width * height cells')
        if any(t not in TERRAINS for t in self.terrain):
            raise ValueError('unknown terrain type: ' + str(set(self.terrain) - TERRAINS))
        if self.steps <= 0 or self.fuel_capacity < 0:
            raise ValueError('steps must be positive, max fuel must be >= 0')
        if not (1 <= self.day <= self.days):
            raise ValueError('invalid day/days')
        if len(self.agents) != len({a.id for a in self.agents}):
            raise ValueError('duplicate agent IDs')
        for a in self.agents:
            if a.role not in ('patrol', 'refuel', 'unknown'):
                raise ValueError(f'unknown role: {a.role}')
            if not 0 <= a.position < len(self.terrain) or self.terrain[a.position] == 'pond':
                raise ValueError(f'agent starts on invalid cell: {a.id}')
            if a.role == 'patrol' and not 0 <= a.fuel <= self.fuel_capacity:
                raise ValueError(f'agent has invalid fuel: {a.id}')
        for spot in self.spots:
            if not 0 <= spot.cell < len(self.terrain) or self.terrain[spot.cell] != 'plain':
                raise ValueError('spot is not on a plain cell')
            if spot.stock < 1:
                raise ValueError('spot stock must be positive')
        if len({s.cell for s in self.spots}) != len(self.spots):
            raise ValueError('duplicate spot cells')
        for k, v in self.road_conditions.items():
            if not 0 <= k < len(self.terrain) or self.terrain[k] != 'road' or v not in ROAD_STATES:
                raise ValueError('invalid road condition entry')

    @property
    def spot_by_cell(self) -> dict[int, Spot]:
        return {s.cell: s for s in self.spots}

    @property
    def all_chains(self) -> set[str]:
        return {s.chain for s in self.spots}

    def clone(self, **kwargs) -> 'Game':
        return replace(self, **kwargs)


@dataclass(frozen=True)
class Command:
    kind: str  # move / wait
    to: int | None = None
    steps: int = 1

    def as_dict(self) -> dict[str, Any]:
        if self.kind == 'move':
            return {'type': 'move', 'to': self.to}
        return {'type': 'wait', 'steps': self.steps}


@dataclass
class Result:
    agents: list[Agent]
    global_types: set[str]
    day_types: set[str]
    servings: int
    per_agent_servings: dict[str, int]
    visited_cells: dict[str, set[int]]
    final_stock: dict[int, int]
    refuels: list[tuple[int, str, str, int]]

    def score(self, previous_global: set[str]) -> tuple[int, int, int]:
        return (len(self.global_types - previous_global), len(self.day_types), self.servings)


def _canonical_terrain(value: Any) -> str:
    val = str(value).lower().strip().replace(' ', '_')
    aliases = {'plains': 'plain', 'mountains': 'mountain', 'lake': 'pond',
               'water': 'pond', 'roads': 'road'}
    return aliases.get(val, val)


def _canonical_role(value: Any) -> str:
    if value is None or str(value).lower() in ('none', '', 'unknown'):
        return 'unknown'
    key = str(value).strip().lower().replace('_', '').replace('-', '')
    m = {'patrol': 'patrol', 'patrolcar': 'patrol', 'collector': 'patrol',
         'refuel': 'refuel', 'refueling': 'refuel', 'refuelingcar': 'refuel', 'fuel': 'refuel'}
    if key not in m:
        raise ValueError(f'unknown agent role {value!r}')
    return m[key]


def normalize(data: dict[str, Any]) -> Game:
    """Parse our documented offline input format, with a few safe common aliases.

    This is NOT a claim about the actual organizer's wire format. If fields
    differ, use the explicit normalization adapter before calling this method.
    """
    game_map = data.get('map') if isinstance(data.get('map'), dict) else data
    width = int(game_map['width'])
    height = int(game_map['height'])
    raw_cells = game_map.get('terrain', game_map.get('cells'))
    if not isinstance(raw_cells, list):
        raise ValueError('missing map.terrain list; please normalize official JSON')
    if raw_cells and isinstance(raw_cells[0], list):
        raw_cells = [v for row in raw_cells for v in row]
    terrain = [_canonical_terrain(c.get('terrain', c.get('type')) if isinstance(c, dict) else c)
               for c in raw_cells]
    spots_data = game_map.get('spots', data.get('spots', []))
    spots = []
    for s in spots_data:
        cell = s.get('cell', s.get('position', s.get('id')))
        chain = s.get('chain', s.get('chain_id', s.get('type')))
        if cell is None or chain is None:
            raise ValueError('every spot requires cell and chain; check API mapping')
        spots.append(Spot(int(cell), str(chain),
                          int(s.get('stock', s.get('max_stock', 1)))))
    cap = int(data.get('fuel_capacity', data.get('max_fuel', game_map.get('fuel_capacity', 0))))
    agents_data = data.get('agents', game_map.get('agents', []))
    agents = [Agent(str(a.get('id', i)),
                    int(a.get('position', a.get('cell'))),
                    int(a.get('fuel', cap)),
                    _canonical_role(a.get('role', a.get('type'))))
              for i, a in enumerate(agents_data)]
    road_conditions = {int(k): str(v).lower().replace('traffic_jam', 'jam').replace('traffic jam','jam')
                       for k, v in data.get('road_conditions', game_map.get('road_conditions', {})).items()}
    return Game(width, height, terrain, spots, agents, cap, int(data['steps']),
                int(data.get('day', 1)), int(data.get('days', 7)), road_conditions,
                set(map(str, data.get('seen_global', []))),
                set(map(str, data.get('collected_day_types', []))))
