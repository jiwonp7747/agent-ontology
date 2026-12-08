"""DB snapshot의 lazy 불변 사본. 조회 경로는 RDF 파서와 추론기를 호출하지 않는다."""

import ctypes
import json
import os
import resource
import sys
import weakref
from collections import defaultdict
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock, local
from time import monotonic
from types import MappingProxyType

from app.config.settings import RDF_GRAPH_TRIPLES_CEILING, get_settings
from app.db.store_protocols import TripleRepository
from app.service.ontology_common import DefinitionError
from app.service.ontology_rdf_traversal_models import absolute_iri

# 저장된 승인 통계의 추론기. owlrl(0.1.3까지)로 승인한 기존 그래프도 계속 읽는다.
KNOWN_ENGINES = {"owlrl/7.6.2", "nemo/0.10.1"}
LOAD_MEMORY_RESERVE = 64 * 1024 * 1024
REQUEST_MEMORY_RESERVE = 8 * 1024 * 1024
RSS_CHECK_INTERVAL = 0.01
RSS_CHECK_STEPS = 256
_resource_state = local()


def thaw(value, check=lambda: None):
    check()
    if isinstance(value, Mapping):
        return {key: thaw(item, check) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [thaw(item, check) for item in value]
    return value


def _freeze(value, check=lambda: None):
    check()
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item, check) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item, check) for item in value)
    return value


def _key(value, check):
    return encode_json(thaw(value, check), check, sort_keys=True).decode()


