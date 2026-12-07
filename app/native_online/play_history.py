"""Durable account play sessions; retries advance a session instead of adding it twice."""
import re
import time
from flask import g, jsonify
from .auth import authenticated, body, failure
from .store import transaction

# Keep in step with peakdecline-harness/collection/games.json: one unknown game rejects the
# whole batch, and the client retries that batch, so every later session stops syncing.
GAME_IDS = frozenset(('zelda3', 'sonic1', 'sonic2', 'devilutionx', 'perfectdark',
                      'driver2', 'sm64', 'mk64', 'cmr2', 'fzerox', 'oot', 'smash64',
                      'marioparty', 'marioparty2', 'oot-remake', 'gow3', 'ufc3', 'mk8',
                      'spyro1', 'spyro2', 'spyro3', 'jackal', 'strikegunner'))
MAX_BATCH = 32
MAX_SECONDS = 366 * 24 * 60 * 60
MIN_TIMESTAMP = 946684800
CLOCK_TOLERANCE = 300


def valid_session(value, now):
    """Reject ambiguous identity, unknown games and unbounded numeric values."""
    if not isinstance(value, dict) or set(value) != {'id', 'game', 'started_at', 'seconds'}:
        return False
    identifier, game = value['id'], value['game']
    if not isinstance(identifier, str) or not re.fullmatch('[a-f0-9]{32}', identifier):
        return False
    if not isinstance(game, str) or game not in GAME_IDS:
        return False
    started, seconds = value['started_at'], value['seconds']
    return (type(started) is int and MIN_TIMESTAMP <= started <= now + CLOCK_TOLERANCE
            and type(seconds) is int and 0 <= seconds <= MAX_SECONDS)


def snapshot(connection, acknowledgements=()):
    """Read totals in the same transaction as acknowledged checkpoints."""
    rows = connection.execute(
        'SELECT game, SUM(seconds) seconds, MAX(started_at) last_played '
        'FROM play_sessions WHERE user_id=? GROUP BY game ORDER BY game',
        (g.native_user.id,)).fetchall()
    return {'account': str(g.native_user.id), 'games': [dict(row) for row in rows],
            'acknowledged': list(acknowledgements)}


def identity_conflict(connection, sessions):
    """An existing session ID may advance time, but cannot change game or start date."""
    for session in sessions:
        row = connection.execute(
            'SELECT game, started_at FROM play_sessions WHERE user_id=? AND id=?',
            (g.native_user.id, session['id'])).fetchone()
        if row and (row['game'] != session['game'] or row['started_at'] != session['started_at']):
            return True
    return False


def checkpoint(connection, session):
    """Merge cumulative elapsed seconds atomically, including out-of-order deliveries."""
    connection.execute(
        'INSERT INTO play_sessions(user_id,id,game,started_at,seconds) VALUES(?,?,?,?,?) '
        'ON CONFLICT(user_id,id) DO UPDATE SET seconds=MAX(play_sessions.seconds,excluded.seconds)',
        (g.native_user.id, session['id'], session['game'], session['started_at'], session['seconds']))
    row = connection.execute('SELECT seconds FROM play_sessions WHERE user_id=? AND id=?',
                             (g.native_user.id, session['id'])).fetchone()
    return {'id': session['id'], 'seconds': row['seconds']}


@authenticated
def read_history():
    """Restore all supported-game totals for the authenticated account, without expiry."""
    with transaction() as connection:
        return jsonify(snapshot(connection))


@authenticated
def sync_history():
    """Acknowledge bounded session batches only after a fully validated transaction."""
    data = body()
    sessions = data.get('sessions')
    if set(data) != {'sessions'} or not isinstance(sessions, list) or len(sessions) > MAX_BATCH:
        return failure('Invalid play-history batch.', 400)
    now = int(time.time())
    if not all(valid_session(session, now) for session in sessions):
        return failure('Invalid play-history session.', 400)
    if len({session['id'] for session in sessions}) != len(sessions):
        return failure('Duplicate play-history session in batch.', 400)
    with transaction() as connection:
        if identity_conflict(connection, sessions):
            return failure('Play-history session identity conflict.', 409)
        acknowledged = [checkpoint(connection, session) for session in sessions]
        result = snapshot(connection, acknowledged)
    return jsonify(result)
