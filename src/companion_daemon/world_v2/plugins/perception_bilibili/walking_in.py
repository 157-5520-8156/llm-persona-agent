from __future__ import annotations

from collections.abc import Mapping, Sequence
import re

from ..bus import _instant
from ..campus_life.walking_in import _find_chat_to_life_origin
from ..fate_world.walking_in import _to_first_person_self_reference
from ..memory_atlas.disclosure_ledger import (
    _is_unshared_in_companion_dialogue,
    _lookup_disclosed_claim,
)

_DANMAKU_TS_RE = re.compile(r"^\[\d+s\]\s*")
_LIKE_COUNT_RE = re.compile(r"\(赞\d+\)\s*$")
_NOISE_DANMAKU_RE = re.compile(r"^(?:跳转至|空降|打卡|第一|前排|\d{1,2}:\d{2})")


def _extract_raw_netizen_flavor(licensed_summary: str) -> str:
    """Extract 1 raw human top comment + up to 2 crisp danmaku lines from licensed_summary.

    Preserves authentic, un-AI-rewritten human internet phrasing as an exogenous
    anti-collapse linguistic anchor without overflowing the lived_moment budget.
    """
    text = str(licensed_summary or "").strip()
    if not text:
        return ""
    bits: list[str] = []

    if "字幕原文实读：" in text:
        sub_tail = text.split("字幕原文实读：", 1)[1].split("；", 1)[0]
        sub_clean = (
            re.sub(r"\s+", " ", sub_tail)
            .replace("。", "，")
            .replace("；", "，")
            .replace(";", "，")
            .strip("，；; ")
        )
        if len(sub_clean) >= 6:
            if len(sub_clean) > 64:
                sub_clean = sub_clean[:63].rstrip("，、 ") + "…"
            bits.append(f"原声字幕：{sub_clean}")

    if "视频画面与声音实看：" in text or "视频内容实看：" in text:
        marker = "视频画面与声音实看：" if "视频画面与声音实看：" in text else "视频内容实看："
        vis_tail = text.split(marker, 1)[1].split("；", 1)[0]
        quoted = re.findall(r"[“\"「]([^”\"」]{4,48})[”\"」]", vis_tail)
        if quoted:
            q_clean = (
                re.sub(r"\s+", " ", quoted[0])
                .replace("。", "，")
                .replace("；", "，")
                .replace(";", "，")
                .strip("，；; ")
            )
            if q_clean and not any(q_clean in b for b in bits):
                bits.append(f"视频原话：“{q_clean}”")

    if "高赞神评：" in text:
        tail = text.split("高赞神评：", 1)[1].split("；", 1)[0]
        for raw_c in tail.split("｜"):
            cand = _LIKE_COUNT_RE.sub("", raw_c.strip()).strip()
            if "：" in cand:
                author, body = cand.split("：", 1)
                if len(author) <= 18 and body.strip():
                    cand = body.strip()
            cand = (
                re.sub(r"\s+", " ", cand)
                .replace("。", "，")
                .replace("；", "，")
                .replace(";", "，")
                .strip("，；; ")
            )
            if len(cand) >= 4:
                if len(cand) > 54:
                    cand = cand[:53].rstrip("，、 ") + "…"
                bits.append(cand)
                break

    if "时间轴弹幕：" in text:
        tail = text.split("时间轴弹幕：", 1)[1].split("；", 1)[0]
        dm_picked: list[str] = []
        for raw_d in tail.split("/"):
            cand = (
                _DANMAKU_TS_RE.sub("", raw_d.strip())
                .replace("。", "，")
                .replace("；", "，")
                .replace(";", "，")
                .strip("，；; ")
            )
            if not cand or len(cand) < 3 or _NOISE_DANMAKU_RE.match(cand):
                continue
            if len(cand) > 22:
                cand = cand[:21].rstrip("，、 ") + "…"
            if cand not in dm_picked:
                dm_picked.append(cand)
            if len(dm_picked) >= 2:
                break
        if dm_picked:
            bits.append(" / ".join(dm_picked))

    return " ｜ ".join(bits)


_CULTURE_EDITORIAL_SIGNAL_KINDS = frozenset(
    {
        "publisher_literary_essay_signal",
        "publisher_culture_signal",
        "publisher_culture_opinion_signal",
        "publisher_lifestyle_culture_signal",
    }
)
_SOCIAL_LIFE_SIGNAL_KINDS = frozenset(
    {
        "publisher_social_life_signal",
        "publisher_news_signal",
        "publisher_public_service_signal",
    }
)


