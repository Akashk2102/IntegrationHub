"""
app/services/webhook_service.py — Webhook Ingestion, Signature Verification & Deduplication.

Pipeline:
  1. Resolve integration & verify service slug matches
  2. Validate JSON payload (raw bytes are preserved for HMAC calculation)
  3. Verify provider HMAC signature if integration has a webhook_secret configured
  4. Extract external_event_id and event_type via connector
  5. Idempotency check (Redis fast-path + DB fallback) so duplicate deliveries return 200
  6. Persist WebhookEvent immediately (RECEIVED)
  7. Route & process event (optionally applying configured webhook_transform) -> PROCESSED / FAILED
"""
import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.connectors.registry import get_connector
from app.core.exceptions import (
    IntegrationNotFoundError,
    NotFoundError,
    ValidationError,
    WebhookSignatureError,
)
from app.core.logging import get_logger
from app.core.redis_client import get_redis
from app.core.security import decrypt_secret
from app.models.integration import Integration
from app.models.webhook_event import EventStatus, WebhookEvent
from app.schemas.transform import TransformConfig
from app.schemas.webhook import (
    WebhookEventDetail,
    WebhookEventSummary,
    WebhookIngestResponse,
)
from app.services.transformer_service import TransformerService

logger = get_logger(__name__)
settings = get_settings()

# In-memory deduplication fallback when Redis is not initialized (e.g. unit tests)
_MEMORY_DEDUP_CACHE: set[str] = set()


