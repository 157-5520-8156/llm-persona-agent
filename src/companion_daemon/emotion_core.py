import math
import re
from dataclasses import dataclass
from datetime import datetime
from companion_daemon.models import MoodState
EMOTION_IDS = (
    "love",
    "joy",
    "trust",
    "fear",
    "surprise",
    "sadness",
    "disgust",
    "anger",
    "anticipation",
)
EMOTION_BASELINE = {
    "love": 10.0,
    "joy": 25.0,
    "trust": 20.0,
    "fear": 12.0,
    "surprise": 15.0,
    "sadness": 12.0,
    "disgust": 8.0,
    "anger": 8.0,
    "anticipation": 25.0,
}
EMOTION_DECAY_PROFILE = {
    "love": (0.035, 0.9),
    "joy": (0.095, 2.0),
    "trust": (0.06, 1.4),
    "fear": (0.14, 2.1),
    "surprise": (0.08, 2.0),
    "sadness": (0.043, 1.1),
    "disgust": (0.08, 1.5),
    "anger": (0.12, 2.0),
    "anticipation": (0.07, 1.7),
}
OPPOSITES = (
    ("love", "disgust"),
    ("joy", "sadness"),
    ("trust", "disgust"),
    ("fear", "anger"),
    ("surprise", "anticipation"),
)
TEXT_EMOTION_KEYWORDS = {
    "love": ["喜欢", "想你", "抱抱", "爱你", "在意", "温柔", "亲密", "舍不得"],
    "joy": ["开心", "高兴", "好玩", "哈哈", "笑死", "期待", "舒服", "喜欢"],
    "trust": ["相信", "靠谱", "谢谢", "辛苦", "认真", "记得", "放心", "安全"],
    "fear": ["害怕", "担心", "焦虑", "慌", "不安", "失眠", "撑不住"],
    "surprise": ["啊", "居然", "竟然", "突然", "没想到", "惊了", "哇"],
    "sadness": ["难过", "委屈", "累", "崩溃", "孤独", "哭", "失落", "难受"],
    "disgust": ["恶心", "讨厌", "烦死", "油腻", "下头", "离谱"],
    "anger": ["生气", "烦", "滚", "闭嘴", "有病", "傻逼", "必须", "命令"],
    "anticipation": ["等你", "想看", "要不要", "以后", "下次", "好奇", "期待"],
}
def text_emotion_deltas(text: str, *, is_user: bool = True) -> dict[str, float]:
    normalized = text.lower()
    multiplier = _text_impact_multiplier(text)
    weight = 1.0 if is_user else 0.9
    result: dict[str, float] = {}
    for emotion, keywords in TEXT_EMOTION_KEYWORDS.items():
        hits = sum(1 for keyword in keywords if keyword in normalized)
        if not hits:
            continue
        delta = min(6, hits) * 1.45 * weight * multiplier
        result[emotion] = result.get(emotion, 0.0) + delta
    return result
def _text_impact_multiplier(text: str) -> float:
    strong_punctuation = len(re.findall(r"(!{2,}|！{2,}|\?{2,}|？{2,}|[!?！？]{2,})", text))
    repeated = len(re.findall(r"(.)\1{2,}", text))
    intense_words = sum(
        1
        for word in ["永远", "绝对", "真的", "特别", "超级", "崩溃", "气死", "喜欢死", "烦死"]
        if word in text
    )
    score = min(1.75, strong_punctuation * 0.18 + repeated * 0.12 + intense_words * 0.25)
    return 1 + score
def _clamp(value: float) -> float:
    return max(0.0, min(100.0, value))
