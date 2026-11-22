import base64
import hashlib
import json
import zlib
from .visible_review_protocols import CONTENT_FIELD_PROTOCOLS, GROUNDED_REVIEW_PROTOCOLS
_COMPRESSED_PROTOCOLS = CONTENT_FIELD_PROTOCOLS | frozenset(GROUNDED_REVIEW_PROTOCOLS.values())
STORAGE_CONTRACT = "visible-source-runtime-evidence.deflate.1"
MAX_STORED_BYTES = 1_048_576
COMPRESS_ABOVE_BYTES = 131_072
MAX_DECODED_BYTES = 4_194_304
def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
def _object(raw):
    value = json.loads(raw)
    if not isinstance(value, dict) or _canonical(value) != raw:
        raise ValueError("review evidence storage requires canonical object bytes")
    return value
def _supports_compression(value) -> bool:
    if value.get("contract") not in {
        "visible-source-runtime-evidence.3",
        "visible-source-text-observation-evidence.1",
    }:
        return False
    req = value.get("requirement_json")
    if not isinstance(req, str):
        return False
    try:
        return json.loads(req).get("review_protocol") in _COMPRESSED_PROTOCOLS
    except ValueError:
        return False
def _require_new_protocol(value):
    if not _supports_compression(value):
        raise ValueError("compressed review evidence requires its explicit pinned protocol")
def store_review_evidence(raw: str) -> str:
    data = raw.encode("utf-8")
    if len(data) > MAX_DECODED_BYTES:
        raise ValueError("decoded review evidence exceeds aggregate bound")
    value = _object(raw)
    if len(data) <= MAX_STORED_BYTES:
        if len(data) <= COMPRESS_ABOVE_BYTES or not _supports_compression(value):
            return raw
        compressed = _canonical({
            "contract": STORAGE_CONTRACT, "decoded_bytes": len(data),
            "decoded_sha256": hashlib.sha256(data).hexdigest(),
            "data_base64": base64.b64encode(zlib.compress(data, level=1)).decode("ascii"),
        })
        return compressed if len(compressed.encode()) < len(data) else raw
    _require_new_protocol(value)
    stored = _canonical({
        "contract": STORAGE_CONTRACT, "decoded_bytes": len(data),
        "decoded_sha256": hashlib.sha256(data).hexdigest(),
        "data_base64": base64.b64encode(zlib.compress(data)).decode("ascii"),
    })
    if len(stored.encode()) > MAX_STORED_BYTES:
        raise ValueError("stored review evidence exceeds carrier bound")
    return stored
def read_review_evidence(raw: str) -> dict:
    if not isinstance(raw, str) or len(raw.encode()) > MAX_STORED_BYTES:
        raise ValueError("visible review evidence is missing or oversized")
    value = _object(raw)
    if value.get("contract") != STORAGE_CONTRACT:
        return value
    if set(value) != {"contract", "decoded_bytes", "decoded_sha256", "data_base64"}:
        raise ValueError("compressed review evidence storage fields differ")
    size = value["decoded_bytes"]
    if type(size) is not int or not 1 <= size <= MAX_DECODED_BYTES:
        raise ValueError("compressed review evidence decoded size is invalid")
    if not isinstance(value["data_base64"], str):
        raise ValueError("compressed review evidence body is invalid")
    try:
        compressed = base64.b64decode(value["data_base64"], validate=True)
        stream = zlib.decompressobj()
        data = stream.decompress(compressed, size + 1)
    except (ValueError, zlib.error) as exc:
        raise ValueError("compressed review evidence stream is invalid") from exc
    if (len(data) != size or not stream.eof or stream.unused_data or stream.unconsumed_tail
        or hashlib.sha256(data).hexdigest() != value["decoded_sha256"]):
        raise ValueError("compressed review evidence size, stream or digest differs")
    decoded = _object(data.decode("utf-8"))
    _require_new_protocol(decoded)
    return decoded
