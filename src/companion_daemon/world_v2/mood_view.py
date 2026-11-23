from __future__ import annotations
MOOD_LABELS = {
    "hurt": "受伤", "anger": "生气", "sadness": "低落", "loneliness": "孤独",
    "anxiety": "不安", "resentment": "郁结", "guilt": "愧疚", "jealousy": "吃味",
    "embarrassment": "窘迫", "boredom": "无聊", "warmth": "温暖", "joy": "愉快",
    "relief": "释然", "curiosity": "好奇",
}
_NOTICEABLE_BP = 600
def active_mood_intensities(
    affect_episodes: tuple[object, ...],
    affect_baselines: tuple[object, ...] = (),
) -> dict[str, int]:
    intensities: dict[str, int] = {}
    for baseline in affect_baselines:
        dimension = str(getattr(baseline, "dimension", ""))
        value = getattr(baseline, "baseline_bp", 0)
        if (
            dimension in MOOD_LABELS
            and isinstance(value, int)
            and 0 <= value <= 10_000
        ):
            intensities[dimension] = max(intensities.get(dimension, 0), value)
    for episode in affect_episodes:
        if getattr(episode, "status", None) != "active":
            continue
        for component in getattr(episode, "components", ()):
            dimension = str(getattr(component, "dimension", ""))
            intensity = getattr(component, "intensity_bp", 0)
            if (
                dimension in MOOD_LABELS
                and isinstance(intensity, int)
                and 0 <= intensity <= 10_000
            ):
                intensities[dimension] = max(intensities.get(dimension, 0), intensity)
    return intensities
__all__ = ["MOOD_LABELS", "active_mood_intensities", ]
