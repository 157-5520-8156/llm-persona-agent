from __future__ import annotations
from datetime import datetime
import json
from typing import Literal
from pydantic import Field, model_validator
from .character_prehistory import (
    PrehistoryArchiveDocument, PrehistoryReview, ReviewedPrehistoryArchive, digest, validate_story_boundary,
)
from .schema_core import FrozenModel
MAX_AUTHORING_PACKET_BYTES = 96_000
MAX_SEMANTIC_REVIEW_PACKET_BYTES = 256_000
AUTHOR_INSTRUCTION = (
    "创作一个虚构角色在原始World启动前的人生档案，返回指定schema的JSON。"
    "profile是已配置设定，accepted_archives是已经成立的历史；不得改写或冲突。"
    "创建普通片段、反复经历和少量转折，给人物地点稳定身份并关联事件；"
    "不是逐日模拟，也不要求每件事戏剧化。新增细节是本次待审核创作，不是旧聊天的证据。"
    "不要根据未交付、被拒绝的草稿补造对应经历。"
    "记录发生了什么；不要预写角色现在的感受、动机、对用户的态度或未来行为。"
    "主观解释留给角色；档案不决定她记住、遗忘或讲述什么。"
    "不得创作与真实用户的共同历史，不得把历史人物变成当前NPC或在场者。"
    "时间严格早于world_started_at；不确定就用区间精度，不伪造具体日期。"
)
REVIEW_INSTRUCTION = (
    "独立审核待创作档案，逐条给出approve或reject及理由，并列出跨记录问题。"
    "核对profile与accepted_archives的一致性、年龄/学年/地点/人物身份、时间先后、"
    "关联记录、隐私、重复或互相矛盾的事件。所有新记录都要覆盖。"
    "必须逐项核对每个句子对所属actor是否可知：亲历、亲眼所见，或原文明示对方曾告诉该actor才可记录。"
    "第三人称叙述者讲出一个人物的工作、日常、私下想法或合作冲突，并不等于主角知道；"
    "‘她有些事会告诉朋友’不能证明任何特定细节已经告诉朋友。仅共享参与者、认识同一个人或同场出现也不是知识来源。"
    "一条记录混有可知和不可知的细节时，拒绝该条，要求按actor视角拆分/删除，而不是用相邻对话推断知情。"
    "检查是否夹带当前角色内心/用户关系/未来行为脚本、真实用户未确认的共同往事，"
    "或把启动后事件伪装成历史。新增片段应有普通生活的多样性和联系。"
    "结构校验通过不代表语义通过；不能只凭格式与哈希批准。"
    "只评审给定内容，不替作者润色或补充事实；有问题则退回修改后重新审核。"
    "cross_record_findings只记录跨记录的事实冲突，不放单条记录或关系边的判断；单条关系边逐项写入story_links。"
    "没有跨记录事实冲突时cross_record_findings必须为[]。"
    "只有每条记录、每条提交的关系边均approve且cross_record_findings为空，decision才为approved；"
    "其他情况必须为rejected。逐条审核依据写入对应rationale，不将推断说成已有设定。"
)
class PrehistoryAuthoringBrief(FrozenModel):
    contract: Literal["prehistory-authoring-brief.1"] = "prehistory-authoring-brief.1"
    world_id: str = Field(min_length=1)
    actor_ref: str = Field(min_length=1)
    world_started_at: datetime
    world_start_event_ref: str = Field(min_length=1)
    world_start_event_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    world_start_payload_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda v: v is None)
    born_at: datetime
    created_at: datetime
    author_ref: str = Field(min_length=1)
    draft_source_ref: str = Field(min_length=1)
    profile_source_ref: str = Field(min_length=1)
    profile_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    profile: dict[str, object]
    accepted_archives: tuple[PrehistoryArchiveDocument, ...] = Field(default=(), max_length=32)
    @model_validator(mode="after")
    def target_is_bounded(self):
        for instant in (self.born_at, self.world_started_at, self.created_at):
            if instant.tzinfo is None or instant.utcoffset() is None:
                raise ValueError("authoring dates must be timezone aware")
        if not self.born_at < self.world_started_at:
            raise ValueError("birth must precede original World start")
        for archive in self.accepted_archives:
            if archive.world_id != self.world_id or archive.actor_ref != self.actor_ref:
                raise ValueError("accepted archive has a different owner or World")
            if any(record.occurred_until >= self.world_started_at for record in archive.records):
                raise ValueError("accepted archive exceeds original World start")
        return self
