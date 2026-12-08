"""ontology_traverse: 질의 에이전트용 짧은 관계 탐색(AGENT-414 조각 다).

`ontology_rdf_traverse`가 트리플·안내를 그대로 주는 것과 달리, 클래스 사이 관계를 한 줄
(from, relation, to, join, cardinality)로 접고 정의 사실(이름·설명·컬럼 대응)과 출처·내부 식별자를
뺀다. 정의는 ontology_describe가 맡는다.

- 등록 타입 클래스의 관계는 메타데이터 `table_relations`에서 읽는다(조인 키·다중성·데이터소스).
- 그 밖의 사실은 저장 그래프 읽기 객체(AGENT-402)로 방문한 노드만 읽는다. 관계 묶음(노드, 술어,
  방향)마다 앞 limit개만 보이고, 더 있으면 more에 보인 수와 전체 수를 싣는다.
- RDF 클래스의 관계는 `P rdfs:domain C`·`P rdfs:range D` 선언을 C -P-> D 한 줄로 접는다.
- 행 IRI는 그 행에 기록된 사실만 같은 모양으로 준다. 행 목록은 조회하지 않는다.
- to가 있으면 깊이 3까지 넓혀 가장 짧은 경로를 주고, 같은 길이 경로가 더 있으면 수와 몇 개를
  더 준다.
- 기한이 가까우면 걷기를 멈추고 그때까지의 결과에 stopped=TIME_LIMIT를 붙인다.
"""

import logging
import re
from copy import copy
from time import monotonic
from typing import Literal
from urllib.parse import quote, unquote

from pydantic import Field, field_validator

from app.config.settings import get_settings
from app.db.ontology_rdf_triple_repository import name_key
from app.service.ontology_common import DefinitionError
from app.service.ontology_common_models import DefinitionModel
from app.service.ontology_link_keys import pairs_for
from app.service.ontology_rdf_graph import check_resource
from app.service.ontology_rdf_models import CURIE_PREFIXES, expand_curie
from app.service.ontology_rdf_relations import LINK_SEGMENT, table_relations
from app.service.ontology_rdf_table_source import AIP, RR, is_table_source_space
from app.service.ontology_service import (
    OntologyError,
    _parse_id,
    _TypeContext,
    _visible,
    instance_id_text,
    instance_values,
    iri_prefix,
    pk_properties,
    range_condition,
    type_class_iri,
)

RDF = CURIE_PREFIXES["rdf"]
RDFS = CURIE_PREFIXES["rdfs"]
OWL = CURIE_PREFIXES["owl"]
SKOS = CURIE_PREFIXES["skos"]
XSD = CURIE_PREFIXES["xsd"]
TYPE, LABEL = RDF + "type", RDFS + "label"
DOMAIN, RANGE = RDFS + "domain", RDFS + "range"
CLASS_TYPES = {OWL + "Class", RDFS + "Class"}
# 정의 사실: 이름·설명·관계 선언. ontology_describe가 보여 준다.
DEFINITION_PREDICATES = {
    LABEL,
    RDFS + "comment",
    RDFS + "isDefinedBy",
    SKOS + "altLabel",
    SKOS + "prefLabel",
    SKOS + "hiddenLabel",
    SKOS + "definition",
    OWL + "inverseOf",
}
INVERSE_OF = OWL + "inverseOf"
DATA_RANGES = {RDFS + "Literal", RDF + "langString", RDF + "PlainLiteral"}
COUNT_CAP = 10000  # more.total을 셀 때의 상한. 넘으면 total=상한, atLeast=true
COUNT_BUDGET = 20  # 호출 하나의 세기 질의 수. 넘으면 total 없이 atLeast=true
SOFT_DEADLINE = 0.8  # 읽기 기한의 이 비율이 지나면 걷기를 멈추고 부분 결과를 준다
PROPERTY_SCAN = 500  # 클래스의 관계 선언(domain·range)을 접을 때 읽는 선언 수 상한
NODE_INFO_LIMIT = 20
PATH_DEPTH = 3  # to가 있으면 depth와 상관없이 이 깊이까지 경로를 찾는다
PATH_ALTERNATIVES = 3  # 길이가 같은 다른 가장 짧은 경로를 이만큼까지 보인다
PATH_COUNT_CAP = 100  # 가장 짧은 경로 수를 셀 때의 상한. 넘으면 pathCountAtLeast
NODE_KINDS = ("class",)  # start·to 이름으로 찾는 종류(노드). 관계 이름과 겹쳐도 모호하지 않다
NOT_READY = object()  # 검색 색인이 아직 없음(이름 찾기는 기다리지 않는다)
logger = logging.getLogger(__name__)
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:\S+$")


