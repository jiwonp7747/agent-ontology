"""메타데이터(테이블 원천)에서 RDF 자동 행을 만든다(AGENT-366 §3.1 그래프 모델, AGENT-383 행 모델).

- 메타데이터 변경 트랜잭션에서 이 생성기의 결과와 저장된 `metadata` 출처 행을 비교해 반영한다
  (ontology_rdf_approval.RdfApproval.sync_metadata). 조회 때는 저장 그래프만 걷는다.
- 노드: 데이터소스 → 스키마 → 테이블 → 컬럼(`{base}/~ds/…`), 속성(`{base}/~prop/{타입}/{속성}`),
  PK 구성(`{base}/~key/{타입}/{n}`), 조인 키(`{관계 주소}/~join/{n}`). `~`는 API 이름에 쓸 수 없어
  타입 클래스·행 주소와 겹치지 않는다.
- 간선: 클래스→테이블(`aip:mappedTable`), 속성→컬럼(`aip:mappedColumn`),
  관계→조인 키(`aip:joinKey`), 관계로 바로 조인할 수 있는 테이블(`aip:joinsWith`, 규칙 1).
  설명은 문자열, 조회 제약은 관계와 값. 사용자는 이 노드에 설명·의미 연결만 덧붙인다.
- 행마다 그 행을 만든 메타데이터 항목(출처 식별자 `type:{id}`·`property:{id}`·
  `link:{id}`·`datasource:{id}`)과 항목 안의 자리(slot)를 붙인다. 이름이 바뀌어도 자리가
  같으면 같은 행을 고친다.
"""

import json
from urllib.parse import quote

from app.service.ontology_link_keys import pairs_for
from app.service.ontology_rdf_relations import relation_iri, table_relations
from app.service.ontology_service import (
    _visible,
    iri_prefix,
    pk_properties,
    range_condition,
    type_class_iri,
)

# 배포(ONTOLOGY_IRI_BASE)와 무관한 고정 서버 어휘 주소(결정 D2)
AIP = "https://ontology.local/vocab#"
RR = "http://www.w3.org/ns/r2rml#"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
RDFS = "http://www.w3.org/2000/01/rdf-schema#"
OWL = "http://www.w3.org/2002/07/owl#"
SKOS = "http://www.w3.org/2004/02/skos/core#"
XSD = "http://www.w3.org/2001/XMLSchema#"

XSD_TYPES = {
    "string": XSD + "string",
    "integer": XSD + "integer",
    "decimal": XSD + "decimal",
    "boolean": XSD + "boolean",
    "date": XSD + "date",
    "datetime": XSD + "dateTime",
}

# 서버 어휘 정의(어휘 목록에 싣는다). (이름, 종류, 설명)
VOCABULARY = (
    ("Datasource", "class", "등록된 데이터소스(접속 정보는 싣지 않음)"),
    ("Schema", "class", "데이터소스의 스키마"),
    ("Table", "class", "등록된 타입이 쓰는 물리 테이블"),
    ("Column", "class", "등록된 속성이 쓰는 물리 컬럼"),
    ("KeyPart", "class", "타입 PK의 구성 요소(순서 포함)"),
    ("JoinKey", "class", "관계의 조인 키 한 쌍(순서 포함)"),
    ("inDatasource", "property", "스키마 → 데이터소스"),
    ("inSchema", "property", "테이블 → 스키마"),
    ("inTable", "property", "컬럼 → 테이블"),
    ("mappedTable", "property", "타입 클래스 → 테이블"),
    ("mappedColumn", "property", "속성 → 컬럼"),
    ("keyPart", "property", "타입 클래스 → PK 구성"),
    ("property", "property", "PK 구성 → 속성"),
    ("position", "property", "PK 구성·조인 키의 순서(1부터)"),
    ("joinKey", "property", "관계 → 조인 키"),
    ("sourceColumn", "property", "조인 키의 출발 컬럼"),
    ("targetColumn", "property", "조인 키의 대상 컬럼"),
    ("sourceProperty", "property", "조인 키의 출발 속성"),
    ("targetProperty", "property", "조인 키의 대상 속성"),
    ("sameDatasource", "property", "관계 양 끝이 같은 데이터소스인지(다르면 한 SQL로 조인 불가)"),
    ("cardinality", "property", "관계의 다중성"),
    ("apiName", "property", "API 이름"),
    ("name", "property", "물리 이름(스키마·테이블·컬럼)"),
    ("dbType", "property", "데이터소스 DB 종류"),
    ("required", "property", "속성 필수 여부"),
    ("queryGuide", "property", "타입 조회 안내(문자열)"),
    (
        "rangeCondition",
        "property",
        "범위 조건 상태(unconfirmed 미확인·not_needed 필요 없음·optional 선택·required 필수)",
    ),
    ("rangeProperty", "property", "기간 조건에 쓰는 속성(rangeCondition이 required면 필수)"),
    ("maxRangeDays", "property", "기간 조건의 최대 일수"),
    ("maxHops", "property", "관계를 따라갈 수 있는 홉 수(0 또는 1)"),
    ("constraintUnavailable", "property", "조회 제약을 읽을 수 없음(제약 없음과 다름)"),
    ("joinsWith", "property", "관계로 바로 조인할 수 있는 테이블(관계 메타데이터에서 생성)"),
)


