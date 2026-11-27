"""Loopback-only, disposable API fixture for the native ES-DE integration tests."""
import argparse
import tempfile
from flask import Flask
from app import db
from app.models import User
from app.native_online import register


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=18764)
    parser.add_argument('--relay', default='127.0.0.1:18765')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='esde-api-test-') as directory:
        app = Flask(__name__, instance_path=directory)
        app.config.update(SQLALCHEMY_DATABASE_URI='sqlite://',
                          SQLALCHEMY_BINDS={'channels_db': 'sqlite://'}, NATIVE_RELAY_ENDPOINT=args.relay)
        db.init_app(app)
        register(app)
        with app.app_context():
            db.create_all()
            for name in ('alice', 'bob', 'carol', 'dan'):
                user = User(id=name, username=name, email=name+'@example.test', is_active=True)
                user.set_password('fixture-password')
                db.session.add(user)
            db.session.commit()
        app.run(host='127.0.0.1', port=args.port, use_reloader=False, threaded=True)


if __name__ == '__main__':
    main()
