"""
app/services/integration_service.py — Integration Management Service.

Handles lifecycle, multi-tenant access control, configuration persistence,
and connectivity testing for third-party integrations.
"""
import json

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.connectors.registry import get_connector
from app.core.exceptions import (
    IntegrationNotFoundError,
    ValidationError,
)
from app.core.logging import get_logger
from app.core.security import encrypt_secret
from app.models.integration import (
    Integration,
    IntegrationStatus,
)
from app.schemas.integration import (
    ConnectionTestResult,
    IntegrationCreate,
    IntegrationResponse,
    IntegrationUpdate,
)
from app.services.credential_service import CredentialService

logger = get_logger(__name__)


class IntegrationService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.credential_service = CredentialService(db)

    @staticmethod
    def to_response(item: Integration, has_credential: bool | None = None) -> IntegrationResponse:
        """Convert an Integration ORM model into a safe API response."""
        return IntegrationResponse(
            id=item.id,
            user_id=item.user_id,
            service_name=item.service_name,
            display_name=item.display_name,
            auth_type=item.auth_type,
            status=item.status,
            config=json.loads(item.config) if item.config else {},
            has_credential=(item.credential is not None) if has_credential is None else has_credential,
            has_webhook_secret=item.webhook_secret is not None,
            created_at=item.created_at,
            updated_at=item.updated_at,
        )

    async def list_user_integrations(self, user_id: str) -> list[IntegrationResponse]:
        """List all integrations configured by the user."""
        stmt = (
            select(Integration)
            .where(Integration.user_id == user_id)
            .options(selectinload(Integration.credential))
            .order_by(Integration.created_at.desc())
        )
        result = await self.db.execute(stmt)
        integrations = result.scalars().all()
        return [self.to_response(item) for item in integrations]

    async def create_integration(
        self, user_id: str, data: IntegrationCreate
    ) -> IntegrationResponse:
        """
        Create a new integration for a verified connector.
        Optionally encrypts and attaches an initial API key and/or webhook secret.
        """
        connector = get_connector(data.service_name)

        if data.auth_type not in connector.supported_auth_types:
            raise ValidationError(
                f"Auth type '{data.auth_type.value}' is not supported by '{connector.display_name}'. "
                f"Supported: {[t.value for t in connector.supported_auth_types]}"
            )

        config_json = json.dumps(data.config or {})
        initial_status = IntegrationStatus.ACTIVE if data.api_key else IntegrationStatus.PENDING
        encrypted_wh_secret = encrypt_secret(data.webhook_secret) if data.webhook_secret else None

        integration = Integration(
            user_id=user_id,
            service_name=connector.service_name,
            display_name=data.display_name or connector.display_name,
            auth_type=data.auth_type,
            status=initial_status,
            config=config_json,
            webhook_secret=encrypted_wh_secret,
        )
        self.db.add(integration)
        await self.db.commit()
        await self.db.refresh(integration)

        has_credential = False
        if data.api_key:
            await self.credential_service.save_credential(
                integration_id=integration.id,
                secret_data={"api_key": data.api_key},
            )
            has_credential = True

        logger.info(
            "integration_created",
            user_id=user_id,
            integration_id=integration.id,
            service=connector.service_name,
        )

        return self.to_response(integration, has_credential=has_credential)

    async def get_user_integration(
        self, user_id: str, integration_id: str
    ) -> Integration:
        """Fetch an integration ensuring tenant boundary isolation."""
        stmt = (
            select(Integration)
            .where(Integration.id == integration_id, Integration.user_id == user_id)
            .options(selectinload(Integration.credential))
        )
        result = await self.db.execute(stmt)
        integration = result.scalar_one_or_none()

        if not integration:
            raise IntegrationNotFoundError(
                f"Integration '{integration_id}' not found for current user."
            )
        return integration

    async def update_integration(
        self, user_id: str, integration_id: str, data: IntegrationUpdate
    ) -> IntegrationResponse:
        """Update integration metadata or configuration."""
        integration = await self.get_user_integration(user_id, integration_id)

        if data.display_name is not None:
            integration.display_name = data.display_name
        if data.config is not None:
            integration.config = json.dumps(data.config)
        if data.status is not None:
            integration.status = data.status
        if data.webhook_secret is not None:
            integration.webhook_secret = encrypt_secret(data.webhook_secret)

        await self.db.commit()
        await self.db.refresh(integration)

        logger.info("integration_updated", integration_id=integration_id)
        return self.to_response(integration)

    async def delete_integration(self, user_id: str, integration_id: str) -> None:
        """Delete an integration and all associated records (cascading)."""
        integration = await self.get_user_integration(user_id, integration_id)
        await self.db.delete(integration)
        await self.db.commit()
        logger.info("integration_deleted", integration_id=integration_id, user_id=user_id)

    async def test_connection(
        self, user_id: str, integration_id: str
    ) -> ConnectionTestResult:
        """
        Verify live credentials with the external service.
        Updates status to ACTIVE on success or ERROR on failure.
        """
        integration = await self.get_user_integration(user_id, integration_id)
        connector = get_connector(integration.service_name)
        credentials = await self.credential_service.get_decrypted_credential(integration.id)

        config_dict = json.loads(integration.config) if integration.config else {}
        base_url = config_dict.get("base_url")

        async with httpx.AsyncClient(timeout=10.0) as client:
            is_valid, msg = await connector.test_connection(client, base_url, credentials)

        new_status = IntegrationStatus.ACTIVE if is_valid else IntegrationStatus.ERROR
        integration.status = new_status
        await self.db.commit()

        logger.info(
            "connection_tested",
            integration_id=integration.id,
            success=is_valid,
            status=new_status.value,
        )

        return ConnectionTestResult(
            success=is_valid,
            message=msg,
            status=new_status,
        )
