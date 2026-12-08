"""Oracle 드라이버 오류를 저장소 중립 오류(app.db.store_errors)로 바꾸는 경계."""

import oracledb

from app.db.error_translation import translator
from app.db.store_errors import (
    StoreBusyError,
    StoreError,
    StoreIntegrityError,
    StoreTimeoutError,
    StoreUnavailableError,
)

# Oracle call_timeout 초과: thin DPY-4024, thick DPI-1067.
TIMEOUT_CODES = ("DPY-4024", "DPI-1067")
# 잠금 대기 제한: ORA-00054(NOWAIT/WAIT 초과), ORA-30006(WAIT 초과), ORA-04021(라이브러리 잠금).
BUSY_CODES = {54, 30006, 4021}


def is_timeout(error):
    return any(code in str(error) for code in TIMEOUT_CODES)


def store_error(error: oracledb.Error) -> StoreError:
    detail = error.args[0] if error.args else None
    code = getattr(detail, "full_code", None)
    if isinstance(error, oracledb.IntegrityError):
        kind = StoreIntegrityError
    elif is_timeout(error):
        kind = StoreTimeoutError
    elif getattr(detail, "code", None) in BUSY_CODES:
        kind = StoreBusyError
    else:
        kind = StoreUnavailableError
    return kind(str(error), code=code if isinstance(code, str) else None)


# 밑줄 메서드와 모듈 함수는 바꾸지 않는다. 저장소 안의 시간 초과 판별·연결 폐기
# (mark_timed_out, DefinitionError 변환)는 원래 oracledb 오류를 보아야 하기 때문이다.
translate_errors = translator(oracledb.Error, store_error)