class OntologyTraverse(DefinitionModel):
    start: str = Field(min_length=1, max_length=10000)
    to: str | None = Field(default=None, min_length=1, max_length=10000)
    depth: int = Field(default=1, strict=True, ge=1, le=3)
    direction: Literal["outgoing", "incoming", "both"] = "both"
    relations: list[str] | None = Field(default=None, min_length=1, max_length=20)
    limit: int = Field(default=10, strict=True, ge=1, le=50)
    include: list[Literal["evidence"]] = Field(default_factory=list, max_length=1)

    @field_validator("start", "to")
    @classmethod
    def trimmed(cls, value):
        if value is not None and not value.strip():
            raise ValueError("빈 값은 받지 않습니다")
        return value.strip() if value is not None else None

    @field_validator("relations")
    @classmethod
    def clean_relations(cls, values):
        if values is None:
            return None
        # 입력 순서·번호를 그대로 둔다(오류 path relations.N이 입력 번호다).
        if any(not value or not value.strip() for value in values):
            raise ValueError("relations에 빈 값은 받지 않습니다")
        return [value.strip() for value in values]


def compact(iri):
    """잘 알려진 접두사 IRI를 `rdf:type`처럼 줄인다(입력에서도 받는 모양)."""
    for prefix, base in CURIE_PREFIXES.items():
        if iri.startswith(base) and len(iri) > len(base):
            return f"{prefix}:{iri[len(base) :]}"
    return iri


def _looks_iri(value):
    return expand_curie(value) != value or bool(_SCHEME.match(value))


def _key(value):
    return name_key(LABEL, {"type": "literal", "value": value}) or ""


def _constrained(record):
    """ontology_describe의 query 묶음을 먼저 읽어야 하는지.

    기간 범위·안내·홉 0·제약 오류가 있거나, 범위 조건 상태가 아직 미확인이면 true다.
    """
    return bool(
        record.get("query_constraint_error")
        or range_condition(record) != "not_needed"
        or (record.get("query_guide") or "").strip()
        or record.get("query_max_hops") == 0
    )


def _is_data_range(iri):
    return iri.startswith(XSD) or iri in DATA_RANGES


class _Metadata:
    """요청 하나의 메타데이터 문맥: 보이는 타입 클래스, 행 주소 앞부분, 테이블 관계."""

    def __init__(self, bundles):
        self.bundles = {b["object_type"]["api_name"]: b for b in bundles}
        self.classes = {}  # 클래스 IRI → 묶음(보이는 타입만)
        self.prefixes = []  # (행 주소 앞부분, 묶음), 긴 앞부분이 먼저
        for bundle in bundles:
            record = bundle["object_type"]
            if _visible(record):
                self.classes[type_class_iri(record["api_name"])] = bundle
            self.prefixes.append((iri_prefix(record["api_name"]), bundle))
        self.prefixes.sort(key=lambda item: -len(item[0]))
        self.relations = table_relations(bundles)
        self.link_base = iri_prefix(LINK_SEGMENT)
        self._unusable = {}  # 행 IRI → 안내 불가 여부(요청 안에서 한 번만 판단)

    def row_type(self, iri):
        """행 IRI면 그 타입 묶음(숨김 포함), 아니면 None."""
        if iri in self.classes:
            return None
        for prefix, bundle in self.prefixes:
            if iri.startswith(prefix) and len(iri) > len(prefix):
                return bundle
        return None

    def structural(self, iri):
        """테이블 원천·관계 주소 공간(정의 노드). 탐색 노드로 보이지 않는다."""
        return is_table_source_space(iri) or iri.startswith(self.link_base)

    def node(self, iri):
        bundle = self.classes.get(iri)
        row = False
        if bundle is None:
            bundle = self.row_type(iri)
            row = bundle is not None
        if bundle is None:
            return {}
        record = bundle["object_type"]
        if not _visible(record) or (row and self.unusable(iri)):
            return {}
        info = {} if row else {"label": record.get("name") or record["api_name"]}
        if record.get("datasource_schema") and record.get("datasource_table"):
            info["table"] = f"{record['datasource_schema']}.{record['datasource_table']}"
        if _constrained(record):
            info["constrained"] = True
        return info

    def unusable(self, iri):
        """안내하지 않는 행: 숨김·제약 오류 타입이거나 PK 인코딩이 정규 형식이 아닌 행 IRI.

        ontology_rdf_traverse의 TABLE_METADATA_UNAVAILABLE 가지와 같은 판단이다.
        """
        if iri not in self._unusable:
            self._unusable[iri] = self._check_row(iri)
        return self._unusable[iri]

    def _check_row(self, iri):
        bundle = self.row_type(iri)
        if bundle is None:
            return False
        record = bundle["object_type"]
        prefix = iri_prefix(record["api_name"])
        try:
            if not _visible(record):
                return True
            context = _TypeContext(bundle, {})
            tail = iri[len(prefix) :]
            if context.composite:
                instance_values(context.pks, tail)
            else:
                data_type = context.pk["data_type"]
                identifier = instance_id_text(_parse_id(unquote(tail), data_type), data_type)
                if prefix + quote(identifier, safe="") != iri:
                    return True
        except (OntologyError, ValueError, KeyError):
            return True
        return False

    def stops(self, iri):
        """다른 곳에서 만난 행 중 관계를 따라가지 않는 행(안내 불가·기간 필수·홉 0).

        ontology_rdf_traverse의 테이블 가지 규칙과 같다. 시작점이면 따라간다.
        """
        bundle = self.row_type(iri)
        if bundle is None:
            return False
        record = bundle["object_type"]
        return bool(
            self.unusable(iri)
            or (record.get("query_range_property_id") and range_condition(record) == "required")
            or record.get("query_max_hops") == 0
        )

    def join(self, info):
        """정방향 관계의 조인 조건 `f.컬럼 = t.컬럼`(f=출발, t=대상 테이블, 여럿이면 AND), 다중성,
        양끝 연결이 같은지."""
        source = self.bundles[info["sourceType"]]
        target = self.bundles[info["targetType"]]
        link = next(
            item
            for item in source["links"]
            if item["api_name"] == info["apiName"]
            and item["source_type_id"] == source["object_type"]["id"]
            and not item.get("is_deleted")
        )
        props = {p["id"]: p for p in [*source["properties"], *target["properties"]]}
        s_rec, t_rec = source["object_type"], target["object_type"]
        pairs = []
        for via_id, target_id in pairs_for(link, pk_properties(target["properties"])):
            via, tgt = props.get(via_id), props.get(target_id)
            if via is None or tgt is None:
                continue
            # ontology_describe와 같은 별칭: f=출발(edge.from) 테이블, t=대상(edge.to) 테이블
            pairs.append((f"f.{via.get('datasource_column')}", f"t.{tgt.get('datasource_column')}"))
        same = s_rec.get("datasource_connection_id") == t_rec.get("datasource_connection_id")
        return " AND ".join(f"{a} = {b}" for a, b in pairs) or None, link.get("cardinality"), same


