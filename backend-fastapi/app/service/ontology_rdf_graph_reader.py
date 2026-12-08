"""탐색이 읽는 저장 그래프. 방문한 노드만 읽는다(AGENT-402).

`StoredGraphReader`는 한 읽기 전용 트랜잭션 안에서 노드별·술어별로 인덱스를 조회한다. 그래서
트리플 수와 관계없이 Pod 메모리는 돌려줄 행만큼만 쓰고, replica마다 그래프를 올리지 않는다.
`SnapshotGraphReader`는 같은 동작을 메모리 snapshot으로 하는 참조 구현이다(테스트·작은 그래프).

관계 묶음(노드, 술어, 방향)의 순서는 두 구현 모두 `TRIPLE_ID` 오름차순이다.
"""

from collections import OrderedDict, defaultdict
from contextlib import contextmanager
from threading import Lock

from app.db.store_protocols import TripleRepository
from app.service.ontology_common import DefinitionError
from app.service.ontology_rdf_graph import KNOWN_ENGINES, _term, check_resource
from app.service.ontology_rdf_table_source import is_table_source_space

# 한 질의에 넣는 노드 수. 노드마다 술어별 앞 몇 행만 읽으므로 결과 크기도 이 수에 비례한다.
NODE_BATCH = 200


def _detail(stats):
    """승인 통계에서 엔진·프로필을 읽는다(build_snapshot과 같은 검증)."""
    stats = stats or {}
    engine = stats.get("engine", "owlrl/7.6.2")
    if engine not in KNOWN_ENGINES or stats.get("profile", "RDFS+OWL2RL") != "RDFS+OWL2RL":
        raise DefinitionError(
            503, "RDF_GRAPH_UNAVAILABLE", "저장 그래프 형식·출처가 잘못되었습니다"
        )
    return {"engine": engine, "profile": "RDFS+OWL2RL"}


def _api_row(value, sources):
    """저장 행 하나를 응답 행으로 바꾸며 형식을 확인한다(build_snapshot의 행 검증과 같다)."""
    try:
        row = {
            "subject": {"type": "iri", "value": value["subject_iri"]},
            "predicate": {"type": "iri", "value": value["predicate_iri"]},
            "object": value["object_term"],
            "kind": value["kind"],
            "origin": "inferred" if value["is_inferred"] == "Y" else "extracted",
            "tripleId": value["triple_id"],
        }
        if row["kind"] not in {"data", "vocabulary", "metadata"}:
            raise ValueError()
        if value["is_inferred"] not in {"N", "Y"}:
            raise ValueError()
        for name in ("subject", "predicate", "object"):
            _term(row[name], position=name)
        if row["object"]["type"] == "literal" and not row["object"].get("datatype"):
            raise ValueError()
        row["sources"] = sorted(sources, key=lambda ref: ref["sourceId"])
        if bool(row["sources"]) != (row["origin"] == "extracted"):
            raise ValueError()
        if len({ref["sourceId"] for ref in row["sources"]}) != len(row["sources"]):
            raise ValueError()
        return row
    except (KeyError, TypeError, ValueError, AttributeError):
        raise DefinitionError(
            503, "RDF_GRAPH_UNAVAILABLE", "저장 그래프 형식·출처가 잘못되었습니다"
        ) from None


def _node_of(row, direction):
    """관계 행에서 묶음 노드(출발 쪽) 항."""
    term = row["subject"] if direction == "outgoing" else row["object"]
    return term["type"], term["value"]


def metadata_status(subject_rows, object_iris, iris, live):
    """방문 노드 iris의 테이블 원천 주소 여부와 원본 없음 여부.

    subject_rows: 주어가 iris인 자동 행(metadata, 직접)의 (주어, 출처 종류, 출처 식별자) 목록.
    출처가 없으면 종류·식별자가 None이다. object_iris: 자동 행의 IRI 목적어로 쓰인 iris.
    원본 없음: 그 주소를 주어로 쓰는 자동 행의 metadata 출처가 모두 지금 메타데이터에 없다.
    """
    subjects, alive = set(), set()
    for subject, source_type, source_ref in subject_rows:
        subjects.add(subject)
        if source_type is not None and (source_type != "metadata" or source_ref in live):
            alive.add(subject)
    terms = {
        iri
        for iri in iris
        if is_table_source_space(iri) and (iri in subjects or iri in object_iris)
    }
    return terms, subjects - alive


