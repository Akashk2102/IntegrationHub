"""
app/services/credential_service.py — Secure Credential Storage & Decryption.

Core security rules:
• Plaintext credentials NEVER touch the database.
• Fernet encryption is used to store credentials at rest as ciphertext.
• Decrypted credentials exist solely in transient memory for the immediate lifecycle
  of an outbound request, and are never logged or exposed via API endpoints.
"""
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import CredentialError
from app.core.logging import get_logger
from app.core.security import decrypt_secret, encrypt_secret
from app.models.integration import Credential

logger = get_logger(__name__)


class CredentialService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def save_credential(
        self,
        integration_id: str,
        secret_data: dict[str, Any],
        token_type: str | None = None,
        scope: str | None = None,
        expires_at: str | None = None,
    ) -> Credential:
        """
        Encrypt and persist credentials for an integration (upsert).
        """
        json_blob = json.dumps(secret_data)
        ciphertext = encrypt_secret(json_blob)

        # Check for existing credential
        stmt = select(Credential).where(Credential.integration_id == integration_id)
        result = await self.db.execute(stmt)
        credential = result.scalar_one_or_none()

        if credential:
            credential.encrypted_value = ciphertext
            credential.token_type = token_type or credential.token_type
            credential.scope = scope or credential.scope
            credential.expires_at = expires_at or credential.expires_at
            logger.info("credential_updated", integration_id=integration_id)
        else:
            credential = Credential(
                integration_id=integration_id,
                encrypted_value=ciphertext,
                token_type=token_type,
                scope=scope,
                expires_at=expires_at,
            )
            self.db.add(credential)
            logger.info("credential_created", integration_id=integration_id)

        await self.db.commit()
        await self.db.refresh(credential)
        return credential

    async def get_decrypted_credential(self, integration_id: str) -> dict[str, Any]:
        """
        Fetch and decrypt the stored credential payload for an integration.
        Raises CredentialError if no credential exists or decryption fails.
        """
        stmt = select(Credential).where(Credential.integration_id == integration_id)
        result = await self.db.execute(stmt)
        credential = result.scalar_one_or_none()

        if not credential:
            raise CredentialError(f"No credential configured for integration '{integration_id}'.")

        plaintext = decrypt_secret(credential.encrypted_value)
        try:
            return json.loads(plaintext)
        except json.JSONDecodeError as exc:
            raise CredentialError(f"Corrupted credential data in storage: {exc}") from exc

    async def delete_credential(self, integration_id: str) -> None:
        """Remove credential for an integration."""
        stmt = select(Credential).where(Credential.integration_id == integration_id)
        result = await self.db.execute(stmt)
        credential = result.scalar_one_or_none()
        if credential:
            await self.db.delete(credential)
            await self.db.commit()
            logger.info("credential_deleted", integration_id=integration_id)