def _seg(value):
    return quote(str(value), safe="")


def datasource_iri(datasource):
    return iri_prefix("~ds") + _seg(datasource)


def schema_iri(datasource, schema):
    return datasource_iri(datasource) + "/" + _seg(schema)


def table_iri(datasource, schema, table):
    return schema_iri(datasource, schema) + "/" + _seg(table)


def column_iri(datasource, schema, table, column):
    return table_iri(datasource, schema, table) + "/" + _seg(column)


def property_iri(type_api_name, property_api_name):
    return iri_prefix("~prop") + _seg(type_api_name) + "/" + _seg(property_api_name)


def key_iri(type_api_name, position):
    return iri_prefix("~key") + _seg(type_api_name) + f"/{position}"


def join_iri(source_api_name, link_api_name, position):
    return relation_iri(source_api_name, link_api_name) + f"/~join/{position}"


def is_table_source_space(iri):
    """테이블 원천 주소 공간인지(존재 여부와 무관). 조인 키는 관계 주소 아래 `~join`."""
    return iri.startswith(tuple(iri_prefix(s) for s in ("~ds", "~prop", "~key"))) or (
        iri.startswith(iri_prefix("~link")) and "/~join/" in iri
    )


def is_mapping_vocabulary(iri):
    """사용자가 술어로 쓸 수 없는 테이블 매핑 어휘(R2RML, 서버 구조 어휘)."""
    return iri.startswith((RR, AIP))


def _iri(value):
    return {"type": "iri", "value": value}


def _literal(value, datatype=None):
    term = {
        "type": "literal",
        "value": str(value).lower() if isinstance(value, bool) else str(value),
    }
    term["datatype"] = datatype or XSD + "string"  # 저장 행과 같게 문자열도 자료형을 적는다
    return term


class MetadataGraph:
    """메타데이터 한 시점의 자동 행 집합."""

    def __init__(self):
        self.rows = {}  # (주어, 술어, 목적어 JSON) → {"triple", "refs", "slots"}
        self.nodes = {}  # (출처 식별자, 역할) → 노드 주소(이름 변경 추적용)

    def add(self, ref, slot, subject, predicate, obj):
        triple = {"subject": subject, "predicate": predicate, "object": obj}
        entry = self.rows.setdefault(
            (subject, predicate, json.dumps(obj, sort_keys=True)),
            {"triple": triple, "refs": set(), "slots": set()},
        )
        entry["refs"].add(ref)
        entry["slots"].add((ref, slot))

    def node(self, ref, role, iri):
        self.nodes[(ref, role)] = iri


def metadata_refs(bundles, connections):
    """지금 메타데이터에 있는 항목의 출처 식별자(숨김 포함, 삭제 제외). 원본 없음 판단에 쓴다."""
    refs = {f"datasource:{c['id']}" for c in connections}
    for bundle in bundles:
        refs.add(f"type:{bundle['object_type']['id']}")
        refs.update(f"property:{p['id']}" for p in bundle["properties"])
        refs.update(f"link:{link['id']}" for link in bundle["links"])
    return refs


