"""
app/routers/integrations.py — Integration Management Endpoints.

Routes:
  GET    /api/v1/integrations/services  — List supported external services & requirements
  GET    /api/v1/integrations           — List all integrations owned by current user
  POST   /api/v1/integrations           — Create a new integration
  GET    /api/v1/integrations/{id}      — Get details of a specific integration
  PATCH  /api/v1/integrations/{id}      — Update integration configuration or display name
  DELETE /api/v1/integrations/{id}      — Delete an integration
  POST   /api/v1/integrations/{id}/test — Test connectivity using configured credentials
"""
from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.connectors.registry import list_connectors
from app.database import get_db
from app.dependencies import get_current_active_user
from app.models.user import User
from app.schemas.integration import (
    ConnectionTestResult,
    IntegrationCreate,
    IntegrationResponse,
    IntegrationUpdate,
    ServiceMetadataResponse,
)
from app.services.integration_service import IntegrationService
from app.services.oauth_service import OAuthService

router = APIRouter(prefix="/integrations", tags=["Integrations"])


@router.get(
    "/services",
    response_model=list[ServiceMetadataResponse],
    summary="List supported service connectors",
)
async def list_services() -> list[ServiceMetadataResponse]:
    """Retrieve all available third-party services and supported auth schemes."""
    connectors = list_connectors()
    return [
        ServiceMetadataResponse(
            service_name=c.service_name,
            display_name=c.display_name,
            description=c.description,
            default_base_url=c.default_base_url,
            supported_auth_types=c.supported_auth_types,
            docs_url=c.docs_url,
        )
        for c in connectors
    ]


@router.get(
    "",
    response_model=list[IntegrationResponse],
    summary="List user integrations",
)
async def list_integrations(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> list[IntegrationResponse]:
    """List all integrations configured by the authenticated user."""
    service = IntegrationService(db)
    return await service.list_user_integrations(current_user.id)


@router.post(
    "",
    response_model=IntegrationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new integration",
)
async def create_integration(
    data: IntegrationCreate,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> IntegrationResponse:
    """Create a new integration. For API key services, supply api_key for instant setup."""
    service = IntegrationService(db)
    return await service.create_integration(current_user.id, data)


@router.get(
    "/{integration_id}",
    response_model=IntegrationResponse,
    summary="Get integration details",
)
async def get_integration(
    integration_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> IntegrationResponse:
    """Retrieve details for a specific integration."""
    service = IntegrationService(db)
    integration = await service.get_user_integration(current_user.id, integration_id)
    return service.to_response(integration)


@router.patch(
    "/{integration_id}",
    response_model=IntegrationResponse,
    summary="Update integration",
)
async def update_integration(
    integration_id: str,
    data: IntegrationUpdate,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> IntegrationResponse:
    """Update display name or configuration parameters for an integration."""
    service = IntegrationService(db)
    return await service.update_integration(current_user.id, integration_id, data)


@router.delete(
    "/{integration_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete integration",
)
async def delete_integration(
    integration_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Delete an integration and all associated credentials, requests, and events."""
    service = IntegrationService(db)
    await service.delete_integration(current_user.id, integration_id)


@router.post(
    "/{integration_id}/test",
    response_model=ConnectionTestResult,
    summary="Test integration connectivity",
)
async def test_connection(
    integration_id: str,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> ConnectionTestResult:
    """Send a verification probe to the external service to test authentication."""
    service = IntegrationService(db)
    return await service.test_connection(current_user.id, integration_id)


# ── OAuth 2.0 Flow ────────────────────────────────────────────────────────────

@router.get(
    "/{integration_id}/oauth/authorize",
    summary="Initiate OAuth 2.0 authorization",
)
async def oauth_authorize(
    integration_id: str,
    scope: str | None = None,
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """Generate third-party consent URL with CSRF state protection."""
    oauth_service = OAuthService(db)
    auth_url = await oauth_service.start_authorization_flow(
        user_id=current_user.id,
        integration_id=integration_id,
        custom_scope=scope,
    )
    return {"authorization_url": auth_url}


@router.get(
    "/oauth/callback",
    summary="Handle OAuth 2.0 provider callback",
)
async def oauth_callback(
    code: str,
    state: str,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """
    Receive authorization code and state from provider, complete token exchange,
    and activate the integration.
    """
    oauth_service = OAuthService(db)
    integration = await oauth_service.process_callback(code=code, state=state)
    return {
        "status": "connected",
        "integration_id": integration.id,
        "service_name": integration.service_name,
        "display_name": integration.display_name or integration.service_name,
    }
