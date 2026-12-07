"""Account isolation, idempotent multi-PC merging and durable reinstall recovery."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import time
import unittest
from flask import Flask
from app import db
from app.models import User
from app.native_online import register
from app.native_online.play_history import GAME_IDS, MAX_SECONDS
from app.native_online.store import transaction


class PlayHistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app = Flask(__name__, instance_path=self.directory.name)
        self.app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite://',
                               SQLALCHEMY_BINDS={'channels_db': 'sqlite://'})
        db.init_app(self.app)
        register(self.app)
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.addCleanup(db.session.remove)
        db.create_all()
        self.tokens = {}
        for name in ('alice', 'bob'):
            user = User(id=name, username=name, email=name+'@example.test', is_active=True)
            user.set_password('test-password')
            db.session.add(user)
        db.session.commit()
        for name in ('alice', 'bob'):
            self.tokens[name] = self.login(name)
        self.started = int(time.time()) - 3600

    def login(self, name):
        response = self.app.test_client().post('/api/native/v1/session',
                    json={'login': name, 'password': 'test-password'})
        self.assertEqual(response.status_code, 200)
        return response.json['token']

    def headers(self, name='alice'):
        return {'Authorization': 'Bearer '+self.tokens[name]}

    def event(self, number=1, seconds=60):
        return {'id': f'{number:032x}', 'game': 'oot-remake',
                'started_at': self.started, 'seconds': seconds}

    def sync(self, events, name='alice'):
        return self.app.test_client().post('/api/native/v1/play-history/sync',
                    json={'sessions': events}, headers=self.headers(name))

    def history(self, name='alice'):
        response = self.app.test_client().get('/api/native/v1/play-history', headers=self.headers(name))
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response.headers['Cache-Control'])
        return response.json

    def test_retry_older_checkpoint_and_lost_response_never_double_count(self):
        for elapsed in (60, 60, 30, 120, 120):
            response = self.sync([self.event(seconds=elapsed)])
            self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['acknowledged'], [{'id': self.event()['id'], 'seconds': 120}])
        self.assertEqual(self.history()['games'][0]['seconds'], 120)
        self.assertEqual(self.history()['games'][0]['last_played'], self.started)

    def test_two_pcs_sum_and_fresh_install_restores_after_signout(self):
        self.assertEqual(self.sync([self.event(1, 3600)]).status_code, 200)
        second_token = self.login('alice')
        self.tokens['alice'] = second_token
        self.assertEqual(self.sync([self.event(2, 7200)]).status_code, 200)
        self.assertEqual(self.history()['games'][0]['seconds'], 10800)
        self.app.test_client().delete('/api/native/v1/session', headers=self.headers())
        self.tokens['alice'] = self.login('alice')
        self.assertEqual(self.history()['games'][0]['seconds'], 10800)
        self.assertEqual(self.history('bob')['games'], [])
        self.assertEqual(self.sync([self.event(1, 7)], 'bob').status_code, 200)
        self.assertEqual(self.history('bob')['games'][0]['seconds'], 7)
        self.assertEqual(self.history()['account'], 'alice')

    def test_expiring_sessions_do_not_expire_history(self):
        self.sync([self.event()])
        with transaction() as connection:
            connection.execute('UPDATE sessions SET expires=0')
        self.tokens['alice'] = self.login('alice')
        self.assertEqual(self.history()['games'][0]['seconds'], 60)

    def test_conflicting_identity_rejects_whole_batch(self):
        self.sync([self.event()])
        for changes in ({'game': 'mk64'}, {'started_at': self.started-1}):
            response = self.sync([self.event(2, 100), self.event() | changes])
            self.assertEqual(response.status_code, 409)
            self.assertEqual(self.history()['games'][0]['seconds'], 60)

    def test_invalid_boundaries_leave_history_untouched(self):
        for changes in ({'seconds': -1}, {'seconds': MAX_SECONDS+1}, {'seconds': True},
                        {'seconds': 1.5}, {'id': '../escape'}, {'game': 'unknown'},
                        {'started_at': 0}, {'started_at': int(time.time())+301},
                        {'user_id': 'bob'}, {'game': []}):
            with self.subTest(changes=changes):
                self.assertEqual(self.sync([self.event() | changes]).status_code, 400)
        self.assertEqual(self.sync([self.event(), self.event()]).status_code, 400)
        self.assertEqual(self.sync([self.event(i) for i in range(33)]).status_code, 400)
        self.assertEqual(self.history()['games'], [])
        self.assertEqual(self.sync([self.event(seconds=0)]).status_code, 200)
        self.assertEqual(self.sync([self.event(seconds=MAX_SECONDS)]).status_code, 200)

    def test_authentication_revocation_and_request_limits(self):
        client = self.app.test_client()
        self.assertEqual(client.get('/api/native/v1/play-history').status_code, 401)
        self.assertEqual(client.post('/api/native/v1/play-history/sync', json={'sessions': []}).status_code, 401)
        self.assertEqual(client.post('/api/native/v1/play-history/sync', data='x', headers=self.headers()).status_code, 415)
        response = client.post('/api/native/v1/play-history/sync', json={'padding': 'x'*8192}, headers=self.headers())
        self.assertEqual(response.status_code, 413)
        db.session.get(User, 'alice').set_password('changed-password')
        db.session.commit()
        self.assertEqual(client.get('/api/native/v1/play-history', headers=self.headers()).status_code, 401)

    def test_concurrent_checkpoints_converge_without_lost_updates(self):
        def send(index):
            with self.app.app_context():
                response = self.sync([self.event(index % 2 + 1, (index+1)*60)])
                return response.status_code
        with ThreadPoolExecutor(max_workers=4) as executor:
            self.assertEqual(list(executor.map(send, range(12))), [200]*12)
        self.assertEqual(self.history()['games'][0]['seconds'], 660+720)

    def test_latest_timestamp_and_separate_game_totals(self):
        self.sync([self.event(1, 180), self.event(2, 240) | {'started_at': self.started+60},
                   self.event(3, 90) | {'game': 'mk64'}])
        rows = {row['game']: row for row in self.history()['games']}
        self.assertEqual(rows['oot-remake']['seconds'], 420)
        self.assertEqual(rows['oot-remake']['last_played'], self.started+60)
        self.assertEqual(rows['mk64']['seconds'], 90)


    def test_every_collection_game_is_accepted(self):
        for number, game in enumerate(sorted(GAME_IDS), 1):
            response = self.sync([self.event(number, 30) | {'game': game}])
            self.assertEqual(response.status_code, 200, game)

    def test_accepted_games_match_the_collection_catalog(self):
        catalog = Path(__file__).resolve().parents[2] / 'peakdecline-harness/collection/games.json'
        if not catalog.is_file():
            self.skipTest('peakdecline-harness checkout is not beside this repository')
        self.assertEqual(GAME_IDS, {game['id'] for game in json.loads(catalog.read_text())})

    def test_spyro_sessions_do_not_block_other_games_in_the_same_batch(self):
        games = ('spyro1', 'spyro2', 'spyro3', 'jackal', 'strikegunner', 'oot-remake')
        events = [self.event(number, number * 30) | {'game': game}
                  for number, game in enumerate(games, 1)]
        response = self.sync(events)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json['acknowledged']), len(games))
        self.assertEqual({row['game']: row['seconds'] for row in self.history()['games']},
                         {game: number * 30 for number, game in enumerate(games, 1)})
        self.assertEqual(self.history('bob')['games'], [])


if __name__ == '__main__':
    unittest.main()
