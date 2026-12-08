"""Seed CQ graph에서 이관한 순수 메타데이터 관측 함수."""

from copy import deepcopy

TYPE_KEYS = ("id", "apiName", "name", "description", "revision")

PROPERTY_KEYS = (
    "id",
    "apiName",
    "name",
    "description",
    "dataType",
    "required",
    "isTitle",
    "isPrimaryKey",
)

LINK_KEYS = (
    "id",
    "apiName",
    "name",
    "description",
    "inverseApiName",
    "inverseName",
    "sourceTypeId",
    "targetTypeId",
    "sourceTypeApiName",
    "targetTypeApiName",
    "sourceTypeName",
    "targetTypeName",
    "viaPropertyId",
    "viaPropertyApiName",
    "cardinality",
)


def logical_detail(value):
    return {
        "objectType": {
            k: deepcopy(v) for k, v in value.get("objectType", {}).items() if k in TYPE_KEYS
        },
        "properties": [
            {k: deepcopy(v) for k, v in p.items() if k in PROPERTY_KEYS}
            for p in value.get("properties", [])
        ],
        "links": [
            {k: deepcopy(v) for k, v in p.items() if k in LINK_KEYS} for p in value.get("links", [])
        ],
    }


def initial_input(inputs):
    return {
        "question": {
            key: inputs["question"].get(key, "") for key in ("question", "purpose", "criteria")
        },
        "objectTypes": [
            {key: item.get(key) for key in ("id", "apiName", "name", "description")}
            for item in inputs["logicalMetadata"]["types"]
        ],
        "validationScope": "타입 목록에서 시작해 필요한 정의와 실데이터를 읽기 도구로 확인한다.",
    }


def observed_metadata(inputs, observations):
    types = {item["id"]: {**item, "properties": [], "links": []} for item in inputs["objectTypes"]}
    for item in observations:
        if item["status"] != "success" or item["toolName"] != "system__get_ontology_type":
            continue
        result = item["result"]
        obj = result.get("objectType", {})
        if obj.get("id") in types:
            types[obj["id"]] = {
                **obj,
                "properties": result.get("properties", []),
                "links": result.get("links", []),
            }
    return {"types": list(types.values())}


def matches_initial_metadata(metadata, observations):
    expected = {item["id"]: item for item in metadata["types"]}
    for observation in observations:
        if (
            observation["status"] != "success"
            or observation["toolName"] != "system__get_ontology_type"
        ):
            continue
        result = observation["result"]
        obj = result.get("objectType", {})
        before = expected.get(obj.get("id"))
        if before is None or any(obj.get(k) != v for k, v in before.items() if k in TYPE_KEYS):
            return False
        for collection in ("properties", "links"):
            after = {item["id"]: item for item in result.get(collection, [])}
            if set(after) != {item["id"] for item in before[collection]}:
                return False
            for item in before[collection]:
                if any(after[item["id"]].get(k) != v for k, v in item.items()):
                    return False
    return True
