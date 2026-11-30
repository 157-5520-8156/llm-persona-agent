"""Mind v3 — Open-Ended Bidirectional Real-World Interaction Engine.

Supports arbitrary real-world interactions between the user and the character:
- `transfer`: QQ/WeChat transfer or red packet (amount_cny + note, instant arrival)
- `instant_delivery`: takeaway / coffee / errand to campus locker or dorm
- `counterpart_parcel`: mailed gift box / courier parcel to campus pickup station
- `custom`: any open-ended real-world gesture (concert tickets, bookstore flowers, postcard, etc.)
- `companion_parcel`: character -> user parcel/letter awaiting user receipt feedback

Strict Brain-in-a-Vat principle:
- Interactions commit ONLY objective external facts (`WorldEvent(causal_weight="causal")`)
  with honest `unknown_boundary` (never scripting how she must feel or whether she accepts/declines).
- Stored inside existing `kv_state["real_world_interactions"]` + `scheduled_wakes` (ZERO new DB tables).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from .clock import Clock, resolve_clock
from .models import SHANGHAI_TZ, ScheduledWake, WorldEvent, to_shanghai
from .store import MindV3Store

INTERACTIONS_KV_KEY = "real_world_interactions"
MAX_STORED_INTERACTIONS = 80

INTERACTION_KINDS: dict[str, dict[str, str]] = {
    "transfer": {
        "label": "转账 / 红包",
        "direction": "你 → 她",
        "icon": "💸",
    },
    "instant_delivery": {
        "label": "外卖 / 饮品 / 闪送",
        "direction": "你 → 她",
        "icon": "🍱",
    },
    "counterpart_parcel": {
        "label": "跨城邮递 / 礼物包裹",
        "direction": "你 → 她",
        "icon": "📦",
    },
    "custom": {
        "label": "自由现实交互",
        "direction": "你 → 她",
        "icon": "✨",
    },
    "companion_parcel": {
        "label": "她寄给你的包裹 / 信",
        "direction": "她 → 你",
        "icon": "💌",
    },
}

INTERACTION_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "preset_id": "transfer_latte",
        "kind": "transfer",
        "label": "💸 转账 ¥52 · 请喝奶茶",
        "title": "请喝一杯热桂花拿铁",
        "amount_cny": 52.0,
        "detail": "微信/QQ 个人转账 ¥52.00",
        "sender_note": "天气凉了，拿去买杯热饮顺便买块小蛋糕",
        "target_place": "微信 / QQ 钱包",
        "eta_minutes": 0,
    },
    {
        "preset_id": "transfer_dinner",
        "kind": "transfer",
        "label": "🧧 红包 ¥200 · 吃顿好的",
        "title": "周末加餐红包",
        "amount_cny": 200.0,
        "detail": "微信/QQ 个人转账 ¥200.00",
        "sender_note": "这周改论文辛苦了，别老吃食堂，去吃顿好的",
        "target_place": "微信 / QQ 钱包",
        "eta_minutes": 0,
    },
    {
        "preset_id": "takeaway_bazirou",
        "kind": "instant_delivery",
        "label": "🍱 外卖 · 把子肉盖饭 + 热汤",
        "title": "东北菜 · 把子肉盖饭 + 青菜豆腐热汤",
        "amount_cny": None,
        "detail": "肥瘦相间的把子肉盖饭一份，配卤蛋与热乎的青菜豆腐汤，骑手送到宿舍楼下外卖柜",
        "sender_note": "说了请你就请你，趁热吃",
        "target_place": "华东师大宿舍楼下外卖柜",
        "eta_minutes": 15,
    },
    {
        "preset_id": "drink_osmanthus_latte",
        "kind": "instant_delivery",
        "label": "☕ 闪送 · 桂花燕麦拿铁 + 栗子小方",
        "title": "热桂花燕麦拿铁（去冰微甜）+ 栗子小蛋糕",
        "amount_cny": None,
        "detail": "保温袋装热桂花燕麦拿铁一杯，配一块栗子奶油小方，骑手送到宿舍/图书馆楼下",
        "sender_note": "看书或者写东西累了垫垫肚子",
        "target_place": "华东师大校园配送点",
        "eta_minutes": 10,
    },
    {
        "preset_id": "parcel_care_box",
        "kind": "counterpart_parcel",
        "label": "📦 邮递 · 随手小礼盒",
        "title": "跨城寄往华东师大的小纸箱",
        "amount_cny": None,
        "detail": "一盒地方特产小零食、护手霜与一张手写小卡片，寄到华东师大校园菜鸟驿站",
        "sender_note": "顺手给你寄了点吃的，到了驿站记得去拿",
        "target_place": "华东师大校园快递驿站",
        "eta_minutes": 30,
    },
    {
        "preset_id": "custom_exhibition_ticket",
        "kind": "custom",
        "label": "🎫 自定义 · 帮抢美术馆特展票",
        "title": "上海当代艺术博物馆周末特展电子票",
        "amount_cny": None,
        "detail": "买好了一张本周末下午场的电子展票，把取票二维码发给了她",
        "sender_note": "刷到说这个展这周要结束了，顺手帮你抢了一张",
        "target_place": "手机票夹 / 短信通知",
        "eta_minutes": 0,
    },
)


def _clean(value: Any, limit: int = 240) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]


def _parse_amount(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    raw = str(value).strip().lstrip("¥￥")
    if not raw:
        return None
    try:
        num = round(float(raw), 2)
    except ValueError:
        return None
    if num <= 0 or num > 100_000:
        return None
    return num


def list_interactions(store: MindV3Store) -> list[dict[str, Any]]:
    raw = store.load_kv(INTERACTIONS_KV_KEY, [])
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, dict) and item.get("interaction_id")]


def _save_interactions(store: MindV3Store, items: list[dict[str, Any]], *, at: datetime) -> None:
    store.save_kv(INTERACTIONS_KV_KEY, items[:MAX_STORED_INTERACTIONS], at=at)


def create_interaction(
    store: MindV3Store,
    *,
    kind: str,
    title: str,
    detail: str = "",
    sender_note: str = "",
    target_place: str = "",
    amount_cny: float | str | None = None,
    eta_minutes: int = 0,
    now: datetime | None = None,
    clock: Clock | None = None,
) -> dict[str, Any]:
    """Create a real-world interaction and schedule its arrival wake if eta_minutes > 0."""
    norm_kind = (kind or "custom").strip().lower()
    if norm_kind not in INTERACTION_KINDS:
        raise ValueError(f"unsupported interaction kind: {norm_kind}")

    clean_title = _clean(title, 120)
    parsed_amount = _parse_amount(amount_cny)
    if norm_kind == "transfer" and not clean_title:
        clean_title = f"转账 ¥{parsed_amount:.2f}" if parsed_amount is not None else "发来一笔转账"
    if not clean_title:
        raise ValueError("interaction title is required")

    ts = (to_shanghai(now) or resolve_clock(clock).now()).astimezone(SHANGHAI_TZ)
    eta = max(0, min(72 * 60, int(eta_minutes or 0)))
    if norm_kind == "transfer" and eta_minutes is None:
        eta = 0

    default_place = (
        "微信 / QQ 钱包"
        if norm_kind == "transfer"
        else ("华东师大校园快递驿站" if norm_kind == "counterpart_parcel" else "华东师大宿舍楼下")
    )
    place = _clean(target_place, 80) or default_place
    clean_detail = _clean(detail, 280)
    clean_note = _clean(sender_note, 180)

    interaction_id = f"ix-{ts.strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:6]}"
    due_at = ts + timedelta(minutes=eta)
    status = "in_transit" if eta > 0 else "pending_delivery"

    record: dict[str, Any] = {
        "interaction_id": interaction_id,
        "kind": norm_kind,
        "kind_label": INTERACTION_KINDS[norm_kind]["label"],
        "direction": INTERACTION_KINDS[norm_kind]["direction"],
        "icon": INTERACTION_KINDS[norm_kind]["icon"],
        "title": clean_title,
        "amount_cny": parsed_amount,
        "detail": clean_detail,
        "sender_note": clean_note,
        "target_place": place,
        "eta_minutes": eta,
        "status": status,
        "created_at": ts.isoformat(),
        "due_at": due_at.isoformat(),
        "delivered_at": None,
        "received_at": None,
        "receiver_note": "",
        "world_event_id": "",
        "character_reaction": "",
    }

    items = list_interactions(store)
    items.insert(0, record)
    _save_interactions(store, items, at=ts)

    if eta > 0:
        store.schedule_wake(
            ScheduledWake(
                wake_id=f"wix-{interaction_id}",
                kind="world_interaction",
                due_at=due_at,
                note=interaction_id,
                messages=[],
                created_after_msg_id=0,
                status="pending",
            )
        )
    return record


def get_interaction(store: MindV3Store, interaction_id: str) -> dict[str, Any] | None:
    for item in list_interactions(store):
        if item.get("interaction_id") == interaction_id:
            return item
    return None


def update_interaction(
    store: MindV3Store,
    interaction_id: str,
    patch: dict[str, Any],
    *,
    now: datetime | None = None,
    clock: Clock | None = None,
) -> dict[str, Any] | None:
    ts = (to_shanghai(now) or resolve_clock(clock).now()).astimezone(SHANGHAI_TZ)
    items = list_interactions(store)
    updated: dict[str, Any] | None = None
    for idx, item in enumerate(items):
        if item.get("interaction_id") == interaction_id:
            merged = {**item, **patch}
            items[idx] = merged
            updated = merged
            break
    if updated is not None:
        _save_interactions(store, items, at=ts)
    return updated


def build_interaction_world_event(
    item: dict[str, Any],
    *,
    counterpart_name: str,
    now: datetime,
) -> WorldEvent:
    """Turn a delivered real-world interaction into an objective factual causal WorldEvent."""
    cp = counterpart_name or "对方"
    kind = str(item.get("kind") or "custom")
    title = str(item.get("title") or "").strip()
    detail = str(item.get("detail") or "").strip()
    note = str(item.get("sender_note") or "").strip()
    place = str(item.get("target_place") or "").strip()
    amt = item.get("amount_cny")

    amt_txt = f"¥{float(amt):.2f}" if isinstance(amt, (int, float)) else ""
    note_clause = f"，附言写着「{note}」" if note else ""
    detail_clause = f"（{detail}）" if detail and detail != title else ""

    if kind == "transfer":
        summary = (
            f"手机弹出转账通知：{cp}发来一笔{amt_txt or ''}转账「{title}」{detail_clause}{note_clause}，"
            f"目前待收款确认。"
        )
        unknown = "沈知栀尚未点击确认收款或退回，也还没在 QQ 上回应这笔转账"
    elif kind == "instant_delivery":
        summary = (
            f"手机收到配送到达通知：{cp}点的一份「{title}」{detail_clause}刚刚送到了{place or '楼下外卖柜'}"
            f"{note_clause}。"
        )
        unknown = "东西刚送到指定地点，沈知栀尚未下楼取回并品尝"
    elif kind == "counterpart_parcel":
        summary = (
            f"快递驿站发来取件码短信：{cp}寄来的包裹「{title}」{detail_clause}已到达{place or '校园快递驿站'}"
            f"{note_clause}。"
        )
        unknown = "包裹刚入库到驿站，沈知栀尚未去取件拆箱"
    else:
        place_part = f"（通过{place}）" if place else ""
        amt_part = f"（涉及金额 {amt_txt}）" if amt_txt else ""
        summary = (
            f"现实里收到{cp}发来的一项安排/心意{place_part}：「{title}」{amt_part}{detail_clause}{note_clause}。"
        )
        unknown = "沈知栀刚看到这项现实交互通知，尚未决定怎么回应或后续怎么安排"

    return WorldEvent(
        event_id=f"we:ix:{item.get('interaction_id')}",
        occurred_at=now.astimezone(SHANGHAI_TZ),
        causal_weight="causal",
        summary=summary,
        unknown_boundary=unknown,
        involved_npcs=(),
        shared_with_user=True,
        irreversible=True,
    )


def build_receive_feedback_world_event(
    item: dict[str, Any],
    *,
    counterpart_name: str,
    receiver_note: str,
    now: datetime,
) -> WorldEvent:
    cp = counterpart_name or "对方"
    title = str(item.get("title") or "包裹").strip()
    note_txt = _clean(receiver_note, 180)
    note_clause = f"，并留言说「{note_txt}」" if note_txt else ""
    return WorldEvent(
        event_id=f"we:ix-rcv:{item.get('interaction_id')}",
        occurred_at=now.astimezone(SHANGHAI_TZ),
        causal_weight="causal",
        summary=f"收到{cp}的签收反馈：他已经签收拆开了你寄过去的「{title}」{note_clause}。",
        unknown_boundary="刚收到对方的签收消息，后续反应看沈知栀自己怎么聊",
        involved_npcs=(),
        shared_with_user=True,
        irreversible=True,
    )


def compute_eta_progress(item: dict[str, Any], *, now: datetime) -> dict[str, Any]:
    """Compute display-friendly progress metadata for the Dashboard UI."""
    status = str(item.get("status") or "in_transit")
    created = to_shanghai(item.get("created_at"))
    due = to_shanghai(item.get("due_at"))
    if status in {"delivered", "received"}:
        pct = 100
        remaining_min = 0
    elif created is not None and due is not None and due > created:
        total = max(1.0, (due - created).total_seconds())
        elapsed = max(0.0, (now.astimezone(SHANGHAI_TZ) - created).total_seconds())
        pct = min(98, max(5, int(round(100.0 * elapsed / total))))
        remaining_min = max(0, int(round((due - now.astimezone(SHANGHAI_TZ)).total_seconds() / 60.0)))
    else:
        pct = 100
        remaining_min = 0
    return {
        **item,
        "progress_pct": pct,
        "remaining_minutes": remaining_min,
    }


__all__ = [
    "INTERACTIONS_KV_KEY",
    "INTERACTION_KINDS",
    "INTERACTION_PRESETS",
    "build_interaction_world_event",
    "build_receive_feedback_world_event",
    "compute_eta_progress",
    "create_interaction",
    "get_interaction",
    "list_interactions",
    "update_interaction",
]
