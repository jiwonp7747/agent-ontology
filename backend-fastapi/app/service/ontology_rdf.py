"""RDF 문법 검증과 승인된 문서 조회. 추론·원격 문서 수집은 수행하지 않는다."""

import hashlib
import json
import os
import selectors
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryFile
from threading import BoundedSemaphore
from time import monotonic

from app.config.settings import get_settings
from app.db.store_protocols import SourceRepository, VocabularyRepository
from app.service.ontology_common import DefinitionError
from app.service.ontology_rdf_parser_worker import BASE_IRI, MAX_BYTES, MAX_OUTPUT_BYTES

_PARSE_SLOTS = BoundedSemaphore(2)
_PARSE_SECONDS = 5


def _run_parser(raw):
    command = [sys.executable, "-I", str(Path(__file__).with_name("ontology_rdf_parser_worker.py"))]
    deadline = monotonic() + _PARSE_SECONDS
    # 제한된 입력 파일을 사용해 stdin 쓰기와 stdout 읽기의 교착을 피한다.
    with TemporaryFile() as source:
        source.write(raw)
        source.seek(0)
        with subprocess.Popen(
            command, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={}
        ) as process:
            try:
                output = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline - monotonic()
                        if remaining <= 0 or not selector.select(remaining):
                            raise subprocess.TimeoutExpired(command, _PARSE_SECONDS)
                        chunk = os.read(
                            process.stdout.fileno(), min(65536, MAX_OUTPUT_BYTES + 1 - len(output))
                        )
                        if not chunk:
                            break
                        output.extend(chunk)
                        if len(output) > MAX_OUTPUT_BYTES:
                            raise DefinitionError(
                                422, "RDF_PARSE_LIMIT", "RDF 검증 출력 한도를 초과했습니다"
                            )
                returncode = process.wait(timeout=max(0, deadline - monotonic()))
                return subprocess.CompletedProcess(command, returncode, bytes(output))
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()


def validate_turtle(turtle):
    try:
        raw = turtle.encode("utf-8")
    except UnicodeEncodeError:
        raise DefinitionError(
            422, "RDF_INVALID_UNICODE", "유효한 UTF-8 원문이 필요합니다"
        ) from None
    if len(raw) > MAX_BYTES:
        raise DefinitionError(413, "RDF_TOO_LARGE", "RDF 원문은 UTF-8 128 KiB 이하여야 합니다")
    if not _PARSE_SLOTS.acquire(blocking=False):
        raise DefinitionError(
            429, "RDF_PARSER_BUSY", "RDF 검증이 진행 중입니다. 다시 시도해 주세요"
        )
    try:
        # -I와 빈 환경으로 서버 자격·PYTHONPATH를 자식 프로세스에 전달하지 않는다.
        result = _run_parser(raw)
    except subprocess.TimeoutExpired:
        raise DefinitionError(422, "RDF_PARSE_LIMIT", "RDF 검증 시간 제한을 초과했습니다") from None
    except OSError:
        raise DefinitionError(
            503, "RDF_PARSER_UNAVAILABLE", "RDF 검증기를 실행할 수 없습니다"
        ) from None
    finally:
        _PARSE_SLOTS.release()
    if result.returncode < 0:
        raise DefinitionError(422, "RDF_PARSE_LIMIT", "RDF 검증 자원 제한을 초과했습니다")
    try:
        detail = json.loads(result.stdout)
        if result.returncode or not isinstance(detail, dict):
            raise ValueError()
        if detail.get("error") == "limit":
            raise DefinitionError(
                422, "RDF_PARSE_LIMIT", "RDF는 5000 triples와 검증 한도 이내여야 합니다"
            )
        if detail.get("error") == "blank":
            raise DefinitionError(
                422,
                "RDF_BLANK_NODE_UNSUPPORTED",
                "이름 없는 노드는 지원하지 않습니다. 전체 IRI를 사용하세요",
            )
        if detail.get("error") == "syntax":
            raise DefinitionError(422, "RDF_INVALID_TURTLE", "Turtle 문법을 확인해 주세요")
        if type(detail.get("tripleCount")) is not int or not 0 <= detail["tripleCount"] <= 5000:
            raise ValueError()
    except (ValueError, TypeError):
        raise DefinitionError(
            503, "RDF_PARSER_UNAVAILABLE", "RDF 검증 결과를 확인할 수 없습니다"
        ) from None
    return {
        "triples": detail.get("triples", []),
        "iris": detail.get("iris", []),
        "predicates": detail.get("predicates", []),
        "classes": detail.get("classes", []),
        "definedTerms": detail.get("definedTerms", []),
        "baseIri": BASE_IRI,
        "validation": {
            "syntax": "valid",
            "tripleCount": detail["tripleCount"],
            "contentSha256": hashlib.sha256(raw).hexdigest(),
        },
    }


def propose_rdf(changes, body, actor, control=None):
    from app.service.ontology_changes import stage_change

    arguments = body.model_dump(
        mode="json", by_alias=True, exclude={"request_id"}, exclude_none=True
    )
    return stage_change(
        changes, "rdf_propose", arguments, actor, request_id=body.request_id, control=control
    )


def propose_bulk_turtle(changes, body, actor, control=None):
    from app.service.ontology_rdf_models import RdfPropose

    arguments = body.model_dump(mode="json", by_alias=True, exclude={"turtle"})
    arguments.update(add=validate_turtle(body.turtle)["triples"], remove=[])
    return propose_rdf(changes, RdfPropose.model_validate(arguments), actor, control)


RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OWL = "http://www.w3.org/2002/07/owl#"
SCHEMA_TYPES = {
    RDFS + "Class",
    OWL + "Class",
    RDF + "Property",
    OWL + "ObjectProperty",
    OWL + "DatatypeProperty",
    OWL + "TransitiveProperty",
    OWL + "SymmetricProperty",
}
SCHEMA_LINKS = {RDFS + x for x in ("subClassOf", "subPropertyOf", "domain", "range")} | {
    OWL + x for x in ("inverseOf", "sameAs", "equivalentClass", "equivalentProperty")
}
SKOS = "http://www.w3.org/2004/02/skos/core#"
# 개념·속성 사이의 의미 연결(동의어·유사·넓은/좁은 개념, AGENT-383). 목적어는 승인된 어휘여야 한다.
SKOS_MATCHES = {
    SKOS + x for x in ("exactMatch", "closeMatch", "relatedMatch", "broadMatch", "narrowMatch")
}
SKOS_LABELS = {SKOS + "altLabel"}  # 같은 뜻의 다른 이름(문자열)
DEFINITION_PREDICATES = (
    SCHEMA_LINKS | SKOS_MATCHES | SKOS_LABELS | {RDF + "type", RDFS + "label", RDFS + "comment"}
)
# 테이블 원천 항(속성·테이블·컬럼 등)에 사용자가 덧붙일 수 있는 것: 설명과 의미 연결만
TABLE_TERM_PREDICATES = (
    SKOS_MATCHES
    | SKOS_LABELS
    | {RDFS + "label", RDFS + "comment", RDFS + "subPropertyOf", OWL + "equivalentProperty"}
)


def _reserved(iri):
    return iri.startswith((RDF, RDFS, OWL))


def validate_triples(
    triples,
    kind,
    vocabulary_triples=(),
    type_classes=frozenset(),
    table_relations=frozenset(),
    table_terms=frozenset(),
    *,
    reject_declaration=True,
):
    """검증은 직접 정의만 사용한다. 엔진 생성 선언은 어휘 승인이 아니다.

    table_terms: 메타데이터에서 계산한 테이블 원천 항(속성·데이터소스·테이블·컬럼·PK·조인 키).
    reject_declaration=False는 이미 저장된 행의 재검증이다. 새 행에만 적용하는 거절 규칙을 건너뛴다.
    """
    from app.service.ontology_rdf_models import RdfTriple
    from app.service.ontology_rdf_table_source import is_mapping_vocabulary

    vocabulary = [
        RdfTriple.model_validate(t).model_dump(exclude_none=True) for t in vocabulary_triples
    ]
    # 등록된 타입의 클래스 주소는 메타데이터에서 읽는 선언된 클래스다(AGENT-283).
    terms = (
        {t["subject"] for t in vocabulary}
        | set(type_classes)
        | set(table_relations)
        | set(table_terms)
    )
    classes = {
        t["subject"]
        for t in vocabulary
        if t["predicate"] == RDF + "type"
        and t["object"]["value"] in {RDFS + "Class", OWL + "Class"}
    } | set(type_classes)
    properties = {
        t["subject"]
        for t in vocabulary
        if t["predicate"] == RDF + "type"
        and t["object"]["value"] in SCHEMA_TYPES - {RDFS + "Class", OWL + "Class"}
    } | set(table_relations)  # 등록된 테이블 관계는 선언된 관계(속성)다
    parsed = [RdfTriple.model_validate(raw).model_dump(exclude_none=True) for raw in triples]
    # 선언된 어휘: 스키마 유형 rdf:type이 저장된 정의나 같은 요청에 있는 주어 + 메타데이터 항(§2.11)
    declared = (
        {
            t["subject"]
            for t in [*vocabulary, *(parsed if kind == "vocabulary" else ())]
            if t["predicate"] == RDF + "type" and t["object"]["value"] in SCHEMA_TYPES
        }
        | set(type_classes)
        | set(table_relations)
        | set(table_terms)
    )
    # 같은 요청에 rdf:type 행이 있는 주어는 선언 누락이 아니라 그 유형 행의 허용 여부로 판단한다.
    typed = {t["subject"] for t in parsed if t["predicate"] == RDF + "type"}
    if kind == "vocabulary":
        # 정의 제안은 새 어휘를 선언할 수 있다(AGENT-280).
        # 같은 제안에서 선언한 주어도 스키마 연결의 목적어가 된다.
        terms |= {t["subject"] for t in parsed}
    result = []
    for t in parsed:
        subject, predicate, obj = t["subject"], t["predicate"], t["object"]
        if kind == "vocabulary":
            if (
                reject_declaration
                and predicate == RDF + "type"
                and (
                    subject in type_classes or subject in table_relations or subject in table_terms
                )
            ):
                raise DefinitionError(
                    422,
                    "RDF_TABLE_TERM_AUTO_DECLARED",
                    "등록된 테이블 타입·관계는 자동 선언됩니다. rdf:type 선언을 제안하지 마세요",
                )
            if reject_declaration and (
                is_mapping_vocabulary(subject)
                or (obj["type"] == "iri" and is_mapping_vocabulary(obj["value"]))
            ):
                raise DefinitionError(
                    422,
                    "RDF_MAPPING_USE_METADATA",
                    "테이블 매핑·조인은 메타데이터(타입·속성·링크)로 등록하세요",
                )
            if (
                reject_declaration
                and subject in table_terms
                and predicate not in TABLE_TERM_PREDICATES
            ):
                raise DefinitionError(
                    422,
                    "RDF_TABLE_TERM_AUTO_DECLARED",
                    "테이블 원천 항에는 설명(label·comment·altLabel)과 의미 연결"
                    "(equivalentProperty·subPropertyOf·skos 매치)만 덧붙일 수 있습니다",
                )
            if (
                reject_declaration
                and predicate == OWL + "sameAs"
                and (
                    subject in table_terms or (obj["type"] == "iri" and obj["value"] in table_terms)
                )
            ):
                raise DefinitionError(
                    422,
                    "RDF_TABLE_TERM_AUTO_DECLARED",
                    "물리 테이블·컬럼은 owl:sameAs로 합칠 수 없습니다. "
                    "같은 뜻은 owl:equivalentProperty나 skos:exactMatch로 표현하세요",
                )
            if predicate in SKOS_MATCHES and (obj["type"] != "iri" or _reserved(obj["value"])):
                raise DefinitionError(
                    422,
                    "RDF_SCHEMA_TERM_FORBIDDEN",
                    "skos 매치의 대상은 사용자 어휘 IRI여야 합니다",
                )
            if predicate in SCHEMA_LINKS and (
                _reserved(subject) or obj["type"] != "iri" or _reserved(obj["value"])
            ):
                raise DefinitionError(
                    422,
                    "RDF_RESERVED_SCHEMA_LINK",
                    "예약 스키마 용어를 사용자 정의에 연결할 수 없습니다",
                )
            if predicate not in DEFINITION_PREDICATES or _reserved(subject):
                raise DefinitionError(
                    422, "RDF_SCHEMA_TERM_FORBIDDEN", "허용된 정의 용어만 사용하세요"
                )
            # 허용 유형 검사를 선언 검사보다 먼저 한다: `X rdf:type ex:Foo`는 선언이 아니라
            # 잘못된 유형이므로 RDF_SCHEMA_TERM_FORBIDDEN으로 알린다.
            if predicate == RDF + "type" and (
                obj["type"] != "iri" or obj["value"] not in SCHEMA_TYPES
            ):
                raise DefinitionError(
                    422, "RDF_SCHEMA_TERM_FORBIDDEN", "허용된 정의 유형이 필요합니다"
                )
            if reject_declaration and subject not in declared and subject not in typed:
                raise DefinitionError(
                    422,
                    "RDF_UNDECLARED_TERM",
                    "선언되지 않은 어휘입니다. 같은 요청에 rdf:type 선언"
                    "(owl:Class·owl:ObjectProperty 등)을 함께 넣으세요",
                    field_issues=[{"subject": subject}],
                )
            if predicate in {RDFS + "label", RDFS + "comment"} | SKOS_LABELS:
                if obj["type"] != "literal":
                    raise DefinitionError(
                        422, "RDF_SCHEMA_TERM_FORBIDDEN", "label/comment는 literal이어야 합니다"
                    )
            if predicate in SCHEMA_LINKS | SKOS_MATCHES and obj["value"] not in (
                declared if reject_declaration else terms
            ):
                raise DefinitionError(
                    422, "RDF_UNREGISTERED_VOCABULARY", "선언된 어휘만 연결할 수 있습니다"
                )
        else:
            if reject_declaration and is_mapping_vocabulary(predicate):
                raise DefinitionError(
                    422,
                    "RDF_MAPPING_USE_METADATA",
                    "테이블 매핑·조인은 메타데이터(타입·속성·링크)로 등록하세요",
                )
            if (
                subject in terms
                or _reserved(subject)
                or (_reserved(predicate) and predicate not in {RDF + "type", RDFS + "label"})
            ):
                raise DefinitionError(
                    422, "RDF_SCHEMA_TERM_FORBIDDEN", "추론 규칙 변경은 정의 제안으로 제출하세요"
                )
            if predicate == RDF + "type":
                if obj["type"] != "iri" or obj["value"] not in classes or _reserved(obj["value"]):
                    raise DefinitionError(
                        422, "RDF_UNREGISTERED_VOCABULARY", "승인된 업무 클래스가 필요합니다"
                    )
            elif predicate == RDFS + "label":
                if obj["type"] != "literal":
                    raise DefinitionError(
                        422, "RDF_SCHEMA_TERM_FORBIDDEN", "label은 literal이어야 합니다"
                    )
            elif predicate not in properties:
                raise DefinitionError(
                    422, "RDF_UNREGISTERED_VOCABULARY", "승인된 관계/속성이 필요합니다"
                )
        result.append(t)
    return result