class WebhookService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.transformer = TransformerService()

    async def _is_duplicate(self, integration_id: str, external_event_id: str | None) -> WebhookEvent | None:
        """
        Check whether an event with `external_event_id` has already been recorded
        for this integration (Redis fast-path + DB check).
        """
        if not external_event_id:
            return None

        cache_key = f"webhook_dedup:{integration_id}:{external_event_id}"
        try:
            r = get_redis()
            if await r.get(cache_key):
                stmt = select(WebhookEvent).where(
                    WebhookEvent.integration_id == integration_id,
                    WebhookEvent.external_event_id == external_event_id,
                )
                res = await self.db.execute(stmt)
                existing = res.scalar_one_or_none()
                if existing:
                    return existing
        except Exception:
            pass

        stmt = select(WebhookEvent).where(
            WebhookEvent.integration_id == integration_id,
            WebhookEvent.external_event_id == external_event_id,
        )
        res = await self.db.execute(stmt)
        existing = res.scalar_one_or_none()
        if existing:
            return existing

        if cache_key in _MEMORY_DEDUP_CACHE:
            # Should normally be caught by DB query above unless DB was wiped
            return None
        return None

    async def _mark_seen(self, integration_id: str, external_event_id: str | None) -> None:
        if not external_event_id:
            return
        cache_key = f"webhook_dedup:{integration_id}:{external_event_id}"
        _MEMORY_DEDUP_CACHE.add(cache_key)
        try:
            r = get_redis()
            await r.setex(cache_key, settings.IDEMPOTENCY_KEY_TTL_SECONDS, "1")
        except Exception:
            pass

    async def ingest_webhook(
        self,
        service_name: str,
        integration_id: str,
        raw_body: bytes,
        headers: dict[str, str],
    ) -> WebhookIngestResponse:
        """
        Verify, deduplicate, persist, and process an incoming webhook event.
        """
        service_slug = service_name.lower()
        connector = get_connector(service_slug)

        # 1. Lookup integration
        integration = await self.db.get(Integration, integration_id)
        if not integration or integration.service_name != service_slug:
            raise IntegrationNotFoundError(
                f"Integration '{integration_id}' for service '{service_slug}' not found."
            )

        # 2. Verify HMAC signature BEFORE parsing/trusting payload
        signature_verified = False
        if integration.webhook_secret:
            secret = decrypt_secret(integration.webhook_secret)
            if not connector.verify_webhook_signature(raw_body, headers, secret):
                logger.warning(
                    "webhook_signature_invalid",
                    integration_id=integration.id,
                    service=service_slug,
                )
                raise WebhookSignatureError("Webhook HMAC signature verification failed.")
            signature_verified = True

        # 3. Parse JSON payload
        try:
            payload_text = raw_body.decode("utf-8")
            payload = json.loads(payload_text)
        except Exception as exc:
            raise ValidationError(f"Webhook payload must be valid JSON: {exc}") from exc

        if not isinstance(payload, dict):
            raise ValidationError("Webhook JSON payload must be an object.")

        # 4. Extract provider metadata
        external_event_id, event_type = connector.extract_webhook_metadata(payload, headers)

        # 5. Idempotency / deduplication check
        existing_event = await self._is_duplicate(integration.id, external_event_id)
        if existing_event:
            logger.info(
                "webhook_duplicate_skipped",
                integration_id=integration.id,
                event_id=existing_event.id,
                external_event_id=external_event_id,
            )
            return WebhookIngestResponse(
                status="duplicate",
                event_id=existing_event.id,
                integration_id=integration.id,
                service_name=service_slug,
                external_event_id=external_event_id,
                event_type=existing_event.event_type,
                signature_verified=signature_verified,
                duplicate=True,
                message="Event already processed (idempotent duplicate).",
            )

        # Redact signature/authorization headers if needed? Keep webhook headers safe
        safe_headers = {
            k: ("[REDACTED]" if k.lower() == "authorization" else v)
            for k, v in headers.items()
        }

        # 6. Persist raw event immediately
        event = WebhookEvent(
            integration_id=integration.id,
            service_name=service_slug,
            external_event_id=external_event_id,
            event_type=event_type,
            raw_payload=payload_text,
            headers=json.dumps(safe_headers),
            signature_verified=signature_verified,
            status=EventStatus.RECEIVED,
        )
        self.db.add(event)
        await self.db.commit()
        await self.db.refresh(event)

        # 7. Process event (apply optional configured webhook_transform)
        event.status = EventStatus.PROCESSING
        try:
            config_dict = json.loads(integration.config) if integration.config else {}
            if config_dict.get("webhook_transform"):
                tx_cfg = TransformConfig.model_validate(config_dict["webhook_transform"])
                self.transformer.transform(payload, tx_cfg)

            event.status = EventStatus.PROCESSED
            await self.db.commit()
            await self._mark_seen(integration.id, external_event_id)

            logger.info(
                "webhook_event_processed",
                event_id=event.id,
                integration_id=integration.id,
                service=service_slug,
                event_type=event_type,
                signature_verified=signature_verified,
            )
            return WebhookIngestResponse(
                status="processed",
                event_id=event.id,
                integration_id=integration.id,
                service_name=service_slug,
                external_event_id=external_event_id,
                event_type=event_type,
                signature_verified=signature_verified,
                duplicate=False,
                message="Webhook received and processed successfully.",
            )
        except Exception as exc:
            event.status = EventStatus.FAILED
            event.error_message = str(exc)
            await self.db.commit()
            logger.error(
                "webhook_event_failed",
                event_id=event.id,
                integration_id=integration.id,
                error=str(exc),
            )
            return WebhookIngestResponse(
                status="failed",
                event_id=event.id,
                integration_id=integration.id,
                service_name=service_slug,
                external_event_id=external_event_id,
                event_type=event_type,
                signature_verified=signature_verified,
                duplicate=False,
                message=f"Webhook stored but processing failed: {exc}",
            )

    async def list_events(
        self,
        user_id: str,
        integration_id: str | None = None,
        status: EventStatus | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[WebhookEventSummary]:
        """List webhook events for integrations owned by the current user."""
        stmt = (
            select(WebhookEvent)
            .join(Integration, WebhookEvent.integration_id == Integration.id)
            .where(Integration.user_id == user_id)
            .order_by(WebhookEvent.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        if integration_id:
            stmt = stmt.where(WebhookEvent.integration_id == integration_id)
        if status:
            stmt = stmt.where(WebhookEvent.status == status)

        res = await self.db.execute(stmt)
        events = res.scalars().all()
        return [WebhookEventSummary.model_validate(e) for e in events]

    async def get_event_detail(self, user_id: str, event_id: str) -> WebhookEventDetail:
        """Get full details for a single webhook event ensuring tenant ownership."""
        stmt = (
            select(WebhookEvent)
            .join(Integration, WebhookEvent.integration_id == Integration.id)
            .where(Integration.user_id == user_id, WebhookEvent.id == event_id)
        )
        res = await self.db.execute(stmt)
        event = res.scalar_one_or_none()
        if not event:
            raise NotFoundError(f"Webhook event '{event_id}' not found.")
        return WebhookEventDetail.model_validate(event)
