"""Transactional, worker-safe native sessions and short-lived private rooms."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import time
from flask import current_app

SCHEMA = '''
CREATE TABLE IF NOT EXISTS play_sessions (
 user_id TEXT NOT NULL, id TEXT NOT NULL, game TEXT NOT NULL,
 started_at INTEGER NOT NULL, seconds INTEGER NOT NULL CHECK(seconds >= 0),
 PRIMARY KEY(user_id,id));
CREATE INDEX IF NOT EXISTS play_sessions_account_game ON play_sessions(user_id,game);
CREATE TABLE IF NOT EXISTS sessions (
 digest TEXT PRIMARY KEY, user_id TEXT NOT NULL, version TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS attempts (
 key TEXT PRIMARY KEY, count INTEGER NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS rooms (
 id TEXT PRIMARY KEY, host TEXT NOT NULL, build TEXT NOT NULL, phase TEXT NOT NULL,
 race TEXT NOT NULL DEFAULT '', expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS members (
 user_id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
 seats INTEGER NOT NULL CHECK(seats BETWEEN 1 AND 4), ready INTEGER NOT NULL DEFAULT 0,
 position INTEGER NOT NULL, session TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS invites (
 id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
 sender TEXT NOT NULL, recipient TEXT NOT NULL, expires INTEGER NOT NULL,
 UNIQUE(room, recipient));
'''


def initialize(app):
    path = Path(app.instance_path) / 'native-online.sqlite3'
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as connection:
        connection.executescript(SCHEMA)
    path.chmod(0o600)
    app.config['NATIVE_ONLINE_DATABASE'] = str(path)


@contextmanager
def transaction():
    connection = sqlite3.connect(current_app.config['NATIVE_ONLINE_DATABASE'], timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('BEGIN IMMEDIATE')
        now = int(time.time())
        for table in ('sessions', 'attempts', 'invites', 'rooms'):
            connection.execute(f'DELETE FROM {table} WHERE expires <= ?', (now,))
        # Session expiry releases seats, and loss of the host closes the room.
        connection.execute('DELETE FROM rooms WHERE id IN (SELECT m.room FROM members m '
                           'JOIN rooms r ON r.id=m.room WHERE m.user_id=r.host '
                           'AND m.session NOT IN (SELECT digest FROM sessions))')
        connection.execute("UPDATE rooms SET phase='lobby', race='' WHERE id IN "
                           '(SELECT room FROM members WHERE session NOT IN (SELECT digest FROM sessions))')
        connection.execute('UPDATE members SET ready=0 WHERE room IN '
                           '(SELECT room FROM members WHERE session NOT IN (SELECT digest FROM sessions))')
        connection.execute('DELETE FROM members WHERE session NOT IN (SELECT digest FROM sessions)')
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
