"""승인 트랜잭션에서 전체 직접 트리플의 격리 추론을 계산한다."""

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import BoundedSemaphore, Thread
from time import monotonic

from app.config.settings import get_settings
from app.service.ontology_common import DefinitionError
from app.service.ontology_rdf_graph import check_resource, encode_json

_INFERENCE_SLOTS = BoundedSemaphore(2)


def triple_limit_message(what, limit=None):
    limit = get_settings().rdf_max_graph_triples if limit is None else limit
    return (
        f"{what} 개수가 한도 {limit:,}개를 넘습니다. 저장 한도는 RDF_MAX_GRAPH_TRIPLES 설정으로 "
        "조정합니다(메모리·시간 설정도 함께 확인)"
    )


def _run_inference(triples, *, timeout, control=None, unstored=0):
    # unstored: 입력에만 쓰고 저장하지 않는 선언 행 수. 저장 한도 계산에서 뺀다.
    if len(triples) - unstored > get_settings().rdf_max_graph_triples:
        raise DefinitionError(
            422,
            "RDF_GRAPH_TRIPLE_LIMIT",
            triple_limit_message("추론 입력(직접 사실과 행 소속)"),
        )
    if not _INFERENCE_SLOTS.acquire(blocking=False):
        raise DefinitionError(429, "RDF_INFERENCE_BUSY", "추론이 진행 중입니다. 다시 시도해 주세요")
    try:
        return _compute(triples, timeout=timeout, control=control, unstored=unstored)
    finally:
        _INFERENCE_SLOTS.release()


def _compute(triples, *, timeout, control, unstored=0):
    deadline = monotonic() + timeout

    def check():
        if control is not None:
            control.check()
        check_resource(deadline)

    check()
    settings = get_settings()
    inputs = []
    for row in triples:
        check()
        inputs.append({key: row[key] for key in ("subject", "predicate", "object")})
    raw = encode_json(inputs, check)
    # 작업 디렉터리는 부모가 소유한다(시간 초과·취소로 작업자를 kill해도 파일이 남지 않게).
    from app.db.sqlite.migrate import scratch_dir

    work = tempfile.mkdtemp(prefix="nmo-", dir=scratch_dir())
    try:
        runner = subprocess.run if control is None else _cancellable_run
        options = {} if control is None else {"control": control}
        result = runner(
            [
                sys.executable,
                "-I",
                str(Path(__file__).with_name("ontology_rdf_inference_worker.py")),
                str(settings.rdf_max_graph_triples + unstored),
                str(settings.rdf_inference_cpu_seconds),
                str(settings.rdf_inference_memory_mb),
                settings.rdf_nmo_path,
                work,
            ],
            input=raw,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=max(0.000001, deadline - monotonic()),
            env={},
            check=False,
            **options,
        )
    except subprocess.TimeoutExpired:
        raise DefinitionError(
            422,
            "RDF_INFERENCE_LIMIT",
            f"추론 시간 제한(대기 {settings.rdf_inference_wait_seconds}초, 승인 전체 "
            f"{settings.rdf_approval_seconds}초 중 먼저 닿는 쪽)을 초과했습니다. "
            "RDF_INFERENCE_WAIT_SECONDS·RDF_APPROVAL_SECONDS를 조정하거나 저장 행 수를 줄여 주세요",
        ) from None
    except OSError:
        raise DefinitionError(
            503, "RDF_INFERENCE_UNAVAILABLE", "추론기를 실행할 수 없습니다"
        ) from None
    finally:
        shutil.rmtree(work, ignore_errors=True)
    check()
    if result.returncode < 0:
        raise DefinitionError(
            422,
            "RDF_INFERENCE_LIMIT",
            f"추론 작업자가 신호 {-result.returncode}로 종료됐습니다. CPU 시간 "
            f"{settings.rdf_inference_cpu_seconds}초 제한 또는 메모리 "
            f"{settings.rdf_inference_memory_mb}MiB 부족일 수 있습니다. "
            "RDF_INFERENCE_CPU_SECONDS·RDF_INFERENCE_MEMORY_MB를 조정하거나 "
            "저장 행 수를 줄여 주세요",
        )
    try:
        if result.returncode:
            raise ValueError()
        check()
        detail = json.loads(result.stdout)
        check()
        if not isinstance(detail, dict):
            raise ValueError()
        if detail.get("error") in {"triple_limit", "size_limit"}:
            code = (
                "RDF_GRAPH_TRIPLE_LIMIT"
                if detail["error"] == "triple_limit"
                else "RDF_GRAPH_SIZE_LIMIT"
            )
            raise DefinitionError(
                422,
                code,
                f"{detail.get('phase', 'graph')} 단계에서 저장 한도 "
                f"{settings.rdf_max_graph_triples:,}개를 넘었습니다"
                "(자명한 추론 제외, 직접 사실과 의미 있는 추론 합계). "
                "RDF_MAX_GRAPH_TRIPLES 설정으로 조정합니다",
            )
        if detail.get("error") == "unavailable":
            raise DefinitionError(
                503,
                "RDF_INFERENCE_UNAVAILABLE",
                "추론 실행 파일(nmo)을 실행할 수 없습니다. "
                f"RDF_NMO_PATH({settings.rdf_nmo_path})를 확인하세요",
            )
        if detail.get("error") == "blank_node":
            raise DefinitionError(
                422, "RDF_BLANK_NODE_UNSUPPORTED", "이름 없는 노드는 지원하지 않습니다"
            )
        if detail.get("error") == "compute_timeout":
            raise DefinitionError(422, "RDF_GRAPH_COMPUTE_TIMEOUT", "추론 시간 제한입니다")
        if detail.get("error") == "limit":
            raise DefinitionError(
                422,
                "RDF_INFERENCE_LIMIT",
                f"추론 메모리 {settings.rdf_inference_memory_mb}MiB 또는 출력 한도를 초과했습니다. "
                "RDF_INFERENCE_MEMORY_MB를 조정하거나 저장 행 수를 줄여 주세요",
            )
        if detail.get("error") == "inconsistent":
            raise DefinitionError(
                422, "RDF_INFERENCE_INCONSISTENT", "추론 중 논리적 모순이 발견됐습니다"
            )
        if not isinstance(detail.get("asserted"), list) or not isinstance(
            detail.get("inferred"), list
        ):
            raise ValueError()
    except (ValueError, TypeError):
        raise DefinitionError(
            503, "RDF_INFERENCE_UNAVAILABLE", "추론 결과를 확인할 수 없습니다"
        ) from None
    return detail


