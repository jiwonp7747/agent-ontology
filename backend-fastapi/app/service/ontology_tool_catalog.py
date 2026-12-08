"""내부 시스템 도구와 MCP가 공유하는 명시적 온톨로지 도구 카탈로그."""

from typing import Annotated, Any, Literal

from pydantic import Field, StrictFloat, StrictInt, StringConstraints, model_validator
from pydantic.json_schema import SkipJsonSchema

from app.service.ontology_common_models import MARKDOWN_NOTE
from app.service.ontology_filters import InstanceListQuery
from app.service.ontology_metadata import OntologyMetadataService
from app.service.ontology_metadata_models import (
    RANGE_CONDITION,
    Change,
    Guide,
    LinkAdd,
    LinkDelete,
    LinkUpdate,
    MetadataModel,
    PropertyAdd,
    PropertyDelete,
    PropertyPatch,
    PropertyUpdate,
    RangeCondition,
    Restore,
    Revision,
    TypeCreate,
    TypePatch,
    TypeUpdate,
)
from app.service.ontology_service import OntologyInputError
from app.service.ontology_source_columns import MAX_COLUMNS, read_source_columns
from app.service.ontology_source_tables import MAX_TABLES, read_source_tables
from app.service.ontology_tool_resolve import resolve_arguments


class ListTypes(MetadataModel):
    include_deleted: bool = Field(default=False, strict=True)
    include_hidden: bool = Field(default=False, strict=True)
    # 같은 원본 테이블에 이미 등록한 타입이 있는지 확인할 때 쓰는 필터(대소문자 구분 없음).
    datasource_connection_id: str | None = Field(
        default=None, min_length=1, max_length=128, description="연결 ID 또는 apiName"
    )
    datasource_schema: str | None = Field(default=None, min_length=1, max_length=128)
    datasource_table: str | None = Field(default=None, min_length=1, max_length=128)


class TypeId(MetadataModel):
    object_type_id: str = Field(
        min_length=1, max_length=128, description="타입 ID(UUID) 또는 apiName"
    )


class TypeDetail(TypeId):
    include_deleted: bool = Field(default=False, strict=True)
    include_hidden: bool = Field(default=False, strict=True)


class History(TypeId):
    limit: int = Field(default=50, ge=1, le=100, strict=True)
    offset: int = Field(default=0, ge=0, le=10000, strict=True)


class RevisionDetail(TypeId):
    revision: Revision


class UpdateType(TypeId, TypeUpdate):
    pass


class DeleteType(TypeId, Change):
    pass


class AddProperty(TypeId, PropertyAdd):
    pass


class UpdateProperty(TypeId, PropertyUpdate):
    property_id: str = Field(min_length=1, max_length=128, description="속성 ID 또는 apiName")


class DeleteProperty(TypeId, PropertyDelete):
    property_id: str = Field(min_length=1, max_length=128, description="속성 ID 또는 apiName")


# 링크 도구의 object_type_id는 source 타입이고 expected_revision도 source 타입 기준이다.
class AddLink(TypeId, LinkAdd):
    pass


class UpdateLink(TypeId, LinkUpdate):
    pass


class DeleteLink(TypeId, LinkDelete):
    pass


class RestoreType(TypeId, Restore):
    pass


class SetVisibility(TypeId, Change):
    property_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="속성 ID 또는 apiName. 생략하면 타입 자체를 대상으로 함",
    )
    visible: bool = Field(strict=True)


class SetQueryConstraint(TypeId, Change):
    # 생략한 항목은 현재 값을 유지하고, null을 주면 그 항목만 해제한다.
    range_property_id: str | None = Field(
        default=None, min_length=1, max_length=128, description="date/datetime 속성 ID 또는 apiName"
    )
    max_range_days: int | None = Field(default=None, strict=True, ge=1, le=3660)
    # 최대 행 수는 폐지했다(AGENT-515). 이전 스킬과 대기 중인 변경이 보내도 무시한다.
    max_limit: SkipJsonSchema[Any] = Field(default=None, exclude=True)
    max_hops: int | None = Field(
        default=None,
        strict=True,
        ge=0,
        le=1,
        description=(
            "이 타입 인스턴스에서 따라갈 관계 홉 수. 0이면 관계를 따라가지 않음, 생략은 1. "
            "서버가 직접 읽는 조회(화면·역량 질문 검증)에만 적용되고 "
            "원본 SQL 조인에는 적용되지 않음"
        ),
    )
    guide: Guide | None = Field(
        default=None,
        description="원본 SQL 조회 방법·주의사항·파티션 조건과 그 이유. "
        + MARKDOWN_NOTE
        + " 생략하면 기존 값 유지, null이면 삭제",
    )
    range_condition: RangeCondition | None = Field(default=None, description=RANGE_CONDITION)