def _extract_editorial_excerpt(
    licensed_summary: str,
    *,
    headline: str = "",
    subjective_summary: str = "",
) -> str:
    """Extract a concise, single-clause excerpt from non-Bilibili editorial RSS/API summaries."""
    text = str(licensed_summary or "").strip()
    if not text:
        return ""
    cleaned = (
        re.sub(r"\s+", " ", text)
        .replace("。", "，")
        .replace("；", "，")
        .replace(";", "，")
        .strip("，；; ")
    )
    if len(cleaned) < 8:
        return ""
    if cleaned == headline or cleaned == subjective_summary or (headline and cleaned in headline):
        return ""
    if subjective_summary and cleaned in subjective_summary:
        return ""
    if len(cleaned) > 64:
        cleaned = cleaned[:63].rstrip("，、 ") + "…"
    return cleaned


def _external_source_epistemic_note(
    item: Mapping[str, object],
    *,
    has_bilibili_flavor: bool,
) -> str:
    """Return accurate source-attribution framing based on structured source metadata."""
    source_id = str(item.get("source_id") or "").strip().casefold()
    signal_kind = str(item.get("signal_kind") or "").strip().casefold()
    if (
        has_bilibili_flavor
        or signal_kind == "bilibili_popular_video"
        or "bilibili" in source_id
    ):
        return "刚刷到的视频见闻（UP主与网友内容，非自己亲身遭遇），无关不必硬插，聊起兴或对上茬再自然带一句"
    if signal_kind in _CULTURE_EDITORIAL_SIGNAL_KINDS or source_id.startswith("cn.culture."):
        return "刚刷到的书影/文化见闻（作者与媒体内容，非自己亲身遭遇），无关不必硬插，聊起兴或对上茬再自然带一句"
    if signal_kind in _SOCIAL_LIFE_SIGNAL_KINDS or source_id.startswith(
        ("cn.life.", "cn.news.", "cn.gov.")
    ):
        return "刚刷到的生活/社会观察（媒体与作者内容，非自己亲身遭遇），无关不必硬插，聊起兴或对上茬再自然带一句"
    if not source_id and not signal_kind:
        # Legacy perception items without source metadata default to general external framing
        return "刚刷到的外界见闻（外部作者与网友内容，非自己亲身遭遇），无关不必硬插，聊起兴或对上茬再自然带一句"
    return "刚刷到的外界见闻（外部来源内容，非自己亲身遭遇），无关不必硬插，聊起兴或对上茬再自然带一句"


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
        licensed_summary = str(item.get("licensed_summary") or "").strip()
        subj_sum = str(
            item.get("subjective_summary")
            or licensed_summary
            or item.get("summary")
            or ""
        ).strip()
        is_external = (
            bool(headline)
            or bool(item.get("subjective_summary"))
            or bool(item.get("influence_id"))
            or bool(item.get("source_id"))
            or bool(item.get("signal_kind"))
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
        if len(sum_clean) > 72:
            sum_clean = sum_clean[:71].rstrip("，、 ") + "…"
        may_quote = item.get("may_quote") is not False
        raw_netizen = (
            _extract_raw_netizen_flavor(licensed_summary)
            if licensed_summary and may_quote
            else ""
        )
        editorial_excerpt = (
            _extract_editorial_excerpt(
                licensed_summary,
                headline=headline_clean,
                subjective_summary=sum_clean,
            )
            if (not raw_netizen and licensed_summary and may_quote)
            else ""
        )
        if raw_netizen:
            flavor_tail = f"；网友原话：{raw_netizen}"
            bare_flavor = f"（网友原话：{raw_netizen}）"
        elif editorial_excerpt:
            flavor_tail = f"；原文摘录：{editorial_excerpt}"
            bare_flavor = f"（原文摘录：{editorial_excerpt}）"
        else:
            flavor_tail = ""
            bare_flavor = ""
        if headline_clean and sum_clean and headline_clean not in sum_clean:
            combined = f"{headline_clean}（{sum_clean}{flavor_tail}）"
        else:
            base_body = sum_clean or headline_clean
            combined = f"{base_body}{bare_flavor}" if bare_flavor else base_body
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
            else _external_source_epistemic_note(item, has_bilibili_flavor=bool(raw_netizen))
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