def _cancellable_run(args, *, input, timeout, control, **kwargs):
    """소유 스레드가 취소를 관측하고 워커 종료와 회수를 끝낸다.

    입력 쓰기와 출력 읽기는 별도 스레드가 한다. communicate(timeout)을 짧게 반복하면 큰 입력에서
    stdin이 닫히지 않는 경우가 있어(Linux에서 재현) 워커가 EOF를 기다리며 멈춘다.
    """
    kwargs.pop("check", None)
    expires = monotonic() + timeout
    with subprocess.Popen(args, stdin=subprocess.PIPE, **kwargs) as process:
        chunks = []

        def feed():
            try:
                process.stdin.write(input)
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass

        def drain():
            chunks.append(process.stdout.read())

        threads = [Thread(target=feed, daemon=True), Thread(target=drain, daemon=True)]
        for thread in threads:
            thread.start()
        try:
            while True:
                control.check()
                # 서버 메모리만 확인한다. 시간은 아래에서 추론 대기 제한으로 알린다.
                check_resource()
                remaining = expires - monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(args, timeout)
                try:
                    process.wait(timeout=min(0.05, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            for thread in threads:
                thread.join(timeout=5)
            return subprocess.CompletedProcess(args, process.returncode, b"".join(chunks))
        except BaseException:
            process.kill()
            process.wait()
            raise


def infer_graph(triples, *, deadline, control=None, unstored=0):
    """전체 승인 후보를 완결된 저장 형식으로 계산한다. 조회에서는 호출하지 않는다."""
    from pydantic import ValidationError

    from app.service.ontology_rdf_models import RdfObject

    try:
        for triple in triples:
            check_resource(deadline)
            for name in ("subject", "predicate", "object"):
                term = triple[name]
                if (isinstance(term, str) and term.startswith("_:")) or (
                    isinstance(term, dict) and term.get("type") == "bnode"
                ):
                    raise DefinitionError(
                        422, "RDF_BLANK_NODE_UNSUPPORTED", "이름 없는 노드는 지원하지 않습니다"
                    )
            RdfObject.model_validate(triple["object"])
    except ValidationError:
        raise DefinitionError(
            422, "RDF_INVALID_TRIPLE", "트리플과 자료형의 lexical value를 확인해 주세요"
        ) from None
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise DefinitionError(422, "RDF_APPROVAL_TIMEOUT", "승인 시간 제한입니다")
    try:
        detail = _run_inference(
            triples,
            timeout=min(get_settings().rdf_inference_wait_seconds, remaining),
            control=control,
            unstored=unstored,
        )
    except DefinitionError as error:
        codes = {
            "RDF_INFERENCE_LIMIT": (422, "RDF_GRAPH_COMPUTE_TIMEOUT"),
            "RDF_INFERENCE_INCONSISTENT": (422, "RDF_GRAPH_INCONSISTENT"),
            "RDF_INFERENCE_UNAVAILABLE": (503, "RDF_GRAPH_COMPUTE_FAILED"),
            "RDF_INFERENCE_BUSY": (409, "RDF_GRAPH_BUSY"),
        }
        if error.reason not in codes:
            raise
        status, code = codes[error.reason]
        raise DefinitionError(status, code, error.message) from None
    return {
        "formatVersion": 1,
        "engine": "nemo/0.10.1",
        "profile": "RDFS+OWL2RL",
        **detail,
        "limitations": ["owl:imports는 수집하지 않습니다", "정확한 추론 증명은 제공하지 않습니다"],
    }
