"""타입·속성 묶음의 변경 검증과 불변 revision. 인스턴스 DB에는 쓰지 않는다."""

from copy import deepcopy
from uuid import uuid4

from app.service.ontology_link_keys import (
    apply_join_keys,
    pair_targets_problem,
    pairs_for,
    target_ids,
    via_ids,
)
from app.service.ontology_metadata_models import (
    PropertyCreate,
    TypeCreate,
    TypePatch,
)
from app.service.ontology_service import (
    OntologyInputError,
    OntologyMetadataError,
    OntologyService,
    OntologyTypeNotFoundError,
    _datasource,
    _public,
    _visible,
    instance_iri_info,
    link_join,
    listed_type,
    pk_properties,
)
from app.service.ontology_tool_resolve import resolve_connection

_CONSTRAINT_FIELDS = {
    "query_range_property_id",
    "query_max_range_days",
    "query_max_hops",
}


class OntologyConflictError(OntologyInputError):
    """stale revision 또는 참조 충돌(API 409). reason은 화면이 원인을 구분하게 한다."""

    def __init__(self, message="", reason=None):
        super().__init__(message)
        self.reason = reason


def _without_empty_via_keys(link):
    """단일 키 관계는 via_keys 키를 두지 않는다.

    snapshot·detail은 변경 제안의 before와 승인 때의 현재 값을 fingerprint로 비교한다. 이 키는
    새로 생겼으므로, 값이 없을 때도 넣으면 0.1.7(또는 구버전 replica)이 만든 before와 달라져
    기존 검토 대기 변경이 CHANGE_STALE이 된다.
    """
    copied = deepcopy(link)
    if copied.get("via_keys") is None:
        copied.pop("via_keys", None)
    return copied


def snapshot(catalog, type_id):
    record = next((t for t in catalog["object_types"] if t["id"] == type_id), None)
    if record is None:
        raise OntologyTypeNotFoundError(type_id)
    return {
        "object_type": deepcopy(record),
        "properties": sorted(
            (deepcopy(p) for p in catalog["properties"] if p["object_type_id"] == type_id),
            key=lambda p: p["id"],
        ),
        # 링크는 source 타입의 revision에 속한다. 속성처럼 삭제된 것도 남긴다.
        "links": sorted(
            (
                _without_empty_via_keys(k)
                for k in catalog["links"]
                if k["source_type_id"] == type_id
            ),
            key=lambda k: k["id"],
        ),
    }


def public_snapshot(bundle):
    return {
        "objectType": _public(bundle["object_type"]),
        "properties": [_public(p) for p in bundle["properties"]],
        # 링크 기록 이전 snapshot에는 links 키가 없다.
        "links": [_public(k) for k in bundle.get("links", [])],
    }


