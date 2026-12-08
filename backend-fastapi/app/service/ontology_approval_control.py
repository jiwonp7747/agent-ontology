"""승인 소유 스레드와 HTTP 취소 사이의 commit 진입 경계."""

import asyncio
from threading import Event, Lock
from time import monotonic

from app.config.settings import get_settings
from app.service.ontology_common import DefinitionError


class ApprovalControl:
    def __init__(self, *, deadline=None):
        self.deadline = (
            deadline if deadline is not None else monotonic() + get_settings().rdf_approval_seconds
        )
        self.cancelled = Event()
        self.lock = Lock()
        self.committing = False

    def cancel(self):
        with self.lock:
            self.cancelled.set()

    def check(self):
        if self.cancelled.is_set():
            raise DefinitionError(499, "RDF_APPROVAL_CANCELLED", "승인이 취소되었습니다")
        if monotonic() >= self.deadline:
            raise DefinitionError(
                422,
                "RDF_APPROVAL_TIMEOUT",
                f"승인 시간 제한 {get_settings().rdf_approval_seconds}초를 초과했습니다. "
                "RDF 승인은 RDF_APPROVAL_SECONDS 설정으로 조정합니다",
            )

    def enter_commit(self):
        with self.lock:
            self.check()
            self.committing = True

    def remaining_ms(self):
        """남은 승인 시간(ms, 최소 1). 저장소가 DB 호출 하나의 시간 제한으로 쓴다."""
        self.check()
        return max(1, int((self.deadline - monotonic()) * 1000))


async def run_approval_work(function, *args, request=None):
    """요청 취소를 소유 스레드에 전달하고 rollback/연결 반환까지 기다린다."""
    control = ApprovalControl()
    work = asyncio.create_task(asyncio.to_thread(function, *args, control=control))
    try:
        while not work.done():
            if request is not None and await request.is_disconnected():
                control.cancel()
            await asyncio.wait({work}, timeout=0.05)
        return work.result()
    except asyncio.CancelledError:
        control.cancel()
        while not work.done():
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                control.cancel()
            except Exception:
                break
        if work.done() and not work.cancelled():
            work.exception()
        raise
