"""Persistent friendships/messages and temporary launcher lobbies, independent of engines."""
import re
import sqlite3
import time
from contextlib import contextmanager
from flask import current_app

SCHEMA = '''
CREATE TABLE IF NOT EXISTS friendships (
 owner TEXT NOT NULL, peer TEXT NOT NULL, favorite INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(owner,peer));
CREATE TABLE IF NOT EXISTS friend_requests (
 sender TEXT NOT NULL, recipient TEXT NOT NULL, PRIMARY KEY(sender,recipient));
CREATE TABLE IF NOT EXISTS social_blocks (
 owner TEXT NOT NULL, peer TEXT NOT NULL, PRIMARY KEY(owner,peer));
CREATE TABLE IF NOT EXISTS social_presence (
 session TEXT PRIMARY KEY, user_id TEXT NOT NULL, status TEXT NOT NULL, seen INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS direct_messages (
 id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT NOT NULL, recipient TEXT NOT NULL,
 body TEXT NOT NULL, created INTEGER NOT NULL, read_at INTEGER NOT NULL DEFAULT 0,
 nonce TEXT NOT NULL, UNIQUE(sender,nonce));
CREATE INDEX IF NOT EXISTS direct_conversation ON direct_messages(sender,recipient,id);
CREATE TABLE IF NOT EXISTS launcher_lobbies (
 id TEXT PRIMARY KEY, host TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS launcher_members (
 user_id TEXT PRIMARY KEY, lobby TEXT NOT NULL REFERENCES launcher_lobbies(id) ON DELETE CASCADE,
 session TEXT NOT NULL, joined INTEGER NOT NULL, seen INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS launcher_invites (
 id TEXT PRIMARY KEY, lobby TEXT NOT NULL REFERENCES launcher_lobbies(id) ON DELETE CASCADE,
 sender TEXT NOT NULL, recipient TEXT NOT NULL, expires INTEGER NOT NULL, UNIQUE(lobby,recipient));
'''


def initialize(app):
    """Add independent tables without changing native session or game-room contracts."""
    with sqlite3.connect(app.config['NATIVE_ONLINE_DATABASE']) as connection:
        connection.executescript(SCHEMA)


@contextmanager
def transaction():
    """Serialize membership changes and expire disconnected members and invitations."""
    connection = sqlite3.connect(current_app.config['NATIVE_ONLINE_DATABASE'], timeout=10)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('BEGIN IMMEDIATE')
        now = int(time.time())
        stale = 'seen<=? OR session NOT IN (SELECT digest FROM sessions WHERE expires>?)'
        connection.execute('DELETE FROM launcher_lobbies WHERE host IN '
                           '(SELECT user_id FROM launcher_members WHERE ' + stale + ')', (now-60, now))
        connection.execute('DELETE FROM launcher_members WHERE ' + stale, (now-60, now))
        connection.execute('DELETE FROM social_presence WHERE ' + stale, (now-60, now))
        connection.execute('DELETE FROM launcher_invites WHERE expires<=?', (now,))
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def blocked(connection, first, second):
    """Blocking in either direction prevents social contact and invitations."""
    return connection.execute('SELECT 1 FROM social_blocks WHERE (owner=? AND peer=?) '
                              'OR (owner=? AND peer=?)', (first, second, second, first)).fetchone() is not None


def valid_identifier(value):
    """Reject malformed identifiers before binding untrusted strings into SQLite."""
    return isinstance(value, str) and re.fullmatch('[A-Za-z0-9_-]{1,64}', value) is not None
