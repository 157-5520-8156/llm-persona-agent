from __future__ import annotations
import hashlib
import json
from typing import Literal
from pydantic import Field, model_validator
from .prehistory_life_materials import LifeMaterialsDraft
from .schema_core import FrozenModel
from .prehistory_story import (
    PrehistoryStoryRelation as PrehistoryStoryRelation,
    StoryLinkEvidence as StoryLinkEvidence,
    StoryRelationKind as StoryRelationKind,
)
MAX_STORY_LINK_RELATIONS = 24
class PrehistoryStoryLinkDraft(FrozenModel):
    contract: Literal["prehistory-story-links.1"] = "prehistory-story-links.1"
    actor_ref: str = Field(min_length=1, max_length=256)
    source_materials_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    relations: tuple[PrehistoryStoryRelation, ...] = Field(max_length=MAX_STORY_LINK_RELATIONS)
    @model_validator(mode="after")
    def relation_pairs_are_unique(self):
        pairs = tuple(frozenset((item.left_record_id, item.right_record_id)) for item in self.relations)
        if len(pairs) != len(set(pairs)):
            raise ValueError("story-link record pairs must be unique, even when proposed relation kinds differ")
        return self
STORY_LINK_INSTRUCTION = (
    "为同一actor已经抽取的prehistory recollections生成有限的叙事关联，输出严格JSON。"
    "原文是完整操作材料；候选记录仅代表指定actor确实有权知道的内容。"
    "每个关系必须有原文中的明确跨事件连接语句，并把其中逐字连续的原文写入bridge_source_quote。"
    "时间先后、共同人物、相似主题、常见人生阶段、推测的因果或‘后来’单词本身都不足以连接；"
    "episode_followup必须有原文明确说明后一段是同一件具体事情的后续阶段；日期、共同人物、关系延续或一般主题都不算。"
    "不要创建横跨数年、以友情或职业为主题的宽泛continuing arc；离散生活事件可以保持互不连接。"
    "later_disclosure要求原文明示后来把早先某件事告诉该actor；单纯晚些时候谈到相关话题不算。"
    "同一无序记录对最多输出一个关系类型，选择证据最明确、最具体的一类；不确定就省略。"
    f"整篇只输出最多{MAX_STORY_LINK_RELATIONS}条关系，优先选择最能恢复核心故事线的明确回指、后续告知和同一场景；"
    "不要穷举普通时间顺序，孤立的日常片段可以保持孤立。"
    "每个关系还必须引用两条记录各自至少一个block_id，并逐字摘录这两个block的source_quote作为evidence。"
    "left/right在明确的前后关系中按叙事顺序排列；对无序关联也须只输出一次。"
    "不能添加新人物、事件、行动、日期、因果、内心或获知事实，也不能从别的actor记录取证。"
    "不确定时不建立关系。actor_ref、source_materials_hash由宿主绑定，请勿转写。"
    "只输出给定output_schema规定的JSON对象。"
)
__all__ = [
    "PrehistoryStoryLinkDraft",
    "PrehistoryStoryRelation",
    "StoryLinkEvidence",
    ]
