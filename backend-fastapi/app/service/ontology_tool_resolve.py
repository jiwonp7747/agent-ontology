"""메타데이터 도구 입력의 대상 지정: UUID(기존)와 apiName을 모두 받아 UUID로 바꾼다.

ID와 일치하면 그대로 쓰고(기존 호출 불변), 없으면 apiName으로 찾는다. 못 찾으면 어떤 값으로
어디에서 찾았는지와 비슷한 이름을 알려 준다.
"""

from difflib import get_close_matches

from app.service.ontology_service import OntologyInputError, OntologyTypeNotFoundError, _visible

_SHOWN = 8


def _hint(value, names):
    close = get_close_matches(value, names, n=5, cutoff=0.5)
    shown = close or sorted(names)[:_SHOWN]
    label = "비슷한 이름" if close else "등록된 이름"
    return f"{label}: {', '.join(shown)}" if shown else "등록된 항목이 없습니다"


def _find(rows, value):
    """ID 일치 우선, 다음 apiName. 삭제된 항목도 대상이 될 수 있다(복원·이력 도구)."""
    for row in rows:
        if row["id"] == value:
            return row
    return next((row for row in rows if row.get("api_name") == value), None)


def resolve_type(catalog, value):
    row = _find(catalog["object_types"], value)
    if row is None:
        # 추천에는 에이전트에 노출되는(숨김이 아닌) 타입만 쓴다.
        names = [t["api_name"] for t in catalog["object_types"] if _visible(t)]
        raise OntologyTypeNotFoundError(
            f"타입 '{value}'을(를) 찾을 수 없습니다(object_type_id는 UUID 또는 apiName, "
            f"list_ontology_types로 확인). {_hint(value, names)}"
        )
    return row


def resolve_connection(connections, value):
    row = _find(connections, value)
    if row is None:
        raise OntologyTypeNotFoundError(
            f"연결 '{value}'을(를) 찾을 수 없습니다(ID 또는 apiName, list_ontology_connections로 "
            f"확인). {_hint(value, [c['api_name'] for c in connections])}"
        )
    return row


def resolve_property(catalog, type_row, value):
    rows = [p for p in catalog["properties"] if p["object_type_id"] == type_row["id"]]
    row = _find(rows, value)
    if row is None:
        raise OntologyTypeNotFoundError(
            f"속성 '{value}'을(를) 타입 {type_row['api_name']}에서 찾을 수 없습니다"
            f"(속성 ID 또는 apiName). {_hint(value, [p['api_name'] for p in rows if _visible(p)])}"
        )
    return row


def resolve_link(catalog, type_row, value):
    rows = [k for k in catalog["links"] if k["source_type_id"] == type_row["id"]]
    row = _find(rows, value)
    if row is None:
        raise OntologyTypeNotFoundError(
            f"관계 '{value}'을(를) 타입 {type_row['api_name']}(source)에서 찾을 수 없습니다"
            f"(관계 ID 또는 apiName). {_hint(value, [k['api_name'] for k in rows])}"
        )
    return row


def resolve_arguments(payload, catalog, connections):
    """검증된 도구 입력(pydantic 모델)의 이름 지정 필드를 ID로 바꾼 사본을 돌려준다."""
    payload = payload.model_copy(deep=True)
    fields = payload.model_fields_set
    type_row = None
    if "object_type_id" in fields:
        type_row = resolve_type(catalog, payload.object_type_id)
        payload.object_type_id = type_row["id"]
    elif hasattr(payload, "datasource_connection_id") and "datasource_connection_id" in fields:
        # create_ontology_type: 타입은 아직 없고 연결만 이름으로 지정할 수 있다.
        payload.datasource_connection_id = resolve_connection(
            connections, payload.datasource_connection_id
        )["id"]
    if type_row is None:
        return payload
    if getattr(payload, "property_id", None):
        payload.property_id = resolve_property(catalog, type_row, payload.property_id)["id"]
    if getattr(payload, "range_property_id", None):
        payload.range_property_id = resolve_property(catalog, type_row, payload.range_property_id)[
            "id"
        ]
    if getattr(payload, "link_id", None):
        payload.link_id = resolve_link(catalog, type_row, payload.link_id)["id"]
    companions = getattr(payload, "companion_changes", None)
    if companions:
        resolved = {}
        for key, patch in companions.items():
            target = resolve_property(catalog, type_row, key)["id"]
            if target in resolved:
                raise OntologyInputError(f"companion_changes에 같은 속성이 두 번 있습니다: {key}")
            resolved[target] = patch
        payload.companion_changes = resolved
    link = getattr(payload, "link", None)
    if link is not None:
        link.target_type_id = resolve_type(catalog, link.target_type_id)["id"]
        if link.via_property_id is not None:
            link.via_property_id = resolve_property(catalog, type_row, link.via_property_id)["id"]
        _resolve_join_keys(catalog, type_row, link, link.target_type_id)
    changes = getattr(payload, "changes", None)
    if changes is not None:
        if getattr(changes, "target_type_id", None):
            changes.target_type_id = resolve_type(catalog, changes.target_type_id)["id"]
        if getattr(changes, "via_property_id", None):
            changes.via_property_id = resolve_property(catalog, type_row, changes.via_property_id)[
                "id"
            ]
        if getattr(changes, "join_keys", None):
            # 대상 타입을 함께 바꾸면 그 타입, 아니면 지금 관계의 대상 타입의 PK 속성을 찾는다.
            current = next(
                (k for k in catalog["links"] if k["id"] == getattr(payload, "link_id", None)), None
            )
            target_id = changes.target_type_id or (current["target_type_id"] if current else None)
            _resolve_join_keys(catalog, type_row, changes, target_id)
        if getattr(changes, "datasource_connection_id", None):
            changes.datasource_connection_id = resolve_connection(
                connections, changes.datasource_connection_id
            )["id"]
    return payload


def _resolve_join_keys(catalog, source_row, holder, target_type_id):
    """join_keys의 속성 이름을 ID로 바꾼다(source 쪽은 source 타입, target 쪽은 대상 타입에서)."""
    if not getattr(holder, "join_keys", None):
        return
    target_row = next((t for t in catalog["object_types"] if t["id"] == target_type_id), None)
    if target_row is None:
        raise OntologyInputError("join_keys의 대상 타입을 확인할 수 없습니다")
    for key in holder.join_keys:
        key.via_property_id = resolve_property(catalog, source_row, key.via_property_id)["id"]
        key.target_property_id = resolve_property(catalog, target_row, key.target_property_id)["id"]
