"""메타데이터 API·시스템 도구·MCP가 공유하는 입력 계약."""

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel
from pydantic.json_schema import SkipJsonSchema

from app.service.ontology_common_models import MARKDOWN_NOTE

Identifier = Annotated[
    str, StringConstraints(strict=True, pattern=r"^[A-Za-z_][A-Za-z0-9_$#]*$", max_length=128)
]
Name = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)
]
DataType = Literal["string", "integer", "decimal", "boolean", "date", "datetime"]
Cardinality = Literal["many_to_one", "one_to_one"]
Description = Annotated[str | None, Field(max_length=20000)]
# 조회 안내 글. 앞뒤 공백을 떼고 검사한다(공백만 있는 글은 받지 않는다).
Guide = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
Revision = Annotated[int, Field(strict=True, ge=1)]
TYPE_DESCRIPTION = "타입이 나타내는 개념 설명. " + MARKDOWN_NOTE
RangeCondition = Literal["unconfirmed", "not_needed", "optional", "required"]
RANGE_CONDITION = (
    "범위 조건 상태. unconfirmed=아직 확인하지 않음(조건을 임의로 붙이지 않고 미확인을 알림), "
    "not_needed=기간 조건 불필요(식별자와 행 상한으로 조회), optional=질문에 기간이 있을 때만 "
    "범위 속성에 조건, required=범위 속성에 기간 조건 필수(기간이 없으면 부족한 조건을 설명). "
    "optional·required는 범위 속성이 있어야 하고 unconfirmed·not_needed는 범위 속성이 없어야 함. "
    "null이면 범위 속성 유무로 정함(있으면 required, 없으면 unconfirmed)"
)
QUERY_GUIDE = "원본 SQL 조회 방법·주의사항·파티션 조건과 그 이유. " + MARKDOWN_NOTE
# 한 번에 함께 고칠 수 있는 다른 속성 수(주 대상 속성 제외).
MAX_COMPANION_CHANGES = 50


class MetadataModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, alias_generator=to_camel)

    @field_validator("*", mode="after")
    @classmethod
    def text_bytes(cls, value, info):
        limits = {
            "name": 200,
            "inverse_name": 200,
            "status": 200,
            "visibility": 200,
            "point_of_contact": 200,
            "datasource_schema": 128,
            "datasource_table": 128,
            "datasource_column": 128,
            "api_name": 128,
        }
        if info.field_name in limits and isinstance(value, str):
            if len(value.encode("utf-8")) > limits[info.field_name] or any(
                ord(c) < 32 for c in value
            ):
                raise ValueError(
                    "메타데이터 문자열의 바이트 길이 또는 제어 문자가 올바르지 않습니다"
                )
        return value


class PropertyCreate(MetadataModel):
    api_name: Identifier
    name: Name
    data_type: DataType
    datasource_column: Identifier
    required: bool = Field(default=False, strict=True)
    is_title: bool = Field(default=False, strict=True)
    is_primary_key: bool = Field(default=False, strict=True)
    is_visible: bool = Field(default=True, strict=True)
    description: Description = None


class PropertyPatch(MetadataModel):
    name: Name | None = None
    data_type: DataType | None = None
    datasource_column: Identifier | None = None
    required: bool | None = Field(default=None, strict=True)
    is_title: bool | None = Field(default=None, strict=True)
    is_primary_key: bool | None = Field(default=None, strict=True)
    is_visible: bool | None = Field(default=None, strict=True)
    # 설명만 null로 지울 수 있다.
    description: Description = None

    @field_validator(
        "name",
        "data_type",
        "datasource_column",
        "required",
        "is_title",
        "is_primary_key",
        "is_visible",
    )
    @classmethod
    def no_explicit_null(cls, value):
        if value is None:
            raise ValueError("속성 필드를 null로 변경할 수 없습니다")
        return value


class JoinKey(MetadataModel):
    """복합 관계의 연결 속성 짝: source 속성 ↔ 대상 속성(ID 또는 apiName).

    짝의 대상 속성 묶음은 대상 PK 전체이거나 PK 전체를 포함하는 UNIQUE 열 묶음이다(AGENT-359).
    """

    via_property_id: str = Field(min_length=1, max_length=128, description="source 타입의 속성")
    target_property_id: str = Field(
        min_length=1, max_length=128, description="대상 타입의 속성(PK 또는 UNIQUE 묶음의 열)"
    )


JoinKeys = Annotated[list[JoinKey], Field(min_length=1, max_length=500)]


class LinkCreate(MetadataModel):
    api_name: Identifier
    name: Name
    inverse_api_name: Identifier
    inverse_name: Name
    target_type_id: str = Field(
        min_length=1, max_length=128, description="대상 타입의 ID 또는 apiName"
    )
    via_property_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="source 타입의 참조 속성 ID 또는 apiName(대상 PK가 하나일 때)",
    )
    join_keys: JoinKeys | None = Field(
        default=None,
        description="복합 관계: 연결 속성↔대상 속성 짝 목록(대상 PK 전체 포함, via_property_id와 "
        "택일)",
    )
    cardinality: Cardinality
    description: Description = None

    @model_validator(mode="after")
    def one_reference_form(self):
        if (self.via_property_id is None) == (self.join_keys is None):
            raise ValueError("via_property_id와 join_keys 중 하나만 지정하세요")
        return self


