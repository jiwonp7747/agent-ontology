"""닫힌 실행 예시의 실행 명세(AGENT-517). 로직 검증이 모델 없이 다시 실행해 비교한다.

닫힌 예시는 절차의 데이터 단계(원본 SQL, RDF 데이터 도구)를 모두 다시 실행할 수 있게 적는다.
기대 결과는 "개수 + 20개 이하면 전체 집합" 한 가지 형태다.
"""

import json
import re
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from app.service.ontology_common_models import DefinitionModel
from app.service.ontology_rdf_models import RdfTripleCountQuery, RdfTripleListQuery
from app.service.ontology_rdf_traversal_models import RdfTraverse

# 기대 결과에 전체 집합을 담는 최대 개수. 넘으면 개수만 비교한다.
FULL_SET_LIMIT = 20
# 실행기는 셀을 1,024바이트에서 자르고 "…"를 붙인다. 자른 값까지 담는다.
CELL_LIMIT = 1100
REPLAY_SIZE_LIMIT = 32000

RDF_DATA_TOOLS = {
    "ontology_rdf_traverse": RdfTraverse,
    "ontology_rdf_triple_list": RdfTripleListQuery,
    "ontology_rdf_triple_count": RdfTripleCountQuery,
}
# 도구별로 저장할 수 있는 잘림 사유. TIME_LIMIT은 실행마다 결과가 달라 받지 않는다.
TRUNCATION_REASONS = {
    "ontology_rdf_traverse": {"LINK_LIMIT", "DEPTH_LIMIT"},
    "ontology_rdf_triple_list": {"HAS_MORE"},
    "ontology_rdf_triple_count": set(),
}

Cell = str | int | float | bool | None


def _period_value(value):
    if not isinstance(value, str):
        raise ValueError("기간은 YYYY-MM-DD 또는 YYYY-MM-DDTHH:MM:SS 문자열입니다")
    for parse, pattern in (
        (date.fromisoformat, r"\d{4}-\d{2}-\d{2}"),
        (datetime.fromisoformat, r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"),
    ):
        if re.fullmatch(pattern, value):
            try:
                return parse(value)
            except ValueError:
                break
    raise ValueError("기간은 YYYY-MM-DD 또는 YYYY-MM-DDTHH:MM:SS 형식의 실제 날짜여야 합니다")


def period_start(value):
    """반열린 구간 [from, to) 비교용 시각. 날짜는 그날 0시다."""
    parsed = _period_value(value)
    return parsed if isinstance(parsed, datetime) else datetime(*parsed.timetuple()[:3])


class ReplayPeriod(DefinitionModel):
    start: str = Field(
        alias="from", description="기간 시작(포함). YYYY-MM-DD 또는 YYYY-MM-DDTHH:MM:SS"
    )
    end: str = Field(alias="to", description="기간 끝(제외). 시작보다 뒤")

    @field_validator("start", "end")
    @classmethod
    def valid(cls, value):
        _period_value(value)
        return value

    @model_validator(mode="after")
    def ordered(self):
        if period_start(self.start) >= period_start(self.end):
            raise ValueError("기간 끝(to)은 시작(from)보다 뒤여야 합니다")
        return self


class SqlExpect(DefinitionModel):
    count: int = Field(ge=0, description="결과 전체 행 수")
    columns: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        default_factory=list,
        max_length=20,
        description="값을 비교할 열. count가 20 이하면 1개 이상, 넘으면 빈 배열",
    )
    rows: list[dict[str, Cell]] = Field(
        default_factory=list,
        max_length=FULL_SET_LIMIT,
        description="columns 열만 담은 결과 행 전체(순서 무관). count가 20을 넘으면 빈 배열",
    )

    @model_validator(mode="after")
    def full_set(self):
        if self.count > FULL_SET_LIMIT:
            if self.columns or self.rows:
                raise ValueError("행이 20개를 넘으면 columns·rows를 비우고 count만 적습니다")
            return self
        if not self.columns:
            raise ValueError("행이 20개 이하면 비교할 columns를 1개 이상 적습니다")
        if len(set(self.columns)) != len(self.columns):
            raise ValueError("columns에 같은 열을 두 번 적을 수 없습니다")
        if len(self.rows) != self.count:
            raise ValueError("rows는 결과 행 전체(count개)여야 합니다")
        wanted = set(self.columns)
        for row in self.rows:
            if set(row) != wanted:
                raise ValueError("rows의 각 행은 columns의 열만 정확히 담아야 합니다")
            for cell in row.values():
                if isinstance(cell, str) and len(cell) > CELL_LIMIT:
                    raise ValueError(f"기대값 셀은 {CELL_LIMIT:,}자 이하여야 합니다")
        return self


Triple = Annotated[
    list[Annotated[str, Field(min_length=1, max_length=10000)]],
    Field(min_length=3, max_length=3),
]