def build(bundles, connections):
    """메타데이터 묶음과 연결 목록에서 자동 행을 만든다(숨김 타입·속성과 그 관계는 뺀다)."""
    graph = MetadataGraph()
    by_id = {c["id"]: c for c in connections}
    types = {b["object_type"]["id"]: b for b in bundles}
    located = {}  # 타입 id → (데이터소스 API, {속성 id: 컬럼 주소}, 연결 id, 테이블 주소)
    for bundle in bundles:
        record = bundle["object_type"]
        if not _visible(record):
            continue
        api = record["api_name"]
        cls = type_class_iri(api)
        ref = f"type:{record['id']}"
        graph.node(ref, "class", cls)

        def add(slot, subject, predicate, obj, ref=ref):
            graph.add(ref, slot, subject, predicate, obj)

        # 타입 클래스도 어휘로 선언하고 이름을 붙인다(AGENT-400 어휘 목록은 rdf:type 선언으로 낸다).
        add("class.type", cls, RDF + "type", _iri(OWL + "Class"))
        add("class.label", cls, RDFS + "label", _literal(record.get("name") or api))
        if record.get("description"):
            add("comment", cls, RDFS + "comment", _literal(record["description"]))
        if record.get("query_constraint_error"):
            add(
                "constraintUnavailable",
                cls,
                AIP + "constraintUnavailable",
                _literal(True, XSD + "boolean"),
            )
        else:
            if record.get("query_guide"):
                add("queryGuide", cls, AIP + "queryGuide", _literal(record["query_guide"]))
            if record.get("query_max_range_days") is not None:
                days = _literal(record["query_max_range_days"], XSD + "integer")
                add("maxRangeDays", cls, AIP + "maxRangeDays", days)
            if not record.get("query_constraint_error"):
                add(
                    "rangeCondition",
                    cls,
                    AIP + "rangeCondition",
                    _literal(range_condition(record)),
                )
            hops = record.get("query_max_hops")
            add(
                "maxHops",
                cls,
                AIP + "maxHops",
                _literal(1 if hops is None else hops, XSD + "integer"),
            )
        properties = [p for p in bundle["properties"] if _visible(p)]
        props_by_id = {p["id"]: p for p in properties}
        range_prop = props_by_id.get(record.get("query_range_property_id"))
        if range_prop is not None and not record.get("query_constraint_error"):
            add(
                "rangeProperty",
                cls,
                AIP + "rangeProperty",
                _iri(property_iri(api, range_prop["api_name"])),
            )
        connection = by_id.get(record.get("datasource_connection_id"))
        columns = {}
        if connection is not None:
            ds, schema, table = (
                connection["api_name"],
                record["datasource_schema"],
                record["datasource_table"],
            )
            ds_iri, sc_iri, tb_iri = (
                datasource_iri(ds),
                schema_iri(ds, schema),
                table_iri(ds, schema, table),
            )
            ds_ref = f"datasource:{connection['id']}"
            graph.node(ds_ref, "datasource", ds_iri)
            graph.add(ds_ref, "type", ds_iri, RDF + "type", _iri(AIP + "Datasource"))
            graph.add(ds_ref, "apiName", ds_iri, AIP + "apiName", _literal(ds))
            graph.add(
                ds_ref, "label", ds_iri, RDFS + "label", _literal(connection.get("name") or ds)
            )
            graph.add(ds_ref, "dbType", ds_iri, AIP + "dbType", _literal(connection["db_type"]))
            graph.node(ref, "schema", sc_iri)
            graph.node(ref, "table", tb_iri)
            add("schema.type", sc_iri, RDF + "type", _iri(AIP + "Schema"))
            add("schema.name", sc_iri, AIP + "name", _literal(schema))
            add("schema.label", sc_iri, RDFS + "label", _literal(schema))
            add("schema.inDatasource", sc_iri, AIP + "inDatasource", _iri(ds_iri))
            add("table.type", tb_iri, RDF + "type", _iri(AIP + "Table"))
            add("table.name", tb_iri, AIP + "name", _literal(table))
            add("table.label", tb_iri, RDFS + "label", _literal(f"{schema}.{table}"))
            add("table.inSchema", tb_iri, AIP + "inSchema", _iri(sc_iri))
            add("mappedTable", cls, AIP + "mappedTable", _iri(tb_iri))
            for prop in properties:
                co_iri = column_iri(ds, schema, table, prop["datasource_column"])
                columns[prop["id"]] = co_iri
                p_ref = f"property:{prop['id']}"
                graph.node(p_ref, "column", co_iri)
                graph.add(p_ref, "column.type", co_iri, RDF + "type", _iri(AIP + "Column"))
                graph.add(
                    p_ref, "column.name", co_iri, AIP + "name", _literal(prop["datasource_column"])
                )
                graph.add(p_ref, "column.inTable", co_iri, AIP + "inTable", _iri(tb_iri))
                graph.add(
                    p_ref,
                    "column.label",
                    co_iri,
                    RDFS + "label",
                    _literal(f"{schema}.{table}.{prop['datasource_column']}"),
                )
            located[record["id"]] = (ds, columns, record.get("datasource_connection_id"), tb_iri)
        for prop in properties:
            p_iri = property_iri(api, prop["api_name"])
            p_ref = f"property:{prop['id']}"
            graph.node(p_ref, "property", p_iri)

            def padd(slot, predicate, obj, p_iri=p_iri, p_ref=p_ref):
                graph.add(p_ref, slot, p_iri, predicate, obj)

            padd("type", RDF + "type", _iri(OWL + "DatatypeProperty"))
            padd("domain", RDFS + "domain", _iri(cls))
            if prop["data_type"] in XSD_TYPES:
                padd("range", RDFS + "range", _iri(XSD_TYPES[prop["data_type"]]))
            padd("apiName", AIP + "apiName", _literal(prop["api_name"]))
            padd("label", RDFS + "label", _literal(prop["api_name"]))
            # 속성 label은 API 이름이라 표시 이름은 동의어로 둔다(검색이 읽는다, AGENT-425).
            name = (prop.get("name") or "").strip()
            if name and name.casefold() != prop["api_name"].casefold():
                padd("altLabel", SKOS + "altLabel", _literal(name))
            padd(
                "required", AIP + "required", _literal(bool(prop.get("required")), XSD + "boolean")
            )
            if prop.get("description"):
                padd("comment", RDFS + "comment", _literal(prop["description"]))
            if prop["id"] in columns:
                padd("mappedColumn", AIP + "mappedColumn", _iri(columns[prop["id"]]))
        for position, prop in enumerate(pk_properties(properties), start=1):
            k_iri = key_iri(api, position)
            graph.node(ref, f"key.{position}", k_iri)
            add(f"keyPart.{position}", cls, AIP + "keyPart", _iri(k_iri))
            add(f"key.{position}.type", k_iri, RDF + "type", _iri(AIP + "KeyPart"))
            add(
                f"key.{position}.property",
                k_iri,
                AIP + "property",
                _iri(property_iri(api, prop["api_name"])),
            )
            add(
                f"key.{position}.position",
                k_iri,
                AIP + "position",
                _literal(position, XSD + "integer"),
            )
    relations = table_relations(bundles)
    for info in relations.values():
        if info["direction"] != "forward":
            continue
        source = next(
            b for b in types.values() if b["object_type"]["api_name"] == info["sourceType"]
        )
        target = next(
            b for b in types.values() if b["object_type"]["api_name"] == info["targetType"]
        )
        link = next(
            item
            for item in source["links"]
            if item["api_name"] == info["apiName"]
            and item["source_type_id"] == source["object_type"]["id"]
        )
        rel = info["iri"]
        l_ref = f"link:{link['id']}"
        graph.node(l_ref, "relation", rel)
        graph.node(l_ref, "inverse", info["inverseIri"])

        def ladd(slot, subject, predicate, obj, l_ref=l_ref):
            graph.add(l_ref, slot, subject, predicate, obj)

        # 정방향·역방향 관계를 모두 어휘로 선언하고 이름을 붙인다.
        inverse = relations[info["inverseIri"]]
        ladd("relation.type", rel, RDF + "type", _iri(OWL + "ObjectProperty"))
        ladd("relation.label", rel, RDFS + "label", _literal(info["name"] or info["apiName"]))
        ladd("inverse.type", inverse["iri"], RDF + "type", _iri(OWL + "ObjectProperty"))
        ladd("inverse.label", inverse["iri"], RDFS + "label", _literal(inverse["name"]))
        if link.get("description"):
            ladd("comment", rel, RDFS + "comment", _literal(link["description"]))
        ladd("cardinality", rel, AIP + "cardinality", _literal(link["cardinality"]))
        s_loc, t_loc = (
            located.get(source["object_type"]["id"]),
            located.get(target["object_type"]["id"]),
        )
        same = bool(s_loc and t_loc and s_loc[2] == t_loc[2])
        ladd("sameDatasource", rel, AIP + "sameDatasource", _literal(same, XSD + "boolean"))
        props = {p["id"]: p for p in [*source["properties"], *target["properties"]]}
        target_pks = pk_properties(target["properties"])
        for position, (via_id, target_id) in enumerate(pairs_for(link, target_pks), start=1):
            via, tgt = props.get(via_id), props.get(target_id)
            if via is None or tgt is None:
                continue
            j_iri = join_iri(info["sourceType"], info["apiName"], position)
            graph.node(l_ref, f"join.{position}", j_iri)
            ladd(f"joinKey.{position}", rel, AIP + "joinKey", _iri(j_iri))
            ladd(f"join.{position}.type", j_iri, RDF + "type", _iri(AIP + "JoinKey"))
            ladd(
                f"join.{position}.position",
                j_iri,
                AIP + "position",
                _literal(position, XSD + "integer"),
            )
            ladd(
                f"join.{position}.sourceProperty",
                j_iri,
                AIP + "sourceProperty",
                _iri(property_iri(info["sourceType"], via["api_name"])),
            )
            ladd(
                f"join.{position}.targetProperty",
                j_iri,
                AIP + "targetProperty",
                _iri(property_iri(info["targetType"], tgt["api_name"])),
            )
            if s_loc and via_id in s_loc[1]:
                ladd(
                    f"join.{position}.sourceColumn",
                    j_iri,
                    AIP + "sourceColumn",
                    _iri(s_loc[1][via_id]),
                )
            if t_loc and target_id in t_loc[1]:
                ladd(
                    f"join.{position}.targetColumn",
                    j_iri,
                    AIP + "targetColumn",
                    _iri(t_loc[1][target_id]),
                )
        # 규칙 1: 관계로 바로 조인할 수 있는 테이블(양 끝 테이블이 메타데이터로 정해진다)
        if s_loc and t_loc:
            ladd("joinsWith", s_loc[3], AIP + "joinsWith", _iri(t_loc[3]))
    return graph


