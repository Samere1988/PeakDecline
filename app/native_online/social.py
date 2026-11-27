"""Launcher social snapshots and account-scoped presence heartbeats."""
import time
from flask import g, jsonify
from .auth import authenticated, body, failure
from .social_friends import friends_state
from .launcher_lobbies import lobby_state
from .social_store import transaction


@authenticated
def snapshot():
    now, owner = int(time.time()), g.native_user.id
    with transaction() as connection:
        connection.execute("INSERT INTO social_presence VALUES (?,?,'Online',?) ON CONFLICT(session) "
                           'DO UPDATE SET seen=excluded.seen', (g.native_session, owner, now))
        connection.execute('UPDATE launcher_members SET seen=? WHERE user_id=? AND session=?',
                           (now, owner, g.native_session))
        presence = connection.execute('SELECT status FROM social_presence WHERE session=?',
                                      (g.native_session,)).fetchone()['status']
        result = friends_state(connection, owner) | lobby_state(connection, owner)
    return jsonify(result | {'id': owner, 'name': g.native_user.username, 'presence': presence})


@authenticated
def presence():
    status = body().get('status')
    if status not in ('Online', 'Away', 'Invisible', 'Offline'):
        return failure('Invalid presence status.', 400)
    with transaction() as connection:
        connection.execute('INSERT INTO social_presence VALUES (?,?,?,?) ON CONFLICT(session) '
                           'DO UPDATE SET status=excluded.status,seen=excluded.seen',
                           (g.native_session, g.native_user.id, status, int(time.time())))
    return jsonify(ok=True)