# 조회 상세는 속성 전체를 포함한다. 인스턴스 조회 query_objects는 별도로 유지한다.
METADATA_TOOLS = {
    "list_ontology_types": (
        ListTypes,
        "객체 타입 메타데이터 목록. include_deleted로 삭제된 타입 포함. 항목마다 원본 스키마·테이블"
        "(datasourceSchema·datasourceTable), 속성 수(propertyCount), 같은 연결·스키마·테이블을 "
        "쓰는 다른 타입(sameTable)을 준다. datasource_connection_id(ID 또는 apiName)·"
        "datasource_schema·datasource_table로 좁히면 이미 등록한 테이블인지 등록 전에 확인할 수 "
        "있다.",
        None,
    ),
    "get_ontology_type": (
        TypeDetail,
        "object_type_id(UUID)로 타입·속성·직접 연결 관계와 현재 타입 revision 조회. "
        "속성은 PK → 제목 → 나머지(apiName) 순으로 항상 같은 순서다. "
        "관계는 양 방향 정의만 포함하며 인스턴스 데이터 아님. 원본 SQL로 넘어갈 때 쓰는 정보의 "
        "단일 출처: datasource(apiName·dbType), 스키마.테이블, 속성별 물리 컬럼, 관계별 조인 키 "
        "(sourceColumn = targetColumn, sameDatasource가 false면 JOIN 불가), instanceIri(PK 값으로 "
        "인스턴스 IRI를 만드는 규칙). 원본 SQL로 조회하기 전에 조회 제약(query*)과 "
        "queryGuide를 읽고 지킨다.",
        None,
    ),
    "create_ontology_type": (
        TypeCreate,
        "필수 PK·제목 속성을 포함하여 객체 타입과 속성을 r1로 등록.",
        "create_type",
    ),
    "update_ontology_type": (
        UpdateType,
        "객체 타입 정의 수정. apiName 불변. expected_revision 필수.",
        "update_type",
    ),
    "delete_ontology_type": (
        DeleteType,
        "타입 soft delete. 속성·이력 보존. 관계 참조 시 거절.",
        "delete_type",
    ),
    "create_ontology_property": (
        AddProperty,
        "소속 타입에 속성 등록. 타입 전체 revision 증가.",
        "create_property",
    ),
    "update_ontology_property": (
        UpdateProperty,
        "속성 수정. 필수 역할 교체는 companion_changes로 함께 변경.",
        "update_property",
    ),
    "delete_ontology_property": (
        DeleteProperty,
        "속성 soft delete. 관계 참조·필수 역할 유실 시 거절.",
        "delete_property",
    ),
    "create_ontology_link": (
        AddLink,
        "관계 등록. object_type_id는 source 타입, via_property_id는 source 타입에서 대상 타입의 "
        "PK를 가리키는 속성(PK와 data_type 계열이 같아야 함, integer·decimal은 서로 허용). "
        "대상이 복합 PK 타입이면 via_property_id 대신 join_keys=[{via_property_id(source 속성), "
        "target_property_id(대상 속성)}]로 대상 PK 속성 전체를 한 번씩 짝지어야 한다(둘 중 "
        "하나만 보낸다, 짝마다 data_type 계열 일치). 원본 FK가 대상의 UNIQUE 열 묶음(PK + 다른 "
        "열)을 참조하면 join_keys에 PK 전체와 그 열을 함께 짝짓는다. 원본이 같은 Oracle 연결이면 "
        "같은 연결 열의 FK 정의와 다른 짝을 거절한다. 복합 관계를 읽으려면 get_ontology_type에서 "
        "joinKeys 전체를 확인한 뒤 원본 SQL로 모든 짝을 AND로 조인해 조회한다. "
        "source 타입 revision 증가. expected_revision 필수.",
        "create_link",
    ),
    "update_ontology_link": (
        UpdateLink,
        "관계의 표시 이름·역방향 이름·cardinality·설명, 대상 타입(target_type_id)·연결 속성"
        "(via_property_id) 또는 복합 PK 대상의 연결 속성 짝(join_keys, via_property_id와 "
        "택일) 수정. "
        "대상·연결 속성은 등록할 때와 같은 검증(join_keys는 대상 PK 전체 포함, 연결 "
        "속성과 대상 PK의 data_type 계열 일치)을 받는다. apiName과 source 타입은 불변. "
        "link_id·via_property_id·target_type_id는 ID 또는 apiName. object_type_id는 source 타입. "
        "RDF 관계 주소는 source 타입·관계 apiName으로 정해져 바뀌지 않고, 새 대상 타입의 "
        "domain/range는 다음 RDF 승인 때 반영된다.",
        "update_link",
    ),
    "delete_ontology_link": (
        DeleteLink,
        "관계 soft delete. 이력 보존, 같은 apiName 재사용 불가, 타입 복원으로 되살아나지 않음. "
        "object_type_id는 source 타입. 인스턴스 데이터는 변경하지 않음.",
        "delete_link",
    ),
    "list_ontology_revisions": (
        History,
        "타입·속성 묶음의 변경 이력 목록. 삭제된 타입도 조회 가능.",
        None,
    ),
    "get_ontology_revision": (RevisionDetail, "타입 revision의 불변 메타데이터 스냅샷 조회.", None),
    "preview_ontology_restore": (
        RestoreType,
        "묶음 복원 전후 비교와 참조 검증. 저장하지 않음.",
        None,
    ),
    "restore_ontology_type": (
        RestoreType,
        "선택한 revision의 타입·속성 묶음을 새 revision으로 복원. 이후 변경을 되돌림.",
        "restore",
    ),
    "set_ontology_visibility": (
        SetVisibility,
        "타입(property_id 생략) 또는 속성의 에이전트 노출 여부 변경. 접근 제어 아님. "
        "PK·제목·조회 범위·관계 연결 속성은 숨길 수 없음. expected_revision 필수.",
        "update_type",
    ),
    "set_ontology_query_constraint": (
        SetQueryConstraint,
        "타입의 조회 제약 설정. 지정한 항목만 바꾸고 생략한 항목은 유지, null을 주면 그 항목만 "
        "해제. range_property_id(date/datetime 속성 ID 또는 apiName)와 max_range_days는 짝이라 "
        "범위를 걸 때 함께, 해제할 때 둘 다 null로 지정. "
        "max_hops는 이 타입에서 따라갈 관계 홉 수(0|1)로 "
        "서버가 직접 읽는 조회(화면·역량 질문 검증)에만 적용되고 원본 SQL 조인에는 "
        "적용되지 않음. guide는 원본 SQL 조회 안내 글(파티션 키가 범위 속성과 다르면 여기에 적음). "
        "range_condition은 범위 조건 상태(unconfirmed|not_needed|optional|required): "
        "required·optional은 범위 속성과 함께, not_needed·unconfirmed는 범위 속성 해제와 "
        "함께 지정. "
        "expected_revision 필수.",
        "update_type",
    ),
}