class OntologyTraverseService:
    def __init__(self, graph, ontology, search=None):
        # graph.open(deadline=)은 그래프 버전 하나로 고정된 읽기 객체를 연다(AGENT-402).
        # search: 이름 찾기·비슷한 후보(ontology_search 색인). 이름 없이 IRI만 쓰면 필요 없다.
        self.graph, self.ontology, self.search = graph, ontology, search

    # --- 이름 찾기 ----------------------------------------------------------------

    def _resolve_start(self, value, field, meta, problems):
        """IRI(또는 rdf: 같은 접두사 형태)는 그대로, 이름은 어휘의 이름·동의어·API 이름 전체 일치.

        start·to는 노드라 이름으로는 클래스만 찾는다(관계·속성·테이블·컬럼 이름은 보지 않는다.
        데이터 행은 IRI로 준다). 메타데이터와 검색 색인 결과를 합쳐, 이름·동의어 중 대소문자까지
        같은 클래스가 하나뿐이면 그것을 고른다. 아니면 대소문자를 무시한 결과로 보고, 클래스 둘
        이상이면 AMBIGUOUS, 없으면 NOT_FOUND 문제를 problems에 더하고 None이다. 색인은 기다리지
        않는다. 준비 전이면 메타데이터 결과로만 판단하고, 거기서도 없으면 503
        ONTOLOGY_SEARCH_NOT_READY다.
        """
        if _looks_iri(value):
            return expand_curie(value)
        key = _key(value)
        found, exact = {}, set()  # exact: 대소문자까지 같은 이름·동의어
        for iri, bundle in meta.classes.items():
            record = bundle["object_type"]
            names = {record["api_name"], record.get("name") or ""}
            if key in {_key(name) for name in names}:
                label = record.get("name") or record["api_name"]
                found[iri] = {"iri": iri, "kind": "class", "label": label}
                if value in names:
                    exact.add(iri)
        hits = self._search("exact_names", value, NODE_KINDS)
        if hits is NOT_READY and not found:
            raise self._not_ready()
        for hit in hits if isinstance(hits, list) else []:
            found.setdefault(
                hit["iri"], {"iri": hit["iri"], "kind": hit["kind"], "label": hit["label"]}
            )
            if hit.get("exact"):
                exact.add(hit["iri"])
        if len(exact) == 1:
            return next(iter(exact))
        if len(found) == 1:
            return next(iter(found))
        if found:
            candidates = sorted(found.values(), key=lambda item: (item["kind"], item["iri"]))[:3]
            problems.append(
                {
                    "path": field,
                    "error": "AMBIGUOUS",
                    "message": f"이름 '{value}'이(가) 어휘 {len(found)}개에 맞습니다. "
                    "candidates의 IRI로 고르세요",
                    "candidates": candidates,
                }
            )
            return None
        problems.append(self._not_found(value, field, NODE_KINDS))
        return None

    def _search(self, method, *args):
        """검색 색인 조회. 색인이 아직 없으면(ONTOLOGY_SEARCH_NOT_READY) 기다리지 않고 NOT_READY다.

        색인 조회가 다른 이유로 실패하면 경고만 남기고 빈 결과(메타데이터 결과로만 판단)다.
        """
        if self.search is None:
            return []
        try:
            return getattr(self.search, method)(*args)
        except DefinitionError as error:
            if error.reason == "ONTOLOGY_SEARCH_NOT_READY":
                return NOT_READY
            logger.warning("ontology_traverse 이름 찾기 색인 조회 실패: %s", error.reason)
            return []
        except Exception:
            logger.warning("ontology_traverse 이름 찾기 색인 조회 실패", exc_info=True)
            return []

    @staticmethod
    def _not_ready():
        return DefinitionError(
            503,
            "ONTOLOGY_SEARCH_NOT_READY",
            "이름을 찾을 검색 색인을 준비하고 있습니다. 잠시 후 다시 부르거나 IRI로 지정하세요",
        )

    def _not_found(self, value, field, kinds):
        # 비슷한 후보(이름 일부 검색 포함)는 원문 2~200자일 때만 찾는다. 긴 IRI·문장 입력이
        # 후보 검색 때문에 실패하지 않게 한다.
        hits = self._search("similar", value, kinds, 3) if 2 <= len(value) <= 200 else []
        return {
            "path": field,
            "error": "NOT_FOUND",
            "message": f"'{value}'에 해당하는 어휘가 없습니다",
            "candidates": hits if isinstance(hits, list) else [],
        }

    def _resolve_relations(self, values, meta, problems):
        """관계 필터: IRI·접두사 형태 또는 이름(관계 API 이름·이름·동의어, 대소문자 무시).

        같은 이름의 관계가 여러 타입에 있으면 모두 거른다(필터라 하나로 고르지 않는다).
        """
        if values is None:
            return None
        wanted = set()
        for index, value in enumerate(values):
            if _looks_iri(value):
                wanted.add(expand_curie(value))
                continue
            key = _key(value)
            matched = {
                iri
                for iri, info in meta.relations.items()
                if key in {_key(info["apiName"]), _key(info.get("name") or "")}
            }
            hits = self._search("exact_names", value, ("relation", "property"))
            if hits is NOT_READY and not matched:
                raise self._not_ready()
            matched |= {hit["iri"] for hit in (hits if isinstance(hits, list) else [])}
            if not matched:
                problems.append(
                    self._not_found(value, f"relations.{index}", ("relation", "property"))
                )
            wanted |= matched
        return wanted

    @staticmethod
    def _raise(problems):
        """start·to·relations 문제를 한 번에 알린다. 모두 AMBIGUOUS일 때만 409, 아니면 404."""
        ambiguous = all(p["error"] == "AMBIGUOUS" for p in problems)
        raise DefinitionError(
            409 if ambiguous else 404,
            "ONTOLOGY_TERM_AMBIGUOUS" if ambiguous else "ONTOLOGY_TERM_NOT_FOUND",
            "이름이 여러 어휘에 맞습니다. candidates의 IRI로 다시 부르세요"
            if ambiguous
            else "어휘를 찾지 못했습니다. candidates나 ontology_search로 찾으세요",
            field_issues=problems,
        )

    # --- 탐색 ---------------------------------------------------------------------

    def traverse(self, body):
        seconds = get_settings().rdf_read_seconds
        deadline = monotonic() + seconds
        soft = monotonic() + seconds * SOFT_DEADLINE
        ontology = self.ontology
        if ontology is not None:
            ontology = copy(ontology)
            ontology.repository = copy(ontology.repository)
            ontology.repository.deadline = deadline
        try:
            # 메타데이터·이름 찾기는 그래프 연결을 열기 전에 한다(동시 요청의 풀 교착 방지,
            # ontology_rdf_traverse와 같은 순서).
            bundles = (
                sorted(
                    ontology.repository.list_type_bundles(),
                    key=lambda item: item["object_type"]["id"],
                )
                if ontology is not None
                else []
            )
            meta = _Metadata(bundles)
            problems = []
            start = self._resolve_start(body.start, "start", meta, problems)
            goal = (
                self._resolve_start(body.to, "to", meta, problems) if body.to is not None else None
            )
            wanted = self._resolve_relations(body.relations, meta, problems)
            if problems:
                self._raise(problems)
            with self.graph.open(deadline=deadline) as reader:
                walk = _Walk(reader, meta, body, wanted, soft)
                return walk.run(start, goal)
        except TimeoutError:
            raise DefinitionError(
                422,
                "RDF_TRAVERSAL_LIMIT",
                "순회 시간 제한을 초과했습니다. depth·limit·relations로 범위를 줄여 다시 부르세요",
            ) from None


