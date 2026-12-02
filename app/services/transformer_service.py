"""
app/services/transformer_service.py — Declarative JSON Data Transformation Engine.

Capabilities:
• Path extraction with dot notation and array indexing (e.g. "data.items[0].price")
• Nested target construction (e.g. "customer.billing.total_usd")
• Built-in type/format converters (cents_to_dollars, iso_to_timestamp, etc.)
• Payload templates with {{path}} interpolation (type-preserving & string embedding)
• Strict validation via TransformationError on missing required fields or invalid casts
"""
import copy
import re
from datetime import datetime, timezone
from typing import Any, Callable

from app.core.exceptions import TransformationError
from app.core.logging import get_logger
from app.schemas.transform import (
    TransformConfig,
    TransformFunctionInfo,
    TransformRule,
)

logger = get_logger(__name__)

# Sentinel to distinguish "key missing" from "key present with value None"
_MISSING = object()

# Matches tokens in paths like "items[0].user.email" -> ["items", "0", "user", "email"]
_PATH_TOKEN_RE = re.compile(r"[^.\[\]]+")

# Matches exact single placeholder "{{path.to.val}}" vs embedded "Hello {{user.name}}"
_EXACT_PLACEHOLDER_RE = re.compile(r"^\{\{\s*([^{}]+?)\s*\}\}$")
_INLINE_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")


# ── Built-in Transform Functions ──────────────────────────────────────────────

def _cents_to_dollars(val: Any) -> float:
    return round(float(val) / 100.0, 2)


def _dollars_to_cents(val: Any) -> int:
    return int(round(float(val) * 100))


def _to_int(val: Any) -> int:
    return int(val)


def _to_float(val: Any) -> float:
    return float(val)


def _to_str(val: Any) -> str:
    return str(val)


def _to_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        normalized = val.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off", ""}:
            return False
        raise ValueError(f"Cannot interpret {val!r} as boolean")
    return bool(val)


def _lowercase(val: Any) -> str:
    return str(val).lower()


def _uppercase(val: Any) -> str:
    return str(val).upper()


def _strip(val: Any) -> str:
    return str(val).strip()


def _iso_to_timestamp(val: Any) -> int:
    dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _timestamp_to_iso(val: Any) -> str:
    dt = datetime.fromtimestamp(float(val), tz=timezone.utc)
    return dt.isoformat()


_TRANSFORMS: dict[str, tuple[Callable[[Any], Any], str]] = {
    "cents_to_dollars": (_cents_to_dollars, "Convert integer cents (2000) to dollars float (20.0)"),
    "dollars_to_cents": (_dollars_to_cents, "Convert dollars (20.5) to integer cents (2050)"),
    "to_int": (_to_int, "Cast value to integer"),
    "to_float": (_to_float, "Cast value to float"),
    "to_str": (_to_str, "Cast value to string"),
    "to_bool": (_to_bool, "Cast value or string ('true'/'false') to boolean"),
    "lowercase": (_lowercase, "Convert string to lowercase"),
    "uppercase": (_uppercase, "Convert string to uppercase"),
    "strip": (_strip, "Trim leading and trailing whitespace"),
    "iso_to_timestamp": (_iso_to_timestamp, "Convert ISO-8601 datetime string to Unix timestamp (seconds)"),
    "timestamp_to_iso": (_timestamp_to_iso, "Convert Unix timestamp (seconds) to ISO-8601 UTC string"),
}