class LinkPatch(MetadataModel):
    # apiName과 source 타입은 바꿀 수 없다(RDF 관계 주소가 이름에 묶여 있다). 대상 타입과 연결
    # 속성은 함께 또는 하나만 바꿀 수 있고 등록할 때와 같은 검증을 받는다.
    name: Name | None = None
    inverse_name: Name | None = None
    cardinality: Cardinality | None = None
    description: Description = None
    target_type_id: str | None = Field(default=None, min_length=1, max_length=128)
    via_property_id: str | None = Field(default=None, min_length=1, max_length=128)
    join_keys: JoinKeys | None = Field(default=None)

    @field_validator(
        "name", "inverse_name", "cardinality", "target_type_id", "via_property_id", "join_keys"
    )
    @classmethod
    def no_explicit_null(cls, value):
        if value is None:
            raise ValueError("관계 필드를 null로 변경할 수 없습니다")
        return value

    @model_validator(mode="after")
    def one_reference_form(self):
        if "via_property_id" in self.model_fields_set and "join_keys" in self.model_fields_set:
            raise ValueError("via_property_id와 join_keys는 함께 지정할 수 없습니다")
        return self


class TypePatch(MetadataModel):
    name: Name | None = None
    description: Description = Field(default=None, description=TYPE_DESCRIPTION)
    datasource_connection_id: str | None = Field(default=None, min_length=1, max_length=128)
    datasource_schema: Identifier | None = None
    datasource_table: Identifier | None = None
    status: str | None = None
    visibility: str | None = Field(
        default=None, description="사용 안 함(호환 보존). 노출 여부는 is_visible을 사용합니다."
    )
    point_of_contact: str | None = None
    edits_enabled: bool | None = Field(default=None, strict=True)
    is_visible: bool | None = Field(default=None, strict=True)
    # 조회 제약은 null로 해제한다. 범위 속성과 최대 일수는 함께 지정해야 한다.
    query_range_property_id: str | None = Field(default=None, min_length=1, max_length=128)
    query_max_range_days: int | None = Field(default=None, strict=True, ge=1, le=3660)
    # 최대 행 수는 폐지했다(AGENT-515). 이전 화면·스킬이 보내도 거절하지 않고 무시한다.
    query_max_limit: SkipJsonSchema[Any] = Field(default=None, exclude=True)
    # 이 타입의 인스턴스에서 더 따라갈 수 있는 관계 홉 수. null이면 1이다.
    query_max_hops: int | None = Field(default=None, strict=True, ge=0, le=1)
    # 조회 방법·주의사항·파티션 조건의 이유를 적는 자유 서술. 타입 설명(개념)과 구분한다.
    query_guide: Guide | None = Field(default=None, description=QUERY_GUIDE)
    query_range_condition: RangeCondition | None = Field(default=None, description=RANGE_CONDITION)

    @field_validator(
        "name",
        "datasource_connection_id",
        "datasource_schema",
        "datasource_table",
        "edits_enabled",
        "is_visible",
    )
    @classmethod
    def no_explicit_null(cls, value):
        if value is None:
            raise ValueError("필수 필드를 null로 변경할 수 없습니다")
        return value


class TypeCreate(MetadataModel):
    api_name: Identifier
    name: Name
    description: Description = Field(default=None, description=TYPE_DESCRIPTION)
    datasource_connection_id: str = Field(
        min_length=1, max_length=128, description="연결 ID 또는 apiName"
    )
    datasource_schema: Identifier
    datasource_table: Identifier
    properties: list[PropertyCreate] = Field(min_length=1, max_length=500)


class Change(MetadataModel):
    expected_revision: Revision
    reason: str = Field(default="", max_length=2000, description="변경 사유. " + MARKDOWN_NOTE)


class TypeUpdate(Change):
    changes: TypePatch


class PropertyAdd(Change):
    property: PropertyCreate


class PropertyUpdate(Change):
    changes: PropertyPatch
    # 필수 역할을 다른 속성으로 옮길 때 같은 트랜잭션에서 함께 수정한다.
    companion_changes: dict[str, PropertyPatch] = Field(
        default_factory=dict, max_length=MAX_COMPANION_CHANGES
    )


class PropertyDelete(Change):
    companion_changes: dict[str, PropertyPatch] = Field(
        default_factory=dict, max_length=MAX_COMPANION_CHANGES
    )


class LinkAdd(Change):
    link: LinkCreate


class LinkUpdate(Change):
    link_id: str = Field(min_length=1, max_length=128, description="관계 ID 또는 apiName")
    changes: LinkPatch


class LinkDelete(Change):
    link_id: str = Field(min_length=1, max_length=128, description="관계 ID 또는 apiName")


class Restore(Change):
    target_revision: Revision
