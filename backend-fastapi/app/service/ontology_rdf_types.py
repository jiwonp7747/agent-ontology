"""등록 타입을 RDF 클래스로 보고, 사실에 언급된 행의 소속을 추론 입력으로 만든다(AGENT-283).

전체 행은 읽지 않는다. 직접 사실의 IRI 항에 나온 행 주소만 소속(`행 rdf:type 클래스`)으로 바꾼다.
"""

from urllib.parse import unquote

from app.config.settings import get_settings
from app.service.ontology_service import type_class_iri

RDF_TYPE = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
OWL_CLASS = "http://www.w3.org/2002/07/owl#Class"


def _iri(value):
    return {"type": "iri", "value": value}


def class_declarations(classes):
    """클래스 주소 집합을 `주소 rdf:type owl:Class` 입력 트리플로 만든다(저장하지 않는다)."""
    return [
        {"subject": cls, "predicate": RDF_TYPE, "object": _iri(OWL_CLASS)}
        for cls in sorted(classes)
    ]


def type_inputs(triples, classes, check=lambda: None):
    """(소속 트리플 목록, 사용된 클래스 선언 트리플 목록)을 돌려준다.

    소속은 추론 행으로 저장하고, 클래스 선언은 추론 입력으로만 쓴다(저장하지 않는다).
    """
    base = get_settings().ontology_iri_base.rstrip("/") + "/"
    members, used = {}, set()
    for triple in triples:
        check()
        terms = [triple["subject"]]
        if triple["object"]["type"] == "iri":
            terms.append(triple["object"]["value"])
        for term in terms:
            if not term.startswith(base):
                continue
            parts = term[len(base) :].split("/")
            cls = type_class_iri(unquote(parts[0]))
            if cls not in classes:
                continue
            used.add(cls)
            if len(parts) > 1:
                members[term] = cls
    membership = [
        {"subject": row, "predicate": RDF_TYPE, "object": _iri(cls)}
        for row, cls in sorted(members.items())
    ]
    declarations = [
        {"subject": cls, "predicate": RDF_TYPE, "object": _iri(OWL_CLASS)} for cls in sorted(used)
    ]
    return membership, declarations