def _validate_lite(types, props, links):
    """조회 제약·visible 불변식. 생성·수정·속성 변경·삭제·복원·dry-run 모두 _validate를 거친다."""
    # 짝의 대상 속성(대상의 UNIQUE 묶음에 든 PK 밖 열 포함)도 조회에 쓰이므로 숨길 수 없다.
    via_id_set = {
        i
        for link in links
        if not link.get("is_deleted")
        for i in (*via_ids(link), *target_ids(link))
    }
    for t in types.values():
        if t.get("is_deleted"):
            continue
        name = t["api_name"]
        range_id = t.get("query_range_property_id")
        days = t.get("query_max_range_days")
        if range_id:
            prop = props.get(range_id)
            if prop is None or prop["object_type_id"] != t["id"]:
                raise OntologyInputError(f"{name}: 조회 범위 속성은 같은 타입의 속성이어야 합니다")
            if prop.get("is_deleted"):
                raise OntologyInputError(
                    f"{name}.{prop['api_name']}: 조회 범위 속성은 삭제된 속성일 수 없습니다"
                )
            if prop["data_type"] not in ("date", "datetime"):
                raise OntologyInputError(f"{name}: 조회 범위 속성은 date/datetime이어야 합니다")
            if days is None:
                raise OntologyInputError(f"{name}: 조회 범위 속성에는 최대 일수가 필요합니다")
        elif days is not None:
            raise OntologyInputError(f"{name}: 최대 일수는 조회 범위 속성과 함께 지정합니다")
        # 저장한 상태와 범위 속성이 어긋나면 에이전트가 따를 조건이 모호해지므로 거절한다.
        # 상태를 저장하지 않은 기존 타입(None)은 범위 속성 유무로 해석하므로 검사하지 않는다.
        condition = t.get("query_range_condition")
        if condition in ("required", "optional") and not range_id:
            raise OntologyInputError(
                f"{name}: 범위 조건 상태가 {condition}이면 조회 범위 속성과 최대 일수가 필요합니다"
            )
        if condition in ("unconfirmed", "not_needed") and range_id:
            raise OntologyInputError(
                f"{name}: 조회 범위 속성이 있으면 범위 조건 상태는 required 또는 optional이어야 "
                f"합니다({condition}이면 범위 속성을 해제하세요)"
            )
        if days is not None and (type(days) is not int or not 1 <= days <= 3660):
            raise OntologyInputError(f"{name}: 최대 일수는 1~3660이어야 합니다")
        hops = t.get("query_max_hops")
        if hops is not None and (type(hops) is not int or hops not in (0, 1)):
            raise OntologyInputError(f"{name}: 관계 홉 수는 0 또는 1이어야 합니다")
        for p in props.values():
            if p["object_type_id"] != t["id"] or p.get("is_deleted") or _visible(p):
                continue
            if p["is_primary_key"] or p["is_title"] or p["id"] == range_id or p["id"] in via_id_set:
                raise OntologyInputError(
                    f"{name}.{p['api_name']}: PK·제목·조회 범위·관계 연결 속성은 숨길 수 없습니다"
                )


def _family(data_type):
    # 계열이 다르면(숫자↔문자 등) 관계 조회 SQL의 비교가 실패한다.
    # integer와 decimal은 같은 숫자 계열이다.
    return "number" if data_type in ("integer", "decimal") else data_type


def _check_link_reference(catalog, link, keys=None):
    """관계의 대상 키·연결 속성 조합 검사(등록·대상/연결 속성 수정 공통).

    keys: 이번 요청의 join_keys를 (via id, 대상 속성 id) 짝으로 푼 목록(없으면 None).
    짝의 대상 속성 묶음은 대상 PK 전체(AGENT-346)이거나 대상 PK 전체를 포함하는 UNIQUE 열 묶음
    (AGENT-354)이어야 한다. 복합 PK 대상은 join_keys가 반드시 있어야 한다(AGENT-359).
    """
    props = {p["id"]: p for p in catalog["properties"]}
    target_pks = [
        p
        for p in catalog["properties"]
        if p["object_type_id"] == link["target_type_id"]
        and p["is_primary_key"]
        and not p.get("is_deleted")
    ]
    pairs = list(keys) if keys else pairs_for(link, target_pks)
    pk_ids = {p["id"] for p in target_pks}
    if len(target_pks) > 1 and not pairs:
        raise OntologyInputError(
            f"복합 PK 타입(PK {len(target_pks)}개)이 대상이면 join_keys로 대상 PK 속성 전체를 "
            "연결 속성과 짝지어야 합니다"
        )
    if keys and len(keys) == 1 and keys[0][1] not in pk_ids:
        raise OntologyInputError(
            "대상 타입의 PK 속성은 하나입니다. 한 쌍만 줄 때는 그 PK와 짝지으세요"
        )
    if pairs:
        problem = pair_targets_problem([t for _, t in pairs], pk_ids)
        if problem:
            raise OntologyInputError(f"join_keys: {problem}")
    if len({v for v, _ in pairs}) != len(pairs):
        raise OntologyInputError("join_keys에 같은 연결 속성이 두 번 있습니다")
    for via_id, target_id in pairs:
        via, target = props.get(via_id), props.get(target_id)
        if via is None or via["object_type_id"] != link["source_type_id"] or via.get("is_deleted"):
            raise OntologyInputError(
                "via_property는 source_type의 property여야 합니다(삭제되지 않은 속성)"
            )
        if (
            target is None
            or target["object_type_id"] != link["target_type_id"]
            or target.get("is_deleted")
        ):
            raise OntologyInputError(
                "join_keys의 대상 속성은 대상 타입의 삭제되지 않은 속성이어야 합니다"
            )
        if _family(via["data_type"]) != _family(target["data_type"]):
            raise OntologyInputError(
                "연결 속성과 대상 타입 PK의 data_type 계열이 같아야 합니다"
                f"(integer·decimal은 서로 허용): {via['api_name']}({via['data_type']}) ↔ "
                f"{target['api_name']}({target['data_type']})"
            )
    if not pairs and target_pks:
        via = props.get(link["via_property_id"])
        if via is not None and _family(via["data_type"]) != _family(target_pks[0]["data_type"]):
            raise OntologyInputError(
                "연결 속성과 대상 타입 PK의 data_type 계열이 같아야 합니다"
                "(integer·decimal은 서로 허용)"
            )


