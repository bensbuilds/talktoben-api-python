"""Health and profile endpoints, including audience overlays."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_health(client: TestClient):
    """GET /health reports ok."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert response.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"


def test_profile_default_and_audience(client: TestClient):
    """The default profile has no audience; ?for= applies the overlay."""
    default = client.get("/api/profile")
    assert default.status_code == 200
    body = default.json()
    assert body["displayName"] == "Ben"
    assert "audience" not in body

    overlay = client.get("/api/profile", params={"for": "example"})
    assert overlay.status_code == 200
    tailored = overlay.json()
    assert tailored["headline"] == "Tailored headline"
    assert tailored["summary"] == "Tailored summary"
    assert tailored["openingMessage"] == "Hello for Example Co"
    assert tailored["starters"] == ["Why Example Co?"]
    assert tailored["audience"] == {
        "id": "example",
        "label": "Example recruiter",
        "company": "Example Co",
    }


def test_profile_unknown_audience_falls_back_to_default(client: TestClient):
    """An unknown audience id returns the base profile."""
    response = client.get("/api/profile", params={"for": "nobody"})
    assert response.status_code == 200
    assert response.json()["headline"] == "Engineer"
    assert "audience" not in response.json()


def test_profile_does_not_mutate_cached_bundle(client: TestClient):
    """Applying an overlay must not leak into later default requests."""
    client.get("/api/profile", params={"for": "example"})
    assert client.get("/api/profile").json()["headline"] == "Engineer"


def test_profile_blank_audience_is_default(client: TestClient):
    """A blank ?for= is treated as no audience."""
    response = client.get("/api/profile", params={"for": ""})
    assert response.json()["headline"] == "Engineer"
