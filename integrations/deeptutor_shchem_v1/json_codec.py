"""Shared JSON representation for local records, request bodies and content hashes.

Callers retain their own size limits, schema validation and domain errors.
Never include raw input, field names or local paths in validation errors.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, NoReturn


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _invalid_number(_: str) -> NoReturn:
    raise ValueError("non-finite number")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        _invalid_number(text)
    return value


def strict_json_loads(raw: bytes | str) -> Any:
    """Require UTF-8, unique keys at every level and representable numbers."""
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    try:
        return json.loads(
            text, object_pairs_hook=_unique_object,
            parse_constant=_invalid_number, parse_float=_finite_float,
        )
    except RecursionError:
        raise ValueError("JSON nesting too deep") from None


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def canonical_json_bytes(value: Any) -> bytes:
    return canonical_json(value).encode("utf-8")


def canonical_digest(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()
