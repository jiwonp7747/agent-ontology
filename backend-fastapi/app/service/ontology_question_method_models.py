"""CQ 등록·재현 방법 저장의 공개 계약(MCP 도구와 REST 공용)."""

import json
import re
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from app.service.ontology_common_models import MARKDOWN_NOTE, DefinitionModel, Text
from app.service.ontology_question_replay_models import RDF_DATA_TOOLS, Replay

STATUSES = ("unexplored", "agent_found", "human_confirmed", "unanswerable")
Status = Literal["unexplored", "agent_found", "human_confirmed", "unanswerable"]
Short = Annotated[str, Field(min_length=1, max_length=500)]
Name = Annotated[str, Field(min_length=1, max_length=260)]


class CqRegister(DefinitionModel):
    question: Annotated[str, Field(min_length=1, max_length=1000)]
    purpose: Text = Field(default="", description="질문을 묻는 목적. " + MARKDOWN_NOTE)
    criteria: Text = Field(default="", description="답이 맞는지 판단하는 기준. " + MARKDOWN_NOTE)

    @field_validator("question")
    @classmethod
    def normalized(cls, value):
        value = " ".join(value.split())
        if not value:
            raise ValueError("질문을 입력해 주세요")
        return value


class CqUpdate(DefinitionModel):
    """보낸 항목만 바꾼다. expectedRevision은 ontology_cq_read의 revision(질문 개정 번호)이다."""

    question_id: UUID
    expected_revision: int = Field(ge=1)
    question: Annotated[str, Field(min_length=1, max_length=1000)] | None = None
    purpose: Text | None = Field(default=None, description="질문을 묻는 목적. " + MARKDOWN_NOTE)
    criteria: Text | None = Field(
        default=None, description="답이 맞는지 판단하는 기준. " + MARKDOWN_NOTE
    )

    @field_validator("question")
    @classmethod
    def normalized(cls, value):
        if value is None:
            return value
        value = " ".join(value.split())
        if not value:
            raise ValueError("질문을 입력해 주세요")
        return value

    @model_validator(mode="after")
    def something_to_change(self):
        if self.question is None and self.purpose is None and self.criteria is None:
            raise ValueError("question·purpose·criteria 중 하나 이상을 보내 주세요")
        return self


class CqList(DefinitionModel):
    deleted_only: bool = Field(default=False, description="true이면 삭제된 질문만 조회합니다.")
    status: list[Status] = Field(default_factory=list, max_length=4)
    q: str = Field(default="", max_length=200)
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class CqRead(DefinitionModel):
    question_id: UUID
    examples_offset: int = Field(default=0, ge=0, description="읽기 시작할 예시 위치(0부터)")
    examples_limit: int = Field(default=3, ge=1, le=50, description="이번에 읽을 예시 수")


class MethodStep(DefinitionModel):
    kind: Literal["tool", "source_sql", "rdf_traverse", "note"]
    purpose: Annotated[str, Field(min_length=1, max_length=1000)] = Field(
        description="이 단계를 하는 이유. " + MARKDOWN_NOTE
    )
    tool: Annotated[str, Field(max_length=128)] | None = None
    arguments: dict[str, Any] | None = None
    connection: Annotated[str, Field(max_length=128)] | None = None
    sql: Annotated[str, Field(max_length=4000)] | None = None
    start_iri: Annotated[str, Field(max_length=2000)] | None = None
    direction: Literal["out", "in", "both"] | None = None
    depth: int | None = Field(default=None, ge=1, le=3)
    path: list[Annotated[str, Field(max_length=2000)]] | None = Field(default=None, max_length=10)

    @field_validator("tool")
    @classmethod
    def bare_tool_name(cls, value):
        # 에이전트 환경이 붙이는 mcp__<서버>__ 접두를 떼고 서버의 도구 이름으로 저장한다.
        return value.rsplit("__", 1)[-1] if value and value.startswith("mcp__") else value

    @model_validator(mode="after")
    def by_kind(self):
        needed = {
            "tool": ("tool",),
            "source_sql": ("connection", "sql"),
            "rdf_traverse": ("start_iri",),
            "note": (),
        }[self.kind]
        own = {
            "tool": {"tool", "arguments"},
            "source_sql": {"connection", "sql"},
            "rdf_traverse": {"start_iri", "direction", "depth", "path"},
            "note": set(),
        }[self.kind]
        for name in needed:
            if not getattr(self, name):
                raise ValueError(f"{self.kind} 단계에는 {name}이(가) 필요합니다")
        stray = (
            set(self.model_fields_set)
            & {"tool", "arguments", "connection", "sql", "start_iri", "direction", "depth", "path"}
        ) - own
        if stray:
            raise ValueError(
                f"{self.kind} 단계에 쓸 수 없는 항목입니다: {', '.join(sorted(stray))}"
            )
        if self.kind == "source_sql" and not re.match(r"\s*(select|with)\b", self.sql, re.I):
            raise ValueError("source_sql에는 읽기 SQL(SELECT 또는 WITH)만 저장할 수 있습니다")
        size = len(json.dumps(self.arguments, default=str, ensure_ascii=False))
        if size > 8000:
            raise ValueError("arguments는 8,000자 이하여야 합니다")
        if self.kind == "tool" and not re.fullmatch(r"[a-z][a-z0-9_]{1,127}", self.tool):
            raise ValueError("도구 이름 형식이 아닙니다")
        return self