def vocabulary_terms():
    """서버 기본 어휘 목록."""
    return [
        {
            "iri": AIP + name,
            "kind": "serverClass" if kind == "class" else "serverProperty",
            "label": name,
            "description": text,
            "origin": "server",
        }
        for name, kind, text in VOCABULARY
    ]


def metadata_sources(bundles, connections):
    """지금 메타데이터 항목별 출처 표시값 {식별자: {"title", "origin"}}(AGENT-401).

    제목은 `컬럼 · 주문.고객번호`처럼 사람이 읽는 이름이고, origin은 원본 메타데이터 화면을
    여는 값이다(화면 주소는 타입 apiName을 쓴다). 숨김 항목도 원본이 있으므로 포함한다."""
    result = {}
    for connection in connections:
        result[f"datasource:{connection['id']}"] = {
            "title": f"데이터소스 · {connection.get('name') or connection['api_name']}",
            "origin": {"kind": "datasource", "connectionId": connection["id"]},
        }
    for bundle in bundles:
        record = bundle["object_type"]
        api, type_name = record["api_name"], record.get("name") or record["api_name"]
        # 숨긴 타입은 타입 관리 화면이 열지 못하므로 화면이 안내만 하도록 표시한다.
        hidden = {} if _visible(record) else {"hidden": True}
        result[f"type:{record['id']}"] = {
            "title": f"타입 · {type_name}",
            "origin": {"kind": "type", "typeApiName": api, **hidden},
        }
        for prop in bundle["properties"]:
            result[f"property:{prop['id']}"] = {
                "title": f"컬럼 · {type_name}.{prop.get('name') or prop['api_name']}",
                "origin": {
                    "kind": "property",
                    "typeApiName": api,
                    "propertyApiName": prop["api_name"],
                    **hidden,
                },
            }
        for link in bundle["links"]:
            # 관계는 양쪽 타입 묶음에 모두 들어 있으므로 시작 타입에서만 만든다.
            if link.get("source_type_id") != record["id"]:
                continue
            result[f"link:{link['id']}"] = {
                "title": f"관계 · {type_name}.{link.get('name') or link['api_name']}",
                "origin": {
                    "kind": "link",
                    "typeApiName": api,
                    "linkApiName": link["api_name"],
                    **hidden,
                },
            }
    return result
