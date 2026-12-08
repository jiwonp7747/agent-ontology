"""실행기가 원천 연결을 얻는 경로. 저장소가 쓰는 실제 테이블 이름에는 의존하지 않는다."""

import asyncio
import json
import logging
from hmac import compare_digest
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, model_validator

from app.api.deps import get_ontology_service
from app.common.credential_crypto import CredentialCryptoError, decrypt_credential
from app.common.response import SuccessCode, api_success_response
from app.security.models import AuthnMode
from app.security.permissions import can_access, current_principal
from app.service.ontology_metadata_models import Identifier, MetadataModel
from app.service.ontology_service import (
    OntologyMetadataError,
    OntologyService,
    validate_connection_config,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["datasources"])
Service = Annotated[OntologyService, Depends(get_ontology_service)]


def require_user():
    principal = current_principal()
    if principal.authn_mode != AuthnMode.JWT or not principal.authorization_enabled:
        raise HTTPException(403, "요청자 인증이 필요합니다")


def require_consumer(request: Request):
    settings = request.app.state.datasource_registry_settings
    current = settings.datasource_resolve_token
    if not current:
        raise HTTPException(503, "레지스트리 소비자 인증이 구성되지 않았습니다")
    supplied = request.headers.getlist("x-datasource-service-token")
    if len(supplied) != 1:
        raise HTTPException(403, "레지스트리 소비자 인증이 필요합니다")
    provided = supplied[0].encode()
    current_ok = compare_digest(current.encode(), provided)
    previous = settings.datasource_resolve_previous_token
    previous_ok = bool(previous) and compare_digest(previous.encode(), provided)
    if not (current_ok or previous_ok):
        raise HTTPException(403, "레지스트리 소비자 인증이 필요합니다")


class Selector(MetadataModel):
    id: str | None = Field(default=None, min_length=1, max_length=36)
    api_name: Identifier | None = None

    @model_validator(mode="after")
    def exactly_one(self):
        if (self.id is None) == (self.api_name is None):
            raise ValueError("id 또는 apiName 하나를 지정하세요")
        return self


def public_fields(row):
    return {
        "id": row["id"],
        "apiName": row["api_name"],
        "name": row["name"],
        "dbType": row["db_type"],
    }


def source_access():
    if can_access("SYSTEM", "DATA", "MANAGE"):
        return None
    return {
        permission.resource_id.removeprefix("DATASOURCE:")
        for permission in current_principal().permissions
        if permission.resource_type == "SYSTEM"
        and permission.action_code == "VIEW"
        and permission.resource_id.startswith("DATASOURCE:")
    }


def resolve(service, selector, allowed):
    repository = service.data_sources
    selected = selector.id
    if selector.api_name is not None:
        name = selector.api_name.casefold()
        matches = [
            row
            for row in repository.list_connections()
            if (allowed is None or row["id"] in allowed) and row["api_name"].casefold() == name
        ]
        if len(matches) > 1:
            raise HTTPException(409, "대소문자로 구분할 수 없는 연결 이름입니다")
        selected = matches[0]["id"] if matches else None
    row = (
        repository.get_connection(selected)
        if selected and (allowed is None or selected in allowed)
        else None
    )
    if not row or (
        selector.api_name and row["api_name"].casefold() != selector.api_name.casefold()
    ):
        raise HTTPException(404, "데이터 소스를 찾을 수 없습니다")
    try:
        raw = decrypt_credential(row["config_encrypted"], service.credential_key)
        config = validate_connection_config(row["db_type"], json.loads(raw))
    except (CredentialCryptoError, OntologyMetadataError, ValueError, TypeError):
        raise HTTPException(503, "원천 연결 설정을 사용할 수 없습니다") from None
    return {**public_fields(row), "config": config}


@router.get("/api/datasources/visible", dependencies=[Depends(require_user)])
@router.get(
    "/internal/datasources", dependencies=[Depends(require_consumer), Depends(require_user)]
)
async def list_datasources(service: Service):
    allowed = source_access()
    rows = (
        await asyncio.to_thread(service.data_sources.list_connections)
        if allowed or allowed is None
        else []
    )
    response = api_success_response(
        SuccessCode.OK,
        [public_fields(row) for row in rows if allowed is None or row["id"] in allowed],
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post(
    "/internal/datasources/resolve", dependencies=[Depends(require_consumer), Depends(require_user)]
)
async def resolve_datasource(selector: Selector, service: Service):
    actor = current_principal().user_id
    try:
        result = await asyncio.to_thread(resolve, service, selector, source_access())
    except Exception:
        logger.info(
            "datasource resolve actor=%r api_name=%r accepted=false", actor, selector.api_name
        )
        raise
    logger.info("datasource resolve actor=%r api_name=%r accepted=true", actor, result["apiName"])
    response = api_success_response(SuccessCode.OK, result)
    response.headers["Cache-Control"] = "no-store"
    return response
