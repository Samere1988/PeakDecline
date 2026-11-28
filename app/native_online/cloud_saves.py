"""Steam-style cloud saves for the PeakDecline launcher, stored on the shared website account.

Each upload is one game's save folder as a zip, kept as a numbered version; the last five versions
per game stay so a player can roll back. Saves have no size limit and accounts no quota. A save larger
than one web request (nginx allows 50 MB) arrives in numbered parts, which the final request joins and
checks against the whole archive's SHA-256. The website only refuses an upload that would leave its disk
almost full. Conflicts are decided by the launcher (newest save wins) and the version it replaces stays
in this history.
"""
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import stat
import time
import zipfile
from flask import Blueprint, current_app, g, jsonify, request, send_file
from .auth import authenticated, failure
from .store import transaction

SINGLE_LIMIT = 48 * 1024 ** 2          # one request: nginx allows 50 MB
PART_LIMIT = 16 * 1024 ** 2            # larger saves arrive in parts of at most this size
PART_COUNT = 100000
FREE_RESERVE = 2 * 1024 ** 3           # never fill the website's disk: keep this much free
STALE_UPLOAD_SECONDS = 24 * 3600       # parts of an upload that was never finished
KEEP_VERSIONS = 5
GAME = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')
MANIFEST = re.compile(r'[0-9a-f]{64}')
SHA256 = re.compile(r'[0-9a-f]{64}')
UPLOAD = re.compile(r'[0-9a-f]{32}')
NO_SPACE = 'The website is out of space for cloud saves right now. Try again later.'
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


def pause():
    """Let other requests run: the website serves everything from one gevent loop, and joining or
    hashing a large save would otherwise hold it."""
    try:
        import gevent
    except ImportError:
        return
    gevent.sleep(0)


def room_for(folder, incoming):
    return shutil.disk_usage(folder).free - incoming >= FREE_RESERVE


def safe_names(archive):
    """A zip of regular files with relative, normalized names and no links."""
    entries = archive.infolist()
    for entry in entries:
        name = PurePosixPath(entry.filename)
        mode = entry.external_attr >> 16
        if (entry.filename.startswith('/') or '\\' in entry.filename or name.is_absolute()
                or any(part in ('', '.', '..') for part in name.parts) or stat.S_ISLNK(mode)):
            return False
    return True


