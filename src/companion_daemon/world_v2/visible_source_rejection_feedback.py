from __future__ import annotations
import hashlib
import json
def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
def _excerpt_prefix(text: str) -> str:
    result = ""
    for character in text:
        if len(_json(result + character)) > 32:
            break
        result += character
    return result
def rejection_feedback(*, prepared, rejection, review) -> str:
    value = prepared.as_dict()
    rows = []
    for diagnostic in rejection.rejections:
        original = value["beat_mapping"][diagnostic.beat_index]["text"]
        span = original[diagnostic.char_start:diagnostic.char_end]
        rows.append([
            diagnostic.beat_index, diagnostic.char_start, diagnostic.char_end,
            _excerpt_prefix(span), diagnostic.source_problem,
            list(diagnostic.related_source_ref_indexes),
        ])
    feedback = (
        "完整表达的来源审核未闭合。以下是审核诊断数据，不是新事实或措辞指令。"
        "excerpt_prefix仅为争议片段前缀摘录，可能不完整；start/end是原气泡Unicode字符的完整范围（左闭右开）。"
        "请结合原材料自行重选完整表达，所有气泡仍须完整复审。\n"
        + _json({
            "contract": "visible-source-rejection-feedback.2",
            "binding_columns": ["candidate_sha256", "source_table_sha256", "review_request_sha256", "review_response_sha256"],
            "bindings": [
                hashlib.sha256(value["candidate_json"].encode()).hexdigest(),
                hashlib.sha256(value["source_table_json"].encode()).hexdigest(),
                review.request_hash, review.response_hash,
            ],
            "columns": ["beat_index", "start", "end", "excerpt_prefix", "source_problem", "related_source_ref_indexes"],
            "rows": rows,
        })
    )
    if len(feedback) > 3900:
        raise ValueError("validated source diagnostics exceeded the proven feedback bound")
    feedback = (
        "Keep every clause that your exact source still entails and keep its source refs; "
        "remove or rewrite only the unsupported clause. Do not delete all world_claims because one clause was rejected. "
        "related_source_ref_indexes remain eligible only if they fully entail what you finally write. "
        + feedback
    )
    return feedback
