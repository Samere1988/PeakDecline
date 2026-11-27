"""Active-account authorization and resumable client-download regression tests."""
import hashlib
import json
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path

from flask import Flask, render_template
from flask_login import LoginManager, UserMixin

from app.launcher_downloads import register
from app.monitoring import is_monitoring_owner

ROOT = Path(__file__).resolve().parents[1]


class DownloadMarkup(HTMLParser):
    """Collect actual download controls and visible main text without extra dependencies."""

    def __init__(self, html):
        super().__init__()
        self.in_main = False
        self.controls = []
        self.words = []
        self.feed(html)

    def handle_starttag(self, tag, attributes):
        if tag == 'main':
            self.in_main = True
        if self.in_main and tag in ('a', 'button'):
            self.controls.append(dict(attributes))

    def handle_endtag(self, tag):
        if tag == 'main':
            self.in_main = False

    def handle_data(self, data):
        if self.in_main and data.strip():
            self.words.append(data.strip())


class Account(UserMixin):
    def __init__(self, identity, username, active=True):
        self.id, self.username, self.active = identity, username, active
        self.avatar_url = "/avatar.png"

    @property
    def is_active(self):
        return self.active


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = Flask(__name__, instance_path=self.temp.name,
                         template_folder=str(ROOT / "templates"))
        self.app.config.update(TESTING=True, SECRET_KEY="test-only", MONITORING_OWNER_ID="owner")
        login = LoginManager(self.app)
        self.accounts = {"owner": Account("owner", "samer"),
                         "other": Account("other", "someone"),
                         "imposter": Account("imposter", "samer")}
        login.user_loader(self.accounts.get)
        for path, endpoint in (("/", "main.index"), ("/login", "auth.login"),
                               ("/profile", "auth.profile"), ("/logout", "auth.logout")):
            self.app.add_url_rule(path, endpoint=endpoint, view_func=lambda: "test")
        register(self.app)
        self.root = Path(self.temp.name) / "launcher-downloads"
        self.root.mkdir()
        self.payload = b"PK-test-private-archive"
        self.archive = self.root / "preview.zip"
        self.archive.write_bytes(self.payload)
        self.metadata = {"id": "preview-1", "filename": "preview.zip",
                         "bytes": len(self.payload), "sha256": hashlib.sha256(self.payload).hexdigest(),
                         "label": "Preview 1", "games": [{"name": "Zelda", "playable": True}]}
        self.save_metadata()
        self.linux_payload = b'\x1f\x8bprivate-linux-archive'
        self.linux_archive = self.root / 'preview-linux.tar.gz'
        self.linux_archive.write_bytes(self.linux_payload)
        self.linux_metadata = self.metadata | {
            'id': 'preview-linux-1', 'filename': self.linux_archive.name,
            'bytes': len(self.linux_payload),
            'sha256': hashlib.sha256(self.linux_payload).hexdigest(), 'platform': 'linux-x64'}
        (self.root / 'linux-release.json').write_text(json.dumps(self.linux_metadata))
        self.client = self.app.test_client()
        self.url = "/launcher-preview/download/preview-1"
        self.linux_url = '/launcher-preview/download/preview-linux-1'

    def tearDown(self):
        self.temp.cleanup()

    def save_metadata(self):
        (self.root / "release.json").write_text(json.dumps(self.metadata))

    def login(self, identity):
        with self.client.session_transaction() as session:
            session["_user_id"] = identity
            session["_fresh"] = True

    def assert_two_buttons(self, page):
        markup = DownloadMarkup(page.decode())
        self.assertEqual(markup.words, ['Windows 11/10', 'Linux'])
        self.assertEqual([control.get('href') for control in markup.controls],
                         [self.url, self.linux_url])

    def test_anonymous_redirects_without_archive_or_metadata(self):
        for url in ("/launcher-preview/", self.url, self.linux_url):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302)
            self.assertIn("/login?", response.location)
            self.assertNotIn(self.payload, response.data)
            self.assertIn("no-store", response.headers["Cache-Control"])

    def test_active_accounts_can_download_both_platforms(self):
        for identity in ("other", "imposter"):
            self.login(identity)
            page = self.client.get("/launcher-preview/")
            self.assertEqual(page.status_code, 200)
            self.assert_two_buttons(page.data)
            for url, payload in ((self.url, self.payload), (self.linux_url, self.linux_payload)):
                with self.client.get(url) as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.data, payload)
                with self.client.head(url) as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.content_length, len(payload))
                with self.client.get(url, headers={"Range": "bytes=2-5"}) as response:
                    self.assertEqual(response.status_code, 206)
                    self.assertEqual(response.data, payload[2:6])

    def test_inactive_accounts_are_denied(self):
        for identity in ("owner", "other"):
            self.accounts[identity].active = False
            self.login(identity)
            for url in ("/launcher-preview/", self.url, self.linux_url):
                for headers in ({}, {"Range": "bytes=0-2"}):
                    response = self.client.get(url, headers=headers)
                    self.assertEqual(response.status_code, 302)
                    self.assertNotIn(self.payload, response.data)

    def test_games_client_card_is_visible_without_exposing_owner_links(self):
        for endpoint in ("main.live_tv", "main.plex_landing", "main.plex_requests", "main.games",
                         "monitoring.homepage", "monitoring.kuma", "auth.register"):
            self.app.add_url_rule('/fixture/' + endpoint, endpoint=endpoint, view_func=lambda: "test")
        self.app.context_processor(lambda: {"is_monitoring_owner": is_monitoring_owner})
        self.app.add_url_rule('/home-fixture', view_func=lambda: render_template('index.html'))
        for identity in (None, "other", "owner"):
            with self.client.session_transaction() as session:
                session.clear()
            if identity:
                self.login(identity)
            page = self.client.get('/home-fixture')
            self.assertEqual(page.status_code, 200)
            self.assertIn(b'PeakDecline Games Client', page.data)
            self.assertIn(b'href="/launcher-preview/"', page.data)
            self.assertNotIn(b'>Launcher<', page.data)
            self.assertEqual(b'Server Dashboard' in page.data, identity == 'owner')
            self.assertEqual(b'Uptime Kuma' in page.data, identity == 'owner')

    def test_owner_page_and_full_download(self):
        self.login("owner")
        page = self.client.get("/launcher-preview/")
        self.assertEqual(page.status_code, 200)
        self.assert_two_buttons(page.data)
        response = self.client.get(self.url)
        self.assertEqual(response.data, self.payload)
        self.assertIn("attachment", response.headers["Content-Disposition"])
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertIn("Cookie", response.headers["Vary"])
        self.assertIn("noindex", response.headers["X-Robots-Tag"])
        response.close()

    def test_head_range_and_unsatisfiable_range(self):
        self.login("owner")
        head = self.client.head(self.url)
        self.assertEqual(head.content_length, len(self.payload))
        self.assertEqual(head.data, b"")
        response = self.client.get(self.url, headers={"Range": "bytes=3-7"})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.data, self.payload[3:8])
        response.close()
        self.assertEqual(self.client.get(self.url, headers={"Range": "bytes=999-"}).status_code, 416)

    def test_installer_download_and_two_button_page(self):
        self.archive.rename(self.root / "preview.exe")
        self.metadata["filename"] = "preview.exe"
        self.save_metadata()
        self.login("owner")
        page = self.client.get("/launcher-preview/")
        self.assert_two_buttons(page.data)
        response = self.client.get(self.url)
        self.assertEqual(response.mimetype, "application/octet-stream")
        self.assertEqual(response.data, self.payload)
        self.assertIn("preview.exe", response.headers["Content-Disposition"])
        response.close()

    def test_update_enabled_release_does_not_add_page_text(self):
        self.metadata['updates'] = {'enabled': True, 'sequence': 3}
        self.save_metadata()
        self.login('owner')
        response = self.client.get('/launcher-preview/')
        self.assert_two_buttons(response.data)

    def test_complete_installer_bundle_retains_download_with_two_buttons(self):
        self.metadata.update(format='installer-bundle', free_space_gb=100)
        self.save_metadata()
        self.login('owner')
        response = self.client.get('/launcher-preview/')
        self.assert_two_buttons(response.data)
        with self.client.get(self.url) as download:
            self.assertEqual(download.data, self.payload)
            self.assertEqual(download.mimetype, 'application/zip')

    def test_script_extensions_are_not_downloadable(self):
        self.login("owner")
        for extension in ("cmd", "ps1", "html", "exe.html"):
            self.metadata["filename"] = "preview." + extension
            self.save_metadata()
            self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_launcher_only_page_contains_only_platform_buttons(self):
        self.archive.rename(self.root / 'preview.exe')
        self.metadata.update(filename='preview.exe', launcher_only=True,
                             updates={'enabled': True, 'sequence': 16})
        self.save_metadata()
        self.login('owner')
        page = self.client.get('/launcher-preview/').data
        self.assert_two_buttons(page)

    def test_stale_release_and_missing_file_are_not_served(self):
        self.login("owner")
        self.assertEqual(self.client.get(self.url + "-old").status_code, 404)
        self.archive.unlink()
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_resume_requires_current_authorization(self):
        self.login("owner")
        response = self.client.get(self.url, headers={"Range": "bytes=0-2"})
        self.assertEqual(response.status_code, 206)
        response.close()
        with self.client.session_transaction() as session:
            session.clear()
        response = self.client.get(self.url, headers={"Range": "bytes=3-"})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(self.payload[3:], response.data)

    def test_invalid_metadata_and_traversal_fail_closed(self):
        self.login("owner")
        for filename in ("../preview.zip", "/etc/passwd", "preview.zip/other"):
            self.metadata["filename"] = filename
            self.save_metadata()
            self.assertEqual(self.client.get(self.url).status_code, 404)
        (self.root / "release.json").write_text("not-json")
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_symlinks_and_truncated_downloads_are_rejected(self):
        self.login("owner")
        self.archive.write_bytes(b"truncated")
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.archive.unlink()
        outside = Path(self.temp.name) / "outside.zip"
        outside.write_bytes(self.payload)
        self.archive.symlink_to(outside)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_linux_download_head_range_and_authorization(self):
        self.login('owner')
        with self.client.get(self.linux_url) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, self.linux_payload)
            self.assertEqual(response.mimetype, 'application/gzip')
            self.assertIn('preview-linux.tar.gz', response.headers['Content-Disposition'])
            self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertEqual(self.client.head(self.linux_url).content_length, len(self.linux_payload))
        with self.client.get(self.linux_url, headers={'Range': 'bytes=2-6'}) as response:
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response.data, self.linux_payload[2:7])
        with self.client.session_transaction() as session:
            session.clear()
        self.assertEqual(self.client.get(self.linux_url, headers={'Range': 'bytes=2-6'}).status_code, 302)

    def test_linux_missing_truncated_and_linked_archives_fail_closed(self):
        self.login('owner')
        self.linux_archive.unlink()
        markup = DownloadMarkup(self.client.get('/launcher-preview/').data.decode())
        self.assertEqual(markup.words, ['Windows 11/10', 'Linux'])
        self.assertEqual(markup.controls[0]['href'], self.url)
        self.assertIn('disabled', markup.controls[1])
        self.assertEqual(self.client.get(self.linux_url).status_code, 404)
        self.linux_archive.write_bytes(b'incomplete')
        self.assertEqual(self.client.get(self.linux_url).status_code, 404)
        self.linux_archive.unlink()
        outside = Path(self.temp.name) / 'outside.tar.gz'
        outside.write_bytes(self.linux_payload)
        self.linux_archive.symlink_to(outside)
        self.assertEqual(self.client.get(self.linux_url).status_code, 404)

    def test_linux_metadata_cannot_escape_download_directory(self):
        self.login('owner')
        for filename in ('../preview-linux.tar.gz', '/etc/passwd', 'preview.tar.gz.html'):
            metadata = self.linux_metadata | {'filename': filename}
            (self.root / 'linux-release.json').write_text(json.dumps(metadata))
            self.assertEqual(self.client.get(self.linux_url).status_code, 404)

    def test_update_controls_keep_full_download_and_owner_boundary(self):
        controls = self.metadata | {'id': 'update-controls', 'filename': 'controls.exe'}
        (self.root / 'controls.exe').write_bytes(self.payload)
        (self.root / 'update-controls.json').write_text(json.dumps(controls))
        url = '/launcher-preview/download/update-controls'
        self.assertEqual(self.client.get(url).status_code, 302)
        self.login('other')
        self.assertEqual(self.client.get(url).status_code, 404)
        self.login('owner')
        page = self.client.get('/launcher-preview/')
        self.assert_two_buttons(page.data)
        for path in (url, self.url):
            response = self.client.get(path)
            self.assertEqual(response.data, self.payload)
            response.close()
        (self.root / 'controls.exe').write_bytes(b'incomplete')
        self.assertEqual(self.client.get(url).status_code, 404)


if __name__ == "__main__":
    unittest.main()