class RdfExpect(DefinitionModel):
    count: int = Field(
        ge=0, description="traverse·triple_list는 돌려받은 트리플 수, triple_count는 센 값"
    )
    triples: list[Triple] = Field(
        default_factory=list,
        max_length=FULL_SET_LIMIT,
        description="[주어, 술어, 목적어] 전체 집합(순서 무관). 글자 값은 N-Triples 표기. "
        "count가 20을 넘거나 triple_count면 빈 배열",
    )
    truncated: list[Annotated[str, Field(max_length=32)]] = Field(
        default_factory=list,
        max_length=3,
        description="잘림 사유 집합. traverse는 LINK_LIMIT·DEPTH_LIMIT, triple_list는 HAS_MORE",
    )


class SqlReplayStep(DefinitionModel):
    step: int = Field(ge=1, description="procedure 배열에서 1부터 센 source_sql 단계 번호")
    kind: Literal["source_sql"]
    connection: Annotated[str, Field(min_length=1, max_length=128)]
    sql: Annotated[str, Field(min_length=1, max_length=4000)] = Field(
        description="이 예시에서 실제로 실행한 SQL 원문(값 포함)"
    )
    period: ReplayPeriod | None = Field(
        default=None, description="기간 조건. 기간이 없는 조회(기준 정보)는 생략"
    )
    expect: SqlExpect

    @field_validator("sql")
    @classmethod
    def read_only(cls, value):
        if not re.match(r"\s*(select|with)\b", value, re.I):
            raise ValueError("실행 명세의 SQL은 읽기 SQL(SELECT 또는 WITH)이어야 합니다")
        return value


class RdfReplayStep(DefinitionModel):
    step: int = Field(ge=1, description="procedure 배열에서 1부터 센 RDF 데이터 단계 번호")
    kind: Literal["rdf"]
    tool: Literal["ontology_rdf_traverse", "ontology_rdf_triple_list", "ontology_rdf_triple_count"]
    arguments: dict[str, Any] = Field(description="실제로 호출한 인자 그대로(MCP 표기)")
    expect: RdfExpect

    @model_validator(mode="after")
    def runnable(self):
        if "continuation" in self.arguments:
            raise ValueError(
                "continuation으로 이어 읽은 탐색은 그래프 버전에 묶여 다시 실행할 수 없습니다. "
                "처음 쪽을 저장하세요"
            )
        RDF_DATA_TOOLS[self.tool].model_validate(self.arguments)
        reasons = set(self.expect.truncated)
        if len(reasons) != len(self.expect.truncated):
            raise ValueError("truncated에 같은 사유를 두 번 적을 수 없습니다")
        if "TIME_LIMIT" in reasons:
            raise ValueError(
                "시간 제한으로 잘린 탐색은 다시 실행할 때마다 결과가 달라 닫힌 예시로 저장할 수 "
                "없습니다. 깊이나 술어를 줄여 다시 조회하세요"
            )
        allowed = TRUNCATION_REASONS[self.tool]
        if reasons - allowed:
            shown = ", ".join(sorted(allowed)) if allowed else "없음"
            raise ValueError(f"{self.tool}의 truncated에 적을 수 있는 사유: {shown}")
        if self.tool == "ontology_rdf_triple_count":
            if self.expect.triples:
                raise ValueError("triple_count는 count만 적습니다")
        elif self.expect.count > FULL_SET_LIMIT:
            if self.expect.triples:
                raise ValueError("트리플이 20개를 넘으면 triples를 비우고 count만 적습니다")
        elif len(self.expect.triples) != self.expect.count:
            raise ValueError("triples는 돌려받은 트리플 전체(count개)여야 합니다")
        if len({tuple(t) for t in self.expect.triples}) != len(self.expect.triples):
            raise ValueError("triples에 같은 트리플을 두 번 적을 수 없습니다")
        return self


ReplayStep = Annotated[SqlReplayStep | RdfReplayStep, Field(discriminator="kind")]


class Replay(DefinitionModel):
    steps: list[ReplayStep] = Field(
        min_length=1,
        max_length=20,
        description="절차의 데이터 단계(source_sql, RDF 데이터 도구)마다 하나. "
        "메타데이터 읽기·note 단계는 적지 않는다",
    )

    @model_validator(mode="after")
    def bounded(self):
        numbers = [step.step for step in self.steps]
        if len(set(numbers)) != len(numbers):
            raise ValueError("replay.steps에 같은 단계를 두 번 적을 수 없습니다")
        size = len(json.dumps(self.model_dump(mode="json", by_alias=True), ensure_ascii=False))
        if size > REPLAY_SIZE_LIMIT:
            raise ValueError(f"replay는 {REPLAY_SIZE_LIMIT:,}자 이하여야 합니다(지금 {size:,}자)")
        return self
