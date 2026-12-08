"""출처 예약과 typed triple delta의 엄격한 공개 계약."""

import re
import unicodedata
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, field_validator, model_validator
from rdflib import URIRef
from rdflib.term import XSDToPython, _check_well_formed_types

from app.service.ontology_common_models import DefinitionModel

RDF_LANG_STRING = "http://www.w3.org/1999/02/22-rdf-syntax-ns#langString"


def absolute_iri(value):
    if (
        not urlsplit(value).scheme
        or value.startswith("_:")
        or any(c.isspace() or unicodedata.category(c).startswith("C") for c in value)
        or any(c in value for c in '<>"{}|\\^`')
    ):
        raise ValueError("전체 절대 IRI가 필요합니다")
    return value


# 조회 조건에서만 펼치는 잘 알려진 접두사(저장·제안 입력은 전체 IRI 그대로 받는다).
CURIE_PREFIXES = {
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "rdfs": "http://www.w3.org/2000/01/rdf-schema#",
    "owl": "http://www.w3.org/2002/07/owl#",
    "skos": "http://www.w3.org/2004/02/skos/core#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "aip": "https://ontology.local/vocab#",
}
_CURIE = re.compile(r"(rdf|rdfs|owl|skos|xsd|aip):([^\s/][^\s]*)")


def expand_curie(value):
    """`rdf:type`처럼 알려진 접두사로 쓴 조회 값을 전체 IRI로 펼친다. 아니면 그대로 둔다.

    펼치지 않으면 스킴이 `rdf`인 절대 IRI로 통과해 0건이 조용히 나온다.
    """
    found = _CURIE.fullmatch(value)
    return CURIE_PREFIXES[found.group(1)] + found.group(2) if found else value


def stable_source_id(value):
    stable_id = value.partition(":")[2]
    if re.fullmatch(
        r"(?:md5:|sha1:|sha256:|sha512:)"
        r"(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{40}|[0-9a-fA-F]{64}|[0-9a-fA-F]{128})",
        stable_id,
    ):
        raise ValueError("내용 해시 대신 출처의 고정 ID 또는 서버 발급 ID를 사용하세요")
    if (
        len(value.encode("utf-8")) > 512
        or not re.fullmatch(r"[a-z][a-z0-9_-]*:[^\s]+", value)
        or any(unicodedata.category(c).startswith("C") for c in value)
        or "/" in value
        or "\\" in value
    ):
        raise ValueError("sourceId는 namespace:stable-id 형식이어야 합니다")
    return value


XSD = "http://www.w3.org/2001/XMLSchema#"
_INTEGER_TYPES = {
    "integer",
    "nonPositiveInteger",
    "negativeInteger",
    "long",
    "int",
    "short",
    "byte",
    "nonNegativeInteger",
    "unsignedLong",
    "unsignedInt",
    "unsignedShort",
    "unsignedByte",
    "positiveInteger",
}
_DECIMAL = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
_YEAR = r"-?(?:[0-9]{4}|[1-9][0-9]{4,})"
_DATE = rf"(?P<year>{_YEAR})-(?P<month>[0-9]{{2}})-(?P<day>[0-9]{{2}})"
_TIME = r"(?P<hour>[0-9]{2}):(?P<minute>[0-9]{2}):(?P<second>[0-9]{2})(?P<fraction>\.[0-9]+)?"
_ZONE = r"(?P<zone>Z|[+-](?:0[0-9]|1[0-3]):[0-5][0-9]|[+-]14:00)?"
_NAME_START = (
    r"A-Z_a-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u02ff\u0370-\u037d"
    r"\u037f-\u1fff\u200c-\u200d\u2070-\u218f\u2c00-\u2fef\u3001-\ud7ff"
    r"\uf900-\ufdcf\ufdf0-\ufffd\U00010000-\U000effff"
)
_NAME_CHAR = _NAME_START + r".0-9\-\u00b7\u0300-\u036f\u203f-\u2040"


