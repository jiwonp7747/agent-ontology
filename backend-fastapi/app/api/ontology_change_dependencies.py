from typing import Annotated

from fastapi import Depends, Request

from app.db.store import get_store
from app.service.ontology_changes import OntologyChangeService


def get_change_service(request: Request):
    override = getattr(request.app.state, "ontology_change_service_override", None)
    return override or OntologyChangeService(get_store().changes())


Changes = Annotated[OntologyChangeService, Depends(get_change_service)]