def valid_archive(raw):
    """One-request uploads: safe names, and every file's contents match its checksum."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
        return safe_names(archive) and archive.testzip() is None
    except (zipfile.BadZipFile, ValueError, OSError):
        return False


def valid_joined(path):
    """Joined uploads: the SHA-256 of the whole archive was already checked against the launcher's,
    so only the names are read here (decompressing a large save would stall the website)."""
    try:
        with zipfile.ZipFile(path) as archive:
            return safe_names(archive)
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


def parts_folder(game, upload):
    return folder_for(g.native_user.id, game) / '.uploads' / upload


def forget_stale_uploads(folder):
    uploads = folder / '.uploads'
    if not uploads.is_dir():
        return
    for leftover in uploads.iterdir():
        try:
            if time.time() - leftover.stat().st_mtime > STALE_UPLOAD_SECONDS:
                shutil.rmtree(leftover, ignore_errors=True)
        except OSError:
            pass


@authenticated
def upload_part(game, upload, part):
    """One part of a save larger than one request; the final PUT /<game> joins them."""
    if not GAME.fullmatch(game) or not UPLOAD.fullmatch(upload) or not 0 <= part < PART_COUNT:
        return failure('Unknown game.', 404)
    if request.content_length is None or not 0 < request.content_length <= PART_LIMIT:
        return failure('Invalid cloud save part.', 400)
    folder = folder_for(g.native_user.id, game)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not room_for(folder, request.content_length):
        return failure(NO_SPACE, 507)
    raw = request.stream.read(PART_LIMIT + 1)
    if len(raw) != request.content_length:
        return failure('The cloud save upload was incomplete or damaged.', 400)
    forget_stale_uploads(folder)
    parts = parts_folder(game, upload)
    parts.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = parts / f'.{secrets.token_hex(8)}.part'
    try:
        temporary.write_bytes(raw)
        temporary.chmod(0o600)
        os.replace(temporary, parts / f'{part:05d}')
    finally:
        temporary.unlink(missing_ok=True)
    os.utime(parts)
    return '', 204


def join_parts(game, upload, count, expected, temporary):
    """Join an upload's parts in order into temporary; returns its size, or None when a part is
    missing or the result is not the archive the launcher hashed."""
    parts = parts_folder(game, upload)
    names = [parts / f'{part:05d}' for part in range(count)]
    if not all(name.is_file() for name in names):
        return None
    total = sum(name.stat().st_size for name in names)
    if not room_for(parts, total):
        raise OSError(NO_SPACE)
    digest = hashlib.sha256()
    with temporary.open('xb') as output:
        for name in names:
            with name.open('rb') as source:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    output.write(chunk)
                    pause()
    if digest.hexdigest() != expected or not valid_joined(temporary):
        return None
    return total


@authenticated
def upload(game):
    if not GAME.fullmatch(game):
        return failure('Unknown game.', 404)
    manifest = request.headers.get('X-Save-Manifest', '')
    device = request.headers.get('X-Save-Device', 'PeakDecline')
    upload_id = request.headers.get('X-Save-Upload', '')
    expected = request.headers.get('X-Save-Sha256', '')
    try:
        modified = int(request.headers.get('X-Save-Modified', ''))
        count = int(request.headers.get('X-Save-Parts', '0'))
    except ValueError:
        modified, count = -1, -1
    if not MANIFEST.fullmatch(manifest) or not DEVICE.fullmatch(device) or not 0 <= modified < 2 ** 40:
        return failure('Invalid cloud save details.', 400)
    joined = bool(upload_id)
    if joined and (not UPLOAD.fullmatch(upload_id) or not SHA256.fullmatch(expected)
                   or not 0 < count <= PART_COUNT or request.content_length):
        return failure('Invalid cloud save details.', 400)
    folder = folder_for(g.native_user.id, game)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Write the upload before taking the database lock: the lock is shared with every account,
    # lobby and friends request, and only needs to cover numbering the version and a rename.
    temporary, placed = folder / f'.{secrets.token_hex(8)}.upload', None
    try:
        if joined:
            try:
                size = join_parts(game, upload_id, count, expected, temporary)
            except OSError as error:
                if str(error) == NO_SPACE:
                    return failure(NO_SPACE, 507)
                raise
            if size is None:
                return failure('The cloud save upload was incomplete or damaged.', 400)
            digest = expected
        else:
            if request.content_length is None or request.content_length > SINGLE_LIMIT:
                # Launchers before 1.0.26 send one request; larger saves need the parts above.
                return failure('This save is too large for one request. Update PeakDecline to sync it.', 413)
            if not room_for(folder, request.content_length):
                return failure(NO_SPACE, 507)
            raw = request.stream.read(SINGLE_LIMIT + 1)
            if len(raw) != request.content_length or not valid_archive(raw):
                return failure('The cloud save upload was incomplete or damaged.', 400)
            digest, size = hashlib.sha256(raw).hexdigest(), len(raw)
            temporary.write_bytes(raw)
        temporary.chmod(0o600)
        with transaction() as connection:
            latest = connection.execute('SELECT MAX(version) FROM cloud_saves WHERE user_id=? AND game=?',
                                        (g.native_user.id, game)).fetchone()[0] or 0
            version = latest + 1
            placed = folder / f'{version}.zip'
            os.replace(temporary, placed)
            connection.execute('INSERT INTO cloud_saves VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                               (g.native_user.id, game, version, manifest, digest, size, modified,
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
        if joined:
            shutil.rmtree(parts_folder(game, upload_id), ignore_errors=True)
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
    blueprint.add_url_rule('/<game>/uploads/<upload>/<int:part>', view_func=upload_part, methods=['PUT'])
    blueprint.add_url_rule('/<game>/<int:version>', view_func=download, methods=['GET'])

    @blueprint.after_request
    def private_response(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Vary'] = 'Authorization'
        return response

    app.register_blueprint(blueprint)
