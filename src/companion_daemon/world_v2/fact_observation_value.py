"""Exact value selection for the installed observation-substring Fact producer.

This verifies bytes chosen by a model, without searching for a value, judging a
predicate or treating the enclosing Observation as an accepted Fact value.
"""
from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import Field, model_validator

from .schema_core import FrozenModel


import base64
import re
import zlib

OBSERVATION_EXACT_VALUE_PREFIX = 'value:observation:'
OBSERVATION_SUMMARY_VALUE_PREFIX = 'value:observation-summary:'
OBSERVATION_SUMMARY_ZLIB_PREFIX = 'value:observation-summary-z:'
MAX_OBSERVATION_VALUE_REF_LENGTH = 512
MAX_OBSERVATION_VALUE_CODEPOINTS = 256
_BASE64URL_RE = re.compile(r'^[A-Za-z0-9_-]+={0,2}$')


def is_observation_summary_value_ref(value_ref: str) -> bool:
    return isinstance(value_ref, str) and value_ref.startswith(
        (OBSERVATION_SUMMARY_VALUE_PREFIX, OBSERVATION_SUMMARY_ZLIB_PREFIX)
    )


def encode_observation_summary_value_ref(value: str) -> str:
    """Encode a concise source-grounded Fact summary into a bounded value_ref."""
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_OBSERVATION_VALUE_CODEPOINTS:
        raise ValueError('Observation Fact summary value must be 1..256 codepoints')
    raw = value.encode('utf-8')
    encoded = base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')
    plain = OBSERVATION_SUMMARY_VALUE_PREFIX + encoded
    if len(plain) <= MAX_OBSERVATION_VALUE_REF_LENGTH:
        return plain
    compressed_raw = zlib.compress(raw, level=9)
    compressed = (
        OBSERVATION_SUMMARY_ZLIB_PREFIX
        + base64.urlsafe_b64encode(compressed_raw).decode('ascii').rstrip('=')
    )
    if len(compressed) <= MAX_OBSERVATION_VALUE_REF_LENGTH:
        return compressed
    raise ValueError('Observation Fact summary value exceeds 512-character value_ref budget')


def decode_observation_summary_value_ref(*, value_ref: str, expected_hash: str) -> str:
    """Decode and hash-verify an observation summary value_ref."""
    if not isinstance(value_ref, str) or len(value_ref) > MAX_OBSERVATION_VALUE_REF_LENGTH:
        raise ValueError('Fact value binding summary reference exceeds length bound')
    if value_ref.startswith(OBSERVATION_SUMMARY_VALUE_PREFIX):
        token = value_ref[len(OBSERVATION_SUMMARY_VALUE_PREFIX):]
        compressed = False
    elif value_ref.startswith(OBSERVATION_SUMMARY_ZLIB_PREFIX):
        token = value_ref[len(OBSERVATION_SUMMARY_ZLIB_PREFIX):]
        compressed = True
    else:
        raise ValueError('Fact value binding is not an observation summary reference')
    if not token or not _BASE64URL_RE.fullmatch(token):
        raise ValueError('Fact observation summary reference has invalid encoding')
    padded = token + '=' * (-len(token) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode('ascii'))
    except Exception as exc:
        raise ValueError('Fact observation summary reference could not decode base64') from exc
    if compressed:
        try:
            decompressor = zlib.decompressobj()
            raw = decompressor.decompress(raw, 1025)
            if decompressor.unconsumed_tail or not decompressor.eof:
                raise ValueError('Fact observation summary exceeds compressed payload bound')
        except Exception as exc:
            raise ValueError('Fact observation summary reference could not decompress') from exc
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError('Fact observation summary is not valid UTF-8') from exc
    if not 1 <= len(text) <= MAX_OBSERVATION_VALUE_CODEPOINTS:
        raise ValueError('Fact observation summary is outside 1..256 codepoints')
    if hashlib.sha256(text.encode('utf-8')).hexdigest() != expected_hash:
        raise ValueError('Fact observation summary hash does not match accepted value_hash')
    return text


class FactObservationValueBinding(FrozenModel):
    contract: Literal['fact-observation-value-binding.1'] = 'fact-observation-value-binding.1'
    value_ref: str
    value_hash: str = Field(pattern=r'^[0-9a-f]{64}$')

    @model_validator(mode='after')
    def reference_matches_hash(self):
        if len(self.value_ref) > MAX_OBSERVATION_VALUE_REF_LENGTH:
            raise ValueError('Fact value binding exceeds maximum reference length')
        if self.value_ref == OBSERVATION_EXACT_VALUE_PREFIX + self.value_hash:
            return self
        if is_observation_summary_value_ref(self.value_ref):
            decode_observation_summary_value_ref(
                value_ref=self.value_ref,
                expected_hash=self.value_hash,
            )
            return self
        raise ValueError('Fact value binding is not the installed observation value reference')

    @classmethod
    def from_fact_values(cls, values):
        if values.assertion_binding.source_kind != 'observed_message':
            return None
        if values.value_ref == OBSERVATION_EXACT_VALUE_PREFIX + values.value_hash:
            return cls(value_ref=values.value_ref, value_hash=values.value_hash)
        if is_observation_summary_value_ref(values.value_ref):
            try:
                return cls(value_ref=values.value_ref, value_hash=values.value_hash)
            except ValueError:
                return None
        return None

    def select(self, *, source_excerpt: str, quoted_value: str) -> str:
        checked = type(self).model_validate_json(self.model_dump_json())
        if (
            not isinstance(source_excerpt, str)
            or not source_excerpt
            or not isinstance(quoted_value, str)
            or not 1 <= len(quoted_value) <= MAX_OBSERVATION_VALUE_CODEPOINTS
            or hashlib.sha256(quoted_value.encode('utf-8')).hexdigest() != checked.value_hash
        ):
            raise ValueError('selected quote is not the exact accepted Fact value')
        if is_observation_summary_value_ref(checked.value_ref):
            summary = decode_observation_summary_value_ref(
                value_ref=checked.value_ref,
                expected_hash=checked.value_hash,
            )
            if quoted_value != summary:
                raise ValueError('selected quote is not the exact accepted Fact value')
            return quoted_value
        if quoted_value not in source_excerpt:
            raise ValueError('selected quote is not the exact accepted Fact value')
        return quoted_value
