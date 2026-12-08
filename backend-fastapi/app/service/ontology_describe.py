"""ontology_describe: 질의 에이전트용 어휘 상세(AGENT-414 조각 나).

ontology_rdf_vocabulary_term(이름·동의어·설명·선언)과 get_ontology_type(테이블·속성·관계·조회
제약)을 어휘 하나의 짧은 응답으로 합친다. 기존 서비스 코드를 그대로 읽고 새 질의를 만들지 않는다.
- 이름도 받는다: 이름(label·altLabel)·물리 이름·apiName 전체 일치(대소문자 무시). 같은 종류가 둘
  이상 맞으면 고르지 않고 AMBIGUOUS로 후보를 준다. 종류가 다르면 클래스를 고르고 나머지를
  sameName으로 알린다(클래스가 없으면 AMBIGUOUS). IRI 모양(콜론)이지만 어휘가 없으면 이름으로 다시
  찾는다.
- 찾지 못하면 ontology_search로 고른 비슷한 후보 3개를 함께 준다(색인 준비 전이면 기다리지 않는다).
- join은 `f.컬럼 = t.컬럼`이다. f는 출발(from) 테이블 행, t는 대상(to) 테이블 행의 별칭이라 자기
  참조·같은 이름 테이블도 구분된다(복합 키는 ` AND `로 잇는다).
- 설명은 300자까지 그대로 주고 넘는 것만 자른다(full_descriptions면 전부).
- 기본 응답은 짧게 둔다(2026-11-30): 같은 이름은 수(sameNameCount)만, 클래스 관계는 toTable을
  뺀 한 줄만 준다. 목록·toTable은 include same_name·relations로 받는다(MCP 설명에는 아직 없다).
"""

import logging
import re
from difflib import get_close_matches
from urllib.parse import unquote

from pydantic import Field, field_validator

from app.db.ontology_rdf_triple_repository import name_key
from app.service.ontology_common import DefinitionError
from app.service.ontology_common_models import DefinitionModel
from app.service.ontology_metadata import OntologyMetadataService
from app.service.ontology_rdf import RDFS
from app.service.ontology_rdf_models import RdfVocabularyFilter, absolute_iri, expand_curie
from app.service.ontology_rdf_relations import relation_iri
from app.service.ontology_rdf_table_source import property_iri
from app.service.ontology_service import (
    OntologyTypeNotFoundError,
    iri_prefix,
    type_class_iri,
)

logger = logging.getLogger(__name__)

INCLUDES = ("usage", "evidence", "full_descriptions", "same_name", "relations")
NAME_KINDS = ("class", "relation", "property", "table", "column")  # 이름으로 찾는 종류(후보 순서)
NAME_LIMIT = 200  # 이름 하나로 볼 어휘 수(넘으면 모호 건수를 "이상"으로 표시)
DESCRIPTION_LIMIT = 300
RELATION_LIMIT = 20
EVIDENCE_LIMIT = 10
CANDIDATES = 3
SAME_NAME_LIMIT = 5  # 클래스를 고를 때 함께 알리는 같은 이름 어휘 수
INVERSE_CARDINALITY = {"many_to_one": "one_to_many", "one_to_many": "many_to_one"}


class OntologyDescribe(DefinitionModel):
    """상세 대상 1~5개(IRI 또는 이름)와 덧붙일 항목."""

    iris: list[str] = Field(min_length=1, max_length=5)
    include: list[str] = Field(default_factory=list)

    @field_validator("iris")
    @classmethod
    def clean_iris(cls, values):
        cleaned = [" ".join(value.split()) for value in values]
        if any(not value for value in cleaned):
            raise ValueError("빈 IRI·이름은 보낼 수 없습니다")
        if any(len(value) > 4000 for value in cleaned):
            raise ValueError("IRI·이름은 4000자 이하로 보냅니다")
        return cleaned

    @field_validator("include")
    @classmethod
    def known_includes(cls, values):
        for value in values:
            if value not in INCLUDES:
                similar = get_close_matches(value, INCLUDES, n=3, cutoff=0) or list(INCLUDES)
                raise ValueError(
                    f"알 수 없는 include입니다: {value}. 비슷한 값: {', '.join(similar[:3])}"
                )
        return list(dict.fromkeys(values))


def cut(text, full):
    """300자를 넘는 설명만 자르고 전체 길이를 붙인다."""
    if not text or full or len(text) <= DESCRIPTION_LIMIT:
        return text
    return f"{text[:DESCRIPTION_LIMIT]}…(전체 {len(text)}자)"


def _tail(iri):
    return unquote(re.split(r"[/#:]", iri.rstrip("/"))[-1])


