"""관측·메타데이터와 CQ 평가의 결정적 정합성 검사. LLM 실행은 소비자 소유다."""

from enum import StrEnum

from app.service.ontology_common import dump


class OutputFailureReason(StrEnum):
    UNKNOWN_REFERENCE = "UNKNOWN_REFERENCE"
    UNKNOWN_PATH_ID = "UNKNOWN_PATH_ID"
    MISSING_PATH_ID = "MISSING_PATH_ID"
    PROPERTY_OBJECT_TYPE = "PROPERTY_OBJECT_TYPE"
    LINK_ENDPOINT_MISMATCH = "LINK_ENDPOINT_MISMATCH"
    PREDICATE_NOT_OWNED = "PREDICATE_NOT_OWNED"
    AMBIGUITY_DESCRIPTION_MISSING = "AMBIGUITY_DESCRIPTION_MISSING"
    EVIDENCE_DESCRIPTION_MISSING = "EVIDENCE_DESCRIPTION_MISSING"
    CONCEPT_RECOMMENDATION_INVALID = "CONCEPT_RECOMMENDATION_INVALID"


class QuestionOutputError(ValueError):
    def __init__(self, reason: OutputFailureReason, message: str):
        super().__init__(message)
        self.reason = OutputFailureReason(reason)


def searched_sources(observations):
    return [
        {
            "evidenceId": o["evidenceId"],
            "toolName": o["toolName"],
            "status": o["status"],
            "source": o.get("arguments", {}).get("type")
            or o.get("arguments", {}).get("object_type_id"),
        }
        for o in observations
    ]


