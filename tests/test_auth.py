"""Tests de l'authentification HTTP Basic."""
import pytest
from fastapi.testclient import TestClient

from app.auth import BasicAuthMiddleware
from app.main import app

CREDENTIALS = ("alice", "mot-de-passe")


@pytest.fixture
def protected():
    return TestClient(BasicAuthMiddleware(app, *CREDENTIALS))


@pytest.mark.parametrize("path", ["/semaine", "/api/media/", "/docs", "/openapi.json"])
def test_requires_credentials(protected, path):
    response = protected.get(path)
    assert response.status_code == 401
    assert response.headers["www-authenticate"].startswith("Basic")


def test_accepts_valid_credentials(protected):
    assert protected.get("/api/media/", auth=CREDENTIALS).status_code == 200


def test_rejects_wrong_password(protected):
    assert protected.get("/api/media/", auth=("alice", "faux")).status_code == 401


def test_rejects_malformed_header(protected):
    response = protected.get("/api/media/", headers={"Authorization": "Basic %%%"})
    assert response.status_code == 401


def test_health_stays_public(protected):
    assert protected.get("/api/health").status_code == 200


def test_blocks_cross_site_writes(protected):
    response = protected.post(
        "/skills", data={"nom": "Rust"}, auth=CREDENTIALS, headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert response.status_code == 403


def test_allows_same_origin_writes(protected):
    response = protected.post(
        "/skills", data={"nom": "Rust"}, auth=CREDENTIALS,
        headers={"Sec-Fetch-Site": "same-origin"}, follow_redirects=False,
    )
    assert response.status_code == 303


def test_refuses_incomplete_configuration():
    with pytest.raises(ValueError):
        BasicAuthMiddleware(app, "alice", "")
