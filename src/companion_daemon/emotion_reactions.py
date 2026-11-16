from dataclasses import dataclass
from companion_daemon.emotion_core import text_emotion_deltas
from companion_daemon.models import MoodState
QQ_EMOJI_IDS = {
    "heart": "10084",   # 红心
    "haha": "128514",   # 笑哭
    "wow": "128558",    # 惊讶
    "sad": "128546",    # 流泪
    "fire": "128293",   # 火
    "like": "128077",   # 赞
    "star": "11088",    # 星星
    "bolt": "9889",     # 闪电
}
def qq_emoji_id(reaction_id: str | None) -> str | None:
    if not reaction_id:
        return None
    return QQ_EMOJI_IDS.get(reaction_id)
REACTION_EMOTION_MAP = {
    "heart": {"love": 2.5, "joy": 1.2, "trust": 1.0, "sadness": -0.8, "disgust": -0.6},
    "haha": {"joy": 2.1, "surprise": 0.9, "sadness": -1.0},
    "wow": {"surprise": 2.0, "anticipation": 1.0},
    "sad": {"sadness": 2.1, "joy": -1.1, "trust": -0.7},
    "fire": {"anticipation": 1.8, "anger": 0.8, "joy": 0.6},
    "like": {"trust": 2.0, "joy": 0.9, "disgust": -0.8},
    "star": {"love": 0.8, "joy": 1.6, "trust": 1.2, "anticipation": 0.7},
    "bolt": {"surprise": 1.9, "anticipation": 1.2, "fear": 0.5},
}