class OntologyMetadataService:
    def __init__(self, service: OntologyService):
        self.service = service
        self.repository = service.repository

    def list_types(
        self,
        include_deleted=False,
        include_hidden=False,
        connection=None,
        schema=None,
        table=None,
    ):
        catalog = self.repository.read_catalog()
        counts = {}
        for prop in catalog["properties"]:
            if not prop.get("is_deleted"):
                counts[prop["object_type_id"]] = counts.get(prop["object_type_id"], 0) + 1

        def table_key(t):
            return (
                t["datasource_connection_id"],
                str(t["datasource_schema"]).lower(),
                str(t["datasource_table"]).lower(),
            )

        # 같은 테이블 후보에도 숨김 정책을 적용한다(숨김 타입 이름을 알리지 않는다).
        live = [
            t
            for t in catalog["object_types"]
            if not t.get("is_deleted") and (include_hidden or _visible(t))
        ]
        by_table = {}
        for t in live:
            by_table.setdefault(table_key(t), []).append(t["api_name"])
        wanted = None
        if connection is not None:
            wanted = resolve_connection(self.service.data_sources.list_connections(), connection)[
                "id"
            ]
        items = []
        for t in catalog["object_types"]:
            if t.get("is_deleted") and not include_deleted:
                continue
            if not (include_hidden or _visible(t)):
                continue
            if wanted is not None and t["datasource_connection_id"] != wanted:
                continue
            if schema is not None and str(t["datasource_schema"]).lower() != schema.lower():
                continue
            if table is not None and str(t["datasource_table"]).lower() != table.lower():
                continue
            same = by_table.get(table_key(t), []) if not t.get("is_deleted") else []
            items.append(
                {
                    **listed_type(t),
                    "propertyCount": counts.get(t["id"], 0),
                    "sameTable": [name for name in same if name != t["api_name"]],
                }
            )
        return items

    def detail(self, type_id, include_deleted=False, include_hidden=True, ordered=False):
        # 변경 제안 snapshot·검증은 숨김 항목까지 필요하므로 기본은 전체다. 도구 계층만 거른다.
        # ordered는 읽기 응답(도구·REST)에서만 켠다. snapshot의 fingerprint는 리스트 순서를
        # 보존하므로, 바꾸면 배포 전·구버전 replica의 대기 변경이 승인 때 CHANGE_STALE이 된다.
        catalog = self.repository.read_catalog()
        result = snapshot(catalog, type_id)
        if not include_deleted:
            if result["object_type"].get("is_deleted"):
                raise OntologyTypeNotFoundError(type_id)
            result["properties"] = [p for p in result["properties"] if not p.get("is_deleted")]
        if not include_hidden:
            if not _visible(result["object_type"]):
                raise OntologyTypeNotFoundError(type_id)
            result["properties"] = [p for p in result["properties"] if _visible(p)]
        public = public_snapshot(result)
        if ordered:
            # 읽는 순서: PK(apiName 오름차순, IRI 키 순서와 같음) → 제목 → 나머지(apiName).
            # 속성 표에 생성 순서 컬럼이 없어 등록 순서는 복원할 수 없으므로 UUID 순(무작위) 대신
            # 결정적인 순서를 준다.
            public["properties"].sort(
                key=lambda p: (
                    0 if p["isPrimaryKey"] else 1 if p["isTitle"] else 2,
                    p["apiName"],
                )
            )
        types = {t["id"]: t for t in catalog["object_types"]}
        properties = {p["id"]: p for p in catalog["properties"]}
        connections = {c["id"]: c for c in self.service.data_sources.list_connections()}
        public["datasource"] = _datasource(
            connections.get(result["object_type"]["datasource_connection_id"])
        )
        public["instanceIri"] = instance_iri_info(
            result["object_type"], pk_properties(result["properties"])
        )
        public["links"] = []
        for link in sorted(catalog["links"], key=lambda item: (item["api_name"], item["id"])):
            if type_id not in (link["source_type_id"], link["target_type_id"]):
                continue
            source = types.get(link["source_type_id"])
            target = types.get(link["target_type_id"])
            via = properties.get(link["via_property_id"])
            if source is None or target is None or via is None:
                raise OntologyMetadataError("관계가 참조하는 타입 또는 속성을 확인할 수 없습니다")
            target_pks = [
                p
                for p in catalog["properties"]
                if p["object_type_id"] == target["id"]
                and p["is_primary_key"]
                and not p.get("is_deleted")
            ]
            if not include_deleted and any(
                row.get("is_deleted") for row in (link, source, target, via)
            ):
                continue
            if not include_hidden and not all(_visible(row) for row in (source, target)):
                continue
            relation = _public(_without_empty_via_keys(link))
            relation.update(
                sourceTypeApiName=source["api_name"],
                sourceTypeName=source["name"],
                targetTypeApiName=target["api_name"],
                targetTypeName=target["name"],
                viaPropertyApiName=via["api_name"],
                # 건너편 타입 상세를 다시 조회하지 않고도 JOIN SQL을 쓸 수 있게 한다.
                **link_join(
                    source,
                    target,
                    via,
                    next(iter(target_pks), None),
                    connections,
                    [(properties[v], properties[t]) for v, t in pairs_for(link, target_pks)],
                ),
            )
            public["links"].append(relation)
        return public

    def history(self, type_id, limit=50, offset=0):
        snapshot(self.repository.read_catalog(), type_id)
        rows = self.repository.revision_history(type_id, limit + 1, offset)
        return {
            "items": [_public(r) for r in rows[:limit]],
            "hasMore": len(rows) > limit,
            "limit": limit,
            "offset": offset,
        }

    def revision(self, type_id, revision):
        result = self.repository.get_revision(type_id, revision)
        if result is None:
            raise OntologyTypeNotFoundError(f"{type_id} revision {revision}")
        return public_snapshot(result)

    def _validate(self, before, after):
        types = {t["id"]: t for t in after["object_types"]}
        props = {p["id"]: p for p in after["properties"]}
        old_types = {t["id"]: t for t in before["object_types"]}
        old_props = {p["id"]: p for p in before["properties"]}
        for key, rows in after.items():
            if len({r["id"] for r in rows}) != len(rows):
                raise OntologyInputError(f"중복 ID: {key}")
        if len({t["api_name"] for t in types.values()}) != len(types):
            raise OntologyConflictError(
                "같은 api_name의 타입은 삭제 후에도 재사용할 수 없습니다", "DUPLICATE_API_NAME"
            )
        names = [(p["object_type_id"], p["api_name"]) for p in props.values()]
        if len(set(names)) != len(names):
            raise OntologyConflictError(
                "중복 property api_name: 삭제 후에도 같은 타입에서 재사용할 수 없습니다",
                "DUPLICATE_PROPERTY_API_NAME",
            )
        for prop in props.values():
            old = old_props.get(prop["id"])
            if old and old["object_type_id"] != prop["object_type_id"]:
                raise OntologyInputError("property object_type_id는 변경할 수 없습니다")
        connections = {c["id"]: c["db_type"] for c in after["connections"]}
        old_links = {k["id"]: k for k in before["links"]}
        # 이번 변경이 건드린 타입(타입 행·속성이 이전과 다른 것). 건드리지 않은 타입의 기존
        # 정의 문제가 무관한 타입의 쓰기를 막지 않도록, 구조 검증은 건드린 타입에만 한다.
        changed = {
            tid
            for tid, t in types.items()
            if t != old_types.get(tid)
            or [p for p in props.values() if p["object_type_id"] == tid]
            != [p for p in old_props.values() if p["object_type_id"] == tid]
        }
        try:
            for t in types.values():
                old = old_types.get(t["id"])
                if old and old["api_name"] != t["api_name"]:
                    raise OntologyInputError("타입 apiName은 변경할 수 없습니다")
                if t["api_name"].startswith("~"):
                    raise OntologyInputError(
                        "타입 apiName은 ~로 시작할 수 없습니다(테이블 관계 RDF 주소 예약)"
                    )
                if not t.get("is_deleted"):
                    if t["datasource_connection_id"] not in connections:
                        raise OntologyInputError(
                            "datasource_connection_id가 등록된 connection이 아닙니다"
                        )
                    if connections[t["datasource_connection_id"]] not in ("oracle", "sqream"):
                        raise OntologyInputError(
                            "객체 타입은 Oracle·SQream 연결만 사용할 수 있습니다"
                        )
                    if t["id"] in changed:
                        self.service._validate_type_properties(
                            t,
                            [
                                p
                                for p in props.values()
                                if p["object_type_id"] == t["id"] and not p.get("is_deleted")
                            ],
                        )
            for p in props.values():
                old = old_props.get(p["id"])
                if old and any(old[k] != p[k] for k in ("api_name", "object_type_id")):
                    raise OntologyInputError("속성 apiName과 소속 타입은 변경할 수 없습니다")
                if p["object_type_id"] not in types:
                    raise OntologyInputError("속성의 소속 타입이 없습니다")
            links = {link["id"]: link for link in after["links"]}
            for link in links.values():
                self.service._validate_link(link, types, props, links)
                # 삭제된 관계는 이름만 예약하고(재사용 불가) 참조 대상 변경을 막지 않는다.
                if link.get("is_deleted"):
                    continue
                source, target = types[link["source_type_id"]], types[link["target_type_id"]]
                # 연결 속성과 짝의 대상 속성(PK 밖 열 포함)은 조인에 쓰여 함께 보호한다.
                references = [props.get(i) for i in (*via_ids(link), *target_ids(link))]
                if (
                    source.get("is_deleted")
                    or target.get("is_deleted")
                    or any(p is None or p.get("is_deleted") for p in references)
                ):
                    raise OntologyConflictError(f"관계 {link['api_name']}이 참조 중입니다")
                link_touched = (
                    link != old_links.get(link["id"])
                    or source["id"] in changed
                    or target["id"] in changed
                )
                target_pk_count = sum(
                    1
                    for p in props.values()
                    if p["object_type_id"] == target["id"]
                    and p["is_primary_key"]
                    and not p.get("is_deleted")
                )
                if link_touched and target_pk_count > 1 and not link.get("via_keys"):
                    raise OntologyInputError(
                        f"관계 {link['api_name']}의 대상 {target['api_name']}은(는) 복합 PK "
                        "타입이라 join_keys로 PK 전체를 짝지어야 합니다"
                    )
                for reference in references:
                    old_reference = old_props.get(reference["id"])
                    if old_reference and any(
                        old_reference[k] != reference[k] for k in ("data_type", "datasource_column")
                    ):
                        raise OntologyConflictError(
                            f"관계 {link['api_name']}의 참조 속성 변경입니다"
                        )
                old_target = old_types.get(target["id"])
                if old_target:
                    old_pk = [
                        (p["id"], p["data_type"], p["datasource_column"])
                        for p in old_props.values()
                        if p["object_type_id"] == target["id"]
                        and p["is_primary_key"]
                        and not p.get("is_deleted")
                    ]
                    new_pk = [
                        (p["id"], p["data_type"], p["datasource_column"])
                        for p in props.values()
                        if p["object_type_id"] == target["id"]
                        and p["is_primary_key"]
                        and not p.get("is_deleted")
                    ]
                    if old_pk != new_pk:
                        raise OntologyConflictError(f"관계 {link['api_name']}의 대상 PK 변경입니다")
                for t in (source, target):
                    old = old_types.get(t["id"])
                    if old and any(
                        old[k] != t[k]
                        for k in (
                            "datasource_connection_id",
                            "datasource_schema",
                            "datasource_table",
                        )
                    ):
                        raise OntologyConflictError(
                            f"관계 {link['api_name']}의 물리 매핑 변경입니다"
                        )
                if link_touched:
                    # 등록·수정뿐 아니라 import(CLI) 경로도 같은 규칙을 한 곳에서 받는다:
                    # 복합 대상은 짝 전체, 짝의 연결 속성은 서로 다르고 source의 삭제되지 않은 속성,
                    # 자료형 종류 일치. 참조 충돌(409) 검사가 먼저 나가도록 마지막에 둔다.
                    _check_link_reference(after, link)
            action_names = set()
            for action in after["actions"]:
                if action["object_type_id"] not in types:
                    raise OntologyInputError("액션의 소속 타입이 없습니다")
                key = (action["object_type_id"], action["api_name"])
                if key in action_names:
                    raise OntologyInputError("중복 액션 apiName입니다")
                action_names.add(key)
        except OntologyMetadataError as error:
            raise OntologyInputError(str(error)) from error
        _validate_lite(types, props, after["links"])

    def _save(self, repo, before, after, touched, operation, actor, reason, restored_from=None):
        self._validate(before, after)
        for type_id in sorted(touched):
            t = next(t for t in after["object_types"] if t["id"] == type_id)
            old = next((t for t in before["object_types"] if t["id"] == type_id), None)
            old_revision = int(old.get("revision", 0)) if old else 0
            if old and old_revision == 0:
                baseline = snapshot(before, type_id)
                baseline["object_type"]["revision"] = 1
                repo.append_revision(baseline, "baseline", "migration", "최초 상태")
                old_revision = 1
            t["revision"] = old_revision + 1
        # RDF 자동 행 원본이 바뀐 항목만 같은 트랜잭션에서 동기화 대기로 표시한다(AGENT-401).
        # revision만 바뀐 것은 뺀다.
        refs = set()
        for key, kind in (("object_types", "type"), ("properties", "property"), ("links", "link")):
            old = {r["id"]: {k: v for k, v in r.items() if k != "revision"} for r in before[key]}
            for record in after[key]:
                if old.get(record["id"]) != {k: v for k, v in record.items() if k != "revision"}:
                    refs.add(f"{kind}:{record['id']}")
        repo.save_metadata(after, pending_refs=refs)
        for type_id in sorted(touched):
            repo.append_revision(snapshot(after, type_id), operation, actor, reason, restored_from)

    def _check_link_constraint(self, catalog, link):
        """복합 참조 키(2쌍 이상)만 원본 Oracle FK와 대조한다. 제안 dry-run과 승인 적용 모두."""
        if link.get("via_keys"):
            self.service.check_link_constraint(
                link,
                {t["id"]: t for t in catalog["object_types"]},
                {p["id"]: p for p in catalog["properties"]},
            )

    def change(
        self,
        operation,
        payload,
        type_id=None,
        property_id=None,
        actor="anonymous",
        change_id=None,
    ):
        sync = getattr(self.service, "rdf_sync", None)
        with self.repository.metadata_transaction() as repo:
            before = repo.read_catalog()
            after, type_id = self._changed(repo, before, operation, payload, type_id, property_id)
            bundles = repo.list_type_bundles() if sync is not None else None
            self._save(
                repo,
                before,
                after,
                {type_id},
                operation,
                actor,
                getattr(payload, "reason", ""),
                getattr(payload, "target_revision", None),
            )
            if sync is not None:
                # 같은 트랜잭션에서 RDF 자동 행을 맞춘다(AGENT-383 §3.2).
                # 실패하면 메타데이터 변경도 되돌린다.
                sync(repo, bundles, actor, change_id)
            return public_snapshot(snapshot(after, type_id))

    def validate_change(self, operation, payload, type_id=None, property_id=None):
        """제안 단계 dry-run. 잠금 없이 현재 catalog로 결과를 만들어 불변식만 검사한다."""
        before = self.repository.read_catalog()
        after, _ = self._changed(self.repository, before, operation, payload, type_id, property_id)
        self._validate(before, after)

    def _changed(self, repo, before, operation, payload, type_id, property_id):
        after = deepcopy(before)
        if operation == "create_type":
            type_id = str(uuid4())
            data = TypeCreate.model_validate(payload).model_dump()
            properties = data.pop("properties")
            record = self.service._normalize_type({"id": type_id, **data})
            record.update(is_deleted=False, revision=0)
            after["object_types"].append(record)
            for prop in properties:
                after["properties"].append(
                    {"id": str(uuid4()), "object_type_id": type_id, "is_deleted": False, **prop}
                )
        else:
            current = snapshot(after, type_id)
            record = next(t for t in after["object_types"] if t["id"] == type_id)
            if int(record.get("revision", 0)) != payload.expected_revision:
                raise OntologyConflictError(
                    "revision이 변경되었습니다. 최신 상태를 다시 조회하세요"
                )
            if record.get("is_deleted") and operation != "restore":
                raise OntologyConflictError("삭제된 타입은 먼저 복원해야 합니다")
            if operation == "update_type":
                changes = payload.changes.model_dump(exclude_unset=True)
                if record.get("query_constraint_error") and any(
                    key.startswith("query_") for key in changes
                ):
                    # 해석하지 못한 저장 값에는 범위 제약이 있었을 수 있다. 일부만 바꾸면 나머지가
                    # 조용히 풀리므로 제약 값 셋을 모두 지정한 경우에만 교체한다.
                    if not _CONSTRAINT_FIELDS <= changes.keys():
                        raise OntologyInputError(
                            f"{record['query_constraint_error']}"
                            "(범위 속성·최대 일수·홉 수를 모두 지정)"
                        )
                    record.pop("query_constraint_error", None)
                    record.pop("query_constraint_raw", None)
                record.update(changes)
            elif operation == "delete_type":
                record["is_deleted"] = True
            elif operation == "create_property":
                after["properties"].append(
                    {
                        "id": str(uuid4()),
                        "object_type_id": type_id,
                        "is_deleted": False,
                        **payload.property.model_dump(),
                    }
                )
            elif operation in ("update_property", "delete_property"):
                targets = {
                    p["id"]: p
                    for p in after["properties"]
                    if p["object_type_id"] == type_id and not p.get("is_deleted")
                }
                if property_id not in targets:
                    raise OntologyTypeNotFoundError(property_id)
                if property_id in payload.companion_changes:
                    raise OntologyInputError("주 대상 속성은 companionChanges에 중복할 수 없습니다")
                for companion_id, changes in payload.companion_changes.items():
                    if companion_id not in targets:
                        raise OntologyTypeNotFoundError(companion_id)
                    targets[companion_id].update(changes.model_dump(exclude_unset=True))
                if operation == "delete_property":
                    targets[property_id]["is_deleted"] = True
                else:
                    targets[property_id].update(payload.changes.model_dump(exclude_unset=True))
            elif operation == "create_link":
                link = {
                    "id": str(uuid4()),
                    "source_type_id": type_id,
                    "is_deleted": False,
                    "via_keys": None,
                    **payload.link.model_dump(exclude={"join_keys"}),
                }
                keys = None
                if payload.link.join_keys:
                    keys = [
                        (k.via_property_id, k.target_property_id) for k in payload.link.join_keys
                    ]
                    apply_join_keys(link, keys)
                _check_link_reference(after, link, keys)
                self._check_link_constraint(after, link)
                after["links"].append(link)
            elif operation in ("update_link", "delete_link"):
                link = next(
                    (
                        k
                        for k in after["links"]
                        if k["id"] == payload.link_id
                        and k["source_type_id"] == type_id
                        and not k.get("is_deleted")
                    ),
                    None,
                )
                if link is None:
                    raise OntologyTypeNotFoundError(payload.link_id)
                if operation == "delete_link":
                    link["is_deleted"] = True
                else:
                    changes = payload.changes.model_dump(exclude_unset=True)
                    join_keys = changes.pop("join_keys", None)
                    link.update(changes)
                    keys = None
                    if join_keys:
                        keys = [(k["via_property_id"], k["target_property_id"]) for k in join_keys]
                        apply_join_keys(link, keys)
                    elif "via_property_id" in changes or "target_type_id" in changes:
                        # 단일 연결 속성으로 바꾸거나 대상만 바꾸면 이전 짝 목록은 비운다
                        link["via_keys"] = None
                    if join_keys or "target_type_id" in changes or "via_property_id" in changes:
                        # 대상·연결 속성을 바꾸면 등록할 때와 같은 검증을 다시 받는다.
                        _check_link_reference(after, link, keys)
                        self._check_link_constraint(after, link)
            elif operation == "restore":
                past = repo.get_revision(type_id, payload.target_revision)
                if past is None:
                    raise OntologyTypeNotFoundError(f"revision {payload.target_revision}")
                record.pop("query_constraint_error", None)
                record.pop("query_constraint_raw", None)
                # 상태가 없던 판으로 되돌리면 저장 상태도 없앤다(범위 속성 유무로 해석).
                record["query_range_condition"] = None
                record.update(past["object_type"])
                historical = {p["id"]: p for p in past["properties"]}
                for prop in after["properties"]:
                    if prop["object_type_id"] == type_id:
                        if prop["id"] in historical:
                            prop.update(historical[prop["id"]])
                        else:
                            prop["is_deleted"] = True
                record["revision"] = current["object_type"]["revision"]
            else:
                raise OntologyInputError("지원하지 않는 변경 작업입니다")
        return after, type_id

    def preview_restore(self, type_id, payload):
        # preview도 현재 참조와 revision을 읽고 검증하지만 저장하지 않는다.
        with self.repository.metadata_transaction() as repo:
            current = repo.read_catalog()
            before = snapshot(current, type_id)
            if before["object_type"].get("revision", 0) != payload.expected_revision:
                raise OntologyConflictError("revision이 변경되었습니다")
            past = repo.get_revision(type_id, payload.target_revision)
            if past is None:
                raise OntologyTypeNotFoundError(f"revision {payload.target_revision}")
            after = deepcopy(current)
            target = next(t for t in after["object_types"] if t["id"] == type_id)
            target.pop("query_constraint_error", None)
            target.pop("query_constraint_raw", None)
            target["query_range_condition"] = None
            target.update(past["object_type"])
            target["revision"] = payload.expected_revision + 1
            historical = {p["id"]: p for p in past["properties"]}
            for prop in after["properties"]:
                if prop["object_type_id"] == type_id:
                    if prop["id"] in historical:
                        prop.update(historical[prop["id"]])
                    else:
                        prop["is_deleted"] = True
            self._validate(current, after)
            return {
                "expectedRevision": payload.expected_revision,
                "targetRevision": payload.target_revision,
                "before": public_snapshot(before),
                "after": public_snapshot(snapshot(after, type_id)),
            }

    def import_metadata(self, bundle, actor="cli"):
        normalizers = {
            "object_types": self.service._normalize_type,
            "properties": self.service._normalize_property,
            "links": self.service._normalize_link,
            "actions": self.service._normalize_action,
        }
        sync = getattr(self.service, "rdf_sync", None)
        with self.repository.metadata_transaction() as repo:
            before = repo.read_catalog()
            bundles = repo.list_type_bundles() if sync is not None else None
            after = deepcopy(before)
            touched = set()
            for key, normalize in normalizers.items():
                rows = {r["id"]: r for r in after[key]}
                for raw in bundle.get(key, []):
                    record = normalize(raw)
                    old = rows.get(record["id"])
                    if old and old.get("is_deleted"):
                        # 타입·속성은 복원으로 되살리지만 관계는 복원 대상이 아니다.
                        raise OntologyConflictError(
                            "삭제된 관계는 import로 되살릴 수 없습니다. "
                            "다른 apiName으로 다시 등록하세요"
                            if key == "links"
                            else "삭제된 항목은 CLI import 대신 revision 복원으로 복구하세요"
                        )
                    if key == "object_types":
                        TypePatch.model_validate(
                            {k: v for k, v in record.items() if k in TypePatch.model_fields}
                        )
                        record.update(is_deleted=False, revision=(old or {}).get("revision", 0))
                        if old and old.get("query_constraint_extra"):
                            record["query_constraint_extra"] = old["query_constraint_extra"]
                        touched.add(record["id"])
                    elif key == "properties":
                        PropertyCreate.model_validate(
                            {k: v for k, v in record.items() if k in PropertyCreate.model_fields}
                        )
                        record["is_deleted"] = False
                        touched.add(record["object_type_id"])
                    elif key == "links":
                        record["is_deleted"] = False
                    rows[record["id"]] = record
                after[key] = list(rows.values())
            self._save(repo, before, after, touched, "import", actor, "관리 CLI import")
            if sync is not None:
                sync(repo, bundles, actor, None)
