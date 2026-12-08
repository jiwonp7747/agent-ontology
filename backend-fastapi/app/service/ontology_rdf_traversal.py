"""저장 그래프를 방문한 노드만 DB에서 읽으며 순회한다(AGENT-402)."""

import hashlib
from copy import copy
from time import monotonic
from urllib.parse import quote, unquote

from app.config.settings import get_settings
from app.service.ontology_common import DefinitionError
from app.service.ontology_rdf_graph import check_resource, encode_json, thaw
from app.service.ontology_rdf_relations import (
    LINK_SEGMENT,
    relations_of_type,
    table_relations,
)
from app.service.ontology_rdf_table_source import is_table_source_space, metadata_refs
from app.service.ontology_service import (
    OntologyError,
    OntologyTypeNotFoundError,
    _parse_id,
    _TypeContext,
    _visible,
    instance_id_text,
    instance_iri_info,
    instance_values,
    iri_prefix,
    range_condition,
    type_class_iri,
)


def _key(value, check=check_resource):
    return encode_json(thaw(value, check), check, sort_keys=True, default=str).decode()


def _term(term):
    return term["type"], term["value"]


class OntologyRdfTraversalService:
    def __init__(self, graph, ontology=None):
        # graph.open(deadline=)은 그래프 버전 하나로 고정된 읽기 객체를 연다
        # (ontology_rdf_graph_reader).
        self.graph, self.ontology = graph, ontology

    def _start(self, body):
        if body.start_iri is not None:
            return body.start_iri
        if self.ontology is None:
            raise DefinitionError(422, "RDF_INVALID_START", "타입 시작점은 메타데이터가 필요합니다")
        try:
            context = self.ontology._context(body.type)
            if context.composite:
                instance_values(context.pks, body.instance_id)
                tail = body.instance_id
            else:
                value = instance_id_text(
                    _parse_id(body.instance_id, context.pk["data_type"]), context.pk["data_type"]
                )
                tail = quote(value, safe="")
        except (OntologyError, ValueError, KeyError):
            raise DefinitionError(
                422, "RDF_INVALID_START", "공개 타입과 유효한 PK 시작점이 필요합니다"
            ) from None
        return iri_prefix(context.api_name) + tail

    def _table_branch(
        self, iri, metadata, relations=None, source_terms=frozenset(), orphans=frozenset()
    ):
        """테이블 행 IRI를 만나면 조회하지 않고 직접 조회 안내만 돌려준다."""
        # TODO(AGENT-281): 써 보면서 서버가 테이블을 조회할지, 안내 형태를 어떻게 할지 다시 정한다.
        relations = relations if relations is not None else table_relations(metadata)
        if iri in orphans:
            # 원본 없음: 자동 행은 남아 있고 계속 걷지만, 만든 메타데이터 항목이 삭제됐음을 알린다.
            return {
                "source": "table",
                "iri": iri,
                "missingSource": True,
                "truncated": {
                    "reason": "METADATA_SOURCE_MISSING",
                    "returned": 0,
                    "next": None,
                    "message": "이 자동 행을 만든 메타데이터 항목이 삭제되었습니다(원본 없음). "
                    "정의서로 다른 항목에 다시 연결하거나 지우세요",
                },
            }
        if iri in source_terms:
            return None  # 저장된 테이블 원천 노드는 저장 간선을 계속 따라간다
        if is_table_source_space(iri):
            return {
                "source": "table",
                "iri": iri,
                "dangling": True,
                "truncated": {
                    "reason": "METADATA_REFERENCE_MISSING",
                    "returned": 0,
                    "next": None,
                    "message": "저장된 자동 행에 없는 테이블·컬럼·속성입니다(숨김·이름 변경 등). "
                    "이 주소를 가리키는 사실은 끊어진 참조입니다",
                },
            }
        if iri in relations:
            return self._relation_branch(iri, metadata, relations[iri])
        if iri.startswith(iri_prefix(LINK_SEGMENT)):
            # 관계 주소 공간(~link는 타입 이름이 될 수 없다)인데 지금 쓸 수 없는 관계(숨김·삭제)
            return {
                "source": "table",
                "iri": iri,
                "targetRelation": True,
                "truncated": {
                    "reason": "TABLE_METADATA_UNAVAILABLE",
                    "returned": 0,
                    "next": None,
                    "message": "숨김·삭제되었거나 등록되지 않은 테이블 관계는 안내하지 않습니다",
                },
            }
        for bundle in metadata:
            record = bundle["object_type"]
            prefix = iri_prefix(record["api_name"])
            is_class = iri == type_class_iri(record["api_name"])  # 타입의 클래스 주소(AGENT-283)
            if not is_class and not iri.startswith(prefix):
                continue
            branch = {"source": "table", "iri": iri, "targetType": record["api_name"]}
            if is_class:
                branch["targetClass"] = True
            try:
                if not _visible(record):
                    raise OntologyTypeNotFoundError(record["api_name"])
                context = _TypeContext(bundle, {})
                tail = iri[len(prefix) :]
                if is_class:
                    identifier = None  # 클래스 주소에는 행 PK가 없다
                elif context.composite:
                    instance_values(context.pks, tail)  # 정규 인코딩·값 형식까지 검사한다
                    identifier = tail
                else:
                    raw = unquote(tail)
                    identifier = instance_id_text(
                        _parse_id(raw, context.pk["data_type"]), context.pk["data_type"]
                    )
                    if prefix + quote(identifier, safe="") != iri:
                        raise ValueError()
                ranged = context.range_required
                reason, message = (
                    ("TABLE_QUERY_GUIDE", "이 타입 클래스의 행 목록은 서버가 조회하지 않습니다")
                    if is_class
                    else ("RANGE_CONSTRAINED", "기간 범위 제약이 있는 타입입니다")
                    if ranged
                    else ("HOP_RULE", "자동 관계 확장이 허용되지 않는 타입입니다")
                    if context.max_hops == 0
                    else ("TABLE_QUERY_GUIDE", "서버는 테이블 행을 조회하지 않습니다")
                )
                following = {
                    "action": "run_sql",
                    "targetType": record["api_name"],
                    "iri": iri,
                    "rangeConstrained": ranged,
                    "readFirst": {
                        "tool": "get_ontology_type",
                        "arguments": {"object_type_id": context.type_id},
                    },
                    # 조회로 얻은 행의 PK로 IRI를 만들어 순회를 다시 시작하는 방법
                    "instanceIri": instance_iri_info(record, context.pks),
                    "iriTool": {
                        "tool": "build_ontology_instance_iris",
                        "arguments": {
                            "type": record["api_name"],
                            "keys": [
                                {p["api_name"]: "<원본 SQL 결과의 값>" for p in context.pks}
                                if context.composite
                                else "<원본 SQL 결과의 PK 값>"
                            ],
                        },
                    },
                    "nextStep": (
                        "직접 조회한 행의 PK 값을 instanceIri.template의 자리표시에 "
                        "idFormat·encoding대로 넣거나 iriTool로 IRI를 만든 뒤, 그 IRI를 startIri로 "
                        "ontology_rdf_traverse를 다시 호출하면 그 행에서 RDF 사실로 이어진다"
                    ),
                }
                following["relations"] = relations_of_type(relations, record["api_name"])
                if identifier is not None:
                    following["instanceId"] = identifier
                else:
                    following["targetClass"] = True
                    following["nextStep"] = (
                        "이 IRI는 테이블 타입의 클래스입니다. readFirst로 타입 상세를 읽고 "
                        "원본 SQL로 행을 조회한 뒤, 행의 PK로 IRI(iriTool)를 만들어 startIri로 "
                        "ontology_rdf_traverse를 호출하면 그 행의 소속(이 클래스와 상위 클래스)과 "
                        "RDF 사실이 나온다(행이 RDF 사실에 언급된 경우)"
                    )
                following["rangeCondition"] = range_condition(record)
                if context.range_property is not None:
                    following["rangeProperty"] = context.range_property["api_name"]
                    following["maxRangeDays"] = context.max_range_days
                guide = record.get("query_guide")
                if guide:
                    following["queryGuide"] = guide
                branch["truncated"] = {
                    "reason": reason,
                    "returned": 0,
                    "message": f"{message}. 타입 상세의 조회 제약과 guide를 읽고 "
                    "원본 SQL로 직접 조회하세요" + (f" 조회 안내: {guide}" if guide else ""),
                    "next": following,
                }
            except (OntologyError, ValueError, KeyError):
                branch["truncated"] = {
                    "reason": "TABLE_METADATA_UNAVAILABLE",
                    "returned": 0,
                    "next": None,
                    "message": "숨김 또는 유효하지 않은 테이블 메타데이터 가지는 안내하지 않습니다",
                }
            return branch
        return None

    def _relation_branch(self, iri, metadata, info):
        """테이블 관계 주소를 만나면 행 사이의 연결은 RDF에 없다는 안내를 준다(조회하지 않는다)."""
        source = next(
            (
                b["object_type"]
                for b in metadata
                if b["object_type"]["api_name"] == info["sourceType"]
            ),
            None,
        )
        return {
            "source": "table",
            "iri": iri,
            "targetType": info["sourceType"],
            "targetRelation": True,
            "truncated": {
                "reason": "TABLE_QUERY_GUIDE",
                "returned": 0,
                "message": "테이블 관계입니다. 행 사이의 연결 사실은 RDF에 저장되지 않으므로 "
                "타입 상세의 조인 키를 확인하고 원본 SQL로 조회하세요",
                "next": {
                    "action": "run_sql",
                    "targetRelation": True,
                    "iri": iri,
                    "relation": {
                        "apiName": info["apiName"],
                        "direction": info["direction"],
                        "sourceType": info["sourceType"],
                        "targetType": info["targetType"],
                        "inverseIri": info["inverseIri"],
                    },
                    "readFirst": {
                        "tool": "get_ontology_type",
                        "arguments": {"object_type_id": source["id"] if source else None},
                    },
                    "nextStep": (
                        "행 사이의 실제 연결은 테이블에 있습니다. 관련 행을 조회한 뒤 그 행 IRI로 "
                        "ontology_rdf_traverse를 다시 호출하세요"
                    ),
                },
            },
        }

    def traverse(self, body, *, render=None):
        deadline = monotonic() + get_settings().rdf_read_seconds
        scoped = copy(self)
        if self.ontology is not None:
            scoped.ontology = copy(self.ontology)
            scoped.ontology.repository = copy(self.ontology.repository)
            scoped.ontology.repository.deadline = deadline
            scoped.ontology.data_sources = copy(self.ontology.data_sources)
            scoped.ontology.data_sources.deadline = deadline
        scoped.resource_check = check_resource
        try:
            # 메타데이터·연결·시작점은 그래프 연결을 열기 전에 읽는다. 그래프 읽기 연결을 쥔 채
            # 다른 풀 연결을 기다리면 동시 요청이 풀을 모두 잡고 서로 기다릴 수 있다.
            context = scoped._context(body)
            with self.graph.open(deadline=deadline) as reader:
                data = scoped._traverse(body, deadline, reader, context)
        except TimeoutError:
            raise DefinitionError(
                422,
                "RDF_TRAVERSAL_LIMIT",
                "순회 시간 제한을 초과했습니다. 범위를 줄여 재조회하세요",
            ) from None
        check_resource()
        return render(data, lambda: check_resource(deadline)) if render is not None else data

    def _context(self, body):
        """그래프와 무관한 요청 문맥: (메타데이터 묶음, 시작 IRI, 테이블 관계, 연결 목록)."""
        self.resource_check()
        metadata = (
            sorted(
                self.ontology.repository.list_type_bundles(),
                key=lambda item: item["object_type"]["id"],
            )
            if self.ontology is not None
            else []
        )
        start = self._start(body)
        relations = table_relations(metadata)
        connections = (
            sorted(self.ontology.data_sources.list_connections(), key=lambda item: item["id"])
            if self.ontology is not None
            else []
        )
        return metadata, start, relations, connections

    def _traverse(self, body, deadline, reader, context):
        self.resource_check()
        metadata, start, relations, connections = context
        # 테이블 원천 자동 행은 메타데이터 변경 때 저장된다(AGENT-383). 저장 그래프만 걷는다.
        # 테이블 원천 주소·원본 없음은 방문한 노드만 묶음으로 확인한다.
        live = metadata_refs(metadata, connections)
        source_terms, orphans, checked = set(), set(), set()

        def prepare(iris):
            fresh = [iri for iri in iris if iri not in checked]
            if fresh:
                terms, missing = reader.metadata_status(fresh, live)
                source_terms.update(terms)
                orphans.update(missing)
                checked.update(fresh)

        table_rules = {}
        # 원본 없음 노드는 안내만 붙이고 저장 간선을 계속 따라간다.
        walking = {"TABLE_QUERY_GUIDE", "METADATA_SOURCE_MISSING"}

        def stop_at(node):
            if node[0] != "iri" or node[1] == start:
                return False
            iri = node[1]
            if iri not in table_rules:
                table_rules[iri] = self._table_branch(
                    iri, metadata, relations, source_terms, orphans
                )
            branch = table_rules[iri]
            # 조회 허용 타입(TABLE_QUERY_GUIDE)과 원본 없음 노드만 RDF 사실을 계속 따라간다.
            return bool(branch and branch["truncated"]["reason"] not in walking)

        def key(value):
            return _key(value, lambda: check_resource(deadline))

        graph = dict(reader.detail)
        reachable, groups, more, boundaries = self._walk(
            reader, start, body, stop_at, deadline=deadline, prepare=prepare
        )
        request = body.model_dump(by_alias=True, exclude_none=True)
        request.pop("continuation", None)
        fingerprint = (
            "sha256:"
            + hashlib.sha256(
                key(
                    {
                        "request": request,
                        "engine": graph["engine"],
                        "metadata": metadata,
                        "connections": [
                            {k: c.get(k) for k in ("id", "api_name", "name", "db_type")}
                            for c in connections
                        ],
                        "profile": graph["profile"],
                        "graphVersion": reader.graph_version,
                    }
                ).encode()
            ).hexdigest()
        )
        page = body.continuation
        if page is not None and page.snapshot_fingerprint != fingerprint:
            raise DefinitionError(
                409,
                "RDF_TRAVERSAL_STALE",
                "그래프 또는 조회 계약이 바뀌었습니다. 처음부터 다시 조회하세요",
            )
        selected, truncated = {}, []
        page_key = (
            (("iri", page.node_iri), page.predicate, page.direction) if page is not None else None
        )
        if page_key is not None and page_key not in groups:
            raise DefinitionError(
                422, "RDF_INVALID_CONTINUATION", "원래 탐색 범위에 없는 관계 페이지입니다"
            )
        for group, rows in sorted(groups.items()):
            self.resource_check()
            if page_key is not None and group != page_key:
                continue
            offset = page.offset if page_key is not None else 0
            if page_key is not None:
                # 관계 묶음은 TRIPLE_ID 순이다. 다음 행이 있는지 보려고 한 행 더 읽는다.
                rows = reader.page(
                    page.node_iri, page.predicate, page.direction, offset, body.link_limit + 1
                )
                has_more = len(rows) > body.link_limit
                returned = rows[: body.link_limit]
            else:
                has_more = group in more
                returned = rows
            selected.update({key(row): row for row in returned})
            if has_more:
                node, predicate, direction = group
                truncated.append(
                    {
                        "reason": "LINK_LIMIT",
                        "returned": len(returned),
                        "message": "이 관계에 더 있는 결과를 조회하세요",
                        "next": {
                            "tool": "ontology_rdf_traverse",
                            "arguments": {
                                **request,
                                "continuation": {
                                    "kind": "relation_page",
                                    "nodeIri": node[1],
                                    "predicate": predicate,
                                    "direction": direction,
                                    "offset": offset + len(returned),
                                    "snapshotFingerprint": fingerprint,
                                },
                            },
                        },
                    }
                )
        for node in sorted(boundaries):
            self.resource_check()
            truncated.append(self._boundary("DEPTH_LIMIT", node, request))
        branches = []
        for node in sorted(reachable):
            self.resource_check()
            if node[0] != "iri" or monotonic() >= deadline:
                continue
            branch = self._table_branch(node[1], metadata, relations, source_terms, orphans)
            if branch:
                branches.append(branch)
                truncated.append(branch["truncated"])
        if monotonic() >= deadline and not any(
            item["reason"] == "TIME_LIMIT" for item in truncated
        ):
            truncated.append(
                {
                    "reason": "TIME_LIMIT",
                    "returned": 0,
                    "next": None,
                    "message": "시간 제한을 초과했습니다. 탐색 범위를 줄이세요",
                }
            )
        return {
            "startIri": start,
            "engine": graph["engine"],
            "profile": graph["profile"],
            "complete": not truncated,
            "inferenceComplete": True,
            "graphVersion": reader.graph_version,
            "snapshotFingerprint": fingerprint,
            "triples": [thaw(selected[key], self.resource_check) for key in sorted(selected)],
            "truncated": truncated,
            "tableBranches": branches,
            "limitations": [
                "owl:imports를 수집하지 않습니다",
                "추론 사실의 정확한 증명은 제공하지 않습니다",
                "테이블 행은 서버가 조회하지 않습니다. next 안내로 SQL을 직접 실행하세요",
                "SQream 연결 단계는 드라이버 제약으로 전체 deadline을 강제하지 못합니다",
            ],
        }

    @staticmethod
    def _boundary(reason, node, request):
        following = {"tool": "ontology_rdf_traverse", "arguments": {**request, "startIri": node[1]}}
        if following:
            following["arguments"].pop("type", None)
            following["arguments"].pop("instanceId", None)
        return {
            "reason": reason,
            "returned": 0,
            "next": following,
            "message": "경계 IRI에서 새 탐색을 시작하세요",
        }

    @staticmethod
    def _walk(reader, start, body, stop_at=lambda node: False, *, deadline, prepare=None):
        """너비 우선으로 깊이별 노드를 묶어 읽는다.

        관계 묶음(노드, 술어, 방향)마다 TRIPLE_ID 순 앞 linkLimit행만 읽고, 그 행의 이웃만
        다음 깊이로 걷는다. 더 있는 묶음은 more에 넣어 이어보기(continuation)로 안내한다.
        반환: (방문 노드 {항: 깊이}, 묶음 {묶음: [행]}, more, 깊이 경계 노드).
        """
        directions = ("outgoing", "incoming") if body.direction == "both" else (body.direction,)
        limit = body.link_limit
        seen, groups, more = {}, {}, set()
        frontier, last = [("iri", start)], []
        for depth in range(body.depth + 1):
            check_resource()
            if monotonic() >= deadline:
                break
            level = []
            for node in frontier:
                if node not in seen:
                    seen[node] = depth
                    level.append(node)
            if not level:
                break
            if prepare is not None:
                prepare([node[1] for node in level if node[0] == "iri"])
            expand = [node[1] for node in level if node[0] == "iri" and not stop_at(node)]
            if depth == body.depth:
                last = expand
                break
            frontier = []
            for group, rows in reader.edges(expand, directions, body.predicates, limit + 1).items():
                check_resource()
                if len(rows) > limit:
                    more.add(group)
                    rows = rows[:limit]
                groups[group] = rows
                for row in rows:
                    target = row["object"] if group[2] == "outgoing" else row["subject"]
                    if target["type"] != "literal":
                        frontier.append(_term(target))
        boundaries = set()
        if last and monotonic() < deadline:
            # 마지막 깊이 노드에 아직 돌려주지 않은 관계가 있으면 경계로 알린다.
            included = {row["tripleId"] for rows in groups.values() for row in rows}
            for (node, _predicate, _direction), rows in reader.edges(
                last, directions, body.predicates, limit + 1
            ).items():
                if any(row["tripleId"] not in included for row in rows):
                    boundaries.add(node)
        return seen, groups, more, boundaries