def validate_vocabulary_candidate(
    rows,
    approved_vocabulary=None,
    type_classes=frozenset(),
    table_relations=frozenset(),
    table_terms=frozenset(),
):
    """rows=[{subject,predicate,object,kind}]; 전체 후보의 정의와 사실을 재검증한다.

    이미 저장된 행이 지금은 없는 메타데이터 항(끊어진 참조)을 가리켜도 승인을 막지 않게,
    호출자는 끊어진 항을 type_classes·table_relations·table_terms에 더해 넘긴다.
    """
    vocabulary = [
        {k: row[k] for k in ("subject", "predicate", "object")}
        for row in rows
        if row["kind"] == "vocabulary"
    ]
    validate_triples(
        vocabulary,
        "vocabulary",
        vocabulary if approved_vocabulary is None else approved_vocabulary,
        type_classes,
        table_relations,
        table_terms,
        reject_declaration=False,  # 이미 저장된 정의는 새 타입 이름과 겹쳐도 승인을 막지 않는다
    )
    validate_triples(
        [
            {k: row[k] for k in ("subject", "predicate", "object")}
            for row in rows
            if row["kind"] == "data"
        ],
        "data",
        vocabulary,
        type_classes,
        table_relations,
        table_terms,
        reject_declaration=False,
    )


def title_key(title):
    import unicodedata

    return " ".join(unicodedata.normalize("NFC", title).casefold().split())


