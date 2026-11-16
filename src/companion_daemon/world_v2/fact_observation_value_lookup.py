from functools import lru_cache
import hashlib
from .fact_observation_value import (
    FactObservationValueBinding,
    decode_observation_summary_value_ref,
    is_observation_summary_value_ref,
)
MAX_SOURCE_CODEPOINTS = 4096
MAX_VALUE_CODEPOINTS = 256
@lru_cache(maxsize=128)
def _lookup_exact_value(source_excerpt: str, value_hash: str) -> str | None:
    characters = tuple(character.encode("utf-8") for character in source_excerpt)
    target = bytes.fromhex(value_hash)
    for start in range(len(characters)):
        running = hashlib.sha256()
        for end in range(start, min(start + MAX_VALUE_CODEPOINTS, len(characters))):
            running.update(characters[end])
            if running.digest() == target:
                return source_excerpt[start:end + 1]
    return None
def resolve_observation_fact_value(*, binding: FactObservationValueBinding, source_excerpt: str) -> str:
    if not isinstance(binding, FactObservationValueBinding):
        raise ValueError("Observation Fact lookup requires its typed value binding")
    checked = FactObservationValueBinding.model_validate_json(binding.model_dump_json(), strict=True)
    if not isinstance(source_excerpt, str) or not 1 <= len(source_excerpt) <= MAX_SOURCE_CODEPOINTS:
        raise ValueError("Observation Fact lookup source exceeds its 1..4096 codepoint bound")
    if is_observation_summary_value_ref(checked.value_ref):
        value = decode_observation_summary_value_ref(
            value_ref=checked.value_ref,
            expected_hash=checked.value_hash,
        )
    else:
        value = _lookup_exact_value(source_excerpt, checked.value_hash)
    if value is None:
        raise ValueError("exact accepted Fact value is unavailable in the bounded Observation")
    return checked.select(source_excerpt=source_excerpt, quoted_value=value)