def validate_xsd_lexical(value, name):
    """XSD lexical space is stricter than Python converters; never normalize the input."""
    pattern = None
    if name in _INTEGER_TYPES:
        pattern = r"[+-]?[0-9]+"
    elif name == "decimal":
        pattern = _DECIMAL
    elif name in {"float", "double"}:
        pattern = rf"(?:{_DECIMAL}(?:[eE][+-]?[0-9]+)?|INF|-INF|NaN)"
    elif name == "boolean":
        pattern = r"true|false|1|0"
    elif name in {
        "date",
        "dateTime",
        "dateTimeStamp",
        "time",
        "gYear",
        "gYearMonth",
        "gMonth",
        "gDay",
        "gMonthDay",
    }:
        patterns = {
            "date": _DATE,
            "dateTime": _DATE + "T" + _TIME,
            "dateTimeStamp": _DATE + "T" + _TIME,
            "time": _TIME,
            "gYear": rf"(?P<year>{_YEAR})",
            "gYearMonth": rf"(?P<year>{_YEAR})-(?P<month>[0-9]{{2}})",
            "gMonth": r"--(?P<month>[0-9]{2})",
            "gDay": r"---(?P<day>[0-9]{2})",
            "gMonthDay": r"--(?P<month>[0-9]{2})-(?P<day>[0-9]{2})",
        }
        match = re.fullmatch(patterns[name] + _ZONE, value)
        if not match or (name == "dateTimeStamp" and not match["zone"]):
            raise ValueError()
        parts = match.groupdict()
        year = int(parts.get("year") or "2000")
        month, day = int(parts.get("month") or "1"), int(parts.get("day") or "1")
        leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
        days = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)
        if year == 0 or not 1 <= month <= 12 or not 1 <= day <= days[month - 1]:
            raise ValueError()
        if "hour" in parts:
            hour, minute, second = (int(parts[k]) for k in ("hour", "minute", "second"))
            if hour > 24 or minute > 59 or second > 59:
                raise ValueError()
            if hour == 24 and (
                minute or second or any(c != "0" for c in (parts["fraction"] or "")[1:])
            ):
                raise ValueError()
        return
    elif name in {"duration", "dayTimeDuration", "yearMonthDuration"}:
        if name == "yearMonthDuration":
            pattern = r"-?P(?=[0-9])(?:[0-9]+Y)?(?:[0-9]+M)?"
        else:
            prefix = r"(?:[0-9]+Y)?(?:[0-9]+M)?" if name == "duration" else ""
            pattern = (
                rf"-?P(?=[0-9T]){prefix}(?:[0-9]+D)?"
                r"(?:T(?=[0-9])(?:[0-9]+H)?(?:[0-9]+M)?(?:[0-9]+(?:\.[0-9]+)?S)?)?"
            )
    elif name == "hexBinary":
        pattern = r"(?:[0-9a-fA-F]{2})*"
    elif name == "base64Binary":
        import base64

        compact = re.sub(r"[ \t\r\n]", "", value)
        # Padding bits must be zero as well as using the base64 alphabet.
        if base64.b64encode(base64.b64decode(compact, validate=True)).decode() != compact:
            raise ValueError()
        return
    elif name == "normalizedString":
        pattern = r"[^\t\r\n]*"
    elif name == "token":
        if value != " ".join(value.split()) or any(c in value for c in "\t\r\n"):
            raise ValueError()
        return
    elif name == "language":
        pattern = r"[a-zA-Z]{1,8}(?:-[a-zA-Z0-9]{1,8})*"
    elif name in {
        "Name",
        "NCName",
        "ID",
        "IDREF",
        "ENTITY",
        "NMTOKEN",
        "QName",
        "NOTATION",
        "NMTOKENS",
        "IDREFS",
        "ENTITIES",
    }:
        ncname = rf"[{_NAME_START}][{_NAME_CHAR}]*"
        patterns = {"Name": rf"[:{_NAME_START}][:{_NAME_CHAR}]*", "NMTOKEN": rf"[:{_NAME_CHAR}]+"}
        if name in {"QName", "NOTATION"}:
            pattern = rf"(?:{ncname}:)?{ncname}"
        elif name in {"NMTOKENS", "IDREFS", "ENTITIES"}:
            item = patterns["NMTOKEN"] if name == "NMTOKENS" else ncname
            pattern = rf"{item}(?: {item})*"
        else:
            pattern = patterns.get(name, ncname)
    elif name in {"string", "anyURI"}:
        return
    else:
        raise ValueError("지원하지 않는 XSD 자료형입니다")
    if re.fullmatch(pattern, value) is None:
        raise ValueError()


