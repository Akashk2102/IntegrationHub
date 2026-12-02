"""
app/schemas/transform.py — Pydantic schemas for declarative data transformation.

Concepts taught:
• Bidirectional Mapping: Reshape internal requests into provider-specific JSON,
  and normalize heterogeneous provider responses into a unified internal schema.
• Declarative Rules vs Templates:
    - Rules map `source` path → `target` path with optional type conversion & defaults.
    - Templates define an exact output structure containing `{{path}}` placeholders.
"""
from typing import Any

from pydantic import BaseModel, Field


class TransformRule(BaseModel):
    """Single field mapping rule from source JSON path to target JSON path."""

    source: str = Field(
        ...,
        description="Dot/index path into source payload, e.g. 'user.email' or 'items[0].amount'",
    )
    target: str = Field(
        ...,
        description="Dot-separated destination path in output object, e.g. 'customer.email'",
    )
    transform: str | None = Field(
        None,
        description="Optional built-in transform function name (e.g. 'cents_to_dollars', 'lowercase')",
    )
    default: Any = Field(
        None,
        description="Fallback value used if source path is missing or null",
    )
    required: bool = Field(
        False,
        description="If true, raises TransformationError when source is missing and no default is set",
    )


class TransformConfig(BaseModel):
    """Configuration for transforming a request or response JSON payload."""

    rules: list[TransformRule] = Field(
        default_factory=list,
        description="Ordered list of field mapping rules",
    )
    template: dict[str, Any] | list[Any] | None = Field(
        None,
        description="Optional JSON template with {{path}} placeholders",
    )
    include_unmapped: bool = Field(
        False,
        description="Preserve original top-level fields not overridden by rules",
    )


class TransformPreviewRequest(BaseModel):
    """Interactive payload to test transformation rules before saving or executing."""

    payload: dict[str, Any] | list[Any] = Field(
        ..., description="Sample input JSON payload"
    )
    config: TransformConfig = Field(
        ..., description="Transformation rules and/or template to apply"
    )


class TransformPreviewResponse(BaseModel):
    """Result of previewing a transformation configuration."""

    transformed: Any
    applied_rules: int


class TransformFunctionInfo(BaseModel):
    """Metadata describing a supported built-in transformation function."""

    name: str
    description: str
