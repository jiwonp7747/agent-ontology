"""승인 추론을 파일로 흘려 보내며 계산한다(AGENT-402). 그래프 전체를 Python 메모리에 올리지 않는다.

규칙과 Nemo 입력 형식은 `ontology_rdf_inference_worker`와 같다.
- 규칙: `ontology_rdf_rules.rls`를 그대로 쓰고, 내보내기만 "도출됐지만 입력에 없는 사실"
  (`d :- t, ~e`)로 바꾼다. 작업자가 Python에서 하던 `도출 - 입력` 차집합과 같은 집합이다.
- 항: 규칙이 이름으로 쓰는 어휘 IRI만 그대로 두고, 나머지 항은 불투명 식별자로 바꾼다. 작업자는
  등장 순서 번호를 썼고, 여기서는 항 내용의 해시를 쓴다(사전 없이 같은 항은 같은 식별자).
  식별자는 규칙에 나오지 않으므로 도출 결과가 같다.
- 항 원문은 처음 볼 때 한 번만 옆 파일에 적고, 결과에 나온 식별자만 되돌린다.
"""

import csv
import hashlib
import json
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from time import monotonic

from app.config.settings import get_settings
from app.service.ontology_common import DefinitionError
from app.service.ontology_rdf_inference_worker import (
    OWL,
    PREFIX,
    RDF,
    RDFS,
    RULES,
    VOCABULARY,
)

ENGINE = "nemo/0.10.1"
EXPORT = "@export t :- csv{} ."
DERIVED = "d(?s, ?p, ?o) :- t(?s, ?p, ?o), ~e(?s, ?p, ?o) .\n@export d :- csv{} ."
REFLEXIVE = {
    OWL + "sameAs",
    OWL + "equivalentClass",
    OWL + "equivalentProperty",
    RDFS + "subClassOf",
    RDFS + "subPropertyOf",
}


def stream_rules():
    rules = RULES.read_text(encoding="utf-8")
    if rules.count(EXPORT) != 1:
        raise RuntimeError("추론 규칙의 내보내기 줄을 찾지 못했습니다")
    return rules.replace(EXPORT, DERIVED)


def _key(value):
    """항을 (종류, 글자, 자료형, 언어)로 바꾼다. 작업자 `term`과 같은 규칙."""
    if isinstance(value, str):
        if value.startswith("_:"):
            raise DefinitionError(
                422, "RDF_BLANK_NODE_UNSUPPORTED", "이름 없는 노드는 지원하지 않습니다"
            )
        return ("iri", value, None, None)
    if value["type"] == "iri":
        return ("iri", value["value"], None, None)
    if value["type"] == "literal" and value.get("datatype"):
        return ("literal", value["value"], value["datatype"], value.get("language"))
    if value["type"] == "bnode":
        raise DefinitionError(
            422, "RDF_BLANK_NODE_UNSUPPORTED", "이름 없는 노드는 지원하지 않습니다"
        )
    raise DefinitionError(
        422, "RDF_INVALID_TRIPLE", "트리플과 자료형의 lexical value를 확인해 주세요"
    )


def _value(key):
    kind, text, datatype, language = key
    if kind == "iri":
        return {"type": "iri", "value": text}
    out = {"type": "literal", "value": text, "datatype": datatype}
    if language:
        out["language"] = language
        out["datatype"] = RDF + "langString"
    return out


