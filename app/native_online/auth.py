"""Native bearer sessions use the same users and password revocation as the website."""
import hashlib
import hmac
import secrets
import time
from functools import wraps
from flask import g, jsonify, request
from sqlalchemy import func, or_
from werkzeug.security import check_password_hash, generate_password_hash
from ..models import User, db
from ..session_security import password_version
from .store import transaction

SESSION_SECONDS = 30 * 24 * 60 * 60
DUMMY_HASH = generate_password_hash('not-an-account-password')


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def failure(message, status):
    return jsonify(error=message), status


def body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def limited(connection, key, limit):
    now = int(time.time())
    connection.execute('INSERT INTO attempts VALUES (?, 1, ?) ON CONFLICT(key) '
                       'DO UPDATE SET count=count+1', (key, now + 900))
    return connection.execute('SELECT count FROM attempts WHERE key=?', (key,)).fetchone()[0] > limit


def sign_in():
    data = body()
    login, password = data.get('login'), data.get('password')
    if not isinstance(login, str) or not isinstance(password, str):
        return failure('Enter your PeakDecline username or email and password.', 400)
    login = login.strip().lower()
    if not login or len(login) > 120 or not password or len(password) > 1024:
        return failure('Sign-in failed. Check your details.', 401)
    with transaction() as connection:
        # Trust only the server's client address, never a caller-supplied forwarding header.
        blocked_ip = limited(connection, 'ip:' + digest(request.remote_addr or 'unknown'), 60)
        blocked_user = limited(connection, 'login:' + digest(login), 10)
    if blocked_ip or blocked_user:
        return failure('Too many sign-in attempts. Try again in 15 minutes.', 429)
    users = User.query.filter(or_(func.lower(User.email) == login,
                                 func.lower(User.username) == login)).limit(2).all()
    user = users[0] if len(users) == 1 else None
    valid = user.check_password(password) if user else check_password_hash(DUMMY_HASH, password)
    if not valid or user is None or not user.is_active:
        return failure('Sign-in failed. Check your details.', 401)
    token = secrets.token_hex(32)
    with transaction() as connection:
        connection.execute('DELETE FROM attempts WHERE key=?', ('login:' + digest(login),))
        connection.execute('INSERT INTO sessions VALUES (?, ?, ?, ?)',
                           (digest(token), user.id, password_version(user), int(time.time()) + SESSION_SECONDS))
    return jsonify(token=token, expires_in=SESSION_SECONDS,
                   profile={'id': user.id, 'username': user.username})


def authenticate_token(token):
    """Validate a native account session for APIs with a separate package credential."""
    if not isinstance(token, str) or len(token) != 64:
        return failure('Sign in to PeakDecline.', 401)
    with transaction() as connection:
        record = connection.execute('SELECT * FROM sessions WHERE digest=?', (digest(token),)).fetchone()
    user = db.session.get(User, record['user_id']) if record else None
    if not user or not user.is_active or not hmac.compare_digest(record['version'], password_version(user)):
        with transaction() as connection:
            connection.execute('DELETE FROM sessions WHERE digest=?', (digest(token),))
        return failure('Your session expired. Sign in again.', 401)
    with transaction() as connection:
        changed = connection.execute('UPDATE sessions SET expires=? WHERE digest=?',
                                     (int(time.time()) + SESSION_SECONDS, digest(token))).rowcount
    if changed != 1:
        return failure('Your session expired. Sign in again.', 401)
    g.native_user, g.native_session = user, digest(token)
    return None


def authenticated(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        header = request.headers.get('Authorization', '')
        token = header.removeprefix('Bearer ') if header.startswith('Bearer ') else ''
        error = authenticate_token(token)
        return error if error is not None else function(*args, **kwargs)
    return wrapped


@authenticated
def sign_out():
    with transaction() as connection:
        connection.execute('DELETE FROM rooms WHERE host=? AND id IN '
                           '(SELECT room FROM members WHERE session=?)', (g.native_user.id, g.native_session))
        member = connection.execute('SELECT room FROM members WHERE session=?', (g.native_session,)).fetchone()
        if member:
            connection.execute("UPDATE rooms SET phase='lobby', race='' WHERE id=?", (member['room'],))
            connection.execute('UPDATE members SET ready=0 WHERE room=?', (member['room'],))
        connection.execute('DELETE FROM members WHERE session=?', (g.native_session,))
        connection.execute('DELETE FROM sessions WHERE digest=?', (g.native_session,))
    return jsonify(ok=True)
