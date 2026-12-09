"""Where the app's database comes from: DATABASE_URL, Postgres built from its parts (what docker compose uses), or SQLite."""
import re

import pytest
from conftest import FAKE_PASSWORD, ROOT
from sqlalchemy.engine import make_url

from app.config import load_settings

PARTS = ("DATABASE_URL", "POSTGRES_HOST", "POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB", "POSTGRES_PORT")


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in PARTS:
        monkeypatch.delenv(name, raising=False)


def test_without_any_setting_the_app_uses_a_local_sqlite_file():
    assert load_settings().database_url.startswith("sqlite:///")


def test_database_url_still_wins_and_is_given_the_right_driver(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://someone@db.internal/ledger")
    monkeypatch.setenv("POSTGRES_HOST", "ignored")
    assert load_settings().database_url == "postgresql+psycopg2://someone@db.internal/ledger"


def test_postgres_is_built_from_its_parts(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "db")
    monkeypatch.setenv("POSTGRES_PASSWORD", FAKE_PASSWORD)
    url = make_url(load_settings().database_url)
    assert (url.drivername, url.host, url.port, url.username, url.database) == ("postgresql+psycopg2", "db", 5432, "handoff", "handoff")
    assert url.password == FAKE_PASSWORD


def test_parts_can_be_overridden(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "db.internal")
    monkeypatch.setenv("POSTGRES_PASSWORD", FAKE_PASSWORD)
    monkeypatch.setenv("POSTGRES_USER", "ledger_app")
    monkeypatch.setenv("POSTGRES_DB", "ledger")
    monkeypatch.setenv("POSTGRES_PORT", "6543")
    url = make_url(load_settings().database_url)
    assert (url.host, url.port, url.username, url.database) == ("db.internal", 6543, "ledger_app", "ledger")


def test_a_password_with_awkward_characters_survives_the_round_trip(monkeypatch):
    """Written into a URL by hand, '@', ':' or '/' in a password would break it; the builder escapes them."""
    awkward = FAKE_PASSWORD + "@:/#? %"
    monkeypatch.setenv("POSTGRES_HOST", "db")
    monkeypatch.setenv("POSTGRES_PASSWORD", awkward)
    built = load_settings().database_url
    assert make_url(built).password == awkward and make_url(built).host == "db"


def test_a_database_host_without_a_password_is_refused_with_a_clear_message(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "db")
    with pytest.raises(ValueError, match="POSTGRES_PASSWORD"):
        load_settings()


def test_an_empty_database_url_counts_as_not_set(monkeypatch):
    """docker compose sets DATABASE_URL to nothing to beat the image's SQLite default, so the Postgres parts must apply."""
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("POSTGRES_HOST", "db")
    monkeypatch.setenv("POSTGRES_PASSWORD", FAKE_PASSWORD)
    assert load_settings().database_url.startswith("postgresql+psycopg2://")


def test_compose_overrides_the_sqlite_default_built_into_the_image():
    """Without this the compose stack silently runs on SQLite while looking healthy: the image sets DATABASE_URL."""
    assert "ENV DATABASE_URL=sqlite" in (ROOT / "Dockerfile").read_text()
    app_service = (ROOT / "docker-compose.yml").read_text().split("\n  app:")[1]
    assert re.search(r'^\s+DATABASE_URL: ""', app_service, re.M)
    assert "POSTGRES_HOST: db" in app_service