class QuestionValidator:
    @staticmethod
    def incomplete_result(summary, observations=()):
        queries = [
            o
            for o in observations
            if o.get("toolName") in {"system__query_objects", "system__get_ontology_instance"}
        ]
        status = (
            "partial"
            if any(o["status"] == "success" for o in queries)
            else "unavailable"
            if queries
            else "not_queried"
        )
        return {
            "requiresInstanceData": None,
            "solvability": "unverified",
            "summary": summary,
            "missingEvidence": [],
            "ambiguousMeaning": [],
            "reasoning": [],
            "conceptVerification": {"status": "unknown"},
            "dataVerification": {
                "status": status,
                "coverage": "unknown",
                "queryPurpose": "unknown",
                "summary": summary,
                "evidenceIds": [],
                "searchedSources": searched_sources(observations),
            },
        }

    def validate_result(self, result, metadata, observations):
        inputs = {"logicalMetadata": metadata}
        valid_ids = set()
        for item in inputs["logicalMetadata"]["types"]:
            valid_ids.add(str(item["id"]))
            for child in item["properties"] + item["links"]:
                valid_ids.add(str(child["id"]))
        reference_ids = valid_ids | {item["evidenceId"] for item in observations}
        for item in [*result.reasoning, *result.missing_evidence, *result.ambiguous_meaning]:
            if set(item.reference_ids) - reference_ids:
                raise QuestionOutputError(
                    OutputFailureReason.UNKNOWN_REFERENCE,
                    "검증 결과에 알려지지 않은 근거 ID가 있습니다",
                )
        types = {str(item["id"]): item for item in inputs["logicalMetadata"]["types"]}
        for triple in result.reasoning:
            for identifier in (triple.subject_id, triple.predicate_id, triple.object_id):
                if identifier is not None and identifier not in valid_ids:
                    raise QuestionOutputError(
                        OutputFailureReason.UNKNOWN_PATH_ID, "경로에 알려지지 않은 ID가 있습니다"
                    )
            subject = types.get(triple.subject_id)
            if (
                triple.subject_id is not None
                and subject is None
                or triple.object_id is not None
                and triple.object_id not in types
                or triple.predicate_id is not None
                and subject is None
            ):
                raise QuestionOutputError(
                    OutputFailureReason.MISSING_PATH_ID,
                    "주어·목적어는 타입이어야 하며 관계에는 주어 타입이 필요합니다",
                )
            if triple.predicate_id is None or subject is None:
                if triple.support != "supported":
                    continue
                raise QuestionOutputError(
                    OutputFailureReason.MISSING_PATH_ID, "검증된 경로의 주어와 관계 ID가 필요합니다"
                )
            properties = {str(p["id"]): p for p in subject["properties"]}
            links = {str(link["id"]): link for link in subject["links"]}
            if triple.predicate_id in properties:
                if triple.object_id is not None:
                    raise QuestionOutputError(
                        OutputFailureReason.PROPERTY_OBJECT_TYPE,
                        "속성 경로의 값은 타입 ID가 아닙니다",
                    )
            elif triple.predicate_id in links:
                link = links[triple.predicate_id]
                if (
                    str(link["sourceTypeId"]) != triple.subject_id
                    or str(link["targetTypeId"]) != triple.object_id
                ):
                    raise QuestionOutputError(
                        OutputFailureReason.LINK_ENDPOINT_MISMATCH,
                        "등록된 관계의 방향과 대상이 일치하지 않습니다",
                    )
            else:
                raise QuestionOutputError(
                    OutputFailureReason.PREDICATE_NOT_OWNED,
                    "주어 타입에 속하지 않는 속성 또는 관계입니다",
                )
            if triple.support != "supported":
                continue
            required_refs = {triple.subject_id, triple.predicate_id}
            if triple.object_id:
                required_refs.add(triple.object_id)
            # 연결 검증을 통과한 경로의 출처는 서버가 확정한다. 중복 출력 누락은 실패가 아니다.
            triple.reference_ids = sorted(set(triple.reference_ids) | required_refs)
            # 모델이 붙인 레이블 대신 확인된 메타데이터 이름을 사용한다.
            triple.subject = subject.get("name") or subject.get("apiName") or triple.subject_id
            predicate = properties.get(triple.predicate_id) or links[triple.predicate_id]
            triple.predicate = (
                predicate.get("name") or predicate.get("apiName") or triple.predicate_id
            )
            if triple.object_id:
                target = types[triple.object_id]
                triple.object = target.get("name") or target.get("apiName") or triple.object_id
            else:
                triple.object = properties[triple.predicate_id].get("dataType") or "값"
        concept_status = (
            "complete"
            if result.reasoning and all(t.support == "supported" for t in result.reasoning)
            else "unknown"
        )
        if result.ambiguous_meaning:
            observed_types = {
                o["result"].get("objectType", {}).get("id")
                for o in observations
                if o["status"] == "success" and o["toolName"] == "system__get_ontology_type"
            }
            confirmed_missing = False
            for gap in result.ambiguous_meaning:
                proposed = gap.recommended_concept
                if (
                    proposed is None
                    or not proposed.name.strip()
                    or not proposed.description.strip()
                ):
                    raise QuestionOutputError(
                        OutputFailureReason.CONCEPT_RECOMMENDATION_INVALID,
                        "부족한 개념의 종류·이름·설명을 제안해야 합니다",
                    )
                for identifier in (proposed.subject_id, proposed.object_id):
                    if identifier is not None and identifier not in types:
                        raise QuestionOutputError(
                            OutputFailureReason.UNKNOWN_PATH_ID,
                            "제안 개념의 기존 타입 참조가 올바르지 않습니다",
                        )
                if proposed.kind == "class":
                    candidates = list(types.values())
                else:
                    if proposed.subject_id is None:
                        raise QuestionOutputError(
                            OutputFailureReason.CONCEPT_RECOMMENDATION_INVALID,
                            "속성·관계 제안에는 기존 주어 타입이 필요합니다",
                        )
                    if proposed.subject_id not in observed_types:
                        continue
                    collection = "properties" if proposed.kind == "property" else "links"
                    candidates = types[proposed.subject_id][collection]
                if any(
                    proposed.name.strip().casefold() == str(item.get(key, "")).strip().casefold()
                    for item in candidates
                    for key in ("name", "apiName")
                ):
                    raise QuestionOutputError(
                        OutputFailureReason.CONCEPT_RECOMMENDATION_INVALID,
                        "이미 등록된 개념을 누락된 개념으로 제안할 수 없습니다",
                    )
                confirmed_missing = True
            concept_status = "missing" if confirmed_missing else "unknown"
            result.solvability = "needs_clarification" if confirmed_missing else "unverified"
        elif result.solvability == "needs_clarification":
            raise QuestionOutputError(
                OutputFailureReason.AMBIGUITY_DESCRIPTION_MISSING,
                "모호한 의미에 대한 설명이 없습니다",
            )
        elif result.solvability == "answerable":
            if (
                result.missing_evidence
                or not result.reasoning
                or any(t.support != "supported" for t in result.reasoning)
            ):
                result.solvability = "unverified"
        if result.solvability == "partial" and not result.missing_evidence:
            raise QuestionOutputError(
                OutputFailureReason.EVIDENCE_DESCRIPTION_MISSING,
                "부족한 근거에 대한 설명이 없습니다",
            )
        value = dump(result)
        value["conceptVerification"] = {"status": concept_status}
        data = value["dataVerification"]
        data["searchedSources"] = searched_sources(observations)
        successful = {
            o["evidenceId"]: o
            for o in observations
            if o["status"] == "success"
            and o["toolName"] in {"system__query_objects", "system__get_ontology_instance"}
        }
        if set(data["evidenceIds"]) - successful.keys():
            raise QuestionOutputError(
                OutputFailureReason.UNKNOWN_REFERENCE, "실제 성공한 조회 근거가 아닙니다"
            )
        refs = [successful[key] for key in data["evidenceIds"]]

        def limited(value):
            if isinstance(value, dict):
                return bool(value.get("hasMore") or value.get("truncated")) or any(
                    limited(v) for v in value.values()
                )
            return isinstance(value, list) and any(limited(v) for v in value)

        existence = data["queryPurpose"] == "existence" and any(
            o["result"].get("items") or o["result"].get("instance") for o in refs
        )
        coverage_ok = (
            bool(refs) and data["coverage"] == "sufficient" and data["queryPurpose"] != "unknown"
        )
        if not existence and any(
            limited(o["result"]) or o["arguments"].get("offset", 0) != 0 for o in refs
        ):
            coverage_ok = False
        # 단순히 아무 조회나 성공한 것으로 모든 경로의 실데이터를 확인했다고 인정하지 않는다.
        queried_types = {o["arguments"].get("type") for o in refs}
        relevant_queries = {
            o["evidenceId"]
            for o in refs
            if o["arguments"].get("type")
            in {types.get(t.subject_id, {}).get("apiName") for t in result.reasoning}
            and (
                o["result"].get("items")
                or o["result"].get("instance")
                or (
                    not limited(o["result"])
                    and o["arguments"].get("offset", 0) == 0
                    and data["coverage"] == "sufficient"
                    and data["queryPurpose"] != "unknown"
                )
            )
        }
        if value["solvability"] == "partial" and (
            concept_status != "complete"
            or not result.requires_instance_data
            or not relevant_queries
            or any(not (set(g.reference_ids) & relevant_queries) for g in result.missing_evidence)
        ):
            value["solvability"] = "unverified"
        actual_links = []
        for observation in refs:
            for link in observation["result"].get("links", []):
                queried_types.add(link.get("targetTypeApiName"))
                actual_links.append((observation["arguments"].get("type"), link))
        for triple in result.reasoning:
            subject = types.get(triple.subject_id, {})
            if subject.get("apiName") not in queried_types:
                coverage_ok = False
            if triple.object_id:
                target = types.get(triple.object_id, {})
                link = next(
                    (
                        link
                        for link in subject.get("links", [])
                        if link["id"] == triple.predicate_id
                    ),
                    {},
                )
                if not any(
                    (
                        source == subject.get("apiName")
                        and actual.get("direction") == "forward"
                        and actual.get("apiName") == link.get("apiName")
                        and actual.get("targetTypeApiName") == target.get("apiName")
                    )
                    or (
                        source == target.get("apiName")
                        and actual.get("direction") == "reverse"
                        and actual.get("apiName") == link.get("inverseApiName")
                        and actual.get("targetTypeApiName") == subject.get("apiName")
                    )
                    for source, actual in actual_links
                ):
                    coverage_ok = False
        queried = [
            o
            for o in observations
            if o["toolName"] in {"system__query_objects", "system__get_ontology_instance"}
        ]
        data["status"] = (
            "checked"
            if coverage_ok
            else "partial"
            if successful
            else "unavailable"
            if queried
            else "not_queried"
        )
        if not coverage_ok and data["coverage"] == "sufficient":
            data["coverage"] = "partial" if successful else "unknown"
        if (
            result.requires_instance_data
            and not coverage_ok
            and value["solvability"] == "answerable"
        ):
            value["solvability"] = "unverified"
        return value
