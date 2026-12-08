"""자격·네트워크 입력 없이 직접 트리플의 RDFS/OWL RL 폐쇄를 Nemo(nmo)로 계산한다.

사용자 IRI·값은 규칙 문법에 섞이지 않는다: 모든 항(규칙이 이름으로 쓰는 어휘 제외)을 불투명
식별자 `urn:t:<번호>`로 바꿔 N-Triples로 넘기고 결과에서 되돌린다. 그래서 값 정규화(Nemo는 "007"을
7로 바꾼다), 따옴표·줄바꿈·꺾쇠 이스케이프, 규칙 주입이 모두 닿지 않는다. 규칙은 저장소에 고정된
ontology_rdf_rules.rls이다.
"""

import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# 기본값. 서버 설정(RDF_MAX_GRAPH_TRIPLES 등)이 실행 인자로 덮어쓴다.
MAX_TRIPLES = 10000
CPU_SECONDS = 8
MEMORY_MB = 512
ENGINE = "nemo/0.10.1"
RULES = Path(__file__).with_name("ontology_rdf_rules.rls")

RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OWL = "http://www.w3.org/2002/07/owl#"
# 규칙이 이름으로 쓰는 어휘. 이 주소만 원래 모양으로 넘기고 나머지는 식별자로 바꾼다.
VOCABULARY = frozenset(
    [
        RDF + "type",
        RDF + "Property",
        RDFS + "Class",
        OWL + "Class",
        OWL + "ObjectProperty",
        OWL + "DatatypeProperty",
        OWL + "SymmetricProperty",
        OWL + "TransitiveProperty",
    ]
    + [RDFS + x for x in ("subClassOf", "subPropertyOf", "domain", "range")]
    + [
        OWL + x
        for x in (
            "equivalentClass",
            "equivalentProperty",
            "inverseOf",
            "sameAs",
            "disjointWith",
            "differentFrom",
            "Nothing",
            "IrreflexiveProperty",
            "AsymmetricProperty",
            "propertyDisjointWith",
        )
    ]
)
PREFIX = "urn:t:"


class InferenceLimit(Exception):
    def __init__(self, phase="closure", limit=MAX_TRIPLES, kind="triple_limit"):
        self.phase, self.limit, self.kind = phase, limit, kind


class BlankNodeUnsupported(Exception):
    pass


class InconsistentGraph(Exception):
    pass


class EngineFailure(Exception):
    """nmo 실행 실패(메모리·시간 제한 포함). 반환 코드로 원인을 구분하지 않는다."""


def _preexec():
    # 작업자가 먼저 죽어도(시간 초과 kill) nmo가 남지 않게 한다(Linux).
    if sys.platform == "linux":
        import ctypes
        import signal

        ctypes.CDLL(None).prctl(1, signal.SIGKILL)