def _as_iri(value):
    """IRI(접두사 형태 포함)면 펼친 IRI, 아니면 None(이름으로 본다)."""
    try:
        return absolute_iri(expand_curie(value))
    except ValueError:
        return None


def _join(pairs):
    return " AND ".join(f"f.{a} = t.{b}" for a, b in pairs)


def _key(text):
    return name_key(RDFS + "label", {"type": "literal", "value": text}) or ""


class OntologyDescribeService:
    def __init__(self, rdf, ontology, search=None):
        self.rdf = rdf  # OntologyRdfService
        self.ontology = ontology  # OntologyService
        self.search = search  # () -> OntologySearchService (후보 고르기에만 쓴다)
        self.metadata = OntologyMetadataService(ontology)
        self.versions = []

    def describe(self, body):
        # 한 호출 안에서 타입 상세·테이블 관계·속성 표시 이름은 한 번만 읽는다.
        self.versions, self.details, self.relations, self.types = [], {}, None, None
        self.display_names = None
        include = set(body.include)
        results, unknown = [], []
        for raw in body.iris:
            iri = _as_iri(raw)
            entry = self._describe(iri, include) if iri else None
            if entry is None:
                # IRI 모양이어도 어휘가 없으면 이름(예: OEE:가동률)으로 다시 찾는다.
                iri, problem, same = self._resolve(raw)
                entry = self._describe(iri, include) if iri else None
                if entry is not None and same:
                    if "same_name" in include:
                        entry["sameName"] = same["items"]
                        if same["more"]:
                            entry["sameNameMore"] = True
                    else:
                        entry["sameNameCount"] = same["count"]
                if entry is None:
                    problem = problem or {
                        "input": raw,
                        "error": "NOT_FOUND",
                        "message": f"'{raw}'에 해당하는 어휘가 없습니다",
                        "candidates": [],
                    }
                    if problem["error"] == "NOT_FOUND":
                        unknown.append(problem)
                    results.append(problem)
                    continue
            if raw != iri:
                entry = {"input": raw, **entry}
            results.append(entry)
        self._candidates(unknown)
        failed = [(i, r) for i, r in enumerate(results) if "error" in r]
        if len(failed) == len(results):
            ambiguous = all(r["error"] == "AMBIGUOUS" for _, r in failed)
            raise DefinitionError(
                409 if ambiguous else 404,
                "ONTOLOGY_TERM_AMBIGUOUS" if ambiguous else "ONTOLOGY_TERM_NOT_FOUND",
                "이름이 여러 어휘에 맞습니다. candidates의 IRI로 다시 부르세요"
                if ambiguous
                else "어휘를 찾지 못했습니다. candidates나 ontology_search로 찾으세요",
                field_issues=[
                    {
                        "path": f"iris.{i}",
                        "error": r["error"],
                        "message": r["message"],
                        "candidates": r["candidates"],
                    }
                    for i, r in failed
                ],
            )
        version = max(self.versions, key=int) if self.versions else None
        return {"graphVersion": version, "results": results}

    # --- 이름·IRI 풀기 ------------------------------------------------------------

    def _resolve(self, raw):
        """(IRI, 문제, 같은 이름). 대소문자까지 같은 어휘가 하나면 그것, 아니면 대소문자 무시로
        본다. 하나만 맞으면 그 IRI, 여럿이어도 클래스가 하나뿐이면 그 클래스(나머지는 같은 이름으로
        알린다). 클래스가 둘 이상이거나 클래스 없이 여럿이면 AMBIGUOUS."""
        key = _key(raw)
        found = {}
        exact = self.rdf.vocabulary(query=RdfVocabularyFilter(query=raw, limit=NAME_LIMIT))
        self.versions.append(exact["graphVersion"])
        exact_iris = {
            t["iri"] for t in exact["terms"] if t["origin"] != "server" and t["kind"] in NAME_KINDS
        } | {t["iri"] for t in self._api_names(key) if t["exact"] == raw}
        if len(exact_iris) == 1:
            return next(iter(exact_iris)), None, None
        terms = list(exact["terms"])
        capped = (exact["termTotal"] or 0) > NAME_LIMIT
        # contains 입력 상한(200자)은 원문 길이로 본다(casefold로 길이가 바뀔 수 있다).
        if 2 <= len(raw) <= 200 and len(key) >= 2:
            # 대소문자만 다른 이름: 이름 일부 검색 키(casefold)로 후보를 모아 전체 일치만 남긴다.
            similar = self.rdf.vocabulary(query=RdfVocabularyFilter(contains=raw, limit=NAME_LIMIT))
            capped = capped or bool(similar.get("termHasMore"))
            terms += [
                t
                for t in similar["terms"]
                if key in {_key(n) for n in [t.get("label") or "", *t.get("altLabels", [])]}
            ]
        for t in terms:
            if t["origin"] != "server" and t["kind"] in NAME_KINDS:
                found.setdefault(t["iri"], t)
        for t in self._api_names(key):
            found.setdefault(t["iri"], t)
        if len(found) > 1:
            # 메타데이터 표시 이름(자동 동의어 행)으로만 걸린 테이블 속성은 다른 후보가 있으면 빼서
            # 표시 이름 행이 없던 때와 같게 푼다(AGENT-425).
            rest = {
                i: t
                for i, t in found.items()
                if not (
                    t["kind"] == "property"
                    and t.get("origin") == "table_mapping"
                    and _key(t.get("label") or "") != key
                    and _key(self._property_name(t["iri"])) == key
                )
            }
            found = rest or found
        if len(found) == 1:
            return next(iter(found)), None, None
        if not found:
            return None, None, None
        ordered = sorted(found.values(), key=lambda t: (NAME_KINDS.index(t["kind"]), t["iri"]))
        classes = [t for t in ordered if t["kind"] == "class"]
        if len(classes) == 1:
            others = [{"iri": t["iri"], "kind": t["kind"]} for t in ordered if t is not classes[0]]
            same = {
                "items": others[:SAME_NAME_LIMIT],
                "count": len(others),
                "more": len(others) > SAME_NAME_LIMIT or capped,
            }
            return classes[0]["iri"], None, same
        count = f"{len(found)}개 이상" if capped else f"{len(found)}개"
        problem = {
            "input": raw,
            "error": "AMBIGUOUS",
            "message": f"이름 '{raw}'이(가) 어휘 {count}에 맞습니다. candidates의 IRI로 고르세요",
            "candidates": [
                {"iri": t["iri"], "kind": t["kind"], "label": t.get("label")}
                for t in ordered[:CANDIDATES]
            ],
            "more": len(found) > CANDIDATES or capped,
        }
        return None, problem, None

    def _table_relations(self):
        if self.relations is None:
            self.relations = self.ontology.table_relations()
        return self.relations

    def _api_names(self, key):
        """등록 타입·테이블 관계의 apiName(대소문자 무시). 선언 행 이름에 없는 경우를 채운다.

        exact는 원래 apiName이다(대소문자까지 같은지 호출부가 본다)."""
        if self.types is None:
            self.types = self.ontology.public_types()
        found = [
            {
                "iri": type_class_iri(t["apiName"]),
                "kind": "class",
                "label": t["name"],
                "exact": t["apiName"],
            }
            for t in self.types
            if _key(t["apiName"]) == key
        ]
        return found + [
            {
                "iri": info["iri"],
                "kind": "relation",
                "label": info["name"],
                "exact": info["apiName"],
            }
            for info in self._table_relations()
            if _key(info["apiName"]) == key
        ]

    def _candidates(self, unknown):
        """찾지 못한 입력들의 비슷한 후보를 ontology_search 한 번으로 고른다.

        색인이 아직 없으면 첫 빌드를 기다리지 않고 후보 없이 답한다."""
        from app.service.ontology_search import OntologySearch

        queries = {}
        for problem in unknown:
            text = _tail(problem["input"]) if _as_iri(problem["input"]) else problem["input"]
            if text.strip():
                queries.setdefault(text.strip()[:500], []).append(problem)
        if not queries or self.search is None:
            return
        try:
            service = self.search()
            index = getattr(service, "index", None)
            if index is not None and index.fingerprint() is None:
                return
            # 개념 단위로 묶지 않은 종류별 후보를 받는다(AGENT-420).
            found = service.search(
                OntologySearch(queries=list(queries), top_k=CANDIDATES), group=False
            )
        except Exception:
            logger.warning("ontology_describe 후보 검색 실패", exc_info=True)
            return
        self.versions.append(found["graphVersion"])
        for problems, result in zip(queries.values(), found["results"], strict=True):
            for problem in problems:
                problem["candidates"] = [
                    {"iri": h["iri"], "kind": h["kind"], "label": h["label"]}
                    for h in result["hits"]
                ]

    # --- 상세 ---------------------------------------------------------------------

    def _describe(self, iri, include):
        term = self.rdf.vocabulary_term(iri, metadata=self.ontology.rdf_term_metadata)
        self.versions.append(term["graphVersion"])
        if not term["declared"] and "typeClass" not in term and "relation" not in term:
            return None
        full = "full_descriptions" in include
        descriptions = list(dict.fromkeys(d["value"] for d in term["descriptions"] if d["value"]))
        entry = {
            "iri": iri,
            "kind": term.get("kind") or ("class" if "typeClass" in term else "relation"),
            "label": term["label"],
        }
        alt = [a["value"] for a in term["altLabels"]]
        if alt:
            entry["altLabels"] = alt
        if descriptions:
            entry["description"] = "\n\n".join(cut(text, full) for text in descriptions)
        extra = None
        if "typeClass" in term:
            extra = self._class(term["typeClass"]["apiName"], full, "relations" in include)
        elif "relation" in term:
            extra = self._relation(term["relation"])
        elif iri.startswith(iri_prefix("~prop")):
            extra = self._property(iri)
        if extra is not None:
            entry.update(extra)
        else:
            entry["source"] = {"origin": term.get("origin")}
            for predicate, key in ((RDFS + "domain", "domain"), (RDFS + "range", "range")):
                value = next(
                    (r["object"]["value"] for r in term["outgoing"] if r["predicate"] == predicate),
                    None,
                )
                if value:
                    entry[key] = value
        if "usage" in include:
            entry["usage"] = self._usage(iri, term)
        if "evidence" in include:
            entry["evidence"] = self._evidence(term)
        return entry

    def _type_detail(self, api_name):
        """get_ontology_type과 같은 타입 상세(숨김 제외). 메타데이터에 없으면 None."""
        if api_name not in self.details:
            record = self.ontology.repository.get_type(api_name)
            detail = None
            if record is not None:
                try:
                    detail = self.metadata.detail(record["id"], include_hidden=False, ordered=True)
                except OntologyTypeNotFoundError:
                    detail = None
            self.details[api_name] = detail
        return self.details[api_name]

    def _class(self, api_name, full, full_relations):
        detail = self._type_detail(api_name)
        if detail is None:
            return None
        record = detail["objectType"]
        properties = detail["properties"]
        by_id = {p["id"]: p for p in properties}
        table = f"{record['datasourceSchema']}.{record['datasourceTable']}"
        relations = []
        for link in detail["links"]:
            forward = link["sourceTypeApiName"] == api_name
            backward = link["targetTypeApiName"] == api_name
            # 자기 참조 관계는 정방향·역방향 둘 다 이 타입에서 갈 수 있다.
            for outward in [True] * forward + [False] * backward:
                row = _relation_row(link, outward)
                if not full_relations:
                    # 기본은 toTable을 뺀다(대상 클래스 describe의 table로 본다).
                    row = {k: v for k, v in row.items() if k != "toTable"}
                relations.append(row)
        datasource = detail.get("datasource") or {}
        range_id = record.get("queryRangePropertyId")
        condition = record.get("queryRangeCondition") or ("required" if range_id else "unconfirmed")
        if record.get("queryConstraintError"):
            condition = None  # 제약을 읽을 수 없으면 상태도 알 수 없다(unavailable이 기준).
        query = {
            # rangeCondition이 기준이다. rangeRequired는 기존 호출자 호환용(required일 때만 true).
            "rangeCondition": condition,
            "rangeRequired": condition == "required",
            "rangeColumn": by_id[range_id]["datasourceColumn"] if range_id in by_id else None,
            "guide": record.get("queryGuide"),
            "maxHops": 1 if record.get("queryMaxHops") is None else record["queryMaxHops"],
            "rowIri": detail["instanceIri"]["template"],
        }
        if record.get("queryMaxRangeDays") is not None:
            query["maxRangeDays"] = record["queryMaxRangeDays"]
        if record.get("queryConstraintError"):
            # 저장된 조회 제약을 읽을 수 없다(제약 없음과 다르다).
            query["unavailable"] = record["queryConstraintError"]
        result = {
            "table": table,
            "key": [p["datasourceColumn"] for p in properties if p["isPrimaryKey"]],
            "properties": [_property_row(p, full) for p in properties],
            "relations": relations[:RELATION_LIMIT],
            "more": len(relations) > RELATION_LIMIT,
            "source": {
                "origin": "table_type",
                "datasource": datasource.get("apiName"),
                "dbType": datasource.get("dbType"),
            },
            "query": query,
        }
        if result["more"]:
            result["relationTotal"] = len(relations)
        return result

    def _relation(self, info):
        forward = info["direction"] == "forward"
        detail = self._type_detail(info["sourceType"])
        # 역방향 이름은 다른 관계와 겹칠 수 있어 관계 주소로 고른다.
        link = next(
            (
                k
                for k in (detail or {}).get("links", [])
                if relation_iri(k["sourceTypeApiName"], k["apiName"], inverse=not forward)
                == info["iri"]
            ),
            None,
        )
        if link is None:
            return None
        row = _relation_row(link, forward)
        inverse_label = (
            (link.get("inverseName") or link["inverseApiName"]) if forward else link["name"]
        )
        result = {
            "from": link["sourceTypeName"] if forward else link["targetTypeName"],
            "fromTable": _table(link, "source" if forward else "target"),
            "to": row["to"],
            "toTable": row["toTable"],
            "join": row["join"],
            "cardinality": row["cardinality"],
            "direction": info["direction"],
            "inverse": {"iri": info["inverseIri"], "label": inverse_label},
            "source": {"origin": "table_link"},
        }
        if "sameDatasource" in row:
            result["sameDatasource"] = False
        return result

    def _property_name(self, iri):
        """속성 주소의 메타데이터 표시 이름. 호출마다 메타데이터를 한 번에 읽어 둔다."""
        if self.display_names is None:
            self.display_names = {
                property_iri(b["object_type"]["api_name"], p["api_name"]): p.get("name") or ""
                for b in self.ontology.repository.list_type_bundles()
                for p in b["properties"]
            }
        return self.display_names.get(iri, "")

    def _property(self, iri):
        owner, _, name = iri[len(iri_prefix("~prop")) :].partition("/")
        owner, name = unquote(owner), unquote(name)
        detail = self._type_detail(owner)
        prop = next((p for p in (detail or {}).get("properties", []) if p["apiName"] == name), None)
        if prop is None:
            return None
        record = detail["objectType"]
        result = {
            "class": record["name"],
            "table": f"{record['datasourceSchema']}.{record['datasourceTable']}",
            "column": prop["datasourceColumn"],
            "type": prop["dataType"],
            "source": {"origin": "table_mapping"},
        }
        if prop.get("isPrimaryKey"):
            result["primaryKey"] = True
        return result

    def _usage(self, iri, term):
        counts = self.rdf.vocabulary_usage(iri)
        usage = {key: counts[key] for key in ("asSubject", "asPredicate", "asObject")}
        if term["instances"]:
            usage["instances"] = [r["subject"] for r in term["instances"]]
        if term["predicateUses"]:
            usage["predicateUses"] = [
                {"subject": r["subject"], "object": r["object"]["value"]}
                for r in term["predicateUses"]
            ]
        return usage

    def _evidence(self, term):
        seen = {}
        for group in ("labels", "altLabels", "descriptions", "declarations", "outgoing"):
            for row in term.get(group, []):
                for source in row.get("sources", []):
                    seen.setdefault(source["sourceId"], source.get("title"))
        items = [{"sourceId": k, "title": v} for k, v in seen.items()]
        return {"sources": items[:EVIDENCE_LIMIT], "more": len(items) > EVIDENCE_LIMIT}


