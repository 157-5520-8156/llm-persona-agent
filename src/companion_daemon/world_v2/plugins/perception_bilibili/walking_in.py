from __future__ import annotations

from collections.abc import Mapping, Sequence

from ..bus import _instant
from ..campus_life.walking_in import _find_chat_to_life_origin
from ..fate_world.walking_in import _to_first_person_self_reference
from ..memory_atlas.disclosure_ledger import (
    _is_unshared_in_companion_dialogue,
    _lookup_disclosed_claim,
)

def _walking_in_recent_browsed_tidbit(
    *,
    perception: object = None,
    companion_texts: Sequence[str] = (),
    materials: Mapping[str, object] | None = None,
) -> str | None:
    if not isinstance(perception, list):
        return None
    unshared_candidates: list[str] = []
    shared_candidates: list[str] = []
    for item in perception:
        if not isinstance(item, Mapping) or item.get("privacy_class") == "withhold":
            continue
        src_ref = str(item.get("source_ref") or item.get("influence_id") or "").strip()
        headline = str(item.get("headline") or item.get("title") or "").strip()
        subj_sum = str(
            item.get("subjective_summary")
            or item.get("licensed_summary")
            or item.get("summary")
            or ""
        ).strip()
        is_external = (
            bool(headline)
            or bool(item.get("subjective_summary"))
            or bool(item.get("influence_id"))
            or src_ref.startswith("life-influence:external-perception:")
        )
        if not is_external or (not headline and not subj_sum):
            continue
        headline_clean = (
            headline.rstrip("。；; ")
            .replace("\n", " ")
            .replace("。", "，")
            .replace("；", "，")
            .replace(";", "，")
        )
        if len(headline_clean) > 38:
            headline_clean = headline_clean[:37].rstrip("，、 ") + "…"
        sum_clean = _to_first_person_self_reference(
            subj_sum.rstrip("。；; ")
            .replace("\n", " ")
            .replace("。", "，")
            .replace("；", "，")
            .replace(";", "，")
        )
        if len(sum_clean) > 46:
            sum_clean = sum_clean[:45].rstrip("，、 ") + "…"
        if headline_clean and sum_clean and headline_clean not in sum_clean:
            combined = f"{headline_clean}（{sum_clean}）"
        else:
            combined = sum_clean or headline_clean
        chat_origin = _find_chat_to_life_origin(
            item,
            cause_raw=headline,
            scene_raw=subj_sum,
            occ_at=_instant(item.get("accepted_at") or item.get("occurred_at")),
            materials=materials,
        )
        disclosed = _lookup_disclosed_claim(
            (item.get("source_ref"), item.get("influence_id")),
            materials=materials,
        )
        is_shared = (
            disclosed is not None
            or item.get("shared_in_chat") is True
            or item.get("already_shared_in_chat") is True
            or (
                bool(companion_texts)
                and not _is_unshared_in_companion_dialogue(f"{headline} {subj_sum}", companion_texts)
            )
        )
        status_note = (
            "此前已在聊天提过，勿重复提"
            if is_shared
            else "仅手边刷到的背景碎片，除非正聊到相关话题，否则不必特地提起"
        )
        clause = f"手边刚刷到的闲事：{chat_origin}{combined}（{status_note}）"
        if is_shared:
            shared_candidates.append(clause)
        else:
            unshared_candidates.append(clause)
    if unshared_candidates:
        return unshared_candidates[0]
    if shared_candidates:
        return shared_candidates[0]
    return None
