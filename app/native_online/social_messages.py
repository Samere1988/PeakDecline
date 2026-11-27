"""Bounded friends-only direct messaging, idempotent sends and explicit read receipts."""
import re
import time
from flask import g, jsonify, request
from .auth import authenticated, body, failure, limited
from .social_store import blocked, transaction, valid_identifier


def allowed(connection, owner, peer):
    return valid_identifier(peer) and connection.execute(
        'SELECT 1 FROM friendships WHERE owner=? AND peer=?', (owner, peer)).fetchone() and not blocked(connection, owner, peer)


@authenticated
def history():
    owner, peer = g.native_user.id, request.args.get('peer', '')
    before = request.args.get('before', str(2**63-1))
    if not before.isascii() or not before.isdigit() or len(before) > 19 or int(before) > 2**63-1:
        return failure('Invalid message cursor.', 400)
    with transaction() as connection:
        if not allowed(connection, owner, peer):
            return failure('Conversation unavailable.', 404)
        rows = connection.execute('SELECT id,sender,body,created FROM direct_messages WHERE '
                                  '((sender=? AND recipient=?) OR (sender=? AND recipient=?)) AND id<? '
                                  'ORDER BY id DESC LIMIT 20', (owner, peer, peer, owner, int(before))).fetchall()
    return jsonify(messages=[dict(row) for row in reversed(rows)])


@authenticated
def send():
    data, owner = body(), g.native_user.id
    peer, text, nonce = data.get('peer'), data.get('text'), data.get('nonce')
    try:
        encoded = text.encode('utf-8') if isinstance(text, str) else b''
    except UnicodeError:
        return failure('Invalid message encoding.', 400)
    if (not isinstance(text, str) or not text.strip() or len(encoded) > 1024
            or any(ord(letter) < 32 and letter != '\n' for letter in text)
            or not isinstance(nonce, str) or not re.fullmatch('[a-f0-9]{32}', nonce)):
        return failure('Message must contain 1–1024 bytes and a valid request identifier.', 400)
    with transaction() as connection:
        if not allowed(connection, owner, peer):
            return failure('Conversation unavailable.', 404)
        if limited(connection, 'messages:' + owner, 300):
            return failure('Message limit reached. Retry later.', 429)
        previous = connection.execute('SELECT id,recipient,body FROM direct_messages WHERE sender=? AND nonce=?',
                                      (owner, nonce)).fetchone()
        if previous and (previous['recipient'] != peer or previous['body'] != text):
            return failure('Message identifier already used.', 409)
        if previous:
            return jsonify(id=previous['id'])
        cursor = connection.execute('INSERT INTO direct_messages(sender,recipient,body,created,nonce) '
                                    'VALUES (?,?,?,?,?)', (owner, peer, text, int(time.time()), nonce))
        return jsonify(id=cursor.lastrowid)


@authenticated
def mark_read():
    data, owner = body(), g.native_user.id
    peer, through = data.get('peer'), data.get('through')
    if type(through) is not int or not 0 < through < 2**63:
        return failure('Invalid read cursor.', 400)
    with transaction() as connection:
        if not allowed(connection, owner, peer):
            return failure('Conversation unavailable.', 404)
        connection.execute('UPDATE direct_messages SET read_at=? WHERE sender=? AND recipient=? AND id<=?',
                           (int(time.time()), peer, owner, through))
    return jsonify(ok=True)
