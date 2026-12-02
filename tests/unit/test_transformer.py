"""
tests/unit/test_transformer.py — Unit & integration tests for Data Transformation.

Tests cover:
• Dot-notation & array index extraction
• Nested target construction
• Built-in conversion functions (currency, types, strings, timestamps)
• Default values & required field enforcement
• JSON template rendering (type-preserving & inline string interpolation)
• Interactive /transforms/preview and /transforms/functions endpoints
• End-to-end request + response transformation in ExecutorService
"""
import json
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.exceptions import TransformationError
from app.database import Base, get_db
from app.main import app
from app.schemas.transform import TransformConfig, TransformRule
from app.services.transformer_service import TransformerService


@pytest.fixture
async def test_db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)

    @event.listens_for(engine.sync_engine, "connect")
    def enable_sqlite_fk(dbapi_conn, record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    async with session_factory() as session:
        yield session

    await engine.dispose()


@pytest.fixture
async def client(test_db_session: AsyncSession):
    async def override_get_db():
        yield test_db_session

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


async def get_auth_headers(client: AsyncClient, email: str = "tx_user@example.com") -> dict[str, str]:
    await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "SecurePassword123!"},
    )
    login_res = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "SecurePassword123!"},
    )
    token = login_res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


class TestTransformerRules:
    def test_nested_extraction_and_mapping(self):
        service = TransformerService()
        payload = {
            "id": "ch_123",
            "amount": 2550,
            "customer": {"profile": {"email": "  ALICE@Example.COM "}},
            "items": [{"sku": "sku-1"}, {"sku": "sku-2"}],
        }
        config = TransformConfig(
            rules=[
                TransformRule(source="id", target="payment.charge_id"),
                TransformRule(source="amount", target="payment.amount_usd", transform="cents_to_dollars"),
                TransformRule(source="customer.profile.email", target="customer.email", transform="strip"),
                TransformRule(source="items[1].sku", target="primary_sku", transform="uppercase"),
            ]
        )
        result = service.transform(payload, config)
        assert result == {
            "payment": {"charge_id": "ch_123", "amount_usd": 25.5},
            "customer": {"email": "ALICE@Example.COM"},
            "primary_sku": "SKU-2",
        }

    def test_conversion_functions(self):
        service = TransformerService()
        payload = {
            "usd": 19.99,
            "count_str": "42",
            "ratio_str": "3.14",
            "flag": "yes",
            "iso": "2026-01-01T00:00:00Z",
            "ts": 1767225600,
        }
        config = TransformConfig(
            rules=[
                TransformRule(source="usd", target="cents", transform="dollars_to_cents"),
                TransformRule(source="count_str", target="count", transform="to_int"),
                TransformRule(source="ratio_str", target="ratio", transform="to_float"),
                TransformRule(source="flag", target="active", transform="to_bool"),
                TransformRule(source="iso", target="unix", transform="iso_to_timestamp"),
                TransformRule(source="ts", target="iso_out", transform="timestamp_to_iso"),
            ]
        )
        result = service.transform(payload, config)
        assert result["cents"] == 1999
        assert result["count"] == 42
        assert result["ratio"] == 3.14
        assert result["active"] is True
        assert result["unix"] == 1767225600
        assert result["iso_out"].startswith("2026-01-01T00:00:00")

    def test_defaults_and_required_fields(self):
        service = TransformerService()
        config = TransformConfig(
            rules=[
                TransformRule(source="missing_opt", target="currency", default="USD"),
                TransformRule(source="must_exist", target="id", required=True),
            ]
        )
        with pytest.raises(TransformationError, match="must_exist"):
            service.transform({"other": 1}, config)

        ok = service.transform({"must_exist": "abc"}, config)
        assert ok == {"currency": "USD", "id": "abc"}

    def test_unknown_transform_raises(self):
        service = TransformerService()
        config = TransformConfig(
            rules=[TransformRule(source="a", target="b", transform="nonexistent_fn")]
        )
        with pytest.raises(TransformationError, match="Unknown transform"):
            service.transform({"a": 1}, config)

    def test_include_unmapped_fields(self):
        service = TransformerService()
        payload = {"keep_me": "hello", "amount": 500}
        config = TransformConfig(
            include_unmapped=True,
            rules=[TransformRule(source="amount", target="amount_usd", transform="cents_to_dollars")],
        )
        result = service.transform(payload, config)
        assert result["keep_me"] == "hello"
        assert result["amount"] == 500
        assert result["amount_usd"] == 5.0


