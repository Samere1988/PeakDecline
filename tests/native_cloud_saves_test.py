"""Cloud saves on the shared account: upload, versions, download, isolation and validation."""
import io
import tempfile
import unittest
import zipfile
from flask import Flask
from app import db
from app.models import User
from app.native_online import register
from app.native_online import cloud_saves

MANIFEST = 'a' * 64


def archive(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as output:
        for name, data in files.items():
            output.writestr(name, data)
    return buffer.getvalue()


class CloudSaveTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.app = Flask(__name__, instance_path=self.directory.name)
        self.app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite://',
                               SQLALCHEMY_BINDS={'channels_db': 'sqlite://'})
        db.init_app(self.app)
        register(self.app)
        self.context = self.app.app_context(); self.context.push()
        db.create_all()
        for name in ('alice', 'bob'):
            user = User(id=name, username=name, email=name + '@example.test', is_active=True)
            user.set_password('test-password'); db.session.add(user)
        db.session.commit()
        self.client = self.app.test_client()
        self.tokens = {name: self.client.post('/api/native/v1/session',
                                              json={'login': name, 'password': 'test-password'}).json['token']
                       for name in ('alice', 'bob')}

    def tearDown(self):
        db.session.remove(); self.context.pop(); self.directory.cleanup()

    def headers(self, name, **extra):
        return {'Authorization': 'Bearer ' + self.tokens[name], **extra}

    def put(self, name, game, raw, manifest=MANIFEST, modified=100, device='Desk PC'):
        return self.client.put(f'/api/native/v1/cloud-saves/{game}', data=raw,
                               content_type='application/zip',
                               headers=self.headers(name, **{'X-Save-Manifest': manifest,
                                                             'X-Save-Modified': str(modified),
                                                             'X-Save-Device': device}))

    def test_upload_list_and_download(self):
        raw = archive({'slot1.sav': b'save data'})
        response = self.put('alice', 'zelda3', raw)
        self.assertEqual(response.status_code, 201, response.json)
        self.assertEqual(response.json['version'], 1)
        games = self.client.get('/api/native/v1/cloud-saves', headers=self.headers('alice')).json['games']
        self.assertEqual([(g['game'], g['version'], g['modified'], g['device']) for g in games],
                         [('zelda3', 1, 100, 'Desk PC')])
        download = self.client.get('/api/native/v1/cloud-saves/zelda3/1', headers=self.headers('alice'))
        self.assertEqual(download.data, raw)
        self.assertEqual(download.headers['Cache-Control'], 'no-store')

    def test_keeps_the_last_five_versions(self):
        for number in range(1, 8):
            self.assertEqual(self.put('alice', 'sm64', archive({'s.sav': bytes([number])}), modified=number)
                             .status_code, 201)
        versions = self.client.get('/api/native/v1/cloud-saves/sm64', headers=self.headers('alice')).json['versions']
        self.assertEqual([v['version'] for v in versions], [7, 6, 5, 4, 3])
        self.assertEqual(self.client.get('/api/native/v1/cloud-saves/sm64/2',
                                         headers=self.headers('alice')).status_code, 404)
        files = sorted(p.name for p in cloud_saves.folder_for('alice', 'sm64').iterdir())
        self.assertEqual(files, ['3.zip', '4.zip', '5.zip', '6.zip', '7.zip'])

    def test_a_failed_upload_leaves_no_files(self):
        from unittest.mock import patch
        self.put('alice', 'sm64', archive({'s.sav': b'one'}))
        # The database step fails after the upload was moved into place (its INSERT reads the time).
        import sys, time as clock
        real = clock.time
        def failing_in_upload():
            caller = sys._getframe(1)
            while caller.f_code.co_filename.endswith('mock.py'):
                caller = caller.f_back
            if caller.f_code.co_name == 'upload':
                self.assertTrue((cloud_saves.folder_for('alice', 'sm64') / '2.zip').exists())
                raise OSError('disk I/O error')
            return real()
        with patch.object(cloud_saves.time, 'time', side_effect=failing_in_upload), \
                self.assertRaises(OSError):
            self.put('alice', 'sm64', archive({'s.sav': b'two'}))
        files = sorted(p.name for p in cloud_saves.folder_for('alice', 'sm64').iterdir())
        self.assertEqual(files, ['1.zip'], 'no unrecorded version or temporary upload left behind')
        self.assertEqual(self.put('alice', 'sm64', archive({'s.sav': b'three'})).json['version'], 2)

    def test_accounts_are_isolated(self):
        self.put('alice', 'zelda3', archive({'a.sav': b'alice'}))
        self.assertEqual(self.client.get('/api/native/v1/cloud-saves', headers=self.headers('bob')).json['games'], [])
        self.assertEqual(self.client.get('/api/native/v1/cloud-saves/zelda3/1',
                                         headers=self.headers('bob')).status_code, 404)
        self.assertEqual(self.client.get('/api/native/v1/cloud-saves').status_code, 401)

    def test_unsafe_or_invalid_uploads_are_refused(self):
        link = io.BytesIO()
        with zipfile.ZipFile(link, 'w') as output:
            info = zipfile.ZipInfo('link'); info.external_attr = (0o120777 << 16)
            output.writestr(info, '/etc/passwd')
        bomb = io.BytesIO()
        with zipfile.ZipFile(bomb, 'w', zipfile.ZIP_DEFLATED) as output:
            output.writestr('big.bin', b'\0' * (cloud_saves.UNPACKED_LIMIT + 1))
        cases = {'traversal': archive({'../escape.sav': b'x'}), 'absolute': archive({'/abs.sav': b'x'}),
                 'link': link.getvalue(), 'not a zip': b'plain bytes', 'bomb': bomb.getvalue()}
        for label, raw in cases.items():
            with self.subTest(label=label):
                self.assertEqual(self.put('alice', 'zelda3', raw).status_code, 400)
        self.assertEqual(self.put('alice', '../x', archive({'a': b'x'})).status_code, 404)
        self.assertEqual(self.put('alice', 'zelda3', archive({'a': b'x'}), manifest='bad').status_code, 400)
        self.assertEqual(self.put('alice', 'zelda3', archive({'a': b'x'}), device='<script>').status_code, 400)
        original = cloud_saves.UPLOAD_LIMIT
        cloud_saves.UPLOAD_LIMIT = 10
        try:
            self.assertEqual(self.put('alice', 'zelda3', archive({'a': b'x' * 100})).status_code, 413)
        finally:
            cloud_saves.UPLOAD_LIMIT = original
        self.assertEqual(self.client.get('/api/native/v1/cloud-saves', headers=self.headers('alice')).json['games'], [])


if __name__ == '__main__':
    unittest.main()
