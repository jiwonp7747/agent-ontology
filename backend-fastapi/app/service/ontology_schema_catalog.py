"""프롬프트에 전달하는 공개 논리 스키마. 연결·물리 컬럼은 반환하지 않는다."""

MAX_CATALOG_TYPES = 200


def visible(record):
    return not record.get("is_deleted") and record.get("is_visible", True) is not False


def build_schema_catalog(bundles, type_api_names):
    by_name = {
        bundle["object_type"]["api_name"]: bundle
        for bundle in bundles
        if visible(bundle["object_type"])
    }
    type_names_by_id = {bundle["object_type"]["id"]: name for name, bundle in by_name.items()}
    names = sorted(by_name) if type_api_names is None else list(dict.fromkeys(type_api_names))
    if len(names) > MAX_CATALOG_TYPES:
        raise ValueError("타입 수가 많습니다. 필요한 API 이름을 지정해 주세요")

    types = []
    unavailable = []
    for name in names:
        bundle = by_name.get(name)
        if bundle is None:
            unavailable.append(name)
            continue
        row = bundle["object_type"]
        properties = [
            {
                "apiName": prop["api_name"],
                "name": prop["name"],
                "dataType": prop["data_type"],
                "required": prop.get("required", False),
                "isPrimaryKey": prop.get("is_primary_key", False),
                "isTitle": prop.get("is_title", False),
            }
            for prop in sorted(bundle["properties"], key=lambda item: item["api_name"])
            if visible(prop)
        ]
        links = [
            {
                "apiName": link["api_name"],
                "name": link["name"],
                "inverseApiName": link["inverse_api_name"],
                "cardinality": link["cardinality"],
                "sourceType": type_names_by_id[link["source_type_id"]],
                "targetType": type_names_by_id[link["target_type_id"]],
            }
            for link in sorted(
                bundle["links"],
                key=lambda item: (
                    item["api_name"],
                    item["source_type_id"],
                    item["target_type_id"],
                    item["id"],
                ),
            )
            if visible(link)
            and {link["source_type_id"], link["target_type_id"]} <= type_names_by_id.keys()
        ]
        actions = [
            {
                "apiName": action["api_name"],
                "name": action["name"],
                "description": action.get("description"),
            }
            for action in sorted(bundle["actions"], key=lambda item: item["api_name"])
            if visible(action)
        ]
        types.append(
            {
                "apiName": name,
                "name": row["name"],
                "description": row.get("description"),
                "properties": properties,
                "links": links,
                "actions": actions,
            }
        )
    return {
        "totalTypeCount": len(by_name),
        "types": types,
        "unavailableTypeApiNames": unavailable,
    }
