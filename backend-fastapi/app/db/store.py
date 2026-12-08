"""자체 저장소 구현을 고르는 한 곳. 서비스·API는 저장소 클래스를 직접 만들지 않고 여기서 받는다.

각 생성 함수는 `connection=`을 받으면 그 연결(같은 트랜잭션)을 쓰고, 없으면 스스로 연결을 얻는다.
"""

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from app.config.settings import Settings, get_settings
from app.db.datasource import DataSourceRepository
from app.db.ontology_change_repository import OracleOntologyChangeRepository
from app.db.ontology_question_repository import OracleOntologyQuestionRepository
from app.db.ontology_rdf_definition_repository import OracleRdfDefinitionRepository
from app.db.ontology_rdf_source_repository import OracleOntologyRdfSourceRepository
from app.db.ontology_rdf_sync_pending_repository import OracleRdfSyncPendingRepository
from app.db.ontology_rdf_triple_repository import OracleOntologyRdfTripleRepository
from app.db.ontology_rdf_vocabulary_repository import OracleOntologyRdfVocabularyRepository
from app.db.ontology_repository import OracleOntologyRepository
from app.db.sqlite.migrate import DB_FILE
from app.db.sqlite.rdf import (
    SqliteDefinitionRepository,
    SqliteSourceRepository,
    SqliteTripleRepository,
    SqliteVocabularyRepository,
)
from app.db.sqlite.repositories import (
    SqliteChangeRepository,
    SqliteDatasourceRegistry,
    SqliteMetadataRepository,
    SqliteQuestionRepository,
    SqliteSyncPendingRepository,
)
from app.db.store_protocols import (
    ChangeRepository,
    DatasourceRegistry,
    DefinitionRepository,
    MetadataRepository,
    QuestionRepository,
    SourceRepository,
    SyncPendingRepository,
    TripleRepository,
    VocabularyRepository,
)


@dataclass(frozen=True)
class Store:
    metadata: Callable[..., MetadataRepository]
    datasources: Callable[..., DatasourceRegistry]
    changes: Callable[..., ChangeRepository]
    questions: Callable[..., QuestionRepository]
    triples: Callable[..., TripleRepository]
    vocabulary: Callable[..., VocabularyRepository]
    sources: Callable[..., SourceRepository]
    definitions: Callable[..., DefinitionRepository]
    sync_pending: Callable[..., SyncPendingRepository]


ORACLE_STORE = Store(
    metadata=OracleOntologyRepository,
    datasources=DataSourceRepository,
    changes=OracleOntologyChangeRepository,
    questions=OracleOntologyQuestionRepository,
    triples=OracleOntologyRdfTripleRepository,
    vocabulary=OracleOntologyRdfVocabularyRepository,
    sources=OracleOntologyRdfSourceRepository,
    definitions=OracleRdfDefinitionRepository,
    sync_pending=OracleRdfSyncPendingRepository,
)


def sqlite_store(path) -> Store:
    """SQLite 파일 하나(path)의 자체 저장소. 단일 컨테이너 전용(app/db/sqlite/migrate.py)."""
    return Store(
        metadata=partial(SqliteMetadataRepository, path),
        datasources=partial(SqliteDatasourceRegistry, path),
        changes=partial(SqliteChangeRepository, path),
        questions=partial(SqliteQuestionRepository, path),
        triples=partial(SqliteTripleRepository, path),
        vocabulary=partial(SqliteVocabularyRepository, path),
        sources=partial(SqliteSourceRepository, path),
        definitions=partial(SqliteDefinitionRepository, path),
        sync_pending=partial(SqliteSyncPendingRepository, path),
    )


def get_store(settings: Settings | None = None) -> Store:
    # 허용 값은 Settings.store_backend(Literal)가 기동 시 검증한다.
    settings = settings or get_settings()
    if settings.store_backend == "sqlite":
        return sqlite_store(Path(settings.ontology_data_dir) / DB_FILE)
    return ORACLE_STORE
