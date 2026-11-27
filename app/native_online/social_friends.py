"""Account-owned friendships, requests and block controls for the launcher."""
import time
from flask import g, jsonify
from sqlalchemy import func
from ..models import User, db
from .auth import authenticated, body, failure, limited
from .social_store import blocked, transaction, valid_identifier

LIMIT = 100


def username(identifier):
    """Use the website's current display name without exposing email or profile fields."""
    user = db.session.get(User, identifier)
    return user.username if user and user.is_active else 'Unavailable account'


def recipient(data):
    """Resolve an exact username; internal IDs are accepted only for existing controls."""
    for key in ('username', 'peer'):
        value = data.get(key)
        if isinstance(value, str):
            try:
                value.encode('utf-8')
            except UnicodeError:
                return None
    name = data.get('username')
    if isinstance(name, str) and 0 < len(name) <= 120:
        users = User.query.filter(func.lower(User.username) == name.strip().lower(),
                                  User.is_active.is_(True)).limit(2).all()
        return users[0] if len(users) == 1 else None
    identifier = data.get('peer')
    user = db.session.get(User, identifier) if valid_identifier(identifier) else None
    return user if user and user.is_active else None


def friend_count(connection, user):
    return connection.execute('SELECT count(*) FROM friendships WHERE owner=?', (user,)).fetchone()[0]


def remove_friend(connection, owner, peer):
    connection.execute('DELETE FROM friendships WHERE (owner=? AND peer=?) OR (owner=? AND peer=?)',
                       (owner, peer, peer, owner))
    connection.execute('DELETE FROM friend_requests WHERE (sender=? AND recipient=?) '
                       'OR (sender=? AND recipient=?)', (owner, peer, peer, owner))


def request_friend(connection, owner, peer):
    if friend_count(connection, owner) >= LIMIT or friend_count(connection, peer) >= LIMIT:
        return failure('Friends list capacity reached.', 409)
    count = connection.execute('SELECT count(*) FROM friend_requests WHERE sender=? OR recipient=?',
                               (owner, peer)).fetchone()[0]
    if count >= 32:
        return failure('Friend request limit reached.', 409)
    if not connection.execute('SELECT 1 FROM friendships WHERE owner=? AND peer=?', (owner, peer)).fetchone():
        connection.execute('INSERT OR IGNORE INTO friend_requests VALUES (?,?)', (owner, peer))
    return None


def accept_friend(connection, owner, peer):
    pending = connection.execute('SELECT 1 FROM friend_requests WHERE sender=? AND recipient=?',
                                 (peer, owner)).fetchone()
    if not pending or max(friend_count(connection, owner), friend_count(connection, peer)) >= LIMIT:
        return failure('Friend request unavailable or friends list full.', 409)
    connection.executemany('INSERT OR IGNORE INTO friendships(owner,peer) VALUES (?,?)',
                           ((owner, peer), (peer, owner)))
    connection.execute('DELETE FROM friend_requests WHERE (sender=? AND recipient=?) '
                       'OR (sender=? AND recipient=?)', (owner, peer, peer, owner))
    return None


@authenticated
def change_friend():
    data, owner = body(), g.native_user.id
    peer = recipient(data)
    action = data.get('action')
    if not peer or peer.id == owner:
        return failure('Account unavailable.', 404)
    with transaction() as connection:
        if limited(connection, 'social:' + owner, 300):
            return failure('Request limit reached. Retry later.', 429)
        if action == 'block':
            connection.execute('INSERT OR IGNORE INTO social_blocks VALUES (?,?)', (owner, peer.id))
            remove_friend(connection, owner, peer.id)
            connection.execute('DELETE FROM launcher_invites WHERE (sender=? AND recipient=?) '
                               'OR (sender=? AND recipient=?)', (owner, peer.id, peer.id, owner))
        elif action == 'unblock':
            connection.execute('DELETE FROM social_blocks WHERE owner=? AND peer=?', (owner, peer.id))
        elif action == 'remove':
            remove_friend(connection, owner, peer.id)
        elif action == 'decline':
            connection.execute('DELETE FROM friend_requests WHERE sender=? AND recipient=?', (peer.id, owner))
        elif blocked(connection, owner, peer.id):
            return failure('Account unavailable.', 404)
        elif action in ('request', 'accept'):
            error = (request_friend if action == 'request' else accept_friend)(connection, owner, peer.id)
            if error is not None:
                return error
        elif action == 'favorite' and type(data.get('value')) is bool:
            connection.execute('UPDATE friendships SET favorite=? WHERE owner=? AND peer=?',
                               (int(data['value']), owner, peer.id))
        else:
            return failure('Invalid friend operation.', 400)
    return jsonify(ok=True)


def friends_state(connection, owner):
    """Return bounded, account-scoped contacts and requests with private presence."""
    now = int(time.time())
    friends = []
    for row in connection.execute('SELECT peer,favorite FROM friendships WHERE owner=? LIMIT 100', (owner,)):
        presence = connection.execute("SELECT status FROM social_presence WHERE user_id=? AND seen>? "
                                      "AND status IN ('Online','Away') ORDER BY seen DESC LIMIT 1",
                                      (row['peer'], now-15)).fetchone()
        unread = connection.execute('SELECT count(*) FROM direct_messages WHERE sender=? AND recipient=? '
                                    'AND read_at=0', (row['peer'], owner)).fetchone()[0]
        friends.append({'id': row['peer'], 'name': username(row['peer']), 'favorite': bool(row['favorite']),
                        'status': presence['status'] if presence else 'Offline', 'unread': unread})
    requests = [{'id': row['sender'], 'name': username(row['sender'])} for row in connection.execute(
        'SELECT sender FROM friend_requests WHERE recipient=? LIMIT 32', (owner,))]
    blocks = [{'id': row['peer'], 'name': username(row['peer'])} for row in connection.execute(
        'SELECT peer FROM social_blocks WHERE owner=? LIMIT 100', (owner,))]
    friends.sort(key=lambda item: (not item['favorite'], item['status'] == 'Offline', item['name'].lower()))
    return {'friends': friends, 'requests': requests, 'blocked': blocks}