class InstanceQuery(InstanceListQuery):
    type: str = Field(min_length=1, max_length=128, strict=True)


PkValue = Annotated[str, StringConstraints(strict=True, max_length=500)] | StrictInt | StrictFloat


class InstanceDetail(MetadataModel):
    type: str = Field(min_length=1, max_length=128, strict=True)
    instance_id: str | None = Field(default=None, min_length=1, max_length=10000, strict=True)
    # 복합 PK 타입은 {PK 속성 apiName: 값}으로 지정할 수 있다. instance_id와 둘 중 하나.
    key: dict[str, PkValue] | None = Field(default=None, min_length=1, max_length=500)
    link_limit: int = Field(default=50, ge=1, le=100, strict=True)
    hops: Literal[0, 1] = 1
    properties: list[str] | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode="after")
    def one_of_id_or_key(self):
        if (self.instance_id is None) == (self.key is None):
            raise ValueError("instance_id와 key 중 하나만 지정하세요")
        return self


class InstanceIriBuild(MetadataModel):
    type: str = Field(min_length=1, max_length=128, strict=True)
    keys: list[PkValue | dict[str, PkValue]] = Field(min_length=1, max_length=100)


class SourceColumns(MetadataModel):
    connection: str = Field(min_length=1, max_length=128, description="연결 ID 또는 apiName")
    schema_name: str = Field(
        min_length=1, max_length=128, alias="schema", description="원본 스키마(소유자) 이름"
    )
    table: str = Field(min_length=1, max_length=128, description="원본 테이블 이름")
    limit: int = Field(default=MAX_COLUMNS, ge=1, le=MAX_COLUMNS, strict=True)


class SourceTables(MetadataModel):
    connection: str = Field(min_length=1, max_length=128, description="연결 ID 또는 apiName")
    schema_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        alias="schema",
        description="생략하면 접근 가능한 스키마 목록, 지정하면 그 스키마의 테이블·뷰 목록",
    )
    query: str | None = Field(default=None, min_length=1, max_length=128, description="이름 검색어")
    limit: int = Field(default=100, ge=1, le=MAX_TABLES, strict=True)