class OntologyRdfService:
    def __init__(
        self,
        repository: SourceRepository,
        graph_cache=None,
        vocabulary_repository: VocabularyRepository | None = None,
    ):
        self.repository = repository
        self.graph_cache = graph_cache
        # 어휘 목록·상세·원본 없음은 그래프 캐시가 아니라 트리플 테이블 질의로 읽는다(AGENT-400).
        self.vocabulary_repository = vocabulary_repository

    def search_sources(self, query="", limit=20, offset=0):
        rows = self.repository.search(title_key(query), limit + 1, offset)
        items = [
            {
                "sourceId": r["source_id"],
                "title": r["title"],
                "sourceType": r.get("source_type") or "document",
                **({"sourceRef": r["source_ref"]} if r.get("source_ref") else {}),
            }
            for r in rows[:limit]
        ]
        return {
            "items": items,
            "limit": limit,
            "offset": offset,
            "hasMore": len(rows) > limit,
            "total": self.repository.count(title_key(query)),
        }

    def similar_sources(self, title, *, exclude_source_id=None):
        from difflib import SequenceMatcher

        key = title_key(title)
        # 부분 일치 후보에서만 유사도를 계산한다. 후보 없음이 자료 부재를 뜻하지 않는다.
        rows = [
            row
            for row in self.repository.search(key, 100, 0)
            if row["source_id"] != exclude_source_id
        ]
        rows.sort(
            key=lambda r: (
                -SequenceMatcher(None, key, title_key(r["title"])).ratio(),
                r["source_id"],
            )
        )
        return [
            {
                "sourceId": r["source_id"],
                "title": r["title"],
                "matchReason": "same_title" if title_key(r["title"]) == key else "similar_title",
            }
            for r in rows[:5]
        ]

    def register_source(self, body):
        from uuid import uuid4

        arguments = body.model_dump(
            mode="json", by_alias=True, exclude={"request_id"}, exclude_none=True
        )
        digest = hashlib.sha256(
            json.dumps(
                arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode()
        ).digest()
        request_id = str(body.request_id)

        def replay(existing):
            if existing["register_digest"] != digest:
                raise DefinitionError(409, "REQUEST_CONFLICT", "같은 requestId의 입력이 다릅니다")
            return {
                "sourceId": existing["source_id"],
                "title": existing["title"],
                "created": False,
                "similarSources": self.similar_sources(
                    existing["title"], exclude_source_id=existing["source_id"]
                ),
            }

        existing = self.repository.find_request(request_id)
        if existing:
            return replay(existing)
        source_id = body.source_id or f"{body.namespace or 'local'}:{uuid4()}"
        if source_id.split(":", 1)[0] == "metadata":
            # metadata 출처는 서버가 메타데이터 항목마다 만든다. 문서 출처가 그 ID를 먼저 차지하면
            # 자동 반영이 출처 종류 충돌로 막힌다. 다른 종류(manual 등)는 기존 문서 ID와 겹칠 수
            # 있어 막지 않고, 겹치면 반영 때 RDF_SOURCE_TYPE_CONFLICT로 알린다.
            raise DefinitionError(
                422,
                "RDF_SOURCE_NAMESPACE_RESERVED",
                "metadata 네임스페이스는 문서 출처에 쓸 수 없습니다",
            )
        existing = self.repository.get(source_id)
        if existing:
            raise DefinitionError(
                409,
                "RDF_SOURCE_EXISTS",
                "이미 등록된 출처입니다. 기존 sourceId를 사용하세요",
                field_issues=[{"sourceId": source_id, "title": existing["title"]}],
            )
        similar = self.similar_sources(body.title)
        value = {
            "source_id": source_id,
            "title": body.title,
            "title_key": title_key(body.title),
            "register_request_id": request_id,
            "register_digest": digest,
        }
        try:
            self.repository.register(value)
        except Exception:
            existing = self.repository.find_request(request_id)
            if existing:
                return replay(existing)
            existing = self.repository.get(source_id)
            if existing:
                raise DefinitionError(
                    409,
                    "RDF_SOURCE_EXISTS",
                    "이미 등록된 출처입니다. 기존 sourceId를 사용하세요",
                    field_issues=[{"sourceId": source_id, "title": existing["title"]}],
                ) from None
            raise
        return {
            "sourceId": source_id,
            "title": body.title,
            "created": True,
            "similarSources": similar,
        }

    def _vocabulary_snapshot(self):
        deadline = monotonic() + get_settings().rdf_read_seconds
        return self.vocabulary_repository.read_snapshot(deadline=deadline)

    def vocabulary(
        self,
        *,
        query=None,
        render=None,
        type_classes=None,
        table_relations=None,
        metadata_refs=None,
    ):
        """어휘 목록. 어휘 = 스키마 유형으로 rdf:type 선언된 주어(직접 행) + 서버 기본·표준 어휘.

        트리플 테이블 해시 인덱스만 읽는다(그래프 캐시를 쓰지 않음, AGENT-400 §2.6).
        - 순서: 서버 어휘 → 선언 유형 순번 → 선언 행 TRIPLE_ID. 한 주어가 유형을 여럿 선언하면
          앞선 유형 하나로만 나온다.
        - query: 이름(rdfs:label·skos:altLabel, 보강 전 설치는 aip:name·aip:apiName) 전체 정확
          일치 또는 IRI 정확 일치. 부분 일치는 지원하지 않는다(AGENT-403).
        - iri: IRI 정확 일치. missingDescription: rdfs:comment가 없는 어휘만.
        type_classes·table_relations·metadata_refs는 이전 호출 호환용이며 쓰지 않는다.
        """
        kind = getattr(query, "kind", None)
        origin = getattr(query, "origin", None)
        text = (getattr(query, "query", "") or "").strip()
        iri = getattr(query, "iri", None)
        contains = getattr(query, "contains", None)
        missing = bool(getattr(query, "missing_description", False))
        limit, offset = (query.limit, query.offset) if query is not None else (500, 0)
        server = [
            entry
            for entry in server_vocabulary()
            if (kind is None or entry["kind"] == kind)
            and (origin is None or entry["origin"] == origin)
            and not missing
            and (not text or text in {entry["iri"], entry["label"]})
            and (iri is None or entry["iri"] == iri)
        ]
        if contains:
            from app.db.ontology_rdf_triple_repository import name_key

            key = name_key(RDFS + "label", {"type": "literal", "value": contains})

            def server_key(entry):
                term = {"type": "literal", "value": entry.get("label") or ""}
                return name_key(RDFS + "label", term) or ""

            server = [entry for entry in server if key in server_key(entry)]
        more = False
        with self._vocabulary_snapshot() as scoped:
            version = scoped.version()
            if contains:
                # 이름 일부: 검색 키 인덱스로 주어 후보를 모은 뒤 어휘 선언이 있는 것만 낸다.
                subjects = scoped.subjects_containing(key, CONTAINS_LIMIT + 1)
                more = len(subjects) > CONTAINS_LIMIT
                found = _search_terms(
                    scoped, text, iri, kind, origin, candidates=set(subjects[:CONTAINS_LIMIT])
                )
                if missing:
                    _decorate(scoped, found)
                    found = [entry for entry in found if not entry.get("description")]
                total = None  # 건수는 세지 않는다(AGENT-403)
                terms = (server + found)[offset : offset + limit]
                more = more or len(server) + len(found) > offset + limit
                if not missing:
                    _decorate(scoped, [entry for entry in terms if entry not in server])
            elif text or iri is not None:
                found = _search_terms(scoped, text, iri, kind, origin)
                if missing:
                    _decorate(scoped, found)
                    found = [entry for entry in found if not entry.get("description")]
                total = len(server) + len(found)
                terms = (server + found)[offset : offset + limit]
                if not missing:
                    # 같은 이름이 많을 수 있어(500만 건 검증 'C25' 944개) 보이는 쪽만 꾸민다.
                    _decorate(scoped, [entry for entry in terms if entry not in server])
            else:
                parts = _declaration_parts(kind, origin)
                # "설명 없음"은 행마다 설명 유무를 확인해 500만 건에서 건수가 느리다(약 11초):
                # 자동으로 세지 않고 termTotal=null로 두며 건수는 GET /vocabulary/count로 센다(U20).
                counts = None if missing else scoped.declaration_counts(parts)
                total = None if missing else len(server) + sum(counts)
                terms = server[offset : offset + limit]
                if len(terms) < limit:
                    rows = scoped.declaration_page(
                        parts, limit - len(terms), max(0, offset - len(server)), missing, counts
                    )
                    found = [_declared_entry(DECLARATION_TYPES[row["ord"]], row) for row in rows]
                    _decorate(scoped, found)
                    terms += found
        data = {
            "graphVersion": str(version),
            "terms": [{k: v for k, v in e.items() if k != "tripleId"} for e in terms],
            "termTotal": total,
            "termLimit": limit,
            "termOffset": offset,
        }
        if contains:
            data["termHasMore"] = more
        return render(data, lambda: None) if render is not None else data

    def vocabulary_count(self, query):
        """어휘 목록과 같은 조건의 건수(누를 때만 센다). "설명 없음" 목록의 건수용이다."""
        if query.missing_description and not query.query.strip() and query.iri is None:
            parts = _declaration_parts(query.kind, query.origin)
            with self._vocabulary_snapshot() as scoped:
                counts = scoped.declaration_counts(parts, True)
                return {"graphVersion": str(scoped.version()), "count": sum(counts)}
        # 그 밖의 조건은 목록이 이미 건수를 함께 센다.
        listing = self.vocabulary(query=query.model_copy(update={"limit": 1, "offset": 0}))
        return {"graphVersion": listing["graphVersion"], "count": listing["termTotal"]}

    def vocabulary_term(self, iri, metadata=None):
        """어휘 상세: 선언·이름·동의어·설명(출처 포함)·스키마 연결(나가는·들어오는)·사용 예.

        선언이 없는 주어도 declared=false로 연다. 설명은 정의서(사용자) 설명이 위, 메타데이터 자동
        설명이 아래다. 각 묶음은 상한까지만 읽고 truncated로 알린다.
        metadata: IRI 하나의 등록 타입 클래스·테이블 관계 정보를 돌려주는 함수
        (OntologyService.rdf_term_metadata). 있으면 typeClass(테이블 요약)·relation(조인 키 요약)을
        붙인다. 이전 어휘 응답의 typeClasses·tableRelations를 IRI 단위로 옮긴 것이다.
        """
        found = metadata(iri) if metadata is not None else {}
        with self._vocabulary_snapshot() as scoped:
            version = scoped.version()
            own = scoped.subject_rows(iri, DETAIL_LIMIT + 1)
            incoming = scoped.object_rows(iri, sorted(SCHEMA_LINKS | SKOS_MATCHES), LINK_LIMIT + 1)
            instances = scoped.object_rows(iri, [RDF + "type"], EXAMPLE_LIMIT)
            uses = scoped.predicate_rows(iri, EXAMPLE_LIMIT)
            truncated = {
                "outgoing": len(own) > DETAIL_LIMIT,
                "incoming": len(incoming) > LINK_LIMIT,
            }
            own, incoming = own[:DETAIL_LIMIT], incoming[:LINK_LIMIT]
            sources = scoped.triple_sources(
                [r["triple_id"] for r in (*own, *incoming, *instances, *uses)]
            )
            entry = {"iri": iri}
            _decorate(scoped, [entry], own)
            extra = {}
            if "typeClass" in found:
                extra["typeClass"] = {**found["typeClass"], **_table_summary(own)}
            if "relation" in found:
                relation = found["relation"]
                # 조인 키 자동 행은 정방향 관계에만 달린다.
                forward = iri if relation["direction"] == "forward" else relation["inverseIri"]
                extra["relation"] = {**relation, "joinKeys": _join_keys(scoped, forward)}

        def item(row):
            return {
                "tripleId": row["triple_id"],
                "subject": row["subject_iri"],
                "predicate": row["predicate_iri"],
                "object": row["object_term"],
                "kind": row["kind"],
                "sources": sources.get(row["triple_id"], []),
            }

        def values(predicate):
            found = [r for r in own if r["predicate_iri"] == predicate]
            found.sort(key=lambda r: (r["kind"] == "metadata", r["triple_id"]))
            return [{"value": r["object_term"]["value"], **item(r)} for r in found]

        declarations = sorted(
            (r for r in own if _declaration_type(r) is not None),
            key=lambda r: (DECLARATION_TYPES.index(_declaration_type(r)), r["triple_id"]),
        )
        shown = {RDF + "type", RDFS + "label", RDFS + "comment", *SKOS_LABELS}
        result = {
            "graphVersion": str(version),
            "iri": iri,
            "declared": bool(declarations),
            "label": entry["label"],
            "labels": values(RDFS + "label"),
            "altLabels": values(SKOS + "altLabel"),
            "descriptions": values(RDFS + "comment"),
            "declarations": [
                {
                    "type": _declaration_type(r),
                    **dict(zip(("kind", "origin"), _classify(r), strict=True)),
                    **item(r),
                }
                for r in declarations
            ],
            "outgoing": [item(r) for r in own if r["predicate_iri"] not in shown],
            "incoming": [item(r) for r in incoming],
            "instances": [item(r) for r in instances],
            "predicateUses": [item(r) for r in uses],
            "truncated": truncated,
            **extra,
        }
        if declarations:
            result["kind"], result["origin"] = _classify(declarations[0])
        server = {e["iri"]: e for e in server_vocabulary()}.get(iri)
        if server is not None:
            result.update(declared=True, kind=server["kind"], origin="server")
            result["label"] = server["label"]
            result["descriptions"].append(
                {"value": server["description"], "kind": "server", "sources": []}
            )
        return result

    def vocabulary_usage(self, iri):
        """위치별(주어·술어·목적어) 현재 직접 행 수. 누를 때만 세는 평범한 COUNT다."""
        with self._vocabulary_snapshot() as scoped:
            return {
                "graphVersion": str(scoped.version()),
                "iri": iri,
                **scoped.usage_counts(iri),
            }

    def dangling(self, metadata_refs):
        """원본 없음: metadata 출처의 식별자가 지금 메타데이터에 없는데 자동 행이 남은 것.

        500만 건 추정에서 metadata 출처가 약 51만 개라 상한을 둔다(500만 건 검증에서 전부
        비교·집계는 시간 제한을 넘었다).
        - 저장된 metadata 출처 식별자(인덱스만)와 지금 메타데이터 식별자를 Python에서 비교한다.
        - 없어진 식별자를 식별자 순으로 DANGLING_CHUNK개씩 보며 자동 행이 남은 출처만
          DANGLING_LIMIT개까지 모은다. 최대 DANGLING_CHECK개까지만 확인한다.
        - danglingTotal: 지금 메타데이터에 없는 metadata 출처 수(이미 행이 모두 지워진 출처 포함).
        - truncated: 행이 남은 출처를 상한 때문에 뺐거나, 확인하지 않은 후보가 남았다.
        legacyMappingSources: 서버 구조 어휘·R2RML 술어를 쓴 사용자 행의 출처별 건수(술어 위치만).
        """
        live = metadata_refs()
        references, truncated = [], False
        with self._vocabulary_snapshot() as scoped:
            version = scoped.version()
            missing = sorted(scoped.metadata_source_refs() - set(live))
            checked = 0
            while (
                checked < len(missing)
                and checked < DANGLING_CHECK
                and len(references) < DANGLING_LIMIT
            ):
                chunk = missing[checked : min(checked + DANGLING_CHUNK, DANGLING_CHECK)]
                checked += len(chunk)
                sources = scoped.metadata_sources_by_ref(chunk)
                found = scoped.source_rows(
                    [row["source_id"] for row in sources], ("metadata",), DANGLING_SCAN
                )
                for row in sources:
                    stats = found.get(row["source_id"])
                    if not stats:
                        continue
                    if len(references) >= DANGLING_LIMIT:
                        truncated = True  # 행이 남은 출처를 상한 때문에 뺐다
                        continue
                    references.append(
                        {
                            "sourceId": row["source_id"],
                            "sourceRef": row["source_ref"],
                            "kind": (row["source_ref"] or "").split(":", 1)[0],
                            "tripleCount": stats["count"],
                            "iris": sorted(set(stats["subjects"]))[:20],
                        }
                    )
            # 확인하지 않은 후보가 남았으면 행이 남은 출처가 더 있을 수 있다.
            truncated = truncated or checked < len(missing)
            legacy = scoped.predicate_sources(MAPPING_PREDICATES, ("data", "vocabulary"))
        return {
            "graphVersion": str(version),
            "danglingReferences": references,
            "danglingTotal": len(missing),
            "truncated": truncated,
            "legacyMappingSources": [
                {"sourceId": source_id, "tripleCount": count}
                for source_id, count in sorted(legacy.items())
            ],
        }


# ontology_rdf_table_source.AIP와 같은 고정 서버 어휘 주소(순환 import를 피해 따로 둔다)
AIP = "https://ontology.local/vocab#"
SCHEMA_TYPE_ORDER = (
    RDFS + "Class",
    OWL + "Class",
    RDF + "Property",
    OWL + "ObjectProperty",
    OWL + "DatatypeProperty",
    OWL + "TransitiveProperty",
    OWL + "SymmetricProperty",
)
# 저장된 자동 행의 rdf:type → 어휘 목록 종류
TABLE_TERM_KINDS = {
    "Datasource": "datasource",
    "Schema": "schema",
    "Table": "table",
    "Column": "column",
    "KeyPart": "keyPart",
    "JoinKey": "joinKey",
}
# 어휘 선언 유형과 목록 순번. 앞선 유형의 선언이 이긴다.
DECLARATION_TYPES = SCHEMA_TYPE_ORDER + tuple(AIP + name for name in TABLE_TERM_KINDS)
DECLARING_KINDS = ("vocabulary", "metadata")
NAME_PREDICATES = (RDFS + "label", SKOS + "altLabel", AIP + "name", AIP + "apiName")
DISPLAY_PREDICATES = (
    RDFS + "label",
    SKOS + "altLabel",
    RDFS + "comment",
    AIP + "name",
    AIP + "apiName",
    AIP + "inSchema",
    AIP + "inTable",
)
SEARCH_LIMIT = 1000  # 이름 정확 일치로 볼 주어 상한(같은 이름의 주어 수)
CONTAINS_LIMIT = 200  # 이름 일부로 볼 주어 상한(넘으면 termHasMore=true, 검색어를 더 구체적으로)
DETAIL_LIMIT = 500
LINK_LIMIT = 200
EXAMPLE_LIMIT = 10
DANGLING_SCAN = 200  # 원본 없음 출처마다 주소 예를 볼 행 수
DANGLING_LIMIT = 200  # 원본 없음 목록에 보일 출처 수
DANGLING_CHUNK = 500  # 한 번에 확인할 없어진 식별자 수
DANGLING_CHECK = 20_000  # 원본 없음 목록을 채우려고 확인할 없어진 식별자 상한
RR = "http://www.w3.org/ns/r2rml#"
# 과거 매핑 어휘: 사용자 행이 술어로 쓴 서버 구조 어휘·R2RML 핵심 술어(술어 해시 인덱스로 센다)
MAPPING_PREDICATES = tuple(
    sorted(
        {
            AIP + name
            for name in (
                "inDatasource",
                "inSchema",
                "inTable",
                "mappedTable",
                "mappedColumn",
                "keyPart",
                "property",
                "position",
                "joinKey",
                "sourceColumn",
                "targetColumn",
                "sourceProperty",
                "targetProperty",
                "sameDatasource",
                "cardinality",
                "apiName",
                "name",
                "dbType",
                "required",
                "queryGuide",
                "rangeCondition",
                "rangeProperty",
                "maxRangeDays",
                "maxHops",
                "constraintUnavailable",
                "joinsWith",
            )
        }
        | {
            RR + name
            for name in (
                "logicalTable",
                "tableName",
                "sqlQuery",
                "subjectMap",
                "predicateObjectMap",
                "predicateMap",
                "objectMap",
                "predicate",
                "object",
                "column",
                "template",
                "constant",
                "class",
                "parentTriplesMap",
                "joinCondition",
                "child",
                "parent",
                "termType",
                "datatype",
            )
        }
    )
)
# 표준 어휘(정의서 허용 술어·유형, U22). 코드 상수이며 DB에 행을 두지 않는다.
STANDARD_VOCABULARY = (
    (RDF + "type", "rdf:type", "standardProperty", "주어가 어떤 클래스·유형인지 선언"),
    (RDFS + "label", "rdfs:label", "standardProperty", "사람이 읽는 이름"),
    (RDFS + "comment", "rdfs:comment", "standardProperty", "어휘 설명"),
    (SKOS + "altLabel", "skos:altLabel", "standardProperty", "같은 뜻의 다른 이름"),
    (RDFS + "subClassOf", "rdfs:subClassOf", "standardProperty", "상위 클래스"),
    (RDFS + "subPropertyOf", "rdfs:subPropertyOf", "standardProperty", "상위 속성·관계"),
    (RDFS + "domain", "rdfs:domain", "standardProperty", "속성·관계의 주어 클래스(정의역)"),
    (RDFS + "range", "rdfs:range", "standardProperty", "속성·관계의 목적어 클래스·자료형(치역)"),
    (OWL + "inverseOf", "owl:inverseOf", "standardProperty", "반대 방향 관계"),
    (OWL + "sameAs", "owl:sameAs", "standardProperty", "같은 대상"),
    (OWL + "equivalentClass", "owl:equivalentClass", "standardProperty", "같은 뜻의 클래스"),
    (OWL + "equivalentProperty", "owl:equivalentProperty", "standardProperty", "같은 뜻의 속성"),
    (SKOS + "exactMatch", "skos:exactMatch", "standardProperty", "같은 개념"),
    (SKOS + "closeMatch", "skos:closeMatch", "standardProperty", "거의 같은 개념"),
    (SKOS + "relatedMatch", "skos:relatedMatch", "standardProperty", "관련 개념"),
    (SKOS + "broadMatch", "skos:broadMatch", "standardProperty", "더 넓은 개념"),
    (SKOS + "narrowMatch", "skos:narrowMatch", "standardProperty", "더 좁은 개념"),
    (RDFS + "Class", "rdfs:Class", "standardClass", "클래스 선언 유형"),
    (OWL + "Class", "owl:Class", "standardClass", "OWL 클래스 선언 유형"),
    (RDF + "Property", "rdf:Property", "standardClass", "속성 선언 유형"),
    (OWL + "ObjectProperty", "owl:ObjectProperty", "standardClass", "대상 사이 관계 선언 유형"),
    (OWL + "DatatypeProperty", "owl:DatatypeProperty", "standardClass", "값 속성 선언 유형"),
    (OWL + "TransitiveProperty", "owl:TransitiveProperty", "standardClass", "추이 관계 선언 유형"),
    (OWL + "SymmetricProperty", "owl:SymmetricProperty", "standardClass", "대칭 관계 선언 유형"),
)


def server_vocabulary():
    """서버 기본 어휘(aip:*) + 표준 어휘. 어휘 목록 맨 앞에 붙는다(origin=server)."""
    from app.service.ontology_rdf_table_source import vocabulary_terms

    return [
        {k: term[k] for k in ("iri", "kind", "origin", "label", "description")} | {"altLabels": []}
        for term in vocabulary_terms()
    ] + [
        {
            "iri": iri,
            "kind": kind,
            "origin": "server",
            "label": label,
            "description": text,
            "altLabels": [],
        }
        for iri, label, kind, text in STANDARD_VOCABULARY
    ]


def _declaration_type(row):
    """선언 행이면 선언 유형, 아니면 None. 서버 구조 유형은 메타데이터 자동 행만 인정한다."""
    obj = row["object_term"]
    if (
        row["predicate_iri"] != RDF + "type"
        or row["kind"] not in DECLARING_KINDS
        or obj["type"] != "iri"
        or obj["value"] not in DECLARATION_TYPES
        or (obj["value"].startswith(AIP) and row["kind"] != "metadata")
    ):
        return None
    return obj["value"]


def _classify(row_or_type, row_kind=None):
    """(종류, 유래). 유래는 선언 행의 KIND와 선언 유형으로 정한다(§2.6 4항)."""
    if isinstance(row_or_type, dict):
        type_iri, row_kind = _declaration_type(row_or_type), row_or_type["kind"]
    else:
        type_iri = row_or_type
    if row_kind == "vocabulary":
        origin = "user"
    elif type_iri == OWL + "Class":
        origin = "table_type"
    elif type_iri == OWL + "ObjectProperty":
        origin = "table_link"
    else:
        origin = "table_mapping"
    if type_iri.startswith(AIP):
        kind = TABLE_TERM_KINDS[type_iri[len(AIP) :]]
    elif type_iri in {RDFS + "Class", OWL + "Class"}:
        kind = "class"
    elif type_iri == OWL + "ObjectProperty" and row_kind == "metadata":
        kind = "relation"
    else:
        kind = "property"
    return kind, origin


def _declaration_parts(kind, origin):
    """어휘 목록의 구간 [(유형 순번, 유형, KIND, 앞선 유형들)]. 거르기에 안 맞는 구간은 뺀다.

    목록 순서: 유형 순번 → 메타데이터 자동 선언 → 사용자 선언 → TRIPLE_ID. 구간마다 목적어+술어
    인덱스(IX_PORDFTRIPLE_OBJ) 범위를 TRIPLE_ID 순으로 읽으므로 깊은 쪽도 그 구간만 훑는다.
    - 메타데이터 구간은 앞선 유형 거르기(NOT EXISTS)를 하지 않는다: 자동 선언은 주어마다 유형이
      하나이고, 사용자는 테이블 원천 항·타입 클래스·관계에 rdf:type을 선언할 수 없다.
    - 사용자 구간만 앞선 유형으로 이미 선언된 주어를 거른다(첫 선언만 보임).
    - 예외(이전 데이터): 메타데이터 선언을 가진 주어에 그보다 앞선 유형의 사용자 선언이 예전에
      저장돼 있으면 두 구간에 모두 나온다.
    """
    parts = []
    for order, type_iri in enumerate(DECLARATION_TYPES):
        allowed = ("metadata",) if type_iri.startswith(AIP) else ("metadata", "vocabulary")
        for row_kind in allowed:
            if (kind is None or _classify(type_iri, row_kind)[0] == kind) and (
                origin is None or _classify(type_iri, row_kind)[1] == origin
            ):
                earlier = DECLARATION_TYPES[:order] if row_kind == "vocabulary" else ()
                parts.append((order, type_iri, row_kind, earlier))
    return parts


def _declared_entry(type_iri, row):
    kind, origin = _classify(type_iri, row["kind"])
    return {"iri": row["subject_iri"], "kind": kind, "origin": origin, "tripleId": row["triple_id"]}


def _search_terms(scoped, text, iri, kind, origin, candidates=None):
    """이름·IRI 정확 일치(와 이름 일부 후보) 주어 가운데 어휘 선언을 가진 것(첫 선언 기준)."""
    if text:
        named = set(scoped.subjects_named(text, NAME_PREDICATES, SEARCH_LIMIT)) | {text}
        candidates = named if candidates is None else candidates & named
    if iri is not None:
        candidates = {iri} if candidates is None else candidates & {iri}
    first = {}
    for row in scoped.rows_by_subject(candidates, (RDF + "type",)):
        type_iri = _declaration_type(row)
        if type_iri is None:
            continue
        rank = (DECLARATION_TYPES.index(type_iri), row["triple_id"])
        if row["subject_iri"] not in first or rank < first[row["subject_iri"]][0]:
            first[row["subject_iri"]] = (rank, type_iri, row)
    found = []
    for _rank, type_iri, row in sorted(first.values(), key=lambda item: item[0]):
        entry = _declared_entry(type_iri, row)
        if (kind is None or entry["kind"] == kind) and (
            origin is None or entry["origin"] == origin
        ):
            found.append(entry)
    return found


def _table_summary(rows):
    """타입 클래스의 매핑 테이블 요약(저장된 aip:mappedTable 자동 행). 없으면 빈 dict."""
    from urllib.parse import unquote

    found = sorted(
        r["object_term"]["value"] for r in rows if r["predicate_iri"] == AIP + "mappedTable"
    )
    if not found:
        return {}
    parts = found[0].split("/")
    return {
        "table": {
            "iri": found[0],
            "datasource": unquote(parts[-3]),
            "schema": unquote(parts[-2]),
            "table": unquote(parts[-1]),
        }
    }


def _join_keys(scoped, relation_iri):
    """정방향 관계의 조인 키 요약 [{position, sourceColumn, targetColumn}](저장된 자동 행)."""
    joins = [
        r["object_term"]["value"]
        for r in scoped.rows_by_subject([relation_iri], (AIP + "joinKey",))
        if r["kind"] == "metadata"
    ]
    if not joins:
        return []
    parts = {}
    for row in scoped.rows_by_subject(
        joins, (AIP + "position", AIP + "sourceColumn", AIP + "targetColumn")
    ):
        name = row["predicate_iri"][len(AIP) :]
        parts.setdefault(row["subject_iri"], {})[name] = row["object_term"]["value"]
    columns = {v for p in parts.values() for k, v in p.items() if k != "position"}
    names = {
        r["subject_iri"]: r["object_term"]["value"]
        for r in scoped.rows_by_subject(sorted(columns), (AIP + "name",))
    }
    keys = [
        {
            "position": int(parts.get(j, {}).get("position", 0)),
            "sourceColumn": names.get(parts.get(j, {}).get("sourceColumn")),
            "targetColumn": names.get(parts.get(j, {}).get("targetColumn")),
        }
        for j in joins
    ]
    return sorted(keys, key=lambda key: key["position"])


def _decorate(scoped, entries, rows=None):
    """한 쪽 어휘의 이름·동의어·설명 첫 줄을 주어+술어 인덱스로 채운다.

    이름: 사용자 rdfs:label → 자동 rdfs:label → aip:name(상위 이름을 이어 `스키마.테이블.컬럼`)
    → aip:apiName → IRI 끝부분. 설명: 정의서 설명이 위, 메타데이터 자동 설명이 아래인 첫 값.
    """
    from urllib.parse import unquote

    iris = [entry["iri"] for entry in entries]
    if rows is None:
        rows = scoped.rows_by_subject(iris, DISPLAY_PREDICATES)
    facts = {}

    def take(found):
        for row in found:
            facts.setdefault(row["subject_iri"], []).append(row)

    take(r for r in rows if r["predicate_iri"] in DISPLAY_PREDICATES)
    parents = {AIP + "inSchema", AIP + "inTable"}
    pending = set(iris)
    for _ in range(3):  # 컬럼 → 테이블 → 스키마
        pending = {
            r["object_term"]["value"]
            for iri in pending
            for r in facts.get(iri, ())
            if r["predicate_iri"] in parents and r["object_term"]["type"] == "iri"
        } - set(facts)
        if not pending:
            break
        take(scoped.rows_by_subject(pending, (RDFS + "label", AIP + "name", *parents)))

    def first(iri, predicate, user_first=True):
        found = [r for r in facts.get(iri, ()) if r["predicate_iri"] == predicate]
        found.sort(key=lambda r: (user_first and r["kind"] == "metadata", r["triple_id"]))
        return found[0]["object_term"]["value"] if found else None

    def label(iri, depth=0):
        value = first(iri, RDFS + "label")
        if value:
            return value
        name, parent = (
            first(iri, AIP + "name"),
            first(iri, AIP + "inSchema") or first(iri, AIP + "inTable"),
        )
        if name and parent and depth < 3:
            return label(parent, depth + 1) + "." + name
        return (
            name
            or first(iri, AIP + "apiName")
            or unquote(iri.rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1])
        )

    for entry in entries:
        iri = entry["iri"]
        entry["label"] = label(iri)
        entry["altLabels"] = sorted(
            r["object_term"]["value"]
            for r in facts.get(iri, ())
            if r["predicate_iri"] == SKOS + "altLabel"
        )
        description = first(iri, RDFS + "comment")
        if description:
            entry["description"] = next(
                (line for line in description.splitlines() if line.strip()), ""
            )
