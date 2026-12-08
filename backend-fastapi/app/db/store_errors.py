"""저장소 구현과 무관한 자체 저장소 오류. 저장소 밖 코드는 드라이버 예외 대신 이 오류를 처리한다."""


class StoreError(Exception):
    """자체 저장소 처리 실패. code는 진단용 드라이버 오류 코드(예: ORA-00001)이며 없을 수 있다."""

    def __init__(self, message="", *, code=None):
        super().__init__(message)
        self.code = code


class StoreIntegrityError(StoreError):
    """고유·무결성 제약 위반."""


class StoreUnavailableError(StoreError):
    """저장소 접속·처리 불가."""


class StoreTimeoutError(StoreUnavailableError):
    """저장소 호출 시간 제한 초과."""


class StoreBusyError(StoreError):
    """다른 작업이 잡은 잠금을 제한 시간 안에 얻지 못했다."""
