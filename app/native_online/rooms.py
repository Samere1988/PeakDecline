"""Private, account-addressed invitations and a four-seat room lifecycle."""
import ipaddress
import re
import secrets
import time
from flask import current_app, g, jsonify
from sqlalchemy import func
from ..models import User
from .auth import authenticated, body, failure
from .store import transaction

ROOM_SECONDS = 15 * 60


def own_room(connection):
    return connection.execute('SELECT r.* FROM rooms r JOIN members m ON m.room=r.id '
                              'WHERE m.user_id=? AND m.session=?',
                              (g.native_user.id, g.native_session)).fetchone()


def occupied(connection):
    """Report this session's own membership, releasing one held by another sign-in.

    Rooms are controlled only by the session that joined them, but an account has one seat
    row. Without the release, a second machine could neither see, leave nor replace a room
    left behind by an earlier sign-in that is still valid.
    """
    member = connection.execute('SELECT m.room, m.session, r.host FROM members m JOIN rooms r '
                                'ON r.id=m.room WHERE m.user_id=?', (g.native_user.id,)).fetchone()
    if member is None:
        return False
    if member['session'] == g.native_session:
        return True
    if member['host'] == g.native_user.id:
        connection.execute('DELETE FROM rooms WHERE id=?', (member['room'],))
    else:
        connection.execute('DELETE FROM members WHERE user_id=?', (g.native_user.id,))
        reset(connection, member['room'])
    return False


def member_list(connection, room):
    return connection.execute('SELECT * FROM members WHERE room=? ORDER BY position', (room,)).fetchall()


def seats(data):
    value = data.get('seats')
    return value if type(value) is int and 1 <= value <= 4 else 0


def profile(user_id):
    user = User.query.filter_by(id=user_id).first()
    return user.username if user else 'Unavailable account'


def room_state(connection, room):
    if room is None:
        return None
    members = member_list(connection, room['id'])
    result = dict(id=room['id'], host=room['host'], build=room['build'], phase=room['phase'],
                  members=[dict(user_id=m['user_id'], username=profile(m['user_id']),
                                seats=m['seats'], ready=bool(m['ready'])) for m in members])
    if room['phase'] == 'playing':
        start = 0
        for member in members:
            if member['user_id'] == g.native_user.id:
                result['launch'] = dict(code=room['race'], endpoint=current_app.config['NATIVE_RELAY_ENDPOINT'],
                                        slot=start, local_players=member['seats'],
                                        players=sum(m['seats'] for m in members), build=room['build'])
            start += member['seats']
    return result


@authenticated
def state():
    with transaction() as connection:
        room = own_room(connection)
        if room and room['host'] == g.native_user.id:
            connection.execute('UPDATE rooms SET expires=? WHERE id=?', (int(time.time()) + ROOM_SECONDS, room['id']))
        invites = connection.execute('SELECT i.*, r.build FROM invites i JOIN rooms r ON r.id=i.room '
                                     "WHERE recipient=? AND r.phase='lobby' ORDER BY i.expires LIMIT 32",
                                     (g.native_user.id,)).fetchall()
        return jsonify(profile=dict(id=g.native_user.id, username=g.native_user.username),
                       room=room_state(connection, room),
                       invites=[dict(id=i['id'], sender=profile(i['sender']), build=i['build']) for i in invites])


@authenticated
def create():
    data = body()
    build, count = data.get('build'), seats(data)
    if not count or not isinstance(build, str) or not re.fullmatch('[a-f0-9]{64}', build):
        return failure('Choose 1–4 local players and install a valid Mario Kart build.', 400)
    endpoint = current_app.config.get('NATIVE_RELAY_ENDPOINT', '')
    try:
        address, port = endpoint.rsplit(':', 1)
        ipaddress.ip_address(address.strip('[]'))
        if not 1 <= int(port) <= 65535:
            raise ValueError()
    except ValueError:
        return failure('Online racing is not configured on this server yet.', 503)
    with transaction() as connection:
        if occupied(connection):
            return failure('Leave your current room first.', 409)
        room = secrets.token_hex(16)
        connection.execute("INSERT INTO rooms(id, host, build, phase, expires) VALUES (?, ?, ?, 'lobby', ?)",
                           (room, g.native_user.id, build, int(time.time()) + ROOM_SECONDS))
        connection.execute('INSERT INTO members VALUES (?, ?, ?, 0, 0, ?)',
                           (g.native_user.id, room, count, g.native_session))
    return jsonify(ok=True)