def validate_lexical(value, datatype):
    # Literal() logs conversion exceptions with raw lexical values. Reuse the pinned
    # RDFLib converters directly, and handle its warning/logging converters locally.
    datatype = URIRef(datatype)
    converter = XSDToPython.get(datatype)
    try:
        if str(datatype).startswith(XSD):
            name = str(datatype)[len(XSD) :]
            validate_xsd_lexical(value, name)
            # Temporal lexical checks cover calendar/timezone semantics without the
            # narrower Python datetime year/hour range. Binary checks are complete.
            if name in {
                "date",
                "dateTime",
                "dateTimeStamp",
                "time",
                "gYear",
                "gYearMonth",
                "gMonth",
                "gDay",
                "gMonthDay",
                "base64Binary",
                "hexBinary",
            }:
                return
        if datatype == URIRef("http://www.w3.org/2001/XMLSchema#boolean"):
            if value not in {"true", "false", "1", "0"}:
                raise ValueError()
            converted = value in {"true", "1"}
        elif datatype == URIRef("http://www.w3.org/1999/02/22-rdf-syntax-ns#HTML"):
            import html5rdf

            parser = html5rdf.HTMLParser(
                tree=html5rdf.treebuilders.getTreeBuilder("dom"), strict=True
            )
            converted = parser.parseFragment(value)
        else:
            converted = converter(value) if converter is not None else value
        if datatype == URIRef(XSD + "long") and not -(2**63) <= converted < 2**63:
            raise ValueError()
        if converter is not None and converted is None:
            raise ValueError()
        checker = _check_well_formed_types.get(datatype)
        if checker is not None and not checker(value, converted):
            raise ValueError()
    except Exception:
        raise ValueError("datatype과 lexical value가 맞지 않습니다") from None


class RdfObject(DefinitionModel):
    type: Literal["iri", "literal"]
    value: str = Field(strict=True)
    datatype: str | None = None
    language: str | None = None

    @model_validator(mode="after")
    def valid_term(self):
        if self.type == "iri":
            absolute_iri(self.value)
            if self.datatype is not None or self.language is not None:
                raise ValueError("IRI에는 datatype/language를 넣지 않습니다")
        else:
            if self.datatype is None:
                raise ValueError("literal에는 datatype이 필요합니다")
            absolute_iri(self.datatype)
            if self.datatype == RDF_LANG_STRING:
                if not self.language or not re.fullmatch(
                    r"[a-zA-Z]+(?:-[a-zA-Z0-9]+)*", self.language
                ):
                    raise ValueError("유효한 language가 필요합니다")
                self.language = self.language.lower()
            elif self.language is not None:
                raise ValueError("language는 rdf:langString에만 허용합니다")
            validate_lexical(self.value, self.datatype)
        return self


class RdfTriple(DefinitionModel):
    subject: str
    predicate: str
    object: RdfObject

    _subject = field_validator("subject")(absolute_iri)
    _predicate = field_validator("predicate")(absolute_iri)


class RdfCreate(DefinitionModel):
    source_id: str
    kind: Literal["data", "vocabulary"] = "data"
    expected_graph_version: str = Field(pattern=r"^(0|[1-9][0-9]*)$")
    add: list[RdfTriple] = Field(default_factory=list, max_length=10000)
    remove: list[RdfTriple] = Field(default_factory=list, max_length=10000)

    _source = field_validator("source_id")(stable_source_id)

    @model_validator(mode="after")
    def no_overlap(self):
        def key(t):
            return t.model_dump_json(exclude_none=True)

        additions, removals = {key(t): t for t in self.add}, {key(t): t for t in self.remove}
        if additions.keys() & removals.keys():
            raise ValueError("같은 트리플을 add와 remove에 넣을 수 없습니다")
        self.add = [additions[k] for k in sorted(additions)]
        self.remove = [removals[k] for k in sorted(removals)]
        return self


class RdfPropose(RdfCreate):
    request_id: UUID


class RdfBulkTurtle(DefinitionModel):
    request_id: UUID
    source_id: str
    kind: Literal["data", "vocabulary"] = "data"
    expected_graph_version: str = Field(pattern=r"^(0|[1-9][0-9]*)$")
    turtle: str = Field(min_length=1, max_length=131072)

    _source = field_validator("source_id")(stable_source_id)


class RdfSourceRegister(DefinitionModel):
    request_id: UUID
    source_id: str | None = None
    namespace: str | None = Field(default=None, max_length=475)
    title: str

    @field_validator("source_id")
    @classmethod
    def source(cls, value):
        return stable_source_id(value) if value is not None else value

    @field_validator("namespace")
    @classmethod
    def namespace_format(cls, value):
        if value is not None and not re.fullmatch(r"[a-z][a-z0-9_-]*", value):
            raise ValueError("유효한 namespace가 필요합니다")
        return value

    @field_validator("title")
    @classmethod
    def normalized_title(cls, value):
        value = unicodedata.normalize("NFC", value.strip())
        if not 1 <= len(value) <= 200 or len(value.encode("utf-8")) > 800:
            raise ValueError("title은 1~200자, UTF-8 800 bytes 이하여야 합니다")
        return value

    @model_validator(mode="after")
    def source_or_namespace(self):
        if self.source_id is not None and self.namespace is not None:
            raise ValueError("sourceId와 namespace 중 하나만 지정합니다")
        return self


