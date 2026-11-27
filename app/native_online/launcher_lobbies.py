"""Private eight-account launcher lobbies; no gameplay or engine launch controls."""
import secrets
import time
from flask import g, jsonify
from .auth import authenticated, body, failure, limited
from .social_friends import recipient, username
from .social_store import blocked, transaction, valid_identifier


def membership(connection, user):
    return connection.execute('SELECT m.*,l.host FROM launcher_members m JOIN launcher_lobbies l '
                              'ON l.id=m.lobby WHERE m.user_id=?', (user,)).fetchone()


def lobby_state(connection, owner):
    """Only members can obtain a lobby roster; invite recipients see the sender."""
    now, member = int(time.time()), membership(connection, owner)
    lobby = None
    if member:
        members = [{'id': row['user_id'], 'name': username(row['user_id']),
                    'status': 'Connected' if row['seen'] > now-15 else 'Reconnecting'}
                   for row in connection.execute('SELECT * FROM launcher_members WHERE lobby=? ORDER BY joined,user_id',
                                                  (member['lobby'],))]
        pending = []
        if owner == member['host']:
            pending = [{'id': row['id'], 'name': username(row['recipient'])} for row in connection.execute(
                'SELECT * FROM launcher_invites WHERE lobby=? LIMIT 32', (member['lobby'],))]
        lobby = {'id': member['lobby'], 'host': member['host'], 'members': members, 'pending': pending}
    invitations = [{'id': row['id'], 'sender': username(row['sender']), 'expires': row['expires']}
                   for row in connection.execute('SELECT * FROM launcher_invites WHERE recipient=? LIMIT 32', (owner,))]
    return {'lobby': lobby, 'invites': invitations}


def create(connection, owner):
    if membership(connection, owner):
        return failure('Leave the current lobby first.', 409)
    identifier, now = secrets.token_hex(16), int(time.time())
    connection.execute('INSERT INTO launcher_lobbies VALUES (?,?)', (identifier, owner))
    connection.execute('INSERT INTO launcher_members VALUES (?,?,?,?,?)',
                       (owner, identifier, g.native_session, now, now))
    return None


def invite(connection, owner, data):
    member, peer = membership(connection, owner), recipient(data)
    if not member or owner != member['host']:
        return failure('Only the lobby host can invite users.', 403)
    if not peer or peer.id == owner or blocked(connection, owner, peer.id):
        return failure('Account unavailable.', 404)
    if membership(connection, peer.id):
        return failure('Account is already in a lobby.', 409)
    count = connection.execute('SELECT count(*) FROM launcher_invites WHERE lobby=? OR recipient=?',
                               (member['lobby'], peer.id)).fetchone()[0]
    if count >= 32:
        return failure('Invitation limit reached.', 409)
    connection.execute('INSERT INTO launcher_invites VALUES (?,?,?,?,?) '
                       'ON CONFLICT(lobby,recipient) DO UPDATE SET expires=excluded.expires',
                       (secrets.token_hex(16), member['lobby'], owner, peer.id, int(time.time())+600))
    return None


def respond(connection, owner, data):
    identifier = data.get('id')
    if not valid_identifier(identifier) or len(identifier) != 32:
        return failure('Invalid invitation.', 400)
    invitation = connection.execute('SELECT * FROM launcher_invites WHERE id=? AND recipient=?',
                                     (identifier, owner)).fetchone()
    if not invitation:
        return failure('Invitation expired or unavailable.', 404)
    if data['action'] == 'accept':
        if blocked(connection, owner, invitation['sender']) or membership(connection, owner):
            return failure('Leave the current lobby before accepting an invitation.', 409)
        members = connection.execute('SELECT user_id FROM launcher_members WHERE lobby=?',
                                      (invitation['lobby'],)).fetchall()
        if len(members) >= 8 or any(blocked(connection, owner, row['user_id']) for row in members):
            return failure('Lobby full or unavailable.', 409)
        now = int(time.time())
        connection.execute('INSERT INTO launcher_members VALUES (?,?,?,?,?)',
                           (owner, invitation['lobby'], g.native_session, now, now))
    connection.execute('DELETE FROM launcher_invites WHERE id=?', (identifier,))
    return None


def manage(connection, owner, data):
    member = membership(connection, owner)
    if not member:
        return failure('Lobby unavailable.', 404)
    action = data['action']
    if action == 'leave':
        if member['host'] == owner:
            connection.execute('DELETE FROM launcher_lobbies WHERE id=?', (member['lobby'],))
        else:
            connection.execute('DELETE FROM launcher_members WHERE user_id=?', (owner,))
        return None
    if member['host'] != owner:
        return failure('Only the lobby host can perform this action.', 403)
    if action == 'close':
        connection.execute('DELETE FROM launcher_lobbies WHERE id=?', (member['lobby'],))
    elif action == 'remove' and valid_identifier(data.get('peer')) and data['peer'] != owner:
        connection.execute('DELETE FROM launcher_members WHERE user_id=? AND lobby=?',
                           (data['peer'], member['lobby']))
    elif action == 'cancel' and valid_identifier(data.get('id')):
        connection.execute('DELETE FROM launcher_invites WHERE id=? AND lobby=?',
                           (data['id'], member['lobby']))
    else:
        return failure('Invalid lobby operation.', 400)
    return None


@authenticated
def change_lobby():
    data, owner = body(), g.native_user.id
    action = data.get('action')
    if action not in ('create', 'invite', 'accept', 'decline', 'leave', 'close', 'remove', 'cancel'):
        return failure('Invalid lobby operation.', 400)
    with transaction() as connection:
        if limited(connection, 'lobbies:' + owner, 300):
            return failure('Lobby operation limit reached.', 429)
        if action == 'create':
            error = create(connection, owner)
        elif action == 'invite':
            error = invite(connection, owner, data)
        elif action in ('accept', 'decline'):
            error = respond(connection, owner, data)
        else:
            error = manage(connection, owner, data)
        if error is not None:
            return error
    return jsonify(ok=True)
