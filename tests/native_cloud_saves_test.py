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

    def send_parts(self, name, game, raw, upload='b' * 32, size=7):
        parts = [raw[i:i + size] for i in range(0, len(raw), size)]
        for number, part in enumerate(parts):
            response = self.client.put(f'/api/native/v1/cloud-saves/{game}/uploads/{upload}/{number}',
                                       data=part, headers=self.headers(name))
            self.assertEqual(response.status_code, 204, response.data)
        return len(parts)

    def commit(self, name, game, count, digest, upload='b' * 32, manifest=MANIFEST, modified=100):
        return self.client.put(f'/api/native/v1/cloud-saves/{game}', data=b'',
                               headers=self.headers(name, **{
                                   'X-Save-Manifest': manifest, 'X-Save-Modified': str(modified),
                                   'X-Save-Device': 'Desk PC', 'X-Save-Upload': upload,
                                   'X-Save-Parts': str(count), 'X-Save-Sha256': digest}))

    def test_a_save_larger_than_one_request_arrives_in_parts(self):
        import hashlib
        raw = archive({'slot1.sav': bytes(range(256)) * 400, 'slot2.sav': b'second'})
        count = self.send_parts('alice', 'oot-remake', raw)
        self.assertGreater(count, 1)
        response = self.commit('alice', 'oot-remake', count, hashlib.sha256(raw).hexdigest())
        self.assertEqual(response.status_code, 201, response.json)
        download = self.client.get('/api/native/v1/cloud-saves/oot-remake/1', headers=self.headers('alice'))
        self.assertEqual(download.data, raw)
        self.assertEqual(download.headers['X-Save-Sha256'], hashlib.sha256(raw).hexdigest())
        versions = self.client.get('/api/native/v1/cloud-saves/oot-remake', headers=self.headers('alice')).json
        self.assertEqual(versions['versions'][0]['bytes'], len(raw))
        self.assertFalse((cloud_saves.folder_for('alice', 'oot-remake') / '.uploads' / ('b' * 32)).exists(),
                         'the parts are removed once joined')

    def test_a_damaged_or_incomplete_join_is_refused(self):
        import hashlib
        raw = archive({'slot1.sav': b'x' * 300})
        digest = hashlib.sha256(raw).hexdigest()
        count = self.send_parts('alice', 'oot-remake', raw)
        self.assertEqual(self.commit('alice', 'oot-remake', count + 1, digest).status_code, 400, 'a part missing')
        count = self.send_parts('alice', 'oot-remake', raw)
        self.assertEqual(self.commit('alice', 'oot-remake', count, 'c' * 64).status_code, 400, 'another archive')
        unsafe = archive({'../escape.sav': b'x'})
        count = self.send_parts('alice', 'oot-remake', unsafe)
        self.assertEqual(self.commit('alice', 'oot-remake', count, hashlib.sha256(unsafe).hexdigest())
                         .status_code, 400)
        count = self.send_parts('bob', 'oot-remake', raw)
        self.assertEqual(self.commit('alice', 'oot-remake', count, digest).status_code, 400,
                         "one account never joins another's parts")
        self.assertEqual(self.client.get('/api/native/v1/cloud-saves', headers=self.headers('alice')).json['games'], [])
        self.assertEqual(self.client.put('/api/native/v1/cloud-saves/oot-remake/uploads/not-hex/0', data=b'x',
                                         headers=self.headers('alice')).status_code, 404)

    def test_a_nearly_full_disk_refuses_uploads(self):
        from unittest.mock import patch
        import collections
        usage = collections.namedtuple('usage', 'total used free')
        with patch.object(cloud_saves.shutil, 'disk_usage', return_value=usage(10, 9, 1024)):
            self.assertEqual(self.put('alice', 'zelda3', archive({'a.sav': b'x'})).status_code, 507)
            self.assertEqual(self.client.put('/api/native/v1/cloud-saves/zelda3/uploads/' + 'b' * 32 + '/0',
                                             data=b'part', headers=self.headers('alice')).status_code, 507)
        self.assertEqual(self.put('alice', 'zelda3', archive({'a.sav': b'x'})).status_code, 201)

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
        cases = {'traversal': archive({'../escape.sav': b'x'}), 'absolute': archive({'/abs.sav': b'x'}),
                 'link': link.getvalue(), 'not a zip': b'plain bytes'}
        for label, raw in cases.items():
            with self.subTest(label=label):
                self.assertEqual(self.put('alice', 'zelda3', raw).status_code, 400)
        self.assertEqual(self.put('alice', '../x', archive({'a': b'x'})).status_code, 404)
        self.assertEqual(self.put('alice', 'zelda3', archive({'a': b'x'}), manifest='bad').status_code, 400)
        self.assertEqual(self.put('alice', 'zelda3', archive({'a': b'x'}), device='<script>').status_code, 400)
        original = cloud_saves.SINGLE_LIMIT
        cloud_saves.SINGLE_LIMIT = 10
        try:  # one request is bounded by nginx; launchers from 1.0.26 send larger saves in parts
            refused = self.put('alice', 'zelda3', archive({'a': b'x' * 100}))
            self.assertEqual(refused.status_code, 413)
            self.assertIn('Update PeakDecline', refused.json['error'])
        finally:
            cloud_saves.SINGLE_LIMIT = original
        self.assertEqual(self.client.get('/api/native/v1/cloud-saves', headers=self.headers('alice')).json['games'], [])


if __name__ == '__main__':
    unittest.main()