def _rss():
    if sys.platform == "linux":
        with open("/proc/self/statm") as stream:
            return int(stream.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    if sys.platform == "darwin":
        # mach_task_basic_info: resident_size는 두 번째 uint64 값이다.
        library = ctypes.CDLL(None)
        info = (ctypes.c_uint64 * 6)()
        count = ctypes.c_uint(12)
        task = library.mach_task_self()
        if library.task_info(task, 20, ctypes.byref(info), ctypes.byref(count)) == 0:
            return info[1]
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def process_memory_budget():
    return get_settings().rdf_process_memory_mb * 1024 * 1024


def check_resource(deadline=None):
    now = monotonic()
    if deadline is not None and now >= deadline:
        raise DefinitionError(503, "RDF_GRAPH_LOAD_TIMEOUT", "그래프 처리 시간 제한입니다")
    steps = getattr(_resource_state, "steps", RSS_CHECK_STEPS) + 1
    _resource_state.steps = steps
    if steps >= RSS_CHECK_STEPS or now >= getattr(_resource_state, "next_check", 0):
        if _rss() + REQUEST_MEMORY_RESERVE > process_memory_budget():
            raise DefinitionError(
                503,
                "RDF_GRAPH_MEMORY_BUDGET",
                f"그래프 메모리 예산 {get_settings().rdf_process_memory_mb}MiB를 초과합니다. "
                "RDF_PROCESS_MEMORY_MB를 올리거나 저장 행 수를 줄여 주세요",
            )
        _resource_state.steps = 0
        _resource_state.next_check = now + RSS_CHECK_INTERVAL


def encode_json(value, check, *, sort_keys=False, default=None):
    """전체 문자열 사본 대신 조각별로 인코딩하며 RSS·기한을 확인한다."""
    check()
    output = bytearray()
    for chunk in json.JSONEncoder(
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=sort_keys,
        default=default,
    ).iterencode(value):
        check()
        output.extend(chunk.encode("utf-8"))
        check()
    result = bytes(output)
    check()
    return result


def graph_response(data, check):
    from starlette.responses import Response

    return Response(
        encode_json({"code": 200, "message": "Success", "data": data}, check),
        media_type="application/json",
    )


@dataclass(frozen=True, eq=False)
class GraphSnapshot:
    version: int
    detail: Mapping
    triples: tuple
    adjacency: Mapping

    @property
    def graph_version(self):
        return str(self.version)

    def inference_response(self, check=lambda: None):
        result = {
            "graphVersion": self.graph_version,
            "engine": self.detail["engine"],
            "profile": self.detail["profile"],
            "asserted": [],
            "inferred": [],
            "assertedCount": len(self.detail["asserted"]),
            "inferredCount": len(self.detail["inferred"]),
            "importsFollowed": False,
            "omittedGeneralizedCount": self.detail["omittedGeneralizedCount"],
        }
        for row in self.triples:
            check()
            direct = row["origin"] == "extracted"
            item = {
                key: thaw(row[key], check)
                for key in (
                    "subject",
                    "predicate",
                    "object",
                    "kind",
                    "origin",
                    "sources",
                    "tripleId",
                )
            }
            if not direct:
                item["origin"] = "inferred"
            result["asserted" if direct else "inferred"].append(item)
        return result


def _term(value, *, position):
    if not isinstance(value, dict) or set(value) - {"type", "value", "datatype", "language"}:
        raise ValueError()
    if value.get("type") not in {"iri", "literal"} or not isinstance(value.get("value"), str):
        raise ValueError()
    if position == "predicate" and value["type"] != "iri":
        raise ValueError()
    if position == "subject" and value["type"] == "literal":
        raise ValueError()
    if value["type"] == "iri":
        absolute_iri(value["value"])
    elif value["type"] == "literal":
        absolute_iri(value["datatype"])
        lang_string = value["datatype"] == "http://www.w3.org/1999/02/22-rdf-syntax-ns#langString"
        if bool(value.get("language")) != lang_string:
            raise ValueError()
    for name in ("datatype", "language"):
        if name in value and (value["type"] != "literal" or not isinstance(value[name], str)):
            raise ValueError()


def build_snapshot(version, rows, sources=(), stats=None, *, check=lambda: None):
    """동일 읽기 트랜잭션의 행·출처만 조립한다. Turtle/추론 실행은 없다."""
    try:
        if type(version) is not int or version < 0 or not isinstance(rows, list):
            raise ValueError()
        stats = stats or {}
        if (
            stats.get("engine", "owlrl/7.6.2") not in KNOWN_ENGINES
            or stats.get("profile", "RDFS+OWL2RL") != "RDFS+OWL2RL"
        ):
            raise ValueError()
        omitted = stats.get("omittedGeneralizedCount", 0)
        if type(omitted) is not int or omitted < 0:
            raise ValueError()
        refs = defaultdict(list)
        for ref in sources:
            check()
            if ref.get("is_deleted", "N") != "N":
                continue
            if any(not isinstance(ref[key], str) or not ref[key] for key in ("source_id", "title")):
                raise ValueError()
            item = {
                "sourceId": ref["source_id"],
                "title": ref["title"],
                "sourceType": ref.get("source_type") or "document",
            }
            if ref.get("source_ref"):
                item["sourceRef"] = ref["source_ref"]
            refs[ref["triple_id"]].append(item)
        seen, result = set(), []
        for value in rows:
            check()
            if value["is_deleted"] != "N":
                continue
            row = {
                "subject": {"type": "iri", "value": value["subject_iri"]},
                "predicate": {"type": "iri", "value": value["predicate_iri"]},
                "object": value["object_term"],
                "kind": value["kind"],
                "origin": "inferred" if value["is_inferred"] == "Y" else "extracted",
                # 정의서 수정·삭제와 행 이력 조회에 쓰는 행 ID(AGENT-383 F1)
                "tripleId": value["triple_id"],
            }
            # metadata: 메타데이터에서 서버가 만든 자동 행(AGENT-383 §3.2)
            if row["kind"] not in {"data", "vocabulary", "metadata"}:
                raise ValueError()
            if value["is_inferred"] not in {"N", "Y"}:
                raise ValueError()
            for name in ("subject", "predicate", "object"):
                _term(row[name], position=name)
            if row["object"]["type"] == "literal" and not row["object"].get("datatype"):
                raise ValueError()
            key = _key({name: row[name] for name in ("subject", "predicate", "object")}, check)
            if key in seen:
                raise ValueError()
            seen.add(key)
            row["sources"] = sorted(refs[value["triple_id"]], key=lambda ref: ref["sourceId"])
            if bool(row["sources"]) != (row["origin"] == "extracted"):
                raise ValueError()
            if len({ref["sourceId"] for ref in row["sources"]}) != len(row["sources"]):
                raise ValueError()
            result.append(_freeze(row, check))
        if len(seen) > RDF_GRAPH_TRIPLES_CEILING or (version == 0 and result):
            raise ValueError()
        detail = {
            "engine": stats.get("engine", "owlrl/7.6.2"),
            "profile": "RDFS+OWL2RL",
            "omittedGeneralizedCount": omitted,
            "asserted": [row for row in result if row["origin"] == "extracted"],
            "inferred": [row for row in result if row["origin"] == "inferred"],
        }
        adjacency = defaultdict(list)
        for row in result:
            check()
            for name, direction in (("subject", "outgoing"), ("object", "incoming")):
                term = row[name]
                adjacency[(term["type"], term["value"])].append((row, direction))
        return GraphSnapshot(
            version,
            _freeze(detail, check),
            tuple(result),
            MappingProxyType({key: tuple(values) for key, values in adjacency.items()}),
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise DefinitionError(
            503, "RDF_GRAPH_UNAVAILABLE", "저장 그래프 형식·출처가 잘못되었습니다"
        ) from None


class OntologyRdfGraphCache:
    def __init__(self, repository: TripleRepository, *, memory_budget=None, rss=_rss):
        self.repository = repository
        self.memory_budget = process_memory_budget() if memory_budget is None else memory_budget
        self.rss = rss
        self._current = None
        self._lock = Lock()
        self._generations = weakref.WeakSet()
        self._budget_lock = Lock()
        self._active_requests = 0
        self._load_reserved = 0
        self._rss_steps = RSS_CHECK_STEPS
        self._next_rss_check = 0

    def _budget(self, reserve):
        if (
            self.rss()
            + reserve
            + self._active_requests * REQUEST_MEMORY_RESERVE
            + self._load_reserved
            > self.memory_budget
        ):
            raise DefinitionError(
                503,
                "RDF_GRAPH_MEMORY_BUDGET",
                f"그래프 메모리 예산 {self.memory_budget // (1024 * 1024)}MiB를 초과합니다. "
                "RDF_PROCESS_MEMORY_MB를 올리거나 저장 행 수를 줄여 주세요",
            )
        self._rss_steps = 0
        self._next_rss_check = monotonic() + RSS_CHECK_INTERVAL

    def check(self, deadline=None):
        now = monotonic()
        if deadline is not None and now >= deadline:
            raise DefinitionError(503, "RDF_GRAPH_LOAD_TIMEOUT", "그래프 처리 시간 제한입니다")
        with self._budget_lock:
            # 예약·적재 게시 경계의 _budget은 항상 새 RSS로 검사한다.
            # 재귀 복제/JSON의 각 조각에서는 기한을 유지하고 RSS만 제한한다.
            self._rss_steps += 1
            if self._rss_steps >= RSS_CHECK_STEPS or now >= self._next_rss_check:
                self._budget(0)

    @contextmanager
    def borrow(self, *, deadline=None):
        with self._budget_lock:
            self._budget(REQUEST_MEMORY_RESERVE)
            self._active_requests += 1
        try:
            yield self.get(deadline=deadline)
        finally:
            with self._budget_lock:
                self._active_requests -= 1

    def get(self, *, deadline=None):
        if deadline is None:
            deadline = monotonic() + get_settings().rdf_read_seconds
        with self._budget_lock:
            self._budget(REQUEST_MEMORY_RESERVE)
        version = self.repository.version(deadline=deadline)
        if monotonic() >= deadline:
            raise DefinitionError(503, "RDF_GRAPH_LOAD_TIMEOUT", "그래프 적재 시간 제한입니다")
        snapshot = self._current
        if snapshot is not None and snapshot.version == version:
            return snapshot
        remaining = deadline - monotonic()
        if remaining <= 0 or not self._lock.acquire(timeout=remaining):
            raise DefinitionError(503, "RDF_GRAPH_LOAD_TIMEOUT", "그래프 적재 잠금 시간 제한입니다")
        load_reserved = False
        try:
            snapshot = self._current
            if snapshot is not None and snapshot.version >= version:
                return snapshot
            with self._budget_lock:
                self._budget(LOAD_MEMORY_RESERVE + REQUEST_MEMORY_RESERVE)
                self._load_reserved = LOAD_MEMORY_RESERVE
                load_reserved = True

            def check():
                return self.check(deadline)

            row = self.repository.get(deadline=deadline, check=check)
            snapshot = build_snapshot(
                row["version"], row["rows"], row["sources"], row.get("stats"), check=check
            )
            if monotonic() >= deadline:
                raise DefinitionError(503, "RDF_GRAPH_LOAD_TIMEOUT", "그래프 적재 시간 제한입니다")
            with self._budget_lock:
                self._budget(REQUEST_MEMORY_RESERVE)
            self._generations.add(snapshot)
            self._current = snapshot
            return snapshot
        finally:
            if load_reserved:
                with self._budget_lock:
                    self._load_reserved = 0
            self._lock.release()
