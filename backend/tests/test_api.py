import asyncio

import httpx

from app.main import app


def make_request(path: str) -> httpx.Response:
    async def send_request():
        transport = httpx.ASGITransport(app=app)

        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test"
        ) as client:
            return await client.get(path)

    return asyncio.run(send_request())


def test_root_endpoint():
    response = make_request("/")

    assert response.status_code == 200

    data = response.json()
    assert data["application"] == "Database Insight AI"
    assert data["environment"] == "local"
    assert data["status"] == "running"


def test_health_endpoint():
    response = make_request("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "service": "Database Insight AI"
    }


def test_readiness_endpoint():
    response = make_request("/api/v1/health/ready")

    assert response.status_code == 200

    data = response.json()
    assert data["status"] == "ready"
    assert data["environment"] == "local"
    assert data["version"] == "0.1.0"


def test_openapi_documentation():
    response = make_request("/openapi.json")

    assert response.status_code == 200

    data = response.json()
    assert data["info"]["title"] == "Database Insight AI"
    assert "/api/v1/health" in data["paths"]
    assert "/api/v1/health/ready" in data["paths"]
    assert "/api/v1/queries" in data["paths"]
    assert "/api/v1/data-sources" in data["paths"]
    assert "/api/v1/data-sources/{data_source_id}/schema" in data["paths"]