# query_objects·get_ontology_instance는 역량 질문 검증의 서버 관찰 전용이다(MCP 미노출).
READ_TOOLS = {
    "list_ontology_connections": (MetadataModel, "자격정보를 제외한 데이터소스 연결 목록.", None),
    "get_ontology_instance": (
        InstanceDetail,
        "인스턴스 상세와 1홉 관계 조회. instance_id는 조회 결과의 id 그대로(다른 표기는 거절). "
        "정수 속성 값이 2^53-1(9007199254740991)을 넘으면 JSON 숫자 대신 문자열로 옴 "
        "(작은 값은 숫자, 같은 속성에서 섞일 수 있음). "
        "복합 PK 타입은 instance_id 대신 key {PK 속성 apiName: 값}도 쓸 수 있음. "
        "hops=0이면 관계를 따라가지 않음. properties로 돌려받을 "
        "속성 지정. 돌려주지 못한 관계는 truncated.next대로 원본 SQL로 조회. 건너편이 "
        "기간 범위 제약 타입이면 관계로 연결하지 않고(RANGE_CONSTRAINED) 원본 SQL을 직접 "
        "실행하라는 안내(next.action=run_sql)를 줌. 쓰기 없음.",
        None,
    ),
    "build_ontology_instance_iris": (
        InstanceIriBuild,
        "원본 SQL로 얻은 행의 PK 값에서 인스턴스 IRI를 만든다(DB 조회 없음, 최대 100개). keys의 각 "
        "항목은 PK 값(문자열·숫자) 또는 {PK 속성 apiName: 값}. 규칙에 맞지 않는 값은 고치지 않고 "
        "항목별 error로 알림. 돌려받은 iri를 ontology_rdf_traverse의 startIri로 넣으면 그 행에서 "
        "RDF 사실로 이어진다. 쓰기 없음.",
        None,
    ),
    "list_ontology_source_columns": (
        SourceColumns,
        "등록된 연결(ID 또는 apiName)로 원본 DB 카탈로그에서 스키마·테이블의 컬럼을 읽는다. 컬럼 "
        "이름(대소문자 그대로 등록에 쓴다)·원본 자료형·nullable·PK 여부와 순서·제안 data_type"
        "(표에 없으면 null)을 준다. 복합 PK면 compositePrimaryKey=true. 읽기 전용이며 데이터 행은 "
        "읽지 않고 컬럼은 최대 500개(넘으면 truncated). 카탈로그에는 연결 계정이 접근할 수 있는 "
        "객체만 보이므로, 보이지 않으면 이름(대소문자)과 조회 권한을 확인하라는 오류를 준다. "
        "SQream은 PK 정보가 없고 질의를 실제로 검증하지 못했다. 타입 등록 전 컬럼 확인에 쓴다.",
        None,
    ),
    "list_ontology_source_tables": (
        SourceTables,
        "등록된 연결(ID 또는 apiName)로 원본 DB 카탈로그에서 스키마와 테이블·뷰 이름을 읽는다. "
        "schema를 생략하면 접근 가능한 스키마 목록(tableCount), 지정하면 그 스키마의 테이블·뷰 "
        "목록(kind, 통계 기준 rowCountEstimate는 있을 때만 — 최신이 아닐 수 있음)을 준다. query로 "
        "이름을 거르고 최대 200개(넘으면 truncated, 검색어로 좁힌다). 읽기 전용이며 데이터 행은 "
        "읽지 않는다. 카탈로그에는 연결 계정이 접근할 수 있는 객체만 보이고 Oracle은 12.2 이상의 "
        "ORACLE_MAINTAINED로 시스템 스키마를 뺀다. SQream은 질의를 실제로 검증하지 못했다. 고른 "
        "테이블의 컬럼은 list_ontology_source_columns로 읽는다.",
        None,
    ),
    "query_objects": (
        InstanceQuery,
        "논리 타입과 속성 조건으로 인스턴스 조회. 기본 50/최대 100건. "
        "정수 속성 값이 2^53-1(9007199254740991)을 넘으면 JSON 숫자 대신 문자열로 옴 "
        "(작은 값은 숫자, 같은 속성에서 섞일 수 있음). "
        "타입에 조회 제약이 있으면 범위 속성 필터(하한·상한 또는 eq 하나)가 필수. "
        "properties로 돌려받을 속성 지정. "
        "hops=1이면 행마다 정방향 관계 대상을 붙임. link_filters는 정방향 관계 이름별 대상 "
        "타입 조건. 더 있으면 truncated.next로 이어서 조회. 건너편이 기간 범위 제약 타입인 "
        "관계는 연결하지 않음(RANGE_CONSTRAINED). 집계 등 여기서 안 되는 조회는 "
        "get_ontology_type의 물리 정보로 원본 SQL을 쓴다.",
        None,
    ),
}


