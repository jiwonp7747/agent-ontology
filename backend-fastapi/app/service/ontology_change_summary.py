"""MCP 쓰기 응답과 변경 목록의 요약형. 전체 내용은 ontology_change_read로 본다."""

_KEEP = (
    "changeId",
    "operation",
    "targetId",
    "status",
    "createUserId",
    "createdAt",
    "reviewedAt",
    "applyError",
    "identityWarning",
)


def _ids(rows):
    return {row["id"] for row in rows or ()}


def _metadata_result(value):
    result = value.get("result")
    if not isinstance(result, dict) or "objectType" not in result:
        return None
    obj = result["objectType"]
    before = value.get("before") or {}
    arguments = value.get("arguments") or {}
    summary = {
        "objectType": {
            key: obj.get(key) for key in ("id", "apiName", "name", "revision", "isVisible")
        }
    }
    props = result.get("properties") or []
    links = result.get("links") or []
    operation = value.get("operation")
    if operation == "create_ontology_type":
        # 이어서 속성·관계를 다룰 때 필요한 ID를 준다.
        summary["properties"] = [
            {"id": p["id"], "apiName": p["apiName"], "isPrimaryKey": p.get("isPrimaryKey")}
            for p in props
        ]
    elif operation == "create_ontology_property":
        old = _ids(before.get("properties"))
        summary["properties"] = [
            {"id": p["id"], "apiName": p["apiName"]} for p in props if p["id"] not in old
        ]
    elif operation in {"update_ontology_property", "delete_ontology_property"}:
        wanted = {arguments.get("propertyId"), *(arguments.get("companionChanges") or {})}
        summary["properties"] = [
            {"id": p["id"], "apiName": p["apiName"], "isDeleted": p.get("isDeleted")}
            for p in props
            if p["id"] in wanted
        ]
    elif operation == "set_ontology_visibility" and arguments.get("propertyId"):
        summary["properties"] = [
            {"id": p["id"], "apiName": p["apiName"], "isVisible": p.get("isVisible")}
            for p in props
            if p["id"] == arguments["propertyId"]
        ]
    elif operation == "create_ontology_link":
        old = _ids(before.get("links"))
        summary["links"] = [
            {key: k.get(key) for key in ("id", "apiName", "targetTypeId", "viaPropertyId")}
            for k in links
            if k["id"] not in old
        ]
    elif operation in {"update_ontology_link", "delete_ontology_link"}:
        summary["links"] = [
            {
                key: k.get(key)
                for key in ("id", "apiName", "targetTypeId", "viaPropertyId", "isDeleted")
            }
            for k in links
            if k["id"] == arguments.get("linkId")
        ]
    elif operation == "set_ontology_query_constraint":
        summary["queryConstraint"] = {
            key: obj.get(key)
            for key in (
                "queryRangePropertyId",
                "queryMaxRangeDays",
                "queryMaxHops",
                "queryRangeCondition",
            )
        }
        summary["hasQueryGuide"] = bool(obj.get("queryGuide"))
    return summary


def summarize_change(value, *, with_result=True):
    """변경 한 건의 요약. pending이면 반영 전이라는 뜻이며 승인에 쓰는 digest를 남긴다."""
    summary = {key: value[key] for key in _KEEP if value.get(key) is not None}
    arguments = value.get("arguments") or {}
    if arguments.get("reason"):
        summary["reason"] = arguments["reason"]
    if arguments.get("expectedRevision") is not None:
        summary["expectedRevision"] = arguments["expectedRevision"]
    if value.get("status") == "pending" and value.get("digest"):
        summary["digest"] = value["digest"]
    if with_result:
        result = _metadata_result(value)
        if result is not None:
            summary["result"] = result
        elif isinstance(value.get("result"), dict) and "graphVersion" in value["result"]:
            summary["result"] = {
                key: value["result"].get(key)
                for key in ("graphVersion", "assertedCount", "inferredCount")
            }
    summary["detail"] = {
        "tool": "ontology_change_read",
        "arguments": {"change_id": value["changeId"]},
    }
    return summary