def _title(value):
    value = unicodedata.normalize("NFC", value.strip())
    if not 1 <= len(value) <= 200 or len(value.encode("utf-8")) > 800:
        raise ValueError("title은 1~200자, UTF-8 800 bytes 이하여야 합니다")
    return value


class RdfDefinitionItem(DefinitionModel):
    """정의서 항목. add는 새 값, update는 대상 행 ID와 새 값, remove·remove_all은 대상 행 ID만.

    remove는 정의서 출처의 연결만 뗀다(남은 출처가 없으면 삭제). remove_all은 그 행의 모든 출처
    연결을 떼고 행을 지운다(다른 출처가 붙인 사실을 사람이 지울 때, 2026-11-26 사용자 확정 Q1).

    kind를 생략하면 add는 data, update·remove는 대상 행의 분류를 쓴다.
    """

    action: Literal["add", "update", "remove", "remove_all"]
    kind: Literal["data", "vocabulary"] | None = None
    triple_id: UUID | None = None
    subject: str | None = None
    predicate: str | None = None
    object: RdfObject | None = None

    @model_validator(mode="after")
    def shape(self):
        content = (self.subject, self.predicate, self.object)
        if self.action in {"remove", "remove_all"}:
            if self.triple_id is None or any(value is not None for value in content):
                raise ValueError("remove·remove_all은 tripleId만 지정합니다")
            return self
        if any(value is None for value in content):
            raise ValueError("add·update는 subject·predicate·object가 필요합니다")
        if (self.action == "update") != (self.triple_id is not None):
            raise ValueError("tripleId는 update·remove에만 지정합니다")
        absolute_iri(self.subject)
        absolute_iri(self.predicate)
        return self


class RdfDefinitionSource(DefinitionModel):
    # 정의서를 작성·수정한 에이전트·사람이 넣는 출처(없어도 된다. 없으면 승인 때 manual:{작성자}).
    source_type: Literal["chat_session", "skill", "manual", "document"] | None = None
    source_ref: str | None = Field(default=None, min_length=1, max_length=400)

    @model_validator(mode="after")
    def pair(self):
        if (self.source_type is None) != (self.source_ref is None):
            raise ValueError("sourceType과 sourceRef는 함께 지정합니다")
        if self.source_ref is not None and any(
            c.isspace() or unicodedata.category(c).startswith("C") for c in self.source_ref
        ):
            raise ValueError("sourceRef에는 공백·제어 문자를 쓸 수 없습니다")
        # 출처 ID({종류}:{식별자})·SOURCE_REF가 VARCHAR2(512 BYTE)에 들어가도록 바이트로 센다.
        if self.source_ref is not None and len(self.source_ref.encode("utf-8")) > 400:
            raise ValueError("sourceRef는 UTF-8 400 bytes 이하여야 합니다")
        return self


class RdfDefinitionCreate(RdfDefinitionSource):
    title: str
    items: list[RdfDefinitionItem] = Field(default_factory=list, max_length=10000)
    # 반려된 정의서를 복제해 다시 쓸 때의 원본. 첫 스냅샷(r1)에만 남긴다(스키마 변경 없음).
    copied_from: UUID | None = None

    _title = field_validator("title")(_title)


class RdfDefinitionSave(RdfDefinitionSource):
    """항목 전체 저장(작성 중만). 생략한 제목·출처는 유지하고, 출처는 null 쌍으로 지운다."""

    expected_revision: int = Field(ge=1, strict=True)
    title: str | None = None
    items: list[RdfDefinitionItem] = Field(max_length=10000)

    @field_validator("title")
    @classmethod
    def title_text(cls, value):
        return _title(value) if value is not None else value


class RdfDefinitionReview(DefinitionModel):
    request_id: UUID
    expected_revision: int = Field(ge=1, strict=True)


class RdfDefinitionApply(DefinitionModel):
    """변경 목록 작업 rdf_definition_apply의 입력(검토 요청이 만든다)."""

    definition_id: UUID
    definition_revision: int = Field(ge=1, strict=True)


class RdfDefinitionQuery(DefinitionModel):
    status: Literal["drafting", "review", "approved", "rejected"] | None = None
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class RdfVocabularyQuery(DefinitionModel):
    """어휘 목록(terms) 거르기. 저장된 정의 트리플·typeClasses·tableRelations는 거르지 않는다."""

    kind: str | None = Field(default=None, max_length=40)
    origin: Literal["server", "table_type", "table_link", "table_mapping", "user"] | None = None
    query: str = Field(default="", max_length=4000)
    # MCP 목록 도구 기본 50(AGENT-414). REST는 limit을 직접 넘긴다.
    limit: int = Field(default=50, ge=1, le=5000)
    offset: int = Field(default=0, ge=0)