def metadata_change(name, payload):
    """도구 입력을 메타데이터 변경 (operation, payload, type_id, property_id)로 바꾼다."""
    type_id = getattr(payload, "object_type_id", None)
    if name not in ("set_ontology_visibility", "set_ontology_query_constraint"):
        # create_ontology_type 입력에는 expected_revision이 없으므로 공통값을 만들지 않는다.
        return METADATA_TOOLS[name][2], payload, type_id, getattr(payload, "property_id", None)
    common = {"expected_revision": payload.expected_revision, "reason": payload.reason}
    if name == "set_ontology_visibility":
        if payload.property_id:
            changes = PropertyPatch(is_visible=payload.visible)
            update = PropertyUpdate(**common, changes=changes)
            return "update_property", update, type_id, payload.property_id
        update = TypeUpdate(**common, changes=TypePatch(is_visible=payload.visible))
        return "update_type", update, type_id, None
    # 지정한 항목만 바꾼다(생략=유지, null=해제). 범위 속성과 최대 일수의 짝은 저장 때 검증한다.
    names = {
        "range_property_id": "query_range_property_id",
        "max_range_days": "query_max_range_days",
        "max_hops": "query_max_hops",
        "guide": "query_guide",
        "range_condition": "query_range_condition",
    }
    fields = {
        column: getattr(payload, field)
        for field, column in names.items()
        if field in payload.model_fields_set
    }
    if not fields:
        raise OntologyInputError(
            "바꿀 조회 제약 항목이 없습니다. range_property_id·max_range_days·"
            "max_hops·guide·range_condition 중 바꿀 것을 지정하세요(null은 해제)"
        )
    return "update_type", TypeUpdate(**common, changes=TypePatch(**fields)), type_id, None


def resolve_tool_arguments(name, arguments, service):
    """쓰기 제안 전에 도구 입력의 apiName 지정을 ID로 바꾼다(읽기 도구는 실행 때 같은 변환)."""
    schema = METADATA_TOOLS[name][0]
    payload = schema.model_validate(arguments)
    resolved = resolve_arguments(
        payload, service.repository.read_catalog(), service.data_sources.list_connections()
    )
    return resolved.model_dump(mode="json", exclude_unset=True)


def execute_metadata_tool(name, arguments, service, actor, change_id=None):
    schema, _, operation = {**METADATA_TOOLS, **READ_TOOLS}[name]
    payload = schema.model_validate(arguments)
    named = "object_type_id" in payload.model_fields_set
    if name in METADATA_TOOLS and operation is None and named:
        payload = resolve_arguments(
            payload, service.repository.read_catalog(), service.data_sources.list_connections()
        )
    if name == "list_ontology_connections":
        return service.public_connections()
    if name == "list_ontology_source_tables":
        return read_source_tables(
            service, payload.connection, payload.schema_name, payload.query, payload.limit
        )
    if name == "list_ontology_source_columns":
        return read_source_columns(
            service, payload.connection, payload.schema_name, payload.table, payload.limit
        )
    if name == "get_ontology_instance":
        instance_id = (
            payload.instance_id
            if payload.key is None
            else service.instance_id_from_key(payload.type, payload.key)
        )
        return service.get_instance(
            payload.type, instance_id, payload.link_limit, payload.hops, payload.properties
        )
    if name == "build_ontology_instance_iris":
        return service.build_instance_iris(payload.type, payload.keys)
    if name == "query_objects":
        return service.query_instances(payload.type, payload)
    metadata = OntologyMetadataService(service)
    if operation:
        return metadata.change(*metadata_change(name, payload), actor, change_id)
    if name == "list_ontology_types":
        return metadata.list_types(
            payload.include_deleted,
            payload.include_hidden,
            payload.datasource_connection_id,
            payload.datasource_schema,
            payload.datasource_table,
        )
    if name == "get_ontology_type":
        return metadata.detail(
            payload.object_type_id,
            payload.include_deleted,
            payload.include_hidden,
            ordered=True,
        )
    if name == "list_ontology_revisions":
        return metadata.history(payload.object_type_id, payload.limit, payload.offset)
    if name == "get_ontology_revision":
        return metadata.revision(payload.object_type_id, payload.revision)
    if name == "preview_ontology_restore":
        return metadata.preview_restore(payload.object_type_id, payload)
    raise ValueError("알 수 없는 온톨로지 도구")
