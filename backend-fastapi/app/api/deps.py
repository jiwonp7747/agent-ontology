from fastapi import Request

from app.common.errors import AppError, ErrorCode
from app.config.settings import get_settings
from app.db.store import get_store
from app.service.ontology_metadata_candidates import MetadataCandidates
from app.service.ontology_service import OntologyService


def _store_configured(settings):
    # sqlite 모드는 기동 때 데이터 디렉터리를 확인했으므로 Oracle 계정이 필요 없다.
    return settings.store_backend == "sqlite" or bool(
        settings.oracle_user and settings.oracle_password
    )


def get_ontology_service(request: Request):
    override = getattr(request.app.state, "ontology_service_override", None)
    if override is not None:
        return override
    settings = get_settings()
    if not _store_configured(settings):
        raise AppError(ErrorCode.DB_UNAVAILABLE)
    store = get_store(settings)
    return OntologyService(
        store.metadata(), settings.datasource_credential_key, store.datasources()
    )


def get_metadata_candidates(request: Request):
    override = getattr(request.app.state, "ontology_metadata_candidates_override", None)
    if override is not None:
        return override
    settings = get_settings()
    if not _store_configured(settings):
        raise AppError(ErrorCode.DB_UNAVAILABLE)
    return MetadataCandidates(get_store(settings).metadata())