def validate_draft(brief: PrehistoryAuthoringBrief, document: PrehistoryArchiveDocument) -> None:
    brief = PrehistoryAuthoringBrief.model_validate_json(brief.model_dump_json())
    document = PrehistoryArchiveDocument.model_validate_json(document.model_dump_json())
    if (document.world_id, document.actor_ref, document.source_artifact_ref) != (
        brief.world_id, brief.actor_ref, brief.draft_source_ref,
    ):
        raise ValueError("draft differs from bound World, actor or creation source")
    if document.import_context is not None:
        from .story_import import validate_context_brief
        validate_context_brief(document, brief)
    existing_records = {r.record_id for archive in brief.accepted_archives for r in archive.records}
    existing_entities = {e.entity_ref: e for archive in brief.accepted_archives for e in archive.entities}
    if document.archive_id in {archive.archive_id for archive in brief.accepted_archives}:
        raise ValueError("draft cannot replace an accepted archive")
    proposed = {record.record_id for record in document.records}
    if proposed & existing_records:
        raise ValueError("draft cannot rewrite an accepted record")
    for entity in document.entities:
        if entity.entity_ref in existing_entities and entity != existing_entities[entity.entity_ref]:
            raise ValueError("draft cannot rename an accepted historical identity")
    for record in document.records:
        validate_story_boundary(record, actor_ref=document.actor_ref, world_started_at=brief.world_started_at)
        if not brief.born_at <= record.occurred_from <= record.occurred_until < brief.world_started_at:
            raise ValueError("draft interval lies outside the character pre-start lifetime")
        if set(record.related_record_refs) - proposed - existing_records:
            raise ValueError("draft relates to an unknown historical record")
class PrehistoryRecordVerdict(FrozenModel):
    record_id: str
    record_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    verdict: Literal["approve", "reject"]
    rationale: str = Field(min_length=1, max_length=4096)
class PrehistorySemanticLinkVerdict(FrozenModel):
    relation_index: int = Field(ge=0, le=127, strict=True,
        description="Zero-based position in the submitted story_link_artifact.draft.relations array.")
    verdict: Literal["approve", "reject"]
    rationale: str = Field(min_length=1, max_length=4096)
class PrehistoryLinkVerdict(FrozenModel):
    relation_index: int = Field(ge=0, le=127, strict=True)
    left_record_id: str = Field(min_length=1, max_length=256)
    right_record_id: str = Field(min_length=1, max_length=256)
    relation_kind: str = Field(min_length=1, max_length=64)
    verdict: Literal["approve", "reject"]
    rationale: str = Field(min_length=1, max_length=4096)
class PrehistoryCreationReview(FrozenModel):
    contract: Literal["prehistory-creation-review.1"] = "prehistory-creation-review.1"
    brief_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    document_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    reviewer_ref: str = Field(min_length=1)
    reviewed_at: datetime
    decision: Literal["approved", "rejected"] = Field(
        description="approved iff every record is approve and cross_record_findings is empty; otherwise rejected",
    )
    records: tuple[PrehistoryRecordVerdict, ...] = Field(min_length=1, max_length=256)
    story_links: tuple[PrehistoryLinkVerdict, ...] = Field(default=(), max_length=128)
    cross_record_findings: tuple[str, ...] = Field(
        default=(), max_length=256,
        description="Blocking cross-record problems only. Empty [] when none; never approval explanations, positive summaries or nonblocking suggestions.",
    )
    @model_validator(mode="after")
    def verdict_is_consistent(self):
        if self.reviewed_at.tzinfo is None or self.reviewed_at.utcoffset() is None:
            raise ValueError("review time must be timezone aware")
        if len({item.record_id for item in self.records}) != len(self.records):
            raise ValueError("review duplicates a record")
        if len({item.relation_index for item in self.story_links}) != len(self.story_links):
            raise ValueError("review duplicates a story-link index")
        all_approved = self._all_approved()
        if (self.decision == "approved") != all_approved:
            raise ValueError("review decision disagrees with record or cross-record findings")
        return self
    def _all_approved(self):
        return (not self.cross_record_findings and all(v.verdict == "approve" for v in self.records)
                and all(v.verdict == "approve" for v in self.story_links))
