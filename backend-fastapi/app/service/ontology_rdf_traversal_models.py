"""상태 없는 RDF 순회와 관계 페이지 입력 계약."""

import re
from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.service.ontology_common_models import DefinitionModel


def absolute_iri(value):
    if not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", value) or value.startswith("_:"):
        raise ValueError("절대 IRI가 필요합니다")
    if any(c.isspace() or ord(c) < 32 or c in '<>"{}|\\^`' for c in value):
        raise ValueError("유효한 IRI가 필요합니다")
    return value


class RdfContinuation(DefinitionModel):
    kind: Literal["relation_page"]
    node_iri: str = Field(min_length=1)
    predicate: str = Field(min_length=1)
    direction: Literal["outgoing", "incoming"]
    offset: int = Field(strict=True, ge=0, le=10000)
    snapshot_fingerprint: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")

    @field_validator("node_iri", "predicate")
    @classmethod
    def valid_iri(cls, value):
        return absolute_iri(value)


class RdfTraverse(DefinitionModel):
    start_iri: str | None = Field(default=None, min_length=1)
    type: str | None = Field(default=None, min_length=1, max_length=128)
    instance_id: str | None = Field(default=None, min_length=1, max_length=10000)
    depth: int = Field(default=3, strict=True, ge=0, le=5)
    predicates: list[str] | None = Field(default=None, max_length=100)
    direction: Literal["outgoing", "incoming", "both"] = "outgoing"
    link_limit: int = Field(default=20, strict=True, ge=1, le=100)
    continuation: RdfContinuation | None = None

    @field_validator("start_iri")
    @classmethod
    def valid_start(cls, value):
        return absolute_iri(value) if value is not None else None

    @field_validator("predicates")
    @classmethod
    def valid_predicates(cls, values):
        return sorted({absolute_iri(value) for value in values}) if values is not None else None

    @model_validator(mode="after")
    def starting_point(self):
        if self.start_iri is not None:
            if self.type is not None or self.instance_id is not None:
                raise ValueError("시작점은 startIri 또는 type+instanceId 중 하나입니다")
        elif self.type is None or self.instance_id is None:
            raise ValueError("startIri 또는 type+instanceId가 필요합니다")
        return self