class StoredGraphReader:
    def __init__(self, repository, version, stats):
        self.repository, self.version = repository, version
        self.detail = _detail(stats)

    @property
    def graph_version(self):
        return str(self.version)

    def _check(self):
        # 기한은 탐색이 깊이 사이에서 확인한다. DB 호출 하나는 연결 call_timeout이 남은 기한으로
        # 끊고, 그때는 503 RDF_TRAVERSAL_TIMEOUT으로 알린다.
        check_resource()

    def _rows(self, values):
        """저장 행에 현재 출처를 붙인다."""
        values = list(values)
        if not values:
            return []
        refs = defaultdict(list)
        for link in self.repository.active_links([value["triple_id"] for value in values]):
            self._check()
            item = {
                "sourceId": link["source_id"],
                "title": link["title"],
                "sourceType": link.get("source_type") or "document",
            }
            if link.get("source_ref"):
                item["sourceRef"] = link["source_ref"]
            refs[link["triple_id"]].append(item)
        return [_api_row(value, refs[value["triple_id"]]) for value in values]

    def edges(self, nodes, directions, predicates, limit):
        """{(노드 항, 술어, 방향): [행]}. 묶음마다 TRIPLE_ID 순 앞 limit행."""
        groups = defaultdict(list)
        wanted = set(nodes)
        for direction in directions:
            for start in range(0, len(nodes), NODE_BATCH):
                self._check()
                values = self.repository.edges(
                    direction, nodes[start : start + NODE_BATCH], predicates, limit
                )
                raw = defaultdict(int)
                for row in self._rows(values):
                    node = _node_of(row, direction)
                    raw[node[1], row["predicate"]["value"]] += 1
                    # 목적어 값 해시는 글자 값도 같은 값이면 같다. IRI 노드만 묶음 노드다.
                    if node[0] != "iri" or node[1] not in wanted:
                        continue
                    groups[node, row["predicate"]["value"], direction].append(row)
                # 같은 값의 글자 값 행이 묶음 상한을 먼저 차지했으면 그 묶음만 IRI 행으로
                # 다시 읽는다.
                for (node, predicate), count in raw.items():
                    group = (("iri", node), predicate, direction)
                    if node in wanted and count >= limit and len(groups.get(group, ())) < count:
                        rows = self.page(node, predicate, direction, 0, limit)
                        if rows:
                            groups[group] = rows
        return dict(groups)

    def page(self, node, predicate, direction, offset, limit):
        self._check()
        rows = self._rows(self.repository.edge_page(direction, node, predicate, offset, limit))
        return [row for row in rows if _node_of(row, direction) == ("iri", node)]

    def count(self, node, predicate, direction, cap):
        """한 관계 묶음의 행 수(page와 같은 조건). cap에서 세기를 멈춘다."""
        self._check()
        return self.repository.edge_count(direction, node, predicate, cap)

    def metadata_status(self, iris, live):
        subject_rows, objects = [], set()
        for start in range(0, len(iris), NODE_BATCH):
            self._check()
            batch = iris[start : start + NODE_BATCH]
            subject_rows.extend(
                (row["subject_iri"], row["source_type"] or "document", row["source_ref"])
                if row["source_id"] is not None
                else (row["subject_iri"], None, None)
                for row in self.repository.metadata_subject_sources(batch)
            )
            spaces = [iri for iri in batch if is_table_source_space(iri)]
            objects |= self.repository.metadata_object_iris(spaces)
        return metadata_status(subject_rows, objects, iris, live)


class SnapshotGraphReader:
    """메모리 snapshot(`GraphSnapshot`)으로 같은 조회를 한다."""

    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.version = snapshot.version
        self.detail = {"engine": snapshot.detail["engine"], "profile": snapshot.detail["profile"]}

    @property
    def graph_version(self):
        return self.snapshot.graph_version

    def _group(self, node, direction, predicates):
        groups = defaultdict(list)
        for row, row_direction in self.snapshot.adjacency.get(("iri", node), ()):
            check_resource()
            if row_direction != direction:
                continue
            if predicates is not None and row["predicate"]["value"] not in predicates:
                continue
            groups[row["predicate"]["value"]].append(row)
        for rows in groups.values():
            rows.sort(key=lambda row: row["tripleId"])
        return groups

    def edges(self, nodes, directions, predicates, limit):
        result = {}
        for direction in directions:
            for node in dict.fromkeys(nodes):
                for predicate, rows in self._group(node, direction, predicates).items():
                    result[("iri", node), predicate, direction] = rows[:limit]
        return result

    def page(self, node, predicate, direction, offset, limit):
        rows = self._group(node, direction, None).get(predicate, [])
        return rows[offset : offset + limit]

    def count(self, node, predicate, direction, cap):
        return min(len(self._group(node, direction, None).get(predicate, [])), cap)

    def metadata_status(self, iris, live):
        wanted = set(iris)
        subject_rows, objects = [], set()
        for row in self.snapshot.triples:
            check_resource()
            if row["kind"] != "metadata" or row["origin"] != "extracted":
                continue
            subject = row["subject"]["value"]
            if subject in wanted:
                subject_rows.extend(
                    (subject, ref.get("sourceType"), ref.get("sourceRef")) for ref in row["sources"]
                )
                if not row["sources"]:
                    subject_rows.append((subject, None, None))
            if row["object"]["type"] == "iri" and row["object"]["value"] in wanted:
                objects.add(row["object"]["value"])
        return metadata_status(subject_rows, objects, iris, live)


# 그래프 버전별 추론 통계(엔진·프로필). 한 버전의 통계는 바뀌지 않으므로 프로세스 안에 몇 개만 둔다.
_STATS = OrderedDict()
_STATS_LOCK = Lock()
STATS_CACHE_SIZE = 8


def _stats(repository, version):
    with _STATS_LOCK:
        if version in _STATS:
            _STATS.move_to_end(version)
            return _STATS[version]
    stats = repository.graph_stats(version)
    with _STATS_LOCK:
        _STATS[version] = stats
        while len(_STATS) > STATS_CACHE_SIZE:
            _STATS.popitem(last=False)
    return stats


class StoredRdfGraph:
    """요청마다 읽기 전용 트랜잭션 하나로 저장 그래프를 연다(그래프 버전 하나로 고정)."""

    def __init__(self, repository: TripleRepository):
        self.repository = repository

    @contextmanager
    def open(self, *, deadline):
        with self.repository.read_snapshot(deadline=deadline) as scoped:
            version = scoped.version()
            yield StoredGraphReader(scoped, version, _stats(scoped, version))


class CachedSnapshotGraph:
    """메모리 그래프 캐시의 snapshot을 탐색 읽기 객체로 연다(평가 서버·메모리 저장소용)."""

    def __init__(self, cache):
        self.cache = cache

    @contextmanager
    def open(self, *, deadline):
        with self.cache.borrow(deadline=deadline) as snapshot:
            yield SnapshotGraphReader(snapshot)