# 실행 단계: 예시마다 관찰이 하나씩 있어야 한다. note는 설명만 담으므로 뺀다.
EXECUTION_KINDS = ("tool", "source_sql", "rdf_traverse")


def data_step_kind(step):
    """닫힌 예시가 다시 실행할 데이터 단계면 replay의 kind, 아니면 None(메타데이터 읽기·note)."""
    if step.kind == "source_sql":
        return "source_sql"
    if step.kind == "rdf_traverse" or (step.kind == "tool" and step.tool in RDF_DATA_TOOLS):
        return "rdf"
    return None


MAX_EXAMPLES = 200


class ExampleObservation(DefinitionModel):
    step: int = Field(ge=1, description="procedure 배열에서 1부터 센 실행 단계 번호")
    result: Annotated[str, Field(min_length=1, max_length=1000)] = Field(
        description="그 단계를 실제로 실행해 본 결과: 나온 건수와 대표 행 2~3개의 실제 값. "
        "'조회됨'·'정상'·'확인함'처럼 값 없는 말만 쓰지 않는다. " + MARKDOWN_NOTE
    )


class MethodExample(DefinitionModel):
    inputs: Annotated[str, Field(min_length=1, max_length=1000)] = Field(
        description="이 실행에 실제로 넣은 값(기간·대상·필터를 그대로, 예: 지역 = 부산, "
        "기간 2026-11-24~2026-12-01). '최근 데이터' 같은 말만 쓰지 않는다. " + MARKDOWN_NOTE
    )
    observations: list[ExampleObservation] = Field(max_length=20)
    conclusion: Annotated[str, Field(min_length=1, max_length=2000)] = Field(
        description="이 입력에서 얻은 질문의 답을 구체 값(숫자·이름)으로. " + MARKDOWN_NOTE
    )
    observed_at: date = Field(description="실제로 관찰한 날짜(YYYY-MM-DD)")
    closed: bool = Field(
        default=False,
        description="재현 방법이 명확한 닫힌 예시인지. true면 replay에 데이터 단계를 모두 적고, "
        "로직 검증이 모델 없이 다시 실행해 기대 결과와 비교한다. 기간 조건은 시작과 끝이 모두 "
        "과거인 고정 날짜로 쓴다. 기본 false(에이전트가 다시 검증)",
    )
    replay: Replay | None = Field(
        default=None,
        description="닫힌 예시의 실행 명세. closed=true일 때만, 그때는 필수",
    )

    @field_validator("observed_at")
    @classmethod
    def not_in_future(cls, value):
        # 에이전트와 서버의 시간대가 달라도 오늘 날짜는 받도록 하루 여유를 둔다.
        if value > (datetime.now(UTC) + timedelta(days=1)).date():
            raise ValueError("observedAt은 미래 날짜일 수 없습니다")
        return value

    @model_validator(mode="after")
    def not_blank(self):
        if not self.inputs.strip() or not self.conclusion.strip():
            raise ValueError("inputs·conclusion에 내용을 적어 주세요")
        if any(not o.result.strip() for o in self.observations):
            raise ValueError("observations의 result에 실제로 본 값을 적어 주세요")
        if self.closed and self.replay is None:
            raise ValueError("closed=true인 예시에는 replay(실행 명세)가 필요합니다")
        if not self.closed and self.replay is not None:
            raise ValueError("replay는 closed=true인 예시에만 적습니다")
        return self


