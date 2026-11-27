"""Installed-client authorization, private artifacts and range downloads."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from flask import Flask
from app.launcher_updates import register
from app import db
from app.models import User
from app.native_online import register as register_native
from app.native_online.store import transaction


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.app = Flask(__name__, instance_path=self.temporary.name)
        self.app.config['TESTING'] = True
        self.app.config.update(SQLALCHEMY_DATABASE_URI='sqlite://',
                               SQLALCHEMY_BINDS={'channels_db': 'sqlite://'})
        db.init_app(self.app)
        register_native(self.app)
        with self.app.app_context():
            db.create_all()
            user = User(id='alice', username='alice', email='alice@example.test', is_active=True)
            user.set_password('fixture-password')
            db.session.add(user)
            db.session.commit()
        register(self.app)
        self.client = self.app.test_client()
        self.root = Path(self.temporary.name) / 'launcher-updates'
        (self.root / 'objects').mkdir(parents=True)
        self.token = 'test-client-only'
        (self.root / 'credential.sha256').write_text(hashlib.sha256(self.token.encode()).hexdigest())
        (self.root / 'latest.json').write_bytes(b'{"signed":"fixture"}')
        self.payload = b'private binary update'
        self.digest = hashlib.sha256(self.payload).hexdigest()
        (self.root / 'objects' / self.digest).write_bytes(self.payload)
        session = self.client.post('/api/native/v1/session',
                                   json={'login': 'alice', 'password': 'fixture-password'}).json['token']
        self.headers = {'Authorization': 'Bearer ' + self.token, 'X-PeakDecline-Session': session}

    def test_package_credential_alone_never_authorizes_downloads_or_cached_installs(self):
        for path in ('authorize', 'latest', 'catalog/windows-x64', 'objects/' + self.digest):
            headers = {'Authorization': 'Bearer ' + self.token, 'Range': 'bytes=0-2'}
            self.assertEqual(self.client.get('/launcher-updates/' + path, headers=headers).status_code, 401)
            headers['X-PeakDecline-Session'] = 'f' * 64
            self.assertEqual(self.client.head('/launcher-updates/' + path, headers=headers).status_code, 401)

    def test_revoked_and_expired_accounts_cannot_download(self):
        with self.app.app_context(), transaction() as connection:
            connection.execute('UPDATE sessions SET expires=0')
        self.assertEqual(self.client.get('/launcher-updates/authorize', headers=self.headers).status_code, 401)
        self.assertEqual(self.client.get('/launcher-updates/objects/' + self.digest,
                                         headers=self.headers).status_code, 401)

    def test_account_does_not_replace_package_entitlement(self):
        headers = {'X-PeakDecline-Session': self.headers['X-PeakDecline-Session']}
        self.assertEqual(self.client.get('/launcher-updates/authorize', headers=headers).status_code, 404)
        self.assertEqual(self.client.get('/launcher-updates/authorize', headers=self.headers).json,
                         {'authorized': True})

    def tearDown(self):
        self.temporary.cleanup()

    def test_authorization_required_for_every_endpoint_and_range(self):
        for path in ('latest', 'objects/' + self.digest):
            for headers in ({}, {'Authorization': 'Bearer wrong'}, {'Range': 'bytes=0-2'}):
                self.assertEqual(self.client.get('/launcher-updates/' + path, headers=headers).status_code, 404)

    def test_authenticated_manifest_and_objects(self):
        response = self.client.get('/launcher-updates/latest', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {'signed': 'fixture'})
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertIn('Authorization', response.headers['Vary'])
        response.close()
        response = self.client.get('/launcher-updates/objects/' + self.digest, headers=self.headers)
        self.assertEqual(response.data, self.payload)
        response.close()

    def test_range_and_head(self):
        path = '/launcher-updates/objects/' + self.digest
        response = self.client.get(path, headers=self.headers | {'Range': 'bytes=0-6'})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.data, self.payload[:7])
        response.close()
        response = self.client.head(path, headers=self.headers)
        self.assertEqual(response.content_length, len(self.payload))
        response.close()

    def test_legacy_clients_receive_bridge_and_capable_clients_receive_latest(self):
        (self.root / 'compatibility.json').write_bytes(b'{"signed":"bridge"}')
        for capability, expected in (('', 'bridge'), ('unknown', 'bridge'), ('2', 'fixture')):
            with self.client.get('/launcher-updates/latest', headers=self.headers |
                                 {'X-PeakDecline-Updater': capability}) as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json, {'signed': expected})
                self.assertIn('X-PeakDecline-Updater', response.headers['Vary'])

    def test_compatibility_feed_keeps_authentication_and_path_checks(self):
        path = self.root / 'compatibility.json'
        path.symlink_to(self.root / 'latest.json')
        self.assertEqual(self.client.get('/launcher-updates/latest',
                                        headers=self.headers).status_code, 404)
        for headers in ({}, {'X-PeakDecline-Updater': '2'}):
            self.assertEqual(self.client.get('/launcher-updates/latest', headers=headers).status_code, 404)

    def test_large_file_bridge_routes_each_client_generation(self):
        (self.root / 'compatibility.json').write_bytes(b'{"signed":"first-bridge"}')
        (self.root / 'compatibility-v2.json').write_bytes(b'{"signed":"large-file-bridge"}')
        for capability, expected in (('', 'first-bridge'), ('unknown', 'first-bridge'),
                                     ('2', 'large-file-bridge'), ('3', 'fixture')):
            with self.client.get('/launcher-updates/latest', headers=self.headers |
                                 {'X-PeakDecline-Updater': capability}) as response:
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json, {'signed': expected})
        for headers in ({}, {'X-PeakDecline-Updater': '2'}):
            self.assertEqual(self.client.get('/launcher-updates/latest', headers=headers).status_code, 404)

    def test_large_file_bridge_rejects_symlink(self):
        (self.root / 'compatibility-v2.json').symlink_to(self.root / 'latest.json')
        response = self.client.get('/launcher-updates/latest', headers=self.headers |
                                   {'X-PeakDecline-Updater': '2'})
        self.assertEqual(response.status_code, 404)

    def test_missing_malformed_and_linked_objects(self):
        for digest in ('invalid', 'a' * 64, '..%2flatest.json'):
            self.assertEqual(self.client.get('/launcher-updates/objects/' + digest,
                                             headers=self.headers).status_code, 404)
        path = self.root / 'objects' / self.digest
        path.unlink()
        path.symlink_to(self.root / 'latest.json')
        self.assertEqual(self.client.get('/launcher-updates/objects/' + self.digest,
                                         headers=self.headers).status_code, 404)

    def test_revocation_and_missing_credential_fail_closed(self):
        (self.root / 'credential.sha256').unlink()
        self.assertEqual(self.client.get('/launcher-updates/latest', headers=self.headers).status_code, 404)

    def test_platform_catalogs_are_private_and_do_not_replace_legacy_feed(self):
        for platform in ('windows-x64', 'linux-x64'):
            path = self.root / ('catalog-' + platform + '.json')
            path.write_bytes(b'{"signed":"package-catalog"}')
            endpoint = '/launcher-updates/catalog/' + platform
            self.assertEqual(self.client.get(endpoint).status_code, 404)
            with self.client.get(endpoint, headers=self.headers) as response:
                self.assertEqual(response.json, {'signed': 'package-catalog'})
                self.assertIn('no-store', response.headers['Cache-Control'])
        with self.client.get('/launcher-updates/latest', headers=self.headers) as response:
            self.assertEqual(response.json, {'signed': 'fixture'})

    def test_platform_catalogs_reject_unknown_linked_and_oversized_files(self):
        endpoint = '/launcher-updates/catalog/windows-x64'
        self.assertEqual(self.client.get('/launcher-updates/catalog/unknown',
                                        headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get(endpoint, headers=self.headers).status_code, 404)
        path = self.root / 'catalog-windows-x64.json'
        path.symlink_to(self.root / 'latest.json')
        self.assertEqual(self.client.get(endpoint, headers=self.headers).status_code, 404)
        path.unlink()
        with path.open('wb') as stream:
            stream.truncate(8 * 1024 * 1024 + 1)
        self.assertEqual(self.client.get(endpoint, headers=self.headers).status_code, 404)


if __name__ == '__main__':
    unittest.main()