class RdfSourceSearch(DefinitionModel):
    query: str = Field(default="", max_length=200)
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)


class RdfInfer(DefinitionModel):
    @model_validator(mode="before")
    @classmethod
    def no_selection(cls, value):
        if isinstance(value, dict) and ("documentIds" in value or "document_ids" in value):
            from app.service.ontology_common import DefinitionError

            raise DefinitionError(
                422, "RDF_INFERENCE_SELECTION_UNSUPPORTED", "문서 선택 추론은 지원하지 않습니다"
            )
        return value


class RdfTripleCountQuery(DefinitionModel):
    """트리플 목록·건수 조건(AGENT-400 §2.1). 주어·술어·목적어는 값 전체 정확 일치다."""

    view: Literal["current", "deleted"] = "current"
    origin: Literal["extracted", "inferred"] | None = None
    kind: Literal["data", "vocabulary", "metadata"] | None = None
    subject: str | None = Field(default=None, max_length=4000)
    predicate: str | None = Field(default=None, max_length=4000)
    # IRI와 글자 값을 같은 해시로 찾는다. 언어·자료형·종류는 고를 때만 더 거른다.
    object: str | None = Field(default=None, max_length=10000)
    object_type: Literal["iri", "literal"] | None = None
    object_language: str | None = Field(default=None, min_length=1, max_length=100)
    object_datatype: str | None = Field(default=None, min_length=1, max_length=4000)
    source_id: str | None = Field(default=None, min_length=1, max_length=512)

    @field_validator("subject", "predicate", "object")
    @classmethod
    def trimmed(cls, value, info):
        # 앞뒤 공백만 지운다(대소문자는 그대로). 빈 값은 조건 없음이다.
        value = value.strip() if value is not None else None
        if not value:
            return None
        return value if info.field_name == "object" else absolute_iri(expand_curie(value))

    @model_validator(mode="after")
    def consistent(self):
        # 목적어는 글자 값일 수 있어(예: "rdf:type"이라는 글자) objectType=iri일 때만 펼친다.
        if self.object is not None and self.object_type == "iri":
            self.object = expand_curie(self.object)
        if self.object is None and (
            self.object_type or self.object_language or self.object_datatype
        ):
            raise ValueError("objectType·objectLanguage·objectDatatype은 object와 함께 지정합니다")
        if self.view == "deleted" and self.origin == "inferred":
            raise ValueError("삭제된 행 보기는 직접 행(extracted)만 다룹니다")
        return self


class RdfTripleListQuery(RdfTripleCountQuery):
    limit: int = Field(default=50, ge=1, le=200)
    # 500만 건 목표의 마지막 쪽까지 닿도록 상한을 둔다(늦은 행 조회라 인덱스만 읽는다).
    offset: int = Field(default=0, ge=0, le=10_000_000)


class RdfVocabularyFilter(RdfVocabularyQuery):
    """어휘 목록 조건(AGENT-400 §2.6). query는 이름·IRI 전체 정확 일치, contains는 이름 일부
    (AGENT-403), iri는 IRI 정확 일치, missingDescription은 rdfs:comment가 없는 어휘만이다."""

    iri: str | None = Field(default=None, max_length=4000)
    missing_description: bool = False
    # 이름 일부(AGENT-403): 이름 술어 글자 값에 이 글자가 들어 있는 어휘. 건수는 세지 않는다.
    contains: str | None = Field(default=None, max_length=200)

    @field_validator("contains")
    @classmethod
    def contains_text(cls, value):
        value = " ".join((value or "").split())
        if not value:
            return None
        if len(value) < 2:
            raise ValueError("이름 일부는 2글자 이상 입력합니다")
        return value

    @field_validator("iri")
    @classmethod
    def absolute(cls, value):
        value = value.strip() if value is not None else None
        return absolute_iri(expand_curie(value)) if value else None


class RdfVocabularyTerm(DefinitionModel):
    """어휘 상세·사용 개수 대상. 선언이 없는 주소도 연다."""

    iri: str = Field(min_length=1, max_length=4000)
    # MCP 어휘 상세에서만 쓴다: 위치별 사용 수(COUNT 3번)를 함께 센다.
    include_usage: bool = False

    @field_validator("iri")
    @classmethod
    def absolute(cls, value):
        return absolute_iri(expand_curie(value.strip()))


class RdfDangling(DefinitionModel):
    """원본 없음 조회(입력 없음)."""
