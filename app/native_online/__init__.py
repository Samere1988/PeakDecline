"""Account and invitation API for the customized ES-DE frontend; no website lobby UI."""
import os
from flask import Blueprint, request
from . import auth, cloud_saves, rooms, play_history, social, social_friends, social_messages, launcher_lobbies, social_store
from .store import initialize


def register(app):
    initialize(app)
    social_store.initialize(app)
    app.config.setdefault('NATIVE_RELAY_ENDPOINT', os.environ.get('NATIVE_RELAY_ENDPOINT', ''))
    blueprint = Blueprint('native_online', __name__, url_prefix='/api/native/v1')
    routes = [('session', auth.sign_in, ['POST']), ('session', auth.sign_out, ['DELETE']),
              ('state', rooms.state, ['GET']), ('rooms', rooms.create, ['POST']),
              ('invites', rooms.invite, ['POST']), ('invites/respond', rooms.respond, ['POST']),
              ('room', rooms.change, ['POST']),
              ('play-history', play_history.read_history, ['GET']),
              ('play-history/sync', play_history.sync_history, ['POST']),
              ('social', social.snapshot, ['GET']), ('social/presence', social.presence, ['POST']),
              ('social/friends', social_friends.change_friend, ['POST']),
              ('social/messages', social_messages.history, ['GET']),
              ('social/messages', social_messages.send, ['POST']),
              ('social/messages/read', social_messages.mark_read, ['POST']),
              ('lobby', launcher_lobbies.change_lobby, ['POST'])]
    for path, view, methods in routes:
        blueprint.add_url_rule('/' + path, view_func=view, methods=methods)

    @blueprint.before_request
    def check_request():
        if request.content_length and request.content_length > 8192:
            return auth.failure('Request is too large.', 413)
        if request.method == 'POST' and not request.is_json:
            return auth.failure('JSON is required.', 415)

    @blueprint.after_request
    def private_response(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Vary'] = 'Authorization'
        return response

    app.register_blueprint(blueprint)
    # Binary uploads, so outside the JSON-only, 8 KB request rules above.
    cloud_saves.register(app)
