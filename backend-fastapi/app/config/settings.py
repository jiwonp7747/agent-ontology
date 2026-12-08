"""Ontology 프로세스가 소유하는 설정. Seed 설정/사용자 DB에 의존하지 않는다."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# 메모리 그래프 캐시(`/rdf/inference`)가 한 번에 올리는 행 수의 방어 상한.
RDF_GRAPH_TRIPLES_CEILING = 500000
# RDF 저장 한도 설정의 허용 최댓값. 승인·추론은 그래프를 메모리에 올리지 않는다(AGENT-402).
RDF_STORED_TRIPLES_CEILING = 50_000_000


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # 자체 저장소(메타데이터·연결 등록부·변경·CQ·RDF) 구현. sqlite는 컨테이너 하나가 로컬에
    # 마운트한 ONTOLOGY_DATA_DIR의 파일 하나를 쓴다(트리플 50만 건 이하).
    store_backend: Literal["oracle", "sqlite"] = "oracle"
    # sqlite 모드의 데이터 디렉터리. 기동할 때 있는지·쓸 수 있는지 확인한다(파일 이름은 고정).
    ontology_data_dir: str = ""
    oracle_user: str | None = None
    oracle_password: str | None = Field(default=None, repr=False)
    oracle_dsn: str | None = None
    oracle_host: str = "localhost"
    oracle_port: int = 1521
    oracle_service_name: str = "FREEPDB1"
    oracle_pool_min: int = Field(default=1, ge=0)
    oracle_pool_max: int = Field(default=10, ge=1)
    oracle_pool_increment: int = Field(default=1, ge=1)
    oracle_pool_ping_interval: int = 60
    oracle_pool_wait_timeout_ms: int = 10000
    oracle_call_timeout_ms: int = 10000
    oracle_expire_time: int = 0
    oracle_client_lib_dir: str | None = None
    oracle_thick_mode: bool = False
    datasource_credential_key: str = Field(default="", repr=False)
    datasource_resolve_token: str = Field(default="", repr=False)
    datasource_resolve_previous_token: str = Field(default="", repr=False)
    auth_jwks_url: str = ""
    auth_issuer: str = ""
    jwt_issuer: str = ""
    jwt_audience: str = "ontology-service"
    jwt_keys_json: str = Field(default="{}", repr=False)
    jwt_grants_json: str = Field(default="{}", repr=False)
    # 폐기(0.2.2): 값이 있으면 시작할 때 경고만 남기고 무시한다.
    jwt_review_keys_json: str = Field(default="{}", repr=False)
    # false면 JWT를 검증하지 않고 모든 접속을 고정 주체로 받는다(신뢰된 네트워크 전용).
    auth_enabled: bool = True
    rdf_approval_mode: Literal["manual", "immediate"] = "manual"
    # RDF 추론 용량(AGENT-285). 환경 변수 이름은 필드 이름의 대문자다.
    # 저장 한도: 직접 사실과 추론 결과(자명한 추론 제외)를 합친 전체 RDF 트리플 수.
    # 승인은 DB에서 흘려 읽어 추론한다. 이 값은 Pod 메모리가 아니라 추론기 메모리·시간과 정한다.
    rdf_max_graph_triples: int = Field(default=10_000_000, ge=1, le=RDF_STORED_TRIPLES_CEILING)
    # 추론 작업자 한도: CPU 초, 대기(wall) 초, 메모리 MiB.
    # 승인 전체 제한(rdf_approval_seconds)이 대기 시간보다 커야 저장 시간이 남는다.
    rdf_inference_cpu_seconds: int = Field(default=60, ge=1, le=600)
    rdf_inference_wait_seconds: int = Field(default=60, ge=1, le=600)
    rdf_inference_memory_mb: int = Field(default=512, ge=128, le=16384)
    # 추론 실행 파일(Nemo nmo)의 절대 경로. 작업자는 env={}로 실행되어 PATH를 쓰지 않는다.
    rdf_nmo_path: str = Field(default="/usr/local/bin/nmo", min_length=1)
    # RDF 그래프 조회(순회·어휘·추론 조회)의 시간 제한(초). 버전이 바뀐 직후 첫 조회는 저장 행
    # 전체를 DB에서 다시 읽어 적재하므로 저장 행 수에 비례해 늘어난다.
    rdf_read_seconds: int = Field(default=30, ge=1, le=600)
    # 승인 한 건의 전체 제한(초). 추론 대기 시간과 저장·재적재 시간을 모두 포함한다.
    rdf_approval_seconds: int = Field(default=120, ge=10, le=900)
    # 서버 프로세스 RSS가 이 값을 넘으면 RDF 그래프 적재·조회를 거절한다(MiB).
    rdf_process_memory_mb: int = Field(default=2048, ge=128, le=16384)
    ontology_host: str = ""
    ontology_port: int = Field(default=8000, ge=1, le=65535)
    # 인증 off에서 받을 Host(host:port, 쉼표 구분). 비우면 Host·Origin을 검사하지 않는다.
    auth_disabled_allowed_hosts: str = ""
    # 외부 조회 기본 timeout(초). 연결 config의 timeout_s가 있으면 그 값이 우선한다.
    datasource_query_timeout_seconds: float = Field(default=30, gt=0, le=3600)
    sqream_query_timeout_seconds: float = Field(default=600, gt=0, le=3600)
    # 인스턴스 IRI의 앞부분. 환경마다 IRI가 달라지지 않도록 접속 주소와 무관한 고정값을 쓴다.
    ontology_iri_base: str = Field(default="https://ontology.local/object", min_length=1)
    # ontology_search(AGENT-414). 임베딩 주소는 OpenAI 호환 `/v1`까지의 주소이며 비우면 의미 검색을
    # 끄고 키워드만 쓴다. API 키가 있으면 Bearer로 보낸다.
    ontology_search_embedding_url: str = ""
    ontology_search_embedding_model: str = Field(default="bge-m3-ko", min_length=1)
    ontology_search_embedding_api_key: str = Field(default="", repr=False)
    ontology_search_embedding_timeout_seconds: float = Field(default=10, gt=0, le=300)
    # Pod 로컬 검색 색인 파일을 두는 쓰기 가능한 디렉터리. 정본에서 다시 만들므로 보존하지 않는다.
    ontology_search_index_dir: str = Field(default="/tmp/ontology-search", min_length=1)
    # 색인을 다시 만들 때 정본(트리플)을 읽는 시간 제한(초).
    ontology_search_build_seconds: int = Field(default=300, ge=10, le=3600)

    @model_validator(mode="after")
    def sqlite_has_data_dir(self):
        if self.store_backend == "sqlite" and not self.ontology_data_dir.strip():
            raise ValueError("STORE_BACKEND=sqlite에는 ONTOLOGY_DATA_DIR가 필요합니다")
        return self

    @model_validator(mode="after")
    def inference_fits_approval(self):
        if self.rdf_inference_wait_seconds >= self.rdf_approval_seconds:
            raise ValueError("RDF_INFERENCE_WAIT_SECONDS는 RDF_APPROVAL_SECONDS보다 작아야 합니다")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