class TransformerService:
    """Stateless service for declarative JSON payload transformations."""

    @staticmethod
    def list_supported_transforms() -> list[TransformFunctionInfo]:
        """Return metadata for all built-in conversion functions."""
        return [
            TransformFunctionInfo(name=name, description=desc)
            for name, (_, desc) in sorted(_TRANSFORMS.items())
        ]

    @staticmethod
    def extract_path(data: Any, path: str) -> Any:
        """
        Traverse nested dicts and lists using dot/bracket syntax.
        Returns `_MISSING` if any segment does not exist or is out of bounds.
        """
        if path in {"", "$", "."}:
            return data

        tokens = _PATH_TOKEN_RE.findall(path)
        current = data
        for token in tokens:
            if isinstance(current, dict):
                if token not in current:
                    return _MISSING
                current = current[token]
            elif isinstance(current, list):
                try:
                    idx = int(token)
                    current = current[idx]
                except (ValueError, IndexError):
                    return _MISSING
            else:
                return _MISSING
        return current

    @staticmethod
    def set_path(target: dict[str, Any], path: str, value: Any) -> None:
        """Assign *value* at a dot-separated *path*, creating intermediate dicts."""
        parts = [p for p in path.split(".") if p]
        if not parts:
            raise TransformationError(f"Invalid target path: {path!r}")

        current = target
        for part in parts[:-1]:
            if part not in current or not isinstance(current[part], dict):
                current[part] = {}
            current = current[part]
        current[parts[-1]] = value

    @staticmethod
    def apply_transform_fn(value: Any, fn_name: str) -> Any:
        """Apply a named built-in conversion function to *value*."""
        entry = _TRANSFORMS.get(fn_name)
        if not entry:
            raise TransformationError(
                f"Unknown transform function '{fn_name}'. "
                f"Supported: {', '.join(sorted(_TRANSFORMS))}"
            )
        fn, _ = entry
        try:
            return fn(value)
        except Exception as exc:
            raise TransformationError(
                f"Transform '{fn_name}' failed on value {value!r}: {exc}"
            ) from exc

    def apply_rules(
        self,
        payload: dict[str, Any] | list[Any],
        rules: list[TransformRule],
        include_unmapped: bool = False,
    ) -> dict[str, Any]:
        """Map fields from *payload* into a new dict according to *rules*."""
        if include_unmapped and isinstance(payload, dict):
            output: dict[str, Any] = copy.deepcopy(payload)
        else:
            output = {}

        for rule in rules:
            raw_val = self.extract_path(payload, rule.source)

            if raw_val is _MISSING or raw_val is None:
                if rule.default is not None:
                    final_val = copy.deepcopy(rule.default)
                elif rule.required:
                    raise TransformationError(
                        f"Required source field '{rule.source}' is missing or null."
                    )
                else:
                    # Skip optional missing fields unless explicitly defaulted
                    continue
            else:
                final_val = (
                    self.apply_transform_fn(raw_val, rule.transform)
                    if rule.transform
                    else copy.deepcopy(raw_val)
                )

            self.set_path(output, rule.target, final_val)

        return output

    def render_template(self, template: Any, context: Any) -> Any:
        """
        Recursively render {{path}} placeholders in a JSON template.

        • Exact string match `"{{user.age}}"` preserves native JSON type (e.g. int/dict/list).
        • Embedded match `"Hello {{user.name}}"` interpolates as string.
        """
        if isinstance(template, dict):
            return {k: self.render_template(v, context) for k, v in template.items()}
        if isinstance(template, list):
            return [self.render_template(item, context) for item in template]
        if isinstance(template, str):
            exact_match = _EXACT_PLACEHOLDER_RE.match(template)
            if exact_match:
                path = exact_match.group(1)
                val = self.extract_path(context, path)
                return None if val is _MISSING else copy.deepcopy(val)

            def _replace_inline(match: re.Match[str]) -> str:
                path = match.group(1)
                val = self.extract_path(context, path)
                return "" if val is _MISSING or val is None else str(val)

            return _INLINE_PLACEHOLDER_RE.sub(_replace_inline, template)
        return template

    def transform(self, payload: Any, config: TransformConfig) -> Any:
        """
        Execute a full TransformConfig (rules and/or template) against *payload*.

        If both `rules` and `template` are supplied:
          1. `rules` run first to produce mapped values.
          2. `template` renders using a merged context (original payload + mapped output),
             giving templates access to both raw fields and converted fields.
        """
        if not isinstance(payload, (dict, list)):
            raise TransformationError(
                "Payload must be a JSON object or array to apply transformations."
            )

        result: Any = payload
        if config.rules:
            result = self.apply_rules(
                payload=payload,
                rules=config.rules,
                include_unmapped=config.include_unmapped,
            )

        if config.template is not None:
            if isinstance(payload, dict) and isinstance(result, dict) and config.rules:
                render_context = {**payload, **result}
            else:
                render_context = result
            result = self.render_template(config.template, render_context)

        return result
