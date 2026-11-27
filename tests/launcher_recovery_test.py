"""Recovery remains narrower than authenticated optional-game downloads."""
import hashlib
import json
import unittest

from launcher_updates_test import UpdateTests


class RecoveryTests(unittest.TestCase):
    tearDown = UpdateTests.tearDown

    def setUp(self):
        UpdateTests.setUp(self)
        self.repair = b'launcher transport repair'
        self.repair_digest = hashlib.sha256(self.repair).hexdigest()
        (self.root / 'objects' / self.repair_digest).write_bytes(self.repair)
        self.catalog = b'{"signed":"launcher-only-recovery"}'
        self.path = self.root / 'recovery-windows-x64.json'
        self.path.write_bytes(self.catalog)
        self.policy = self.root / 'launcher-recovery.json'
        self.value = {'catalogs': {'windows-x64': hashlib.sha256(self.catalog).hexdigest()},
                      'objects': [self.repair_digest]}
        self.policy.write_text(json.dumps(self.value))
        self.legacy = {'Authorization': 'Bearer ' + self.token, 'X-PeakDecline-Updater': '3'}

    def test_recovery_never_authorizes_games_or_cached_installs(self):
        for path in ('authorize', 'latest', 'objects/' + self.digest, 'catalog/linux-x64'):
            for method in (self.client.get, self.client.head):
                response = method('/launcher-updates/' + path,
                                  headers=self.legacy | {'Range': 'bytes=0-2'})
                self.assertEqual(response.status_code, 401)

    def test_recovery_cannot_override_present_invalid_or_expired_session(self):
        for session in ('', 'f' * 64, 'invalid'):
            for path in ('catalog/windows-x64', 'objects/' + self.repair_digest):
                response = self.client.get('/launcher-updates/' + path,
                                           headers=self.legacy | {'X-PeakDecline-Session': session})
                self.assertEqual(response.status_code, 401)

    def test_recovery_still_requires_package_entitlement_and_capability(self):
        for headers, expected in (({}, 404), ({'X-PeakDecline-Updater': '3'}, 404),
                                  (self.legacy | {'Authorization': 'Bearer wrong'}, 404),
                                  (self.legacy | {'X-PeakDecline-Updater': '2'}, 401)):
            response = self.client.get('/launcher-updates/catalog/windows-x64', headers=headers)
            self.assertEqual(response.status_code, expected)

    def test_missing_malformed_and_oversized_policy_fail_closed(self):
        for raw in (b'[]', b'null', b'{', b'{}', b' ' * (1024 * 1024 + 1),
                    json.dumps(self.value | {'objects': ['../private']}).encode(),
                    json.dumps(self.value | {'catalogs': {'../private': 'a' * 64}}).encode()):
            self.policy.write_bytes(raw)
            response = self.client.get('/launcher-updates/catalog/windows-x64', headers=self.legacy)
            self.assertEqual(response.status_code, 401)
        self.policy.unlink()
        self.assertEqual(self.client.get('/launcher-updates/objects/' + self.repair_digest,
                                         headers=self.legacy).status_code, 401)

    def test_linked_or_changed_catalog_and_linked_policy_fail_closed(self):
        self.path.write_bytes(b'changed')
        endpoint = '/launcher-updates/catalog/windows-x64'
        self.assertEqual(self.client.get(endpoint, headers=self.legacy).status_code, 401)
        self.path.unlink()
        self.path.symlink_to(self.root / 'latest.json')
        self.assertEqual(self.client.get(endpoint, headers=self.legacy).status_code, 401)
        self.policy.unlink()
        other = self.root / 'policy-copy.json'
        other.write_text(json.dumps(self.value))
        self.policy.symlink_to(other)
        self.assertEqual(self.client.get(endpoint, headers=self.legacy).status_code, 401)

    def test_signed_in_client_receives_full_catalog(self):
        (self.root / 'catalog-windows-x64.json').write_bytes(b'{"signed":"full"}')
        response = self.client.get('/launcher-updates/catalog/windows-x64',
                                   headers=self.headers | {'X-PeakDecline-Updater': '3'})
        self.assertEqual(response.json, {'signed': 'full'})

    def test_recovery_catalog_and_exact_objects_support_head_and_resume(self):
        response = self.client.get('/launcher-updates/catalog/windows-x64', headers=self.legacy)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, self.catalog)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertIn('X-PeakDecline-Session', response.headers['Vary'])
        endpoint = '/launcher-updates/objects/' + self.repair_digest
        with self.client.get(endpoint, headers=self.legacy | {'Range': 'bytes=3-'}) as response:
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.data, self.repair[3:])
        with self.client.head(endpoint, headers=self.legacy) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content_length, len(self.repair))
        path = self.root / 'objects' / self.repair_digest
        path.unlink()
        path.symlink_to(self.root / 'latest.json')
        self.assertEqual(self.client.get(endpoint, headers=self.legacy).status_code, 404)


if __name__ == '__main__':
    unittest.main()
