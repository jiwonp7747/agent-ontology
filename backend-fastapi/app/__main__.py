"""`python -m app` 실행 진입점."""

import os


def _sqlite_tmpdir():
    """sqlite 모드면 SQLite 임시 파일을 데이터 디렉터리의 tmp/에 둔다(시스템 /tmp가 작을 수 있다).

    SQLite는 sqlite3 모듈을 처음 import할 때 라이브러리를 초기화하며 SQLITE_TMPDIR을 읽고,
    그 뒤에 바꾼 값은 쓰지 않는다. 그래서 sqlite3를 import하는 어떤 모듈보다 먼저 프로세스 환경
    변수로 정한다(.env 파일의 값은 여기서 읽지 않는다). 이미 지정돼 있으면 그대로 둔다.
    """
    data_dir = os.environ.get("ONTOLOGY_DATA_DIR", "").strip()
    if os.environ.get("STORE_BACKEND", "").strip().lower() != "sqlite" or not data_dir:
        return
    if "SQLITE_TMPDIR" in os.environ or not os.path.isdir(data_dir):
        return
    directory = os.path.join(data_dir, "tmp")
    os.makedirs(directory, exist_ok=True)
    os.environ["SQLITE_TMPDIR"] = directory


_sqlite_tmpdir()

import logging  # noqa: E402

import uvicorn  # noqa: E402

from app.config.settings import get_settings  # noqa: E402

logger = logging.getLogger(__name__)


def main():
    settings = get_settings()
    if not settings.auth_enabled:
        logger.warning(
            "AUTH_ENABLED=false: 인증 없이 모든 접속을 받습니다. 신뢰된 네트워크에서만 사용하세요"
        )
    uvicorn.run(
        "app.main:create_app",
        factory=True,
        host=settings.ontology_host.strip() or "0.0.0.0",
        port=settings.ontology_port,
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