class PrehistoryImportVerdict(FrozenModel):
    index: int = Field(ge=0, le=255)
    verdict: Literal["approve", "reject"]
    rationale: str = Field(min_length=1, max_length=4096)
class PrehistoryDeltaCreationReview(PrehistoryCreationReview):
    contract: Literal["prehistory-creation-review.2"] = "prehistory-creation-review.2"
    event_matches: tuple[PrehistoryImportVerdict, ...] = Field(max_length=128)
    cross_story_links: tuple[PrehistoryImportVerdict, ...] = Field(max_length=128)
    def _all_approved(self):
        return (super()._all_approved() and all(v.verdict == "approve" for v in self.event_matches)
                and all(v.verdict == "approve" for v in self.cross_story_links))
class MissingStoryConnection(FrozenModel):
    new_record_id: str
    prior_record_id: str
    new_source_quote: str = Field(min_length=1, max_length=1200)
    prior_source_quote: str = Field(min_length=1, max_length=1200)
    rationale: str = Field(min_length=1, max_length=2000)
class PrehistoryCoverageCreationReview(PrehistoryDeltaCreationReview):
    contract: Literal["prehistory-creation-review.3"] = "prehistory-creation-review.3"
    missing_connections: tuple[MissingStoryConnection, ...] = Field(max_length=128)
    def _all_approved(self):
        return super()._all_approved() and not self.missing_connections
def parse_creation_review(raw: str) -> PrehistoryCreationReview | PrehistoryDeltaCreationReview:
    model = {"prehistory-creation-review.1": PrehistoryCreationReview,
             "prehistory-creation-review.2": PrehistoryDeltaCreationReview,
             "prehistory-creation-review.3": PrehistoryCoverageCreationReview}[json.loads(raw).get("contract", "prehistory-creation-review.1")]
    return model.model_validate_json(raw)
class PrehistorySemanticRecordVerdict(FrozenModel):
    record_index: int = Field(ge=0, le=255, strict=True,
        description="Zero-based position in the submitted document.records array.")
    verdict: Literal["approve", "reject"]
    rationale: str = Field(min_length=1, max_length=4096)
class PrehistorySemanticAssessment(FrozenModel):
    contract: Literal["prehistory-semantic-assessment.2"] = "prehistory-semantic-assessment.2"
    records: tuple[PrehistorySemanticRecordVerdict, ...] = Field(min_length=1, max_length=256)
    story_links: tuple[PrehistorySemanticLinkVerdict, ...] = Field(default=(), max_length=128)
    cross_record_findings: tuple[str, ...] = Field(default=(), max_length=256,
        description="Blocking cross-record problems only; [] when none. No positive summaries.")
    @property
    def decision(self) -> Literal["approved", "rejected"]:
        return "approved" if (not self.cross_record_findings
            and all(item.verdict == "approve" for item in self.records)
            and all(item.verdict == "approve" for item in self.story_links)) else "rejected"
    @model_validator(mode="after")
    def independent_verdicts_are_unique(self):
        if not {"records", "story_links", "cross_record_findings"} <= self.model_fields_set:
            raise ValueError("assessment requires explicit records, story_links and cross_record_findings")
        if len({item.record_index for item in self.records}) != len(self.records):
            raise ValueError("review duplicates a record index")
        if len({item.relation_index for item in self.story_links}) != len(self.story_links):
            raise ValueError("review duplicates a story-link index")
        return self
