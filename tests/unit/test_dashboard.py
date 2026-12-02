"""
tests/unit/test_dashboard.py — Verify Dashboard HTML and static asset serving.
"""
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


class TestDashboardServing:
    async def test_root_redirects_to_dashboard(self, client: AsyncClient):
        res = await client.get("/", follow_redirects=False)
        assert res.status_code in (302, 307)
        assert res.headers["location"] == "/dashboard"

    async def test_dashboard_html_served(self, client: AsyncClient):
        res = await client.get("/dashboard")
        assert res.status_code == 200
        assert "text/html" in res.headers["content-type"]
        html = res.text
        assert "IntegrationHub" in html
        assert "Connected Services" in html
        assert "Failed Requests" in html
        assert "Webhook History" in html
        assert "/dashboard/static/app.js" in html

    async def test_dashboard_static_assets_served(self, client: AsyncClient):
        css_res = await client.get("/dashboard/static/styles.css")
        assert css_res.status_code == 200
        assert "text/css" in css_res.headers["content-type"]

        js_res = await client.get("/dashboard/static/app.js")
        assert js_res.status_code == 200
        assert "javascript" in js_res.headers["content-type"]
        assert "/api/v1" in js_res.text
