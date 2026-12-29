"""API tests use a separate <POSTGRES_DB>_test database, so your real rows are never touched.

To run parts of the tests at the same time, give each part its own database: TEST_DB=2 uv run pytest tests/test_jobs.py
"""

import os
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.auth import hash_password, limiter
from app.config import settings
from app.database import Base, engine, get_db
from app.main import app
from app.models import BrandProfile, Business, Post, PostStatus, PostType
from app.schemas import BrandProfileCreate


@pytest.fixture(scope="session")
def test_engine():
    name = f"{settings.postgres_db}_test{os.environ.get('TEST_DB', '')}"
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as admin:
        if not admin.scalar(text("select 1 from pg_database where datname = :name"), {"name": name}):
            admin.execute(text(f'create database "{name}"'))
    test_db = create_engine(settings.database_url.set(database=name))
    Base.metadata.drop_all(test_db)
    Base.metadata.create_all(test_db)
    yield test_db
    test_db.dispose()


@pytest.fixture
def connection(test_engine):
    """Each test runs in a transaction that is rolled back at the end."""
    with test_engine.connect() as connection:
        transaction = connection.begin()
        yield connection
        transaction.rollback()


@pytest.fixture
def db(connection):
    with Session(connection, join_transaction_mode="create_savepoint") as session:
        yield session


@pytest.fixture(autouse=True)
def no_real_ai(monkeypatch):
    """Tests never spend money, even when .env has a key."""
    monkeypatch.setattr(settings, "openai_api_key", "")
    monkeypatch.setattr(settings, "google_key", "")  # and never open your real Drive


@pytest.fixture(autouse=True)
def no_real_publishing(monkeypatch):
    """Tests never post anything, even when .env has the keys."""
    for name in ("buffer_api_key", "ig_access_token", "ig_user_id", "fb_page_access_token", "fb_page_id"):
        monkeypatch.setattr(settings, name, "")


@pytest.fixture(autouse=True)
def media_folder(monkeypatch, tmp_path):
    """Test images go to a temporary folder, never to your real media/."""
    monkeypatch.setattr(settings, "media_dir", str(tmp_path / "media"))
    return tmp_path / "media"


PASSWORD = "correct horse battery"
PASSWORD_HASH = hash_password(PASSWORD)


@pytest.fixture
def anonymous(connection, monkeypatch):
    """A visitor who hasn't logged in."""
    monkeypatch.setattr(settings, "admin_password_hash", PASSWORD_HASH)
    limiter.reset("testclient")

    def test_session():
        with Session(connection, join_transaction_mode="create_savepoint") as session:
            yield session

    app.dependency_overrides[get_db] = test_session
    yield TestClient(app, follow_redirects=False)
    app.dependency_overrides.clear()


@pytest.fixture
def client(anonymous):
    """The admin, logged in."""
    assert anonymous.post("/login", data={"password": PASSWORD}).status_code == 303
    return anonymous


@pytest.fixture
def business(db):
    business = Business(
        name="Test Dental",
        industry="dental",
        timezone="Asia/Kolkata",
        approval_mode="web",
        brand_profile=BrandProfile(**BrandProfileCreate().model_dump()),
    )
    db.add(business)
    db.commit()
    return business


@pytest.fixture
def post(db, business):
    post = Post(
        business=business,
        topic="Teeth whitening",
        type=PostType.CAROUSEL,
        scheduled_at=datetime(2099, 1, 10, 13, 0, tzinfo=UTC),
        status=PostStatus.AWAITING_APPROVAL,
    )
    db.add(post)
    db.commit()
    return post
