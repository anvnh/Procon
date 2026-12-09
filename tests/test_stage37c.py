"""Verify the sanitized six-day Technical Check without the source archive."""

from copy import deepcopy
from pathlib import Path
import unittest

from benchmarks.stage37c import (
    audit_replay, audit_road_evidence, evaluate_fixed_state, frozen_observations, load,
)
from benchmarks.stage37c_capture import FIXTURE, config_fields, observation_fields


class TechnicalCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = load(FIXTURE)
        cls.games = frozen_observations(cls.fixture)
        cls.replay = audit_replay(cls.fixture, cls.games)

    def test_all_six_days_match_the_archived_and_server_evidence(self):
        self.assertEqual(self.replay['discrepancies'], [])
        self.assertEqual(self.replay['replayed_score'], [25, 150, 582])
        self.assertEqual(self.replay['recorded_result']['rank'], 4)
        self.assertEqual(self.replay['participant_counts']['never_submitted'], 19)
        self.assertEqual(len(self.fixture['source']['artifact_basenames']), 32)
        self.assertEqual(self.replay['totals']['refueling_events'], 47)
        self.assertEqual(self.replay['totals']['uncollected_servings_within_ceiling'], 102)
        self.assertEqual(self.replay['totals']['serving_ceiling'], 684)
        self.assertEqual([day['replay']['score']['servings'] for day in self.replay['days']],
                         [112, 106, 88, 97, 87, 92])
        for game, day in zip(self.games, self.replay['days'], strict=True):
            self.assertEqual(game['traffic_thresholds'], {'teams': 24, 'busy': 1, 'jam': 2})
            self.assertEqual(len(game['others']), 23)
            self.assertEqual(len(game['road_conditions']), 64)
            self.assertEqual(day['search']['alns']['worker_iterations'], [100_000] * 8)
            self.assertEqual(day['search']['alns']['forecasts'], 16)
        published = Path(__file__).resolve().parents[1] / 'benchmarks' / 'stage37c-results.json'
        self.assertEqual(self.replay, load(published))

    def test_fixed_state_candidate_changes_only_its_own_day(self):
        def candidate(day, actions):
            return {'day': day, 'observation_sha256': self.replay['days'][day - 1]['observation_sha256'],
                    'official_actions': actions}

        wait = [[-self.games[0]['steps']] for _ in self.games[0]['agents']]
        second = self.fixture['days'][1]['official_actions']
        request = {'days': [candidate(2, second), candidate(1, wait)]}
        isolated = evaluate_fixed_state(self.games, self.replay, request)
        self.assertEqual(isolated['evaluation'], 'fixed_state_daily_only')
        self.assertEqual(isolated['discrepancies'], [])
        first, second = isolated['days']
        self.assertEqual(first['delta_from_recorded']['servings'], -112)
        self.assertEqual(second['replay'], self.replay['days'][1]['replay'])
        self.assertEqual(second['delta_from_recorded'], {'new_match_types': 0, 'day_types': 0, 'servings': 0})
        altered = deepcopy(self.games)
        altered[1]['seen_global'] = []
        with self.assertRaisesRegex(ValueError, 'frozen observation'):
            evaluate_fixed_state(altered, self.replay, request)

    def test_local_and_server_checks_flag_divergent_evidence(self):
        fixture = deepcopy(self.fixture)
        fixture['days'][0]['local_report']['refuels'].pop()
        last_agent = fixture['server']['final_state']['agents'][0]
        last_agent['fuel'] += 1
        audit = audit_replay(fixture, self.games)
        self.assertEqual({(row['day'], row['evidence'], row['field']) for row in audit['discrepancies']}, {
            (1, 'archived_local_report', 'refuels'), (6, 'server_finished_state', 'end_agents'),
            (6, 'server_fuel_balance', 'fuel_received'),
        })

    def test_road_categories_bound_our_occupancy_using_all_24_teams(self):
        game = {'day': 2, 'road_conditions': {'1': 'smooth', '2': 'congested', '3': 'jam'},
                'traffic_thresholds': self.games[1]['traffic_thresholds']}
        check, mismatches = audit_road_evidence(game, [{'1': 23, '2': 47, '3': 32}])
        self.assertEqual(mismatches, [])
        self.assertEqual(check['minimum_opponent_steps_in_window'], 16)
        _, mismatches = audit_road_evidence(game, [{'1': 24, '2': 48, '3': 32}])
        self.assertEqual([row['field'] for row in mismatches], ['1', '2'])

    def test_sanitizer_projects_only_permitted_observation_fields(self):
        config = deepcopy(self.fixture['config'])
        config['startsAt'] = 1234567890
        config['token'] = 'sample-credential'
        config['map']['annotation'] = 'sample-private-label'
        self.assertEqual(config_fields(config), self.fixture['config'])
        observation = deepcopy(self.fixture['days'][0]['observation'])
        raw = {**observation, 'endsAt': 1234567920, 'others': [
            {'id': 901, 'agents': [{'kind': 1, 'pos': 10, 'fuel': 0, 'token': 'sample-credential'}],
             'team_name': 'sample-private-label'},
            {'id': 788, 'agents': [{'kind': 0, 'pos': 5, 'agent_id': 'sample-agent'}]},
        ]}
        sanitized = observation_fields(raw, [788, 901])
        self.assertEqual(set(sanitized), {'agents', 'day', 'traffics', 'opponent_rosters'})
        self.assertEqual(sanitized['opponent_rosters'], [[{'kind': 0, 'pos': 5}], [{'kind': 1, 'pos': 10}]])


if __name__ == '__main__':
    unittest.main()
