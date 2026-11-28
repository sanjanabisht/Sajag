import pytest

from app import create_app, db


@pytest.fixture()
def app():
    app = create_app({
        "SQLALCHEMY_DATABASE_URI": "sqlite://",  # in-memory, no MySQL needed for tests
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SECRET_KEY": "test-key",
    })
    with app.app_context():
        db.create_all()
        yield app


@pytest.fixture()
def client(app):
    return app.test_client()
