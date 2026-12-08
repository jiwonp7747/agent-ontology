"""CQ가 질문·평가 입력으로 쓰는 메타데이터 후보(논리 이름·속성·관계만, 물리 이름 제외)."""

from app.db.store_protocols import MetadataRepository
from app.service.ontology_common import DefinitionError


class MetadataCandidates:
    def __init__(self, metadata_repository: MetadataRepository | None = None):
        self.metadata_repository = metadata_repository

    def metadata_candidates(self):
        if self.metadata_repository is None:
            raise DefinitionError(503, "METADATA_UNAVAILABLE", "메타데이터를 확인할 수 없습니다")
        catalog = self.metadata_repository.read_catalog()

        def logical(row, keys):
            from pydantic.alias_generators import to_camel

            return {to_camel(k): row[k] for k in keys if k in row}

        active_types = {t["id"] for t in catalog["object_types"] if not t.get("is_deleted")}
        active_properties = {p["id"] for p in catalog["properties"] if not p.get("is_deleted")}
        types = []
        for row in catalog["object_types"]:
            if row.get("is_deleted"):
                continue
            item = logical(row, ("id", "api_name", "name", "description", "revision"))
            item["properties"] = [
                logical(
                    p,
                    (
                        "id",
                        "api_name",
                        "name",
                        "data_type",
                        "required",
                        "is_title",
                        "is_primary_key",
                    ),
                )
                for p in catalog["properties"]
                if p["object_type_id"] == row["id"] and not p.get("is_deleted")
            ]
            item["links"] = [
                logical(
                    p,
                    (
                        "id",
                        "api_name",
                        "name",
                        "inverse_api_name",
                        "inverse_name",
                        "source_type_id",
                        "target_type_id",
                        "via_property_id",
                        "cardinality",
                    ),
                )
                for p in catalog["links"]
                if (p["source_type_id"] == row["id"] or p["target_type_id"] == row["id"])
                and not p.get("is_deleted")
                and p["source_type_id"] in active_types
                and p["target_type_id"] in active_types
                and p["via_property_id"] in active_properties
            ]
            types.append(item)
        return {"types": types}
