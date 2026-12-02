"""
app/routers/transforms.py — Data Transformation Preview & Discovery Endpoints.

Routes:
  GET  /api/v1/transforms/functions  — List built-in conversion functions
  POST /api/v1/transforms/preview    — Interactively test transformation rules/templates
"""
from fastapi import APIRouter, Depends

from app.dependencies import get_current_active_user
from app.models.user import User
from app.schemas.transform import (
    TransformFunctionInfo,
    TransformPreviewRequest,
    TransformPreviewResponse,
)
from app.services.transformer_service import TransformerService

router = APIRouter(prefix="/transforms", tags=["Data Transformation"])


@router.get(
    "/functions",
    response_model=list[TransformFunctionInfo],
    summary="List supported transformation functions",
)
async def list_transform_functions() -> list[TransformFunctionInfo]:
    """Return all built-in conversion functions available for mapping rules."""
    return TransformerService.list_supported_transforms()


@router.post(
    "/preview",
    response_model=TransformPreviewResponse,
    summary="Preview a payload transformation",
)
async def preview_transformation(
    data: TransformPreviewRequest,
    current_user: User = Depends(get_current_active_user),
) -> TransformPreviewResponse:
    """
    Test mapping rules and/or JSON templates against a sample payload without
    sending any external API request.
    """
    service = TransformerService()
    transformed = service.transform(data.payload, data.config)
    return TransformPreviewResponse(
        transformed=transformed,
        applied_rules=len(data.config.rules),
    )
