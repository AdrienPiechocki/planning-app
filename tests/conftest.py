"""
Configuration des tests.

Par défaut, les tests tournent sur une base SQLite temporaire. Pour les lancer
sur PostgreSQL, définir TEST_DATABASE_URL. La base visée est VIDÉE à chaque
test : DATABASE_URL est volontairement ignorée pour ne jamais toucher à tes données.
"""
import os
import tempfile

_tmp_dir = tempfile.mkdtemp(prefix="planning-tests-")
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_tmp_dir}/test.db"
# Isole les tests du fichier .env local
os.environ["AUTH_USERNAME"] = ""
os.environ["AUTH_PASSWORD"] = ""
os.environ["NEXTCLOUD_URL"] = ""
os.environ["GITHUB_TOKEN"] = ""
os.environ["LUDODEX_SYNC"] = "false"
os.environ["OLLAMA_WRITER_MODEL"] = ""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.database import Base, engine
from app.main import app
from app.services import ai, paris_events

if engine.dialect.name == "sqlite":
    # SQLite ignore les clés étrangères par défaut, contrairement à PostgreSQL
    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    engine.dispose()  # les connexions déjà ouvertes n'ont pas le PRAGMA


@pytest.fixture(autouse=True)
def fresh_database():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


@pytest.fixture(autouse=True)
def no_ollama(monkeypatch):
    """Aucun test ne doit appeler un vrai serveur Ollama."""
    def unavailable(*_args, **_kwargs):
        raise ai.OllamaError("Ollama désactivé pendant les tests")

    monkeypatch.setattr(ai, "call_ollama", unavailable)


@pytest.fixture(autouse=True)
def no_agenda(monkeypatch):
    """Aucun test ne doit interroger le vrai agenda (les tests de l'agenda le simulent)."""
    def unavailable(*_args, **_kwargs):
        raise paris_events.httpx.ConnectError("Agenda désactivé pendant les tests")

    monkeypatch.setattr(paris_events.httpx, "get", unavailable)


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client
