"""등록된 테이블 관계(link)를 RDF 관계(속성)로 인정한다(AGENT-283 범위 변경, 가정 포함).

- 관계 주소는 행 주소 공간과 겹치지 않는다: `{base}/~link/{출발 타입}/{관계 이름}`(정방향),
  뒤에 `/inverse`를 붙이면 역방향. `~`는 타입 API 이름(Identifier)에 쓸 수 없는 문자라 타입 이름과
  충돌하지 않는다(가정 1).
- 정방향·역방향을 각각 관계로 두고 `owl:inverseOf`로 묶는다(가정 2). 출발·대상 타입 클래스를
  `rdfs:domain`/`rdfs:range`로 둔다(가정 3). 에이전트가 predicate로 쓰는 것은 막지 않는다(가정 4).
- 메타데이터에서 읽고 RDF 테이블에 선언 행을 만들지 않는다. 행 사이의 실제 연결 사실은 넣지 않는다.
이 모듈을 떼어 내면 관계 인정은 사라지고 타입 클래스 인정만 남는다.
"""

from urllib.parse import quote

from app.service.ontology_service import _visible, iri_prefix, type_class_iri

LINK_SEGMENT = "~link"
RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
RDFS_DOMAIN = "http://www.w3.org/2000/01/rdf-schema#domain"
RDFS_RANGE = "http://www.w3.org/2000/01/rdf-schema#range"
OWL_INVERSE_OF = "http://www.w3.org/2002/07/owl#inverseOf"
OWL_OBJECT_PROPERTY = "http://www.w3.org/2002/07/owl#ObjectProperty"


def relation_iri(source_api_name, link_api_name, *, inverse=False):
    """관계 주소. 정방향 `{base}/~link/{출발 타입}/{관계}`, 역방향은 끝에 `/inverse`."""
    iri = (
        iri_prefix(LINK_SEGMENT)
        + quote(source_api_name, safe="")
        + "/"
        + quote(link_api_name, safe="")
    )
    return iri + "/inverse" if inverse else iri


def table_relations(bundles):
    """{관계 주소: 정보}. 보이는 타입 사이의 삭제되지 않은 관계만이고 정방향·역방향 둘 다 넣는다."""
    types = {b["object_type"]["id"]: b["object_type"] for b in bundles}
    result = {}
    for bundle in bundles:
        source = bundle["object_type"]
        if not _visible(source):
            continue
        for link in bundle["links"]:
            if link["source_type_id"] != source["id"] or link.get("is_deleted"):
                continue
            target = types.get(link["target_type_id"])
            if target is None or not _visible(target):
                continue
            forward = relation_iri(source["api_name"], link["api_name"])
            inverse = relation_iri(source["api_name"], link["api_name"], inverse=True)
            source_class = type_class_iri(source["api_name"])
            target_class = type_class_iri(target["api_name"])
            for iri, other, api_name, name, direction, domain, range_ in (
                (
                    forward,
                    inverse,
                    link["api_name"],
                    link["name"],
                    "forward",
                    source_class,
                    target_class,
                ),
                (
                    inverse,
                    forward,
                    link["inverse_api_name"],
                    link.get("inverse_name") or link["inverse_api_name"],
                    "inverse",
                    target_class,
                    source_class,
                ),
            ):
                result[iri] = {
                    "iri": iri,
                    "apiName": api_name,
                    "name": name,
                    "direction": direction,
                    "inverseIri": other,
                    "sourceType": source["api_name"],
                    "targetType": target["api_name"],
                    "domain": domain,
                    "range": range_,
                    "source": "table_link",
                }
    return result


def relation_inputs(triples, relations, check=lambda: None):
    """사실에 쓰인 테이블 관계의 선언(역방향·domain·range)을 추론 입력으로 만든다. 저장하지 않는다.

    반환: (입력 트리플 목록, 관계 선언 때문에 필요한 클래스 주소 집합).
    """
    used = set()
    for triple in triples:
        check()
        terms = [triple["subject"], triple["predicate"]]
        if triple["object"]["type"] == "iri":
            terms.append(triple["object"]["value"])
        used.update(term for term in terms if term in relations)
    used |= {relations[iri]["inverseIri"] for iri in used}  # 짝이 되는 방향도 함께 선언한다
    inputs, classes = [], set()

    def add(subject, predicate, obj):
        inputs.append(
            {"subject": subject, "predicate": predicate, "object": {"type": "iri", "value": obj}}
        )

    for iri in sorted(used):
        info = relations[iri]
        add(iri, RDF_TYPE, OWL_OBJECT_PROPERTY)
        add(iri, RDFS_DOMAIN, info["domain"])
        add(iri, RDFS_RANGE, info["range"])
        add(iri, OWL_INVERSE_OF, info["inverseIri"])
        classes.update((info["domain"], info["range"]))
    return inputs, classes


def relations_of_type(relations, api_name):
    """한 타입에서 갈 수 있는 테이블 관계 안내(정방향은 출발 타입, 역방향은 대상 타입 기준)."""
    result = []
    for info in sorted(relations.values(), key=lambda item: item["iri"]):
        forward = info["direction"] == "forward"
        here, there = (
            (info["sourceType"], info["targetType"])
            if forward
            else (info["targetType"], info["sourceType"])
        )
        if here != api_name:
            continue
        result.append(
            {
                "iri": info["iri"],
                "apiName": info["apiName"],
                "direction": info["direction"],
                "targetType": there,
            }
        )
    return result
