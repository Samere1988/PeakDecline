"""Real-account native sign-in, recipient isolation, and four-seat lobby lifecycle."""
import tempfile
import time
from unittest.mock import patch
import unittest
from flask import Flask
from app import db
from app.models import User
from app.native_online import register
from app.native_online.auth import SESSION_SECONDS
from app.native_online.store import transaction


class NativeOnlineTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.app = Flask(__name__, instance_path=self.directory.name)
        self.app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite://',
                               SQLALCHEMY_BINDS={'channels_db': 'sqlite://'},
                               NATIVE_RELAY_ENDPOINT='127.0.0.1:27020')
        db.init_app(self.app)
        register(self.app)
        self.context = self.app.app_context()
        self.context.push()
        db.create_all()
        for name in ('alice', 'bob', 'carol', 'dan'):
            user = User(id=name, username=name, email=name+'@example.test', is_active=True)
            user.set_password('test-password')
            db.session.add(user)
        db.session.commit()
        self.clients = {name: self.app.test_client() for name in ('alice', 'bob', 'carol', 'dan')}
        self.tokens = {}
        for name in self.clients:
            response = self.post(name, 'session', {'login': name, 'password': 'test-password'})
            self.assertEqual(response.status_code, 200)
            self.tokens[name] = response.json['token']
        self.build = 'a' * 64

    def tearDown(self):
        db.session.remove()
        self.context.pop()
        self.directory.cleanup()

    def headers(self, name):
        return {'Authorization': 'Bearer ' + self.tokens.get(name, '')}

    def post(self, name, path, data):
        return self.clients[name].post('/api/native/v1/' + path, json=data, headers=self.headers(name))

    def state(self, name):
        response = self.clients[name].get('/api/native/v1/state', headers=self.headers(name))
        self.assertEqual(response.status_code, 200)
        return response.json

    def create(self, count=1):
        self.assertEqual(self.post('alice', 'rooms', {'build': self.build, 'seats': count}).status_code, 200)

    def invite(self, name):
        self.assertEqual(self.post('alice', 'invites', {'username': name}).status_code, 200)
        return self.state(name)['invites'][0]['id']

    def join(self, name, count=1):
        invitation = self.invite(name)
        return self.post(name, 'invites/respond', {'id': invitation, 'action': 'accept',
                                                 'build': self.build, 'seats': count})

    def test_remembered_session_renews_and_expires_after_inactivity(self):
        self.assertEqual(SESSION_SECONDS, 30 * 24 * 60 * 60)
        issued = int(time.time())
        day = 24 * 60 * 60
        for elapsed in (29 * day, 58 * day):
            with patch('app.native_online.auth.time.time', return_value=issued + elapsed):
                self.assertEqual(self.state('alice')['profile']['username'], 'alice')
                with transaction() as connection:
                    expires = connection.execute(
                        "SELECT expires FROM sessions WHERE user_id='alice'").fetchone()['expires']
                self.assertEqual(expires, issued + elapsed + SESSION_SECONDS)
        with patch('app.native_online.auth.time.time', return_value=issued + 88 * day):
            response = self.clients['alice'].get('/api/native/v1/state', headers=self.headers('alice'))
            self.assertEqual(response.status_code, 401)
        with transaction() as connection:
            self.assertIsNone(connection.execute(
                "SELECT 1 FROM sessions WHERE user_id='alice'").fetchone())

    def test_sign_out_revokes_remembered_session(self):
        response = self.clients['alice'].delete('/api/native/v1/session', headers=self.headers('alice'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.clients['alice'].get(
            '/api/native/v1/state', headers=self.headers('alice')).status_code, 401)

    def test_login_email_case_revocation_and_generic_errors(self):
        response = self.post('alice', 'session', {'login': 'ALICE@EXAMPLE.TEST', 'password': 'test-password'})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('password', str(response.json))
        wrong = self.post('alice', 'session', {'login': 'alice', 'password': 'wrong'})
        missing = self.post('alice', 'session', {'login': 'nobody', 'password': 'wrong'})
        self.assertEqual(wrong.json, missing.json)
        self.assertEqual(wrong.status_code, 401)
        db.session.get(User, 'alice').set_password('changed-password')
        db.session.commit()
        self.assertEqual(self.clients['alice'].get('/api/native/v1/state', headers=self.headers('alice')).status_code, 401)

    def test_unauthorized_expired_disabled_and_logout(self):
        self.assertEqual(self.app.test_client().get('/api/native/v1/state').status_code, 401)
        response = self.clients['alice'].delete('/api/native/v1/session', headers=self.headers('alice'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.clients['alice'].get('/api/native/v1/state', headers=self.headers('alice')).status_code, 401)
        db.session.get(User, 'bob').is_active = False
        db.session.commit()
        self.assertEqual(self.clients['bob'].get('/api/native/v1/state', headers=self.headers('bob')).status_code, 401)
        with transaction() as connection:
            connection.execute('UPDATE sessions SET expires=0')
        self.assertEqual(self.clients['carol'].get('/api/native/v1/state', headers=self.headers('carol')).status_code, 401)

    def test_invites_are_recipient_only_and_capacity_is_atomic(self):
        self.create(2)
        invitation = self.invite('bob')
        self.assertEqual(self.state('carol')['invites'], [])
        payload = {'id': invitation, 'action': 'accept', 'build': self.build, 'seats': 2}
        self.assertEqual(self.post('carol', 'invites/respond', payload).status_code, 404)
        self.assertEqual(self.post('bob', 'invites/respond', payload | {'seats': 3}).status_code, 409)
        self.assertEqual(self.post('bob', 'invites/respond', payload | {'build': 'b'*64}).status_code, 409)
        self.assertEqual(self.post('bob', 'invites/respond', payload).status_code, 200)
        self.assertEqual(self.post('bob', 'invites/respond', payload).status_code, 404)
        self.assertEqual(self.post('alice', 'invites', {'username': 'carol'}).status_code, 409)
        self.assertEqual(self.post('bob', 'invites', {'username': 'carol'}).status_code, 409)

    def test_all_four_player_layouts_and_return_to_same_room(self):
        for layout in ((2, 2), (3, 1), (2, 1, 1), (1, 1, 1, 1), (4,)):
            self.create(layout[0])
            participants = list(self.clients)[:len(layout)]
            for name, count in zip(participants[1:], layout[1:]):
                self.assertEqual(self.join(name, count).status_code, 200)
            self.assertEqual(self.post('alice', 'room', {'action': 'start'}).status_code, 409)
            for name in participants:
                self.assertEqual(self.post(name, 'room', {'action': 'ready', 'ready': True}).status_code, 200)
            if len(participants) > 1:
                self.assertEqual(self.post('bob', 'room', {'action': 'start'}).status_code, 409)
            self.assertEqual(self.post('alice', 'room', {'action': 'start'}).status_code, 200)
            start, codes = 0, set()
            original = self.state('alice')['room']['id']
            for name, count in zip(participants, layout):
                launch = self.state(name)['room']['launch']
                self.assertEqual((launch['slot'], launch['local_players'], launch['players']), (start, count, 4))
                codes.add(launch['code'])
                start += count
            self.assertEqual(len(codes), 1)
            finished_code = codes.pop()
            self.assertEqual(self.post('alice', 'room', {'action': 'finish', 'code': finished_code}).status_code, 200)
            room = self.state('alice')['room']
            self.assertEqual((room['id'], room['phase']), (original, 'lobby'))
            self.assertFalse(any(member['ready'] for member in room['members']))
            self.assertNotIn('launch', room)
            self.post('alice', 'room', {'action': 'ready', 'ready': True})
            self.assertEqual(self.post(participants[-1], 'room', {'action': 'finish', 'code': finished_code}).status_code, 200)
            self.assertTrue(self.state('alice')['room']['members'][0]['ready'])
            self.post('alice', 'room', {'action': 'leave'})
            for name in participants:
                self.assertIsNone(self.state(name)['room'])

    def test_decline_leave_expiry_and_session_ownership(self):
        self.create()
        invitation = self.invite('bob')
        self.assertEqual(self.post('bob', 'invites/respond', {'id': invitation, 'action': 'decline'}).status_code, 200)
        self.assertEqual(self.state('bob')['invites'], [])
        self.assertEqual(self.join('bob').status_code, 200)
        self.assertEqual(self.post('bob', 'room', {'action': 'leave'}).status_code, 200)
        self.assertEqual(len(self.state('alice')['room']['members']), 1)
        other = self.post('alice', 'session', {'login': 'alice', 'password': 'test-password'}).json['token']
        response = self.clients['alice'].post('/api/native/v1/room', json={'action': 'start'},
                                            headers={'Authorization': 'Bearer '+other})
        self.assertEqual(response.status_code, 404)
        self.invite('bob')
        with transaction() as connection:
            connection.execute('UPDATE rooms SET expires=0')
        self.assertIsNone(self.state('alice')['room'])
        self.assertEqual(self.state('bob')['invites'], [])

    def test_expired_session_releases_guest_seats_and_closes_host_room(self):
        self.create(2)
        self.assertEqual(self.join('bob', 2).status_code, 200)
        with transaction() as connection:
            connection.execute("UPDATE sessions SET expires=0 WHERE user_id='bob'")
        self.assertEqual(len(self.state('alice')['room']['members']), 1)
        other = self.post('bob', 'session', {'login': 'bob', 'password': 'test-password'})
        self.tokens['bob'] = other.json['token']
        self.assertEqual(self.join('bob', 2).status_code, 200)
        with transaction() as connection:
            connection.execute("UPDATE sessions SET expires=0 WHERE user_id='alice'")
        self.assertIsNone(self.state('bob')['room'])

    def test_second_sign_in_replaces_a_room_left_by_an_earlier_one(self):
        self.create()
        self.assertEqual(self.join('bob').status_code, 200)
        self.post('alice', 'room', {'action': 'ready', 'ready': True})
        second = self.post('bob', 'session', {'login': 'bob', 'password': 'test-password'})
        self.tokens['bob'] = second.json['token']
        self.assertIsNone(self.state('bob')['room'])
        # Creating a room on the new machine releases the guest seat the old sign-in held.
        self.assertEqual(self.post('bob', 'rooms', {'build': self.build, 'seats': 1}).status_code, 200)
        alice = self.state('alice')['room']
        self.assertEqual([member['user_id'] for member in alice['members']], ['alice'])
        self.assertFalse(alice['members'][0]['ready'])
        self.assertEqual(self.state('bob')['room']['host'], 'bob')
        # A third sign-in that hosts elsewhere closes the abandoned hosted room instead.
        third = self.post('bob', 'session', {'login': 'bob', 'password': 'test-password'})
        self.tokens['bob'] = third.json['token']
        self.post('alice', 'room', {'action': 'leave'})
        self.create()
        self.assertEqual(self.join('bob').status_code, 200)
        self.assertEqual(self.state('bob')['room']['host'], 'alice')

    def test_same_session_still_cannot_hold_two_rooms(self):
        self.create()
        self.assertEqual(self.post('alice', 'rooms', {'build': self.build, 'seats': 1}).status_code, 409)

    def test_unconfigured_relay_bad_input_and_throttling(self):
        self.app.config['NATIVE_RELAY_ENDPOINT'] = ''
        self.assertEqual(self.post('alice', 'rooms', {'seats': 1, 'build': self.build}).status_code, 503)
        for count in (True, 0, 5, '2'):
            self.assertEqual(self.post('alice', 'rooms', {'seats': count, 'build': self.build}).status_code, 400)
        for _ in range(11):
            response = self.post('alice', 'session', {'login': 'unknown', 'password': 'wrong'})
        self.assertEqual(response.status_code, 429)
        response = self.post('alice', 'session', {'login': 'x' * 9000, 'password': 'x'})
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.headers['Cache-Control'], 'no-store')


if __name__ == '__main__':
    unittest.main()