@authenticated
def invite():
    username = body().get('username')
    if not isinstance(username, str) or not username.strip() or len(username) > 64:
        return failure('Enter a PeakDecline username.', 400)
    recipient = User.query.filter(func.lower(User.username) == username.strip().lower()).first()
    if not recipient or not recipient.is_active or recipient.id == g.native_user.id:
        return failure('That player cannot be invited.', 400)
    with transaction() as connection:
        room = own_room(connection)
        if not room or room['host'] != g.native_user.id or room['phase'] != 'lobby':
            return failure('Only the host can invite players from the lobby.', 409)
        if sum(m['seats'] for m in member_list(connection, room['id'])) >= 4:
            return failure('All four seats are occupied.', 409)
        if connection.execute('SELECT count(*) FROM invites WHERE room=?', (room['id'],)).fetchone()[0] >= 16:
            return failure('This room already has too many pending invitations.', 429)
        connection.execute('INSERT INTO invites VALUES (?, ?, ?, ?, ?) ON CONFLICT(room, recipient) '
                           'DO UPDATE SET expires=excluded.expires',
                           (secrets.token_hex(16), room['id'], g.native_user.id, recipient.id, int(time.time()) + ROOM_SECONDS))
    return jsonify(ok=True)


@authenticated
def respond():
    data = body()
    if data.get('action') not in ('accept', 'decline') or not isinstance(data.get('id'), str):
        return failure('Invalid invitation response.', 400)
    with transaction() as connection:
        invitation = connection.execute('SELECT i.*, r.phase, r.build FROM invites i JOIN rooms r ON r.id=i.room '
                                        'WHERE i.id=? AND recipient=?', (data['id'], g.native_user.id)).fetchone()
        if not invitation or invitation['phase'] != 'lobby':
            return failure('This invitation has expired or the race has started.', 404)
        if data['action'] == 'accept':
            error = accept(connection, invitation, data)
            if error:
                return error
        connection.execute('DELETE FROM invites WHERE id=?', (data['id'],))
    return jsonify(ok=True)


def accept(connection, invitation, data):
    count = seats(data)
    if not count or data.get('build') != invitation['build']:
        return failure('Install the same Mario Kart build and choose 1–4 local players.', 409)
    if occupied(connection):
        return failure('Leave your current room first.', 409)
    members = member_list(connection, invitation['room'])
    if sum(m['seats'] for m in members) + count > 4:
        return failure('There are not enough free seats for your local players.', 409)
    connection.execute('INSERT INTO members VALUES (?, ?, ?, 0, ?, ?)',
                       (g.native_user.id, invitation['room'], count, max(m['position'] for m in members) + 1, g.native_session))
    connection.execute('UPDATE members SET ready=0 WHERE room=?', (invitation['room'],))
    return None


@authenticated
def change():
    data = body()
    with transaction() as connection:
        room = own_room(connection)
        if not room:
            return failure('You are no longer in this room.', 404)
        action = data.get('action')
        if action == 'leave':
            leave(connection, room)
        elif action == 'ready' and room['phase'] == 'lobby' and type(data.get('ready')) is bool:
            connection.execute('UPDATE members SET ready=? WHERE user_id=?', (data['ready'], g.native_user.id))
        elif action == 'start' and room['phase'] == 'lobby' and room['host'] == g.native_user.id:
            members = member_list(connection, room['id'])
            if sum(m['seats'] for m in members) < 2 or not all(m['ready'] for m in members):
                return failure('At least two racers and every machine must be ready.', 409)
            connection.execute("UPDATE rooms SET phase='playing', race=?, expires=? WHERE id=?",
                               (secrets.token_hex(16), int(time.time()) + ROOM_SECONDS, room['id']))
        elif action == 'finish' and room['race'] and data.get('code') == room['race']:
            if room['phase'] == 'playing':
                reset(connection, room['id'])
        else:
            return failure('That action is not available in this room.', 409)
    return jsonify(ok=True)


def reset(connection, room):
    connection.execute("UPDATE rooms SET phase='lobby' WHERE id=?", (room,))
    connection.execute('UPDATE members SET ready=0 WHERE room=?', (room,))


def leave(connection, room):
    if room['host'] == g.native_user.id:
        connection.execute('DELETE FROM rooms WHERE id=?', (room['id'],))
    else:
        connection.execute('DELETE FROM members WHERE user_id=?', (g.native_user.id,))
        reset(connection, room['id'])