class CqMethodSave(DefinitionModel):
    question_id: UUID
    expected_method_revision: int = Field(ge=0)
    outcome: Literal["found", "unanswerable"]
    procedure: list[MethodStep] = Field(default_factory=list, max_length=20)
    related_types: list[Name] = Field(default_factory=list, max_length=30)
    related_properties: list[Name] = Field(default_factory=list, max_length=30)
    related_links: list[Name] = Field(default_factory=list, max_length=30)
    answer_summary: Annotated[str, Field(max_length=2000)] = Field(
        default="", description="확인한 답. " + MARKDOWN_NOTE
    )
    missing_kind: Literal["concept", "value"] | None = None
    missing: list[Short] = Field(default_factory=list, max_length=20)
    examples: list[MethodExample] = Field(default_factory=list, max_length=MAX_EXAMPLES)
    save_mode: Literal["new", "append"] = Field(
        default="new",
        description="new: 새 판을 저장한다(이전 판은 보관). append: 최신 판 절차는 그대로 두고 "
        "examples만 덧붙인다. append는 저장된 절차와 같은 procedure를 보내야 한다",
    )

    @model_validator(mode="after")
    def by_outcome(self):
        if self.save_mode == "append":
            if self.outcome != "found" or not self.procedure or not self.examples:
                raise ValueError(
                    "append에는 outcome=found, 저장된 절차와 같은 procedure, examples 1개 이상이 "
                    "필요합니다"
                )
            if (
                self.answer_summary
                or self.related_types
                or self.related_properties
                or self.related_links
                or self.missing_kind
                or self.missing
            ):
                raise ValueError(
                    "append에는 answerSummary·related*·missingKind·missing을 보낼 수 없습니다. "
                    "바꾸려면 saveMode=new로 새 판을 저장해 주세요"
                )
            self._check_observations()
            self._check_replays()
            return self
        if self.outcome == "found":
            if not self.procedure or not self.answer_summary.strip():
                raise ValueError("found에는 procedure 1개 이상과 answerSummary가 필요합니다")
            if self.missing_kind or self.missing:
                raise ValueError("found에는 missingKind·missing을 쓸 수 없습니다")
            if not self.examples:
                raise ValueError("found에는 examples 1개 이상이 필요합니다")
            self._check_observations()
            self._check_replays()
        else:
            if not self.missing_kind or not self.missing:
                raise ValueError("unanswerable에는 missingKind와 missing 1개 이상이 필요합니다")
            if self.examples:
                raise ValueError("unanswerable에는 examples를 쓸 수 없습니다")
        return self

    def _check_observations(self):
        # 단계 번호는 이 요청의 procedure 배열 위치다(1부터).
        # 실행 단계마다 관찰이 정확히 하나여야 한다.
        steps = {n for n, step in enumerate(self.procedure, 1) if step.kind in EXECUTION_KINDS}
        problems = []
        for number, example in enumerate(self.examples, 1):
            given = [o.step for o in example.observations]
            parts = []
            missing = sorted(steps - set(given))
            if missing:
                parts.append(f"단계 {'·'.join(map(str, missing))}의 관찰이 없습니다")
            wrong = sorted(set(given) - steps)
            if wrong:
                parts.append(
                    f"단계 {'·'.join(map(str, wrong))}은(는) 실행 단계가 아닙니다"
                    "(note이거나 없는 번호)"
                )
            repeated = sorted({n for n in given if given.count(n) > 1})
            if repeated:
                parts.append(f"단계 {'·'.join(map(str, repeated))}의 관찰이 두 번 이상입니다")
            if parts:
                problems.append(f"예시 {number}: " + ", ".join(parts))
        if problems:
            shown = problems[:5]
            if len(problems) > 5:
                shown.append(f"외 {len(problems) - 5}개 예시")
            if not steps:
                raise ValueError(
                    "; ".join(shown)
                    + ". 이 절차에는 실행 단계가 없으니 예시의 observations를 비워 주세요"
                )
            expected = "·".join(map(str, sorted(steps)))
            raise ValueError(
                "; ".join(shown)
                + f". 이 절차의 실행 단계는 {expected}번입니다. 예시마다 이 번호마다 "
                "{step, result}를 하나씩, 그 단계를 실제로 실행해 본 결과로 적어 주세요"
            )

    def _check_replays(self):
        # 닫힌 예시는 절차의 데이터 단계를 모두 한 번씩, 같은 종류로 적는다.
        data = {
            n: (step, data_step_kind(step))
            for n, step in enumerate(self.procedure, 1)
            if data_step_kind(step)
        }
        problems = []
        for number, example in enumerate(self.examples, 1):
            if not example.closed:
                continue
            if not data:
                raise ValueError(
                    "다시 실행해 비교할 데이터 단계(SQL·RDF)가 없어 닫힌 예시로 저장할 수 "
                    "없습니다. closed를 빼고 저장하세요"
                )
            given = {s.step: s for s in example.replay.steps}
            parts = []
            missing = sorted(set(data) - set(given))
            if missing:
                parts.append(f"단계 {'·'.join(map(str, missing))}의 실행 명세가 없습니다")
            wrong = sorted(set(given) - set(data))
            if wrong:
                parts.append(
                    f"단계 {'·'.join(map(str, wrong))}은(는) 데이터 단계가 아닙니다"
                    "(메타데이터 읽기·note이거나 없는 번호)"
                )
            for n in sorted(set(given) & set(data)):
                step, kind = data[n]
                spec = given[n]
                if spec.kind != kind:
                    parts.append(f"단계 {n}은(는) kind={kind}로 적어야 합니다")
                elif kind == "source_sql" and spec.connection != step.connection:
                    parts.append(f"단계 {n}의 connection이 절차({step.connection})와 다릅니다")
                elif kind == "rdf":
                    tool = "ontology_rdf_traverse" if step.kind == "rdf_traverse" else step.tool
                    if spec.tool != tool:
                        parts.append(f"단계 {n}의 tool이 절차({tool})와 다릅니다")
            if parts:
                problems.append(f"예시 {number}: " + ", ".join(parts))
        if problems:
            shown = problems[:5] + ([f"외 {len(problems) - 5}개 예시"] if len(problems) > 5 else [])
            expected = "·".join(map(str, sorted(data)))
            raise ValueError(
                "; ".join(shown)
                + f". 닫힌 예시의 replay.steps에는 데이터 단계 {expected}번을 하나씩 적습니다"
            )


class CqConfirm(DefinitionModel):
    expected_method_revision: int = Field(ge=1)
