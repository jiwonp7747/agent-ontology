"""역량 질문과 검증 결과의 공개 계약."""

import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.service.ontology_common_models import MARKDOWN_NOTE, DefinitionModel, Identifier, Text
from app.service.ontology_question_method_models import MAX_EXAMPLES, CqMethodSave


class QuestionCreate(DefinitionModel):
    question: Annotated[str, Field(min_length=1, max_length=1000)]
    purpose: Text = Field(default="", description="질문을 묻는 목적. " + MARKDOWN_NOTE)
    criteria: Text = Field(default="", description="답이 맞는지 판단하는 기준. " + MARKDOWN_NOTE)

    @field_validator("question")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("질문을 입력해 주세요")
        return value.strip()


class QuestionUpdate(QuestionCreate):
    expected_revision: int = Field(ge=1)


class QuestionTarget(DefinitionModel):
    question_id: UUID
    expected_revision: int = Field(ge=1, strict=True)


class QuestionDeleteBatch(DefinitionModel):
    items: list[QuestionTarget] = Field(min_length=1, max_length=50)

    @field_validator("items")
    @classmethod
    def unique(cls, items):
        if len({item.question_id for item in items}) != len(items):
            raise ValueError("질문 ID는 중복될 수 없습니다")
        return items


class QuestionBatch(DefinitionModel):
    question_ids: list[UUID] = Field(min_length=1, max_length=50)

    @field_validator("question_ids")
    @classmethod
    def unique(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("같은 질문을 중복 선택할 수 없습니다")
        return value


class SourceSuggestion(DefinitionModel):
    source_kind: Literal["database", "document", "vector", "unknown"]
    location: Text | None = None
    reason: Text


class ConceptRecommendation(DefinitionModel):
    kind: Literal["class", "property", "relation"]
    name: Annotated[str, Field(min_length=1, max_length=200)]
    description: Text
    subject_id: Identifier | None = None
    object_id: Identifier | None = None


class EvidenceGap(DefinitionModel):
    description: Text
    reference_ids: list[Identifier] = Field(max_length=30)
    suggested_sources: list[SourceSuggestion] = Field(default_factory=list, max_length=20)


class MeaningAmbiguity(EvidenceGap):
    clarification_question: Text
    recommended_concept: ConceptRecommendation | None = None


class ReasoningTriple(DefinitionModel):
    subject: Identifier
    predicate: Identifier
    object: Identifier
    subject_id: Identifier | None
    predicate_id: Identifier | None
    object_id: Identifier | None
    reference_ids: list[Identifier] = Field(max_length=30)
    conditions: list[Text] = Field(max_length=20)
    support: Literal["supported", "missing", "ambiguous", "unverified"]


class DataVerification(DefinitionModel):
    coverage: Literal["sufficient", "partial", "unknown"] = "unknown"
    query_purpose: Literal["existence", "complete", "detail", "unknown"] = "unknown"
    summary: Text = "실데이터를 조회하지 않았습니다."
    evidence_ids: list[Identifier] = Field(default_factory=list, max_length=24)


class QuestionAssessment(DefinitionModel):
    requires_instance_data: bool
    solvability: Literal["answerable", "partial", "needs_clarification", "unverified"]
    summary: Text
    missing_evidence: list[EvidenceGap] = Field(max_length=50)
    ambiguous_meaning: list[MeaningAmbiguity] = Field(max_length=50)
    reasoning: list[ReasoningTriple] = Field(max_length=100)

    data_verification: DataVerification = Field(default_factory=DataVerification)


class RecheckInput(DefinitionModel):
    """로직 검증이 깨진 예시(AGENT-517). 에이전트 재검증의 참고 입력이며 근거가 아니다."""

    method_id: UUID
    example_no: int = Field(ge=1)
    mismatch_count: int = Field(ge=1, le=MAX_EXAMPLES)
    steps: list[dict] = Field(max_length=20)

    @model_validator(mode="after")
    def bounded(self):
        size = len(json.dumps(self.steps, ensure_ascii=False, default=str))
        if size > 64000:
            raise ValueError("recheck.steps는 64,000자 이하여야 합니다")
        return self


class ValidationStart(QuestionBatch):
    execution_snapshot: dict = Field(default_factory=dict)
    recheck: dict[UUID, RecheckInput] = Field(
        default_factory=dict,
        description="질문 ID별 재검증 입력. 로직 검증이 깨진 질문에만 보낸다",
    )

    @model_validator(mode="after")
    def recheck_targets(self):
        if set(self.recheck) - set(self.question_ids):
            raise ValueError("recheck는 이번에 검증할 질문에만 보낼 수 있습니다")
        return self


class ReplayResult(DefinitionModel):
    example_no: int = Field(ge=1)
    result: Literal["match", "mismatch"]
    cause: Literal["result", "error", "permission", "time_limit"] | None = Field(
        default=None, description="불일치 원인. 일치면 생략"
    )
    detail: Annotated[str, Field(max_length=500)] = ""
    steps_run: int = Field(default=0, ge=0, le=20)

    @model_validator(mode="after")
    def cause_for_mismatch(self):
        if (self.result == "mismatch") != (self.cause is not None):
            raise ValueError("불일치에만 cause를 적습니다")
        return self


class ReplayClaim(DefinitionModel):
    method_id: UUID


class ReplayResults(DefinitionModel):
    method_id: UUID
    lease_id: UUID = Field(description="replay-lease로 받은 작업 ID. 결과를 기록하면 풀린다")
    results: list[ReplayResult] = Field(min_length=1, max_length=20)
    recheck_validation_id: UUID | None = None

    @model_validator(mode="after")
    def unique(self):
        numbers = [item.example_no for item in self.results]
        if len(set(numbers)) != len(numbers):
            raise ValueError("같은 예시를 두 번 보낼 수 없습니다")
        return self


class ValidationCommand(DefinitionModel):
    request_id: UUID


class ObservationCommand(ValidationCommand):
    tool_name: Literal["get_ontology_type", "query_objects", "get_ontology_instance"]
    arguments: dict


class AssessmentCommand(ValidationCommand):
    assessment: QuestionAssessment


class MethodResultCommand(ValidationCommand):
    method: CqMethodSave


class FailureCommand(ValidationCommand):
    error_code: Literal[
        "MODEL_ERROR",
        "TIMEOUT",
        "OUTPUT_SCHEMA_INVALID",
        "OUTPUT_EVIDENCE_INVALID",
        "INPUT_REJECTED",
        "INPUT_TOO_LARGE",
        "CANCELLED",
    ]


class IncompleteCommand(ValidationCommand):
    reason: Literal[
        "EXPLORATION_LIMIT", "METADATA_CHANGED", "INPUT_BUDGET", "TIMEOUT", "INSUFFICIENT_EVIDENCE"
    ]
