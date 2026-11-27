"""Steam-style cloud saves for the PeakDecline launcher, stored on the shared website account.

Each upload is one game's save folder as a zip, kept as a numbered version; the last five versions
per game stay so a player can roll back. There is no account quota; one upload is capped below the
web server's request limit. Conflicts are decided by the launcher (newest save wins) and the
version it replaces stays in this history.
"""
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import stat
import time
import zipfile
from flask import Blueprint, current_app, g, jsonify, request, send_file
from .auth import authenticated, failure
from .store import transaction

UPLOAD_LIMIT = 48 * 1024 ** 2          # nginx allows 50 MB per request
UNPACKED_LIMIT = 512 * 1024 ** 2       # refuse archives that expand far beyond their size
ENTRY_LIMIT = 20000
KEEP_VERSIONS = 5
GAME = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')
MANIFEST = re.compile(r'[0-9a-f]{64}')
DEVICE = re.compile(r'[A-Za-z0-9 ._()\-]{1,64}')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS cloud_saves (
 user_id TEXT NOT NULL, game TEXT NOT NULL, version INTEGER NOT NULL, manifest TEXT NOT NULL,
 sha256 TEXT NOT NULL, bytes INTEGER NOT NULL, modified INTEGER NOT NULL, uploaded INTEGER NOT NULL,
 device TEXT NOT NULL, PRIMARY KEY(user_id, game, version));
'''


def initialize(app):
    import sqlite3
    with sqlite3.connect(app.config['NATIVE_ONLINE_DATABASE']) as connection:
        connection.executescript(SCHEMA)
    folder = Path(app.instance_path) / 'cloud-saves'
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    app.config['CLOUD_SAVES_FOLDER'] = str(folder)


def folder_for(user_id, game):
    """Per-account folders are named by a hash, never by the account identifier itself."""
    account = hashlib.sha256(('cloud-saves:' + str(user_id)).encode()).hexdigest()[:32]
    return Path(current_app.config['CLOUD_SAVES_FOLDER']) / account / game


def row(record):
    return {'game': record['game'], 'version': record['version'], 'manifest': record['manifest'],
            'bytes': record['bytes'], 'modified': record['modified'], 'uploaded': record['uploaded'],
            'device': record['device']}


def valid_archive(raw):
    """A zip of regular files with relative, normalized names; no links or zip bombs."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        entries = archive.infolist()
    except (zipfile.BadZipFile, ValueError):
        return False
    if len(entries) > ENTRY_LIMIT or sum(entry.file_size for entry in entries) > UNPACKED_LIMIT:
        return False
    for entry in entries:
        name = PurePosixPath(entry.filename)
        mode = entry.external_attr >> 16
        if (entry.filename.startswith('/') or '\\' in entry.filename or name.is_absolute()
                or any(part in ('', '.', '..') for part in name.parts) or stat.S_ISLNK(mode)):
            return False
    try:
        return archive.testzip() is None
    except (zipfile.BadZipFile, ValueError, OSError):
        return False


@authenticated
def list_games():
    with transaction() as connection:
        records = connection.execute(
            'SELECT * FROM cloud_saves c WHERE user_id=? AND version='
            '(SELECT MAX(version) FROM cloud_saves WHERE user_id=c.user_id AND game=c.game) '
            'ORDER BY game', (g.native_user.id,)).fetchall()
    return jsonify(games=[row(record) for record in records])


@authenticated
def list_versions(game):
    if not GAME.fullmatch(game):
        return failure('Unknown game.', 404)
    with transaction() as connection:
        records = connection.execute('SELECT * FROM cloud_saves WHERE user_id=? AND game=? '
                                     'ORDER BY version DESC', (g.native_user.id, game)).fetchall()
    return jsonify(versions=[row(record) for record in records])


@authenticated
def upload(game):
    if not GAME.fullmatch(game):
        return failure('Unknown game.', 404)
    manifest = request.headers.get('X-Save-Manifest', '')
    device = request.headers.get('X-Save-Device', 'PeakDecline')
    try:
        modified = int(request.headers.get('X-Save-Modified', ''))
    except ValueError:
        modified = -1
    if not MANIFEST.fullmatch(manifest) or not DEVICE.fullmatch(device) or not 0 <= modified < 2 ** 40:
        return failure('Invalid cloud save details.', 400)
    if request.content_length is None or request.content_length > UPLOAD_LIMIT:
        return failure('This save is too large for cloud saves (48 MB at most).', 413)
    raw = request.stream.read(UPLOAD_LIMIT + 1)
    if len(raw) != request.content_length or not valid_archive(raw):
        return failure('The cloud save upload was incomplete or damaged.', 400)
    folder = folder_for(g.native_user.id, game)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()
    # Write the upload before taking the database lock: the lock is shared with every account,
    # lobby and friends request, and only needs to cover numbering the version and a rename.
    temporary, placed = folder / f'.{secrets.token_hex(8)}.upload', None
    try:
        temporary.write_bytes(raw)
        temporary.chmod(0o600)
        with transaction() as connection:
            latest = connection.execute('SELECT MAX(version) FROM cloud_saves WHERE user_id=? AND game=?',
                                        (g.native_user.id, game)).fetchone()[0] or 0
            version = latest + 1
            placed = folder / f'{version}.zip'
            os.replace(temporary, placed)
            connection.execute('INSERT INTO cloud_saves VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                               (g.native_user.id, game, version, manifest, digest, len(raw), modified,
                                int(time.time()), device))
            old = connection.execute('SELECT version FROM cloud_saves WHERE user_id=? AND game=? '
                                     'ORDER BY version DESC LIMIT -1 OFFSET ?',
                                     (g.native_user.id, game, KEEP_VERSIONS)).fetchall()
            for record in old:
                connection.execute('DELETE FROM cloud_saves WHERE user_id=? AND game=? AND version=?',
                                   (g.native_user.id, game, record['version']))
    except BaseException:
        if placed is not None:
            placed.unlink(missing_ok=True)  # the version was never recorded
        raise
    finally:
        temporary.unlink(missing_ok=True)
    for record in old:
        (folder / f"{record['version']}.zip").unlink(missing_ok=True)
    return jsonify(version=version, sha256=digest), 201


@authenticated
def download(game, version):
    if not GAME.fullmatch(game):
        return failure('Unknown game.', 404)
    with transaction() as connection:
        record = connection.execute('SELECT * FROM cloud_saves WHERE user_id=? AND game=? AND version=?',
                                    (g.native_user.id, game, version)).fetchone()
    path = folder_for(g.native_user.id, game) / f'{version}.zip'
    if record is None or not path.is_file():
        return failure('That cloud save is not available.', 404)
    response = send_file(path, mimetype='application/zip', max_age=0)
    response.headers['X-Save-Sha256'] = record['sha256']
    return response


def register(app):
    initialize(app)
    blueprint = Blueprint('native_cloud_saves', __name__, url_prefix='/api/native/v1/cloud-saves')
    blueprint.add_url_rule('', view_func=list_games, methods=['GET'])
    blueprint.add_url_rule('/<game>', view_func=list_versions, methods=['GET'])
    blueprint.add_url_rule('/<game>', view_func=upload, methods=['PUT'])
    blueprint.add_url_rule('/<game>/<int:version>', view_func=download, methods=['GET'])

    @blueprint.after_request
    def private_response(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Vary'] = 'Authorization'
        return response

    app.register_blueprint(blueprint)
