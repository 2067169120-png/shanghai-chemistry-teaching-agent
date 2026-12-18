"""Compatibility at the boundaries which share the JSON representation."""

import hashlib
import json

import pytest

from integrations.deeptutor_shchem_v1 import intake_batches_v2 as batches
from integrations.deeptutor_shchem_v1.json_codec import (
    canonical_digest, canonical_json_bytes, strict_json_loads,
)


@pytest.mark.parametrize("raw", [
    b'\xff', b'{"a":1,"a":2}', '{"rows":[{"a":0,"\\u0061":1}]}',
    b'{"n":NaN}', "[Infinity]", "-Infinity", '{"n":1e999}', "-1e400",
    "[" * 5000 + "]" * 5000,
])
def test_invalid_records_rejected_without_losing_batch_error_contract(raw):
    with pytest.raises(ValueError):
        strict_json_loads(raw)
    with pytest.raises(batches.IntakeBatchV2Error) as error:
        batches.strict_json_loads(raw)
    assert error.value.code == "provider_output_invalid_json"


def test_unchanged_canonical_bytes_and_identity():
    value = {"稿": ["原题", 0, True, None], "a": {"k": "🔬", "r": 12.5}}
    expected = '{"a":{"k":"🔬","r":12.5},"稿":["原题",0,true,null]}'.encode()
    assert canonical_json_bytes(value) == expected == batches.canonical_json_bytes(value)
    assert canonical_digest(value) == hashlib.sha256(expected).hexdigest()
    assert strict_json_loads(expected) == strict_json_loads(json.dumps(value)) == value
    with pytest.raises(batches.IntakeBatchV2Error) as error:
        batches.canonical_json_bytes({"bad": float("nan")})
    assert error.value.code == "canonical_json_invalid"