def _table(link, side):
    return f"{link[side + 'Schema']}.{link[side + 'Table']}"


def _relation_row(link, outward):
    """타입 상세의 관계 하나를 이 타입에서 나가는 방향으로 접는다."""
    pairs = [(k["sourceColumn"], k["targetColumn"]) for k in link.get("joinKeys") or []] or [
        (link.get("sourceColumn"), link.get("targetColumn"))
    ]
    if outward:
        row = {
            "label": link["name"],
            "to": link["targetTypeName"],
            "toTable": _table(link, "target"),
            "join": _join(pairs),
            "cardinality": link["cardinality"],
        }
    else:
        row = {
            "label": link.get("inverseName") or link["inverseApiName"],
            "to": link["sourceTypeName"],
            "toTable": _table(link, "source"),
            "join": _join([(b, a) for a, b in pairs]),
            "cardinality": INVERSE_CARDINALITY.get(link["cardinality"], link["cardinality"]),
        }
    row["relation"] = link["apiName"]  # traverse와 같은 정방향 API 이름; 역방향 이름이 같아도 구별한다.
    row["direction"] = "forward" if outward else "inverse"
    row["toIri"] = type_class_iri(link["targetTypeApiName"] if outward else link["sourceTypeApiName"])
    if link.get("sameDatasource") is False:
        # 데이터소스가 달라 한 SQL로 조인할 수 없다.
        row["sameDatasource"] = False
    return row


def _property_row(prop, full):
    row = {"name": prop["apiName"]}
    if prop.get("name") and prop["name"] != prop["apiName"]:
        row["label"] = prop["name"]
    row["column"] = prop["datasourceColumn"]
    row["type"] = prop["dataType"]
    note = cut(prop.get("description"), full)
    if note:
        row["note"] = note
    return row