class TestTemplateRendering:
    def test_template_type_preservation_and_inline_interpolation(self):
        service = TransformerService()
        payload = {
            "user": {"login": "octocat", "id": 583231},
            "repos": [{"name": "hello-world"}],
        }
        config = TransformConfig(
            template={
                "username": "{{user.login}}",
                "external_id": "{{user.id}}",
                "summary": "GitHub user {{user.login}} owns {{repos[0].name}}",
                "missing": "{{does.not.exist}}",
            }
        )
        result = service.transform(payload, config)
        assert result == {
            "username": "octocat",
            "external_id": 583231,  # native int preserved
            "summary": "GitHub user octocat owns hello-world",
            "missing": None,
        }

    def test_combined_rules_and_template(self):
        service = TransformerService()
        payload = {"price_cents": 4950, "buyer": {"email": "  Bob@Corp.io "}}
        config = TransformConfig(
            rules=[
                TransformRule(source="price_cents", target="price_usd", transform="cents_to_dollars"),
                TransformRule(source="buyer.email", target="clean_email", transform="strip"),
            ],
            template={
                "invoice": {
                    "email": "{{clean_email}}",
                    "total": "{{price_usd}}",
                    "label": "Charged ${{price_usd}}",
                }
            },
        )
        result = service.transform(payload, config)
        assert result == {
            "invoice": {
                "email": "Bob@Corp.io",
                "total": 49.5,
                "label": "Charged $49.5",
            }
        }


class TestTransformEndpointsAndExecution:
    async def test_transform_functions_and_preview_api(self, client: AsyncClient):
        headers = await get_auth_headers(client, "preview@example.com")

        fn_res = await client.get("/api/v1/transforms/functions")
        assert fn_res.status_code == 200
        fn_names = [f["name"] for f in fn_res.json()]
        assert "cents_to_dollars" in fn_names
        assert "iso_to_timestamp" in fn_names

        preview_res = await client.post(
            "/api/v1/transforms/preview",
            json={
                "payload": {"amount": 1500, "email": "USER@Test.COM"},
                "config": {
                    "rules": [
                        {"source": "amount", "target": "usd", "transform": "cents_to_dollars"},
                        {"source": "email", "target": "email", "transform": "lowercase"},
                    ]
                },
            },
            headers=headers,
        )
        assert preview_res.status_code == 200
        data = preview_res.json()
        assert data["applied_rules"] == 2
        assert data["transformed"] == {"usd": 15.0, "email": "user@test.com"}

    async def test_executor_request_and_response_transforms(
        self, client: AsyncClient, respx_mock
    ):
        headers = await get_auth_headers(client, "exec_tx@example.com")

        # Create active Stripe integration
        int_res = await client.post(
            "/api/v1/integrations",
            json={
                "service_name": "stripe",
                "auth_type": "api_key",
                "api_key": "sk_test_tx_123",
            },
            headers=headers,
        )
        int_id = int_res.json()["id"]

        # Mock Stripe charge endpoint
        route = respx_mock.post("https://api.stripe.com/v1/charges").respond(
            200,
            json={
                "id": "ch_999",
                "amount": 2500,
                "currency": "usd",
                "billing_details": {"email": "alice@corp.com"},
            },
        )

        # Execute with both request_transform (USD -> cents) and response_transform (cents -> USD)
        exec_res = await client.post(
            "/api/v1/requests",
            json={
                "integration_id": int_id,
                "method": "POST",
                "path": "/v1/charges",
                "body": {"total_usd": 25.0, "customer_email": "alice@corp.com"},
                "request_transform": {
                    "rules": [
                        {"source": "total_usd", "target": "amount", "transform": "dollars_to_cents"},
                        {"source": "customer_email", "target": "receipt_email"},
                    ]
                },
                "response_transform": {
                    "rules": [
                        {"source": "id", "target": "charge_id"},
                        {"source": "amount", "target": "amount_usd", "transform": "cents_to_dollars"},
                        {"source": "billing_details.email", "target": "email"},
                    ]
                },
            },
            headers=headers,
        )
        assert exec_res.status_code == 200

        # Verify outbound body sent to Stripe was reshaped into cents
        sent_body = json.loads(route.calls.last.request.content.decode())
        assert sent_body == {"amount": 2500, "receipt_email": "alice@corp.com"}

        # Verify response returned to caller was normalized
        res_data = exec_res.json()
        assert res_data["transformed"] is True
        assert res_data["body"] == {
            "charge_id": "ch_999",
            "amount_usd": 25.0,
            "email": "alice@corp.com",
        }
        assert res_data["raw_body"]["amount"] == 2500