def infer(triple_rows, max_triples=None, nmo=None, work=None):
    limit = MAX_TRIPLES if max_triples is None else max_triples
    nmo = nmo or os.environ.get("NMO_BIN") or "nmo"
    ids, terms = {}, []

    def identify(key):
        value = ids.get(key)
        if value is None:
            value = ids[key] = f"{PREFIX}{len(terms)}"
            terms.append(key)
        return value

    def term(value):
        """어휘 IRI만 그대로 두고 나머지는 식별자로 바꾼다."""
        if isinstance(value, str):
            if value.startswith("_:"):
                raise BlankNodeUnsupported()
            kind, text, datatype, language = "iri", value, None, None
        else:
            if value["type"] == "bnode":
                raise BlankNodeUnsupported()
            if value["type"] == "iri":
                kind, text, datatype, language = "iri", value["value"], None, None
            elif value["type"] == "literal" and value.get("datatype"):
                kind, text = "literal", value["value"]
                language, datatype = value.get("language"), value["datatype"]
            else:
                raise ValueError("typed literal required")
        if kind == "iri" and text in VOCABULARY:
            return text
        return identify((kind, text, datatype, language))

    def is_literal(identifier):
        return identifier.startswith(PREFIX) and terms[int(identifier[len(PREFIX) :])][0] != "iri"

    seen, rows = set(), []
    for row in triple_rows:
        triple = tuple(term(row[key]) for key in ("subject", "predicate", "object"))
        if is_literal(triple[0]) or is_literal(triple[1]):
            raise ValueError("IRI subject and predicate required")
        if triple not in seen:
            seen.add(triple)
            rows.append(triple)
    if len(rows) > limit:
        raise InferenceLimit("asserted", limit)

    owned = work is None
    work = tempfile.mkdtemp(prefix="nmo-") if owned else work
    try:
        with open(os.path.join(work, "in.nt"), "w", encoding="ascii") as stream:
            for s, p, o in rows:
                stream.write(f"<{s}> <{p}> <{o}> .\n")
        shutil.copyfile(RULES, os.path.join(work, "rules.rls"))
        result = subprocess.run(
            [nmo, "rules.rls", "-D", "out", "-o"],
            cwd=work,
            env={},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            preexec_fn=_preexec,
            check=False,
        )
        if result.returncode != 0:
            raise EngineFailure()
        errors = os.path.join(work, "out", "err.csv")
        if os.path.exists(errors) and os.path.getsize(errors):
            raise InconsistentGraph()
        with open(os.path.join(work, "out", "t.csv"), newline="", encoding="utf-8") as stream:
            derived = [(s, p, o) for s, p, o in csv.reader(stream)]
    finally:
        if owned:  # 부모가 작업 디렉터리를 넘기면 부모가 회수한다(작업자가 kill돼도 남지 않게).
            shutil.rmtree(work, ignore_errors=True)

    asserted = set(rows)
    inferred, omitted, trivial = [], 0, 0
    reflexive = {OWL + "sameAs", OWL + "equivalentClass", OWL + "equivalentProperty"}
    reflexive |= {RDFS + "subClassOf", RDFS + "subPropertyOf"}
    for triple in derived:
        if triple in asserted:
            continue
        # 교체 규칙이 되돌려 만드는 자기 자신과의 동치·하위 관계는 정보가 없어 저장하지 않는다.
        if triple[1] in reflexive and triple[0] == triple[2]:
            trivial += 1
            continue
        # 리터럴을 주어·술어로 하는 결과는 RDF가 아니라 저장하지 않는다.
        if is_literal(triple[0]) or is_literal(triple[1]):
            omitted += 1
            continue
        inferred.append(triple)
    if len(asserted) + len(inferred) > limit:
        raise InferenceLimit("closure", limit)

    def value(identifier):
        if not identifier.startswith(PREFIX):
            return {"type": "iri", "value": identifier}
        kind, text, datatype, language = terms[int(identifier[len(PREFIX) :])]
        if kind == "iri":
            return {"type": "iri", "value": text}
        out = {"type": "literal", "value": text, "datatype": datatype}
        if language:
            out["language"] = language
            out["datatype"] = RDF + "langString"
        return out

    def render(items):
        rows_ = [
            dict(zip(("subject", "predicate", "object"), map(value, triple), strict=True))
            for triple in items
        ]
        return sorted(rows_, key=lambda row: json.dumps(row, sort_keys=True, ensure_ascii=False))

    return {
        "asserted": render(asserted),
        "inferred": render(inferred),
        "omittedGeneralizedCount": omitted,
        "omittedTrivialCount": trivial,
        "engine": ENGINE,
    }


def main():
    import resource

    # 실행 인자: [최대 트리플 수, CPU 초, 메모리 MB, nmo 경로, 작업 디렉터리].
    # env={}로 실행되므로 인자로만 받는다.
    args = sys.argv[1:6]
    numbers = [int(value) for value in args[:3]]
    max_triples, cpu, memory = numbers + [MAX_TRIPLES, CPU_SECONDS, MEMORY_MB][len(numbers) :]
    nmo = args[3] if len(args) > 3 else None
    work = args[4] if len(args) > 4 else None
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (memory * 1024 * 1024, memory * 1024 * 1024))
    raw = sys.stdin.buffer.read()
    try:
        result = infer(json.loads(raw), max_triples, nmo, work)
        # ensure_ascii=False면 비BMP 문자(이모지) 하나가 큰 결과 전체를 4바이트 문자열로 만들어
        # 메모리 한도를 넘긴다(실제 Oracle 확인에서 발견). ASCII로 내보내면 부모가 되돌린다.
        encoded = json.dumps(result).encode()
    except InferenceLimit as error:
        encoded = json.dumps(
            {"error": error.kind, "phase": error.phase, "limit": error.limit}
        ).encode()
    except (FileNotFoundError, PermissionError, NotADirectoryError):
        encoded = b'{"error":"unavailable"}'
    except (MemoryError, RecursionError, EngineFailure):
        encoded = b'{"error":"limit"}'
    except BlankNodeUnsupported:
        encoded = b'{"error":"blank_node"}'
    except InconsistentGraph:
        encoded = b'{"error":"inconsistent"}'
    except Exception:
        encoded = b'{"error":"invalid"}'
    sys.stdout.buffer.write(encoded)


if __name__ == "__main__":
    main()
