"""Tests des protections qui restent sans mot de passe."""


def test_blocks_cross_site_writes(client):
    response = client.post("/skills", data={"nom": "Rust"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403


def test_allows_same_origin_writes(client):
    response = client.post(
        "/skills", data={"nom": "Rust"}, headers={"Sec-Fetch-Site": "same-origin"}, follow_redirects=False,
    )
    assert response.status_code == 303


def test_refuses_unknown_host(client):
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 400
