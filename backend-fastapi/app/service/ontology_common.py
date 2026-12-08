"""변경 목록·CQ·RDF가 함께 쓰는 오류·지문·시각 도구."""

import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime


def now():
    return datetime.now(UTC).isoformat()


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
        ).encode()
    ).hexdigest()


def dump(value):
    return (
        value.model_dump(mode="json", by_alias=True)
        if hasattr(value, "model_dump")
        else deepcopy(value)
    )


class DefinitionError(Exception):
    def __init__(self, status, reason, message, *, latest_revision=None, field_issues=None):
        super().__init__(message)
        self.status = status
        self.reason = reason
        self.message = message
        self.latest_revision = latest_revision
        self.field_issues = field_issues or []
