"""Real-account launcher lobby, friendship, privacy and message lifecycle checks."""
import time
import unittest
from unittest.mock import patch
from tests.native_online_test import NativeOnlineTests
from app.native_online.social_store import transaction


class SocialTests(unittest.TestCase):
    setUp = NativeOnlineTests.setUp
    tearDown = NativeOnlineTests.tearDown
    headers = NativeOnlineTests.headers
    post = NativeOnlineTests.post

    def snapshot(self, name):
        response = self.clients[name].get('/api/native/v1/social', headers=self.headers(name))
        self.assertEqual(response.status_code, 200)
        return response.json

    def friends(self):
        self.assertEqual(self.post('alice', 'social/friends', {'action': 'request', 'username': 'bob'}).status_code, 200)
        self.assertEqual(self.snapshot('bob')['requests'], [{'id': 'alice', 'name': 'alice'}])
        self.assertEqual(self.post('bob', 'social/friends', {'action': 'accept', 'peer': 'alice'}).status_code, 200)

    def invitation(self):
        self.assertEqual(self.post('alice', 'lobby', {'action': 'create'}).status_code, 200)
        self.assertEqual(self.post('alice', 'lobby', {'action': 'invite', 'username': 'bob'}).status_code, 200)
        return self.snapshot('bob')['invites'][0]['id']

    def test_anonymous_requests_and_membership_isolation(self):
        self.assertEqual(self.app.test_client().get('/api/native/v1/social').status_code, 401)
        invitation = self.invitation()
        self.assertIsNone(self.snapshot('bob')['lobby'])
        self.assertEqual(self.snapshot('carol')['invites'], [])
        self.assertEqual(self.post('carol', 'lobby', {'action': 'accept', 'id': invitation}).status_code, 404)
        self.assertEqual(self.post('bob', 'lobby', {'action': 'accept', 'id': invitation}).status_code, 200)
        self.assertEqual(len(self.snapshot('alice')['lobby']['members']), 2)
        self.assertEqual(self.post('bob', 'lobby', {'action': 'close'}).status_code, 403)
        self.assertEqual(self.post('alice', 'lobby', {'action': 'close'}).status_code, 200)
        self.assertIsNone(self.snapshot('bob')['lobby'])

    def test_friend_presence_favorites_blocking_and_messages(self):
        self.friends()
        self.snapshot('alice')
        self.assertEqual(self.snapshot('bob')['friends'][0]['status'], 'Online')
        self.post('alice', 'social/presence', {'status': 'Invisible'})
        self.assertEqual(self.snapshot('bob')['friends'][0]['status'], 'Offline')
        self.post('bob', 'social/friends', {'action': 'favorite', 'peer': 'alice', 'value': True})
        self.assertTrue(self.snapshot('bob')['friends'][0]['favorite'])
        message = {'peer': 'bob', 'text': 'Technical message', 'nonce': 'a' * 32}
        first = self.post('alice', 'social/messages', message)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(self.post('alice', 'social/messages', message).json, first.json)
        self.assertEqual(self.snapshot('bob')['friends'][0]['unread'], 1)
        endpoint = '/api/native/v1/social/messages?peer=alice'
        self.assertEqual(self.clients['carol'].get(endpoint, headers=self.headers('carol')).status_code, 404)
        history = self.clients['bob'].get(endpoint, headers=self.headers('bob')).json['messages']
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['body'], message['text'])
        self.post('bob', 'social/messages/read', {'peer': 'alice', 'through': history[-1]['id']})
        self.assertEqual(self.snapshot('bob')['friends'][0]['unread'], 0)
        self.post('bob', 'social/friends', {'action': 'block', 'peer': 'alice'})
        self.assertEqual(self.snapshot('alice')['friends'], [])
        self.assertEqual(self.post('alice', 'social/messages', message).status_code, 404)
        self.post('alice', 'lobby', {'action': 'create'})
        self.assertEqual(self.post('alice', 'lobby', {'action': 'invite', 'username': 'bob'}).status_code, 404)

    def test_disconnect_grace_host_expiry_and_invite_expiry(self):
        invitation = self.invitation()
        self.post('bob', 'lobby', {'action': 'accept', 'id': invitation})
        with transaction() as connection:
            connection.execute("UPDATE launcher_members SET seen=? WHERE user_id='alice'", (int(time.time())-20,))
        self.assertEqual(self.snapshot('bob')['lobby']['members'][0]['status'], 'Reconnecting')
        with transaction() as connection:
            connection.execute("UPDATE launcher_members SET seen=0 WHERE user_id='alice'")
        self.assertIsNone(self.snapshot('bob')['lobby'])
        invitation = self.invitation()
        with transaction() as connection:
            connection.execute('UPDATE launcher_invites SET expires=0')
        self.assertEqual(self.post('bob', 'lobby', {'action': 'accept', 'id': invitation}).status_code, 404)

    def test_eight_account_capacity_and_host_removal(self):
        invitation = self.invitation()
        with transaction() as connection:
            lobby = connection.execute('SELECT id FROM launcher_lobbies').fetchone()[0]
            session = connection.execute("SELECT digest FROM sessions WHERE user_id='alice'").fetchone()[0]
            now = int(time.time())
            for index in range(7):
                connection.execute('INSERT INTO launcher_members VALUES (?,?,?,?,?)',
                                   (str(index), lobby, session, now, now))
        self.assertEqual(self.post('bob', 'lobby', {'action': 'accept', 'id': invitation}).status_code, 409)
        self.assertEqual(self.post('alice', 'lobby', {'action': 'remove', 'peer': '0'}).status_code, 200)
        self.assertEqual(self.post('bob', 'lobby', {'action': 'accept', 'id': invitation}).status_code, 200)
        self.assertEqual(len(self.snapshot('alice')['lobby']['members']), 8)

    def test_malformed_identifiers_and_message_pagination(self):
        self.friends()
        for peer in ('\ud800', [], 'x' * 1000):
            self.assertEqual(self.post('alice', 'social/messages',
                {'peer': peer, 'text': 'Valid', 'nonce': 'a' * 32}).status_code, 404)
            self.assertEqual(self.post('alice', 'social/friends',
                {'peer': peer, 'action': 'request'}).status_code, 404)
        for number in range(23):
            self.assertEqual(self.post('alice', 'social/messages',
                {'peer': 'bob', 'text': str(number), 'nonce': format(number, '032x')}).status_code, 200)
        endpoint = '/api/native/v1/social/messages?peer=alice'
        latest = self.clients['bob'].get(endpoint, headers=self.headers('bob')).json['messages']
        self.assertEqual(len(latest), 20)
        earlier = self.clients['bob'].get(endpoint + '&before=' + str(latest[0]['id']),
            headers=self.headers('bob')).json['messages']
        self.assertEqual([item['body'] for item in earlier], ['0', '1', '2'])
        self.assertEqual(latest[-1]['body'], '22')

    def test_nonce_conflicts_invalid_payloads_and_signed_out_membership(self):
        self.friends()
        original = {'peer': 'bob', 'text': 'First', 'nonce': 'a' * 32}
        self.assertEqual(self.post('alice', 'social/messages', original).status_code, 200)
        self.assertEqual(self.post('alice', 'social/messages', original | {'text': 'Changed'}).status_code, 409)
        for value in ('', '\x00', '\ud800', 'x' * 1025):
            self.assertEqual(self.post('alice', 'social/messages', original | {'text': value}).status_code, 400)
        invitation = self.invitation()
        self.post('bob', 'lobby', {'action': 'accept', 'id': invitation})
        self.clients['alice'].delete('/api/native/v1/session', headers=self.headers('alice'))
        self.assertIsNone(self.snapshot('bob')['lobby'])


if __name__ == '__main__':
    unittest.main()