class StreamInference:
    """입력 사실을 하나씩 받아 Nemo 입력 파일에 쓰고, 실행 뒤 도출 사실을 하나씩 돌려준다."""

    def __init__(self, work, *, check=lambda: None):
        self.work, self.check = Path(work), check
        self.facts = 0
        self._seen = set()
        self._input = open(self.work / "in.nt", "w", encoding="ascii")
        self._terms = open(self.work / "terms.jsonl", "w", encoding="utf-8")
        self.omitted = self.trivial = 0

    def _identify(self, value):
        key = _key(value)
        if key[0] == "iri" and key[1] in VOCABULARY:
            return key[1]
        digest = hashlib.sha256(json.dumps(key, ensure_ascii=False).encode()).digest()[:16]
        if digest not in self._seen:
            self._seen.add(digest)
            self._terms.write(f"{digest.hex()}\t{json.dumps(key, ensure_ascii=False)}\n")
        return PREFIX + digest.hex()

    def add(self, triple):
        """입력 사실 하나. 주어·술어는 IRI여야 한다(작업자와 같은 검사)."""
        self.check()
        subject, predicate = (_key(triple[name]) for name in ("subject", "predicate"))
        if subject[0] != "iri" or predicate[0] != "iri":
            raise DefinitionError(
                422, "RDF_INVALID_TRIPLE", "트리플과 자료형의 lexical value를 확인해 주세요"
            )
        ids = [self._identify(triple[name]) for name in ("subject", "predicate", "object")]
        self._input.write(f"<{ids[0]}> <{ids[1]}> <{ids[2]}> .\n")
        self.facts += 1

    def run(self, *, deadline, control=None):
        self._input.close()
        self._terms.close()
        self._seen = set()
        settings = get_settings()
        (self.work / "rules.rls").write_text(stream_rules(), encoding="utf-8")
        timeout = min(settings.rdf_inference_wait_seconds, deadline - monotonic())
        if timeout <= 0:
            raise DefinitionError(422, "RDF_APPROVAL_TIMEOUT", "승인 시간 제한입니다")
        cpu, memory = settings.rdf_inference_cpu_seconds, settings.rdf_inference_memory_mb

        def limits():
            import resource

            resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
            if sys.platform == "linux":
                import ctypes

                resource.setrlimit(resource.RLIMIT_AS, (memory * 2**20, memory * 2**20))
                # 서버가 먼저 죽어도 nmo가 남지 않게 한다.
                ctypes.CDLL(None).prctl(1, signal.SIGKILL)

        try:
            process = subprocess.Popen(
                [settings.rdf_nmo_path, "rules.rls", "-D", "out", "-o"],
                cwd=self.work,
                env={},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                preexec_fn=limits,
            )
        except OSError:
            raise DefinitionError(
                503,
                "RDF_GRAPH_COMPUTE_FAILED",
                "추론 실행 파일(nmo)을 실행할 수 없습니다. "
                f"RDF_NMO_PATH({settings.rdf_nmo_path})를 확인하세요",
            ) from None
        expires = monotonic() + timeout
        try:
            while True:
                if control is not None:
                    control.check()
                self.check()
                remaining = expires - monotonic()
                if remaining <= 0:
                    raise DefinitionError(
                        422,
                        "RDF_GRAPH_COMPUTE_TIMEOUT",
                        f"추론 시간 제한(대기 {settings.rdf_inference_wait_seconds}초, 승인 전체 "
                        f"{settings.rdf_approval_seconds}초 중 먼저 닿는 쪽)을 초과했습니다. "
                        "RDF_INFERENCE_WAIT_SECONDS·RDF_APPROVAL_SECONDS를 조정하세요",
                    )
                try:
                    process.wait(timeout=min(0.05, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            process.kill()
            process.wait()
            raise
        if process.returncode != 0:
            raise DefinitionError(
                422,
                "RDF_GRAPH_COMPUTE_TIMEOUT",
                f"추론이 끝나지 않았습니다(종료 코드 {process.returncode}). CPU 시간 {cpu}초 제한 "
                f"또는 메모리 {memory}MiB 부족일 수 있습니다. "
                "RDF_INFERENCE_CPU_SECONDS·RDF_INFERENCE_MEMORY_MB를 조정하세요",
            )
        errors = self.work / "out" / "err.csv"
        if errors.exists() and errors.stat().st_size:
            raise DefinitionError(
                422, "RDF_GRAPH_INCONSISTENT", "추론 중 논리적 모순이 발견됐습니다"
            )

    def _rows(self):
        with open(self.work / "out" / "d.csv", newline="", encoding="utf-8") as stream:
            for row in csv.reader(stream):
                self.check()
                yield row

    def derived(self):
        """도출됐지만 입력에 없는 사실({subject, predicate, object}, 주어·술어는 문자열)."""
        needed = set()
        for row in self._rows():
            needed.update(value[len(PREFIX) :] for value in row if value.startswith(PREFIX))
        terms = {}
        with open(self.work / "terms.jsonl", encoding="utf-8") as stream:
            for line in stream:
                self.check()
                identifier, _, raw = line.rstrip("\n").partition("\t")
                if identifier in needed:
                    terms[identifier] = tuple(json.loads(raw))
        needed = None

        def key(value):
            if value.startswith(PREFIX):
                return terms[value[len(PREFIX) :]]
            return ("iri", value, None, None)

        self.omitted = self.trivial = 0
        for subject, predicate, obj in self._rows():
            # 교체 규칙이 되돌려 만드는 자기 자신과의 동치·하위 관계는 저장하지 않는다
            # (작업자와 같다).
            if predicate in REFLEXIVE and subject == obj:
                self.trivial += 1
                continue
            s, p, o = key(subject), key(predicate), key(obj)
            # 리터럴을 주어·술어로 하는 결과는 RDF가 아니라 저장하지 않는다.
            if s[0] != "iri" or p[0] != "iri":
                self.omitted += 1
                continue
            yield {"subject": s[1], "predicate": p[1], "object": _value(o)}

    def close(self):
        for stream in (self._input, self._terms):
            if not stream.closed:
                stream.close()
        shutil.rmtree(self.work, ignore_errors=True)


def make_workdir():
    import tempfile

    from app.db.sqlite.migrate import scratch_dir

    return tempfile.mkdtemp(prefix="nmo-stream-", dir=scratch_dir())


class _Derived:
    """도출 사실 반복자. 읽기 시작 여부와 관계없이 close()가 작업 파일·추론 자리를 돌려준다."""

    def __init__(self, run, payload, release):
        self.run, self.payload, self._release = run, payload, release
        self._closed = False

    def __iter__(self):
        if self._closed:
            raise RuntimeError("닫힌 추론 결과입니다")
        for triple in self.run.derived():
            yield {
                "subject": {"type": "iri", "value": triple["subject"]},
                "predicate": {"type": "iri", "value": triple["predicate"]},
                "object": triple["object"],
            }
        self.payload["omittedGeneralizedCount"] = self.run.omitted
        self.payload["omittedTrivialCount"] = self.run.trivial

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.run.close()
        finally:
            self._release()


def infer_graph(triples, *, deadline, control=None, check=lambda: None):
    """입력 사실 반복자로 추론한다. 반환 모양은 전의 `infer_graph`와 같다.

    `inferred`는 도출 사실을 하나씩 내는 반복자다(전에는 목록). 호출자는 다 쓴 뒤(실패해도) 반드시
    `inferred.close()`로 작업 파일과 동시 추론 자리를 돌려준다. 생략 건수는 다 읽은 뒤 채워진다.
    """
    from app.service.ontology_rdf_inference import _INFERENCE_SLOTS

    if not _INFERENCE_SLOTS.acquire(blocking=False):
        raise DefinitionError(409, "RDF_GRAPH_BUSY", "추론이 진행 중입니다. 다시 시도해 주세요")
    run = StreamInference(make_workdir(), check=check)
    try:
        for triple in triples:
            run.add(triple)
        run.run(deadline=deadline, control=control)
    except BaseException:
        close = getattr(triples, "close", None)
        if close is not None:
            close()  # 입력 생성기(DB 커서)를 바로 닫는다
        run.close()
        _INFERENCE_SLOTS.release()
        raise
    payload = {
        "engine": ENGINE,
        "profile": "RDFS+OWL2RL",
        "omittedGeneralizedCount": 0,
        "omittedTrivialCount": 0,
    }
    payload["inferred"] = _Derived(run, payload, _INFERENCE_SLOTS.release)
    return payload