class _Walk:
    """요청 하나의 너비 우선 탐색. 간선 키는 (from, relation IRI, to)."""

    def __init__(self, reader, meta, body, wanted, soft_deadline):
        self.reader, self.meta, self.body = reader, meta, body
        self.wanted, self.soft_deadline = wanted, soft_deadline
        both = body.direction == "both"
        self.directions = ("outgoing", "incoming") if both else (body.direction,)
        self.evidence = "evidence" in body.include
        self.info = {}  # IRI → {"label", "class"}(저장 그래프의 rdf:type·rdfs:label)
        self.edges = {}  # 키 → 간선
        self.iri_ends = {}  # 키 → 간선 끝 중 IRI 노드(글자 값 제외)
        self.more = []
        self.counts = 0
        self.stopped = None

    def _late(self):
        """기한이 가까우면 걷기를 멈춘다(그때까지 결과를 준다). 메모리 예산은 계속 본다."""
        check_resource()
        if self.stopped is None and monotonic() >= self.soft_deadline:
            self.stopped = "TIME_LIMIT"
        return self.stopped is not None

    # 노드 정보 -------------------------------------------------------------------

    def _load_info(self, iris):
        fresh = [iri for iri in dict.fromkeys(iris) if iri not in self.info]
        if not fresh:
            return
        for iri in fresh:
            self.info[iri] = {"label": None, "class": False}
        groups = self.reader.edges(fresh, ("outgoing",), [TYPE, LABEL], NODE_INFO_LIMIT)
        for (node, predicate, _direction), rows in sorted(groups.items()):
            check_resource()
            entry = self.info[node[1]]
            for row in rows:
                obj = row["object"]
                if predicate == TYPE and obj["type"] == "iri" and obj["value"] in CLASS_TYPES:
                    entry["class"] = True
                elif predicate == LABEL and obj["type"] == "literal" and entry["label"] is None:
                    entry["label"] = obj["value"]

    def _is_class(self, iri):
        return iri in self.meta.classes or self.info.get(iri, {}).get("class", False)

    # 간선 -------------------------------------------------------------------------

    def _edge(self, source, relation_iri, target, relation=None, value=False, **extra):
        """(키, 간선, IRI 끝). value=True면 한쪽 끝이 글자 값이라 노드가 아니다."""
        # relationLabel은 _finish에서 채운다(저장 그래프 관계 이름은 노드 정보와 같이 읽는다).
        name = relation or compact(relation_iri)
        edge = {"from": source, "relation": name, "relationLabel": name, "to": target}
        edge.update({k: v for k, v in extra.items() if v is not None})
        key = (source, relation_iri, target)
        if value:
            # 글자 값 간선은 들어오는 방향에 없다(주어는 항상 IRI). 노드 쪽은 from이다.
            return key, edge, (source,)
        return key, edge, (source, target)

    def _allowed(self, relation_iri):
        return self.wanted is None or relation_iri in self.wanted

    def _sources(self, rows):
        titles = []
        for row in rows:
            for ref in row.get("sources", ()):
                if ref["title"] not in titles:
                    titles.append(ref["title"])
        return titles[:3]

    def _more(self, node, predicate, direction, shown, count=None):
        """잘린 관계 하나. count가 None이면 total 없이 atLeast(보인 것보다 많다)만 둔다."""
        item = {
            "node": node,
            "relation": compact(predicate),
            "relationLabel": compact(predicate),
            "direction": "out" if direction == "outgoing" else "in",
            "shown": shown,
        }
        if count is None:
            item["atLeast"] = True
        else:
            total, at_least = count
            item["total"] = total
            if at_least:
                item["atLeast"] = True
        item["_predicate"] = predicate  # 표시 이름을 찾을 때만 쓰고 _finish에서 뺀다
        self.more.append(item)

    def _count(self, node, predicate, direction):
        """(total, atLeast). 호출당 세기 수·기한을 넘으면 None(세지 않는다)."""
        if self.counts >= COUNT_BUDGET or self._late():
            return None
        self.counts += 1
        total = self.reader.count(node, predicate, direction, COUNT_CAP)
        return total, total >= COUNT_CAP

    def _metadata_edges(self, node):
        """등록 타입 클래스의 테이블 관계. 관계 하나는 정방향(출발 타입 → 대상 타입) 한 줄이다.

        outgoing은 이 클래스가 출발인 관계, incoming은 대상인 관계, both는 둘 다다. 역방향 이름으로
        relations를 걸러도 같은 줄이 걸린다.
        """
        if node not in self.meta.classes:
            return []
        out = []
        for iri, info in sorted(self.meta.relations.items()):
            if info["direction"] != "forward":
                continue
            ends = []
            if "outgoing" in self.directions:
                ends.append(info["domain"])
            if "incoming" in self.directions:
                ends.append(info["range"])
            if node not in ends:
                continue
            if not (self._allowed(iri) or self._allowed(info["inverseIri"])):
                continue
            join, cardinality, same = self.meta.join(info)
            extra = {"join": join, "cardinality": cardinality}
            if not same:
                extra["sameDatasource"] = False
            if self.evidence:
                extra["sources"] = ["metadata"]
            out.append(
                self._edge(info["domain"], iri, info["range"], relation=info["apiName"], **extra)
            )
        return out

    def _collapse(self, node, predicate, rows, truncated, probe):
        """클래스로 들어오는 `P rdfs:domain|range C` 선언을 C -P-> D(D -P-> C) 한 줄로 접는다.

        relations에 rdfs:domain(rdfs:range)을 넣으면 접은 줄 모두가 걸린다(more 안내 값).
        """
        if truncated and not probe:
            rows = self.reader.page(node, predicate, "incoming", 0, PROPERTY_SCAN)
        scan_capped = len(rows) >= PROPERTY_SCAN
        whole = self._allowed(predicate)
        properties = [
            row["subject"]["value"]
            for row in rows
            if row["subject"]["type"] == "iri" and not self.meta.structural(row["subject"]["value"])
        ]
        properties = [p for p in dict.fromkeys(properties) if whole or self._allowed(p)]
        if not properties:
            return []
        if self._late():
            return []
        other = RANGE if predicate == DOMAIN else DOMAIN
        ends = self.reader.edges(properties, ("outgoing",), [other], NODE_INFO_LIMIT)
        out = []
        for prop in properties:
            for row in ends.get((("iri", prop), other, "outgoing"), []):
                end = row["object"]
                if end["type"] != "iri" or _is_data_range(end["value"]):
                    continue  # 값 속성은 정의(컬럼)다
                pair = (node, end["value"])
                source, target = pair if predicate == DOMAIN else pair[::-1]
                extra = {"sources": self._sources([row])} if self.evidence else {}
                out.append(self._edge(source, prop, target, **extra))
        if len(out) > self.body.limit:
            if not probe:
                side = "outgoing" if predicate == DOMAIN else "incoming"
                self._more(node, predicate, side, self.body.limit, (len(out), scan_capped))
            out = out[: self.body.limit]
        return out

    def _predicates(self, iris):
        """DB에 넘길 술어 조건: relations(클래스가 있으면 접기용 domain·range 포함)."""
        if self.wanted is None:
            return None
        predicates = set(self.wanted)
        if any(self._is_class(iri) for iri in iris):
            predicates |= {DOMAIN, RANGE}
        return sorted(predicates)

    def _expand(self, nodes, probe=False):
        """노드들의 간선 [(키, 간선, IRI 끝)]. probe면 more를 남기지 않는다(frontier 판정용)."""
        iris = list(dict.fromkeys(nodes))
        self._load_info(iris)
        limit = self.body.limit
        result = []
        if self._late():
            return result
        for node in iris:
            result.extend(self._metadata_edges(node))
        groups = dict(self.reader.edges(iris, self.directions, self._predicates(iris), limit + 1))
        if "incoming" not in self.directions and not self._late():
            # 나가는 쪽만 볼 때도 클래스의 관계 선언(P rdfs:domain C)은 들어오는 행이다.
            groups.update(self.reader.edges(iris, ("incoming",), [DOMAIN], limit + 1))
        for (term, predicate, direction), rows in sorted(groups.items()):
            if self._late():
                break
            node = term[1]
            truncated = len(rows) > limit
            rows = rows[:limit]
            if predicate in (DOMAIN, RANGE):
                collapse = direction == "incoming" and self._is_class(node)
                wanted_side = "outgoing" if predicate == DOMAIN else "incoming"
                if collapse and wanted_side in self.directions:
                    result.extend(self._collapse(node, predicate, rows, truncated, probe))
                continue
            if (
                predicate in DEFINITION_PREDICATES
                or predicate.startswith((AIP, RR))
                or not self._allowed(predicate)
            ):
                continue
            kept = []
            for row in rows:
                other = row["object"] if direction == "outgoing" else row["subject"]
                if other["type"] == "iri":
                    value = other["value"]
                    if self.meta.structural(value):
                        continue
                    if (
                        predicate == TYPE
                        and direction == "outgoing"
                        and value.startswith((RDF, RDFS, OWL))
                    ):
                        continue  # 클래스·속성 선언
                elif other["type"] == "literal":
                    if self._is_class(node):
                        continue  # 클래스의 글자 값은 정의다
                    value = other["value"]
                else:
                    continue
                source, target = (node, value) if direction == "outgoing" else (value, node)
                extra = {"value": other["type"] == "literal"}
                if self.evidence:
                    extra["sources"] = self._sources([row])
                    if row.get("origin") == "inferred":
                        extra["inferred"] = True
                kept.append(self._edge(source, predicate, target, **extra))
            result.extend(kept)
            if truncated and kept and not probe:
                count = self._count(node, predicate, direction)
                self._more(node, predicate, direction, len(kept), count)
        return result

    # 걷기 -------------------------------------------------------------------------

    def run(self, start, goal):
        """너비 우선으로 깊이마다 걷는다. to가 있으면 depth와 상관없이 PATH_DEPTH까지 넓히고,
        to에 처음 닿은 깊이에서 멈춰 가장 짧은 경로를 준다."""
        seen, parents = {start: 0}, {}  # parents: 노드 → [(한 깊이 앞 노드, 간선 키)]
        level, stopped = [start], []
        for depth in range(PATH_DEPTH if goal is not None else self.body.depth):
            if self._late():
                break
            expand = [n for n in level if n == start or not self.meta.stops(n)]
            stopped.extend(n for n in level if n not in expand)
            following = []
            for key, edge, ends in self._expand(expand):
                if key not in self.edges:
                    self.edges[key], self.iri_ends[key] = edge, ends
                source, _relation, target = key
                for here, end in ((source, target), (target, source)):
                    if seen.get(here) != depth or end not in ends:
                        continue
                    if end not in seen:
                        seen[end] = depth + 1
                        following.append(end)
                    if seen[end] == depth + 1 and (here, key) not in parents.setdefault(end, []):
                        parents[end].append((here, key))
            if self.stopped is not None:
                # 이 깊이를 다 읽지 못했다. 펼친 노드도 다시 부를 수 있게 frontier에 둔다.
                level = expand + following
                break
            level = following
            if goal is not None and goal in seen:
                break
        result = {"start": start}
        if goal is None:
            return self._finish(result, list(self.edges), self._frontier(level + stopped))
        result["to"] = goal
        if goal not in seen:
            result["found"] = False
            if self.stopped is not None:
                return self._finish(result, [], self._frontier(level + stopped))
            # 다 걸었는데 없다. 따라가지 않은 행(stopped)만 frontier로 남기고, 잘린 관계(more)
            # 너머의 경로는 보지 못했을 수 있다고 알린다.
            result["notFound"] = f"{PATH_DEPTH}단계 안에 연결 없음" + (
                "(잘린 관계 너머는 보지 못함)" if self.more else ""
            )
            if self.more:
                result["truncatedRelations"] = len(self.more)
            self.more = []
            return self._finish(result, [], self._frontier(stopped))
        parents = self._merge_reverse(parents)
        paths = self._paths(start, goal, parents)
        count, at_least = self._path_count(start, goal, parents)
        # 보인 범위 안의 수다. 다 읽지 못했거나 잘린 관계가 있으면 더 있을 수 있다.
        at_least = at_least or self.stopped is not None or bool(self.more)
        on_path = {start, goal} | {
            end for path in paths for key in path for end in self.iri_ends[key]
        }
        self.more = [item for item in self.more if item["node"] in on_path]
        result["found"] = True
        others = [key for path in paths[1:] for key in path]
        result = self._finish(result, paths[0], [], others)
        if count > 1 or at_least:
            result["pathCount"] = count
            if at_least:
                result["pathCountAtLeast"] = True
        if count > 1:
            result["alternatives"] = [[self.edges[key] for key in path] for path in paths[1:]]
        return result

    def _merge_reverse(self, parents):
        """같은 노드 쌍을 방향만 바꿔 잇는 간선(대칭 관계·역관계 추론 행)은 한 부모로 센다.

        관계 묶음 {r, r의 역관계}가 같으면 방향과 상관없이 같은 연결이다. 역관계는 메타데이터 관계의
        짝과 저장 그래프의 owl:inverseOf에서 읽는다.
        """
        relations = sorted({key[1] for entries in parents.values() for _here, key in entries})
        inverse = {}
        for iri in relations:
            info = self.meta.relations.get(iri)
            if info is not None:
                inverse.setdefault(iri, set()).add(info["inverseIri"])
        if relations and not self._late():
            directions = ("outgoing", "incoming")
            groups = self.reader.edges(relations, directions, [INVERSE_OF], NODE_INFO_LIMIT)
            for (term, _predicate, direction), rows in groups.items():
                for row in rows:
                    other = row["object"] if direction == "outgoing" else row["subject"]
                    if other["type"] == "iri":
                        inverse.setdefault(term[1], set()).add(other["value"])
        merged = {}
        for node, entries in parents.items():
            kept, marks = [], set()
            for here, key in entries:
                mark = (here, frozenset({key[1], *inverse.get(key[1], ())}))
                if mark not in marks:
                    marks.add(mark)
                    kept.append((here, key))
            merged[node] = kept
        return merged

    @staticmethod
    def _paths(start, goal, parents):
        """가장 짧은 경로 [간선 키] 1 + PATH_ALTERNATIVES개. 첫 경로는 처음 만난 부모를 따른다."""
        found = []

        def back(node, tail):
            if len(found) > PATH_ALTERNATIVES:
                return
            if node == start:
                found.append(tail)
                return
            for here, key in parents[node]:
                back(here, [key, *tail])

        back(goal, [])
        return found

    @staticmethod
    def _path_count(start, goal, parents):
        """가장 짧은 경로 수(PATH_COUNT_CAP에서 멈춤)와 상한에 닿았는지."""
        memo = {start: 1}

        def count(node):
            if node not in memo:
                memo[node] = min(PATH_COUNT_CAP, sum(count(here) for here, _key in parents[node]))
            return memo[node]

        total = count(goal)
        return total, total >= PATH_COUNT_CAP

    def _frontier(self, candidates):
        """더 걸을 수 있는 노드: 마지막 깊이·멈춘 행 중 아직 보이지 않은 간선이 있는 것.

        숨김·PK 형식 오류 행은 넣지 않는다. 시간 제한으로 멈췄으면 다시 읽지 않고 남은 노드를 준다.
        """
        candidates = [c for c in dict.fromkeys(candidates) if not self.meta.unusable(c)]
        if not candidates or self._late():
            return candidates
        open_nodes = set()
        for key, _edge, ends in self._expand(candidates, probe=True):
            if key not in self.edges:
                open_nodes.update(n for n in ends if n in candidates)
        if self.stopped is not None:
            return candidates  # 판정 도중 기한이 가까워졌다. 다 읽지 못했으니 그대로 준다
        return [c for c in candidates if c in open_nodes]

    def _relation_label(self, iri):
        """관계 표시 이름: 테이블 관계는 등록 이름(역방향 IRI면 역방향 이름), 그 밖은 rdfs:label.

        없으면 None이다(부르는 쪽이 relation 값으로 대신한다).
        """
        info = self.meta.relations.get(iri)
        if info is not None:
            return info.get("name") or info["apiName"]
        return self.info.get(iri, {}).get("label")

    def _finish(self, result, keys, frontier, other_keys=()):
        """keys는 edges, other_keys(다른 가장 짧은 경로)는 nodes에만 더한다."""
        ends = [result["start"]] + ([result["to"]] if "to" in result else [])
        for key in [*keys, *other_keys]:
            ends.extend(self.iri_ends[key])
        ends = list(dict.fromkeys(ends + frontier))
        relations = {key[1] for key in [*keys, *other_keys]}
        relations |= {item["_predicate"] for item in self.more}
        if not self._late():
            # 저장 그래프 관계의 rdfs:label도 노드 정보와 같은 읽기로 가져온다.
            stored = sorted(iri for iri in relations if iri not in self.meta.relations)
            self._load_info(ends + stored)
        for key in [*keys, *other_keys]:
            edge = self.edges[key]
            edge["relationLabel"] = self._relation_label(key[1]) or edge["relation"]
        for item in self.more:
            item["relationLabel"] = self._relation_label(item.pop("_predicate")) or item["relation"]
        nodes = {}
        for iri in ends:
            entry = self.meta.node(iri)
            label = self.info.get(iri, {}).get("label")
            if "label" not in entry and label and not self.meta.unusable(iri):
                entry = {"label": label, **entry}
            nodes[iri] = entry
        result.update(
            {
                "edges": [self.edges[key] for key in keys],
                "nodes": nodes,
                "more": self.more,
                "frontier": frontier,
                "graphVersion": self.reader.graph_version,
            }
        )
        if self.stopped is not None:
            result["stopped"] = self.stopped
        return result
