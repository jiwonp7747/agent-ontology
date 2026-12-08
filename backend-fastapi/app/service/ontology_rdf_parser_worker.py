"""Turtle 전용 제한 프로세스. 원문·파서 예외를 출력하지 않는다."""

import json
import sys

MAX_BYTES = 131072
MAX_TRIPLES = 5000
MAX_IRI_BYTES = 4096
MAX_TOTAL_IRI_BYTES = 128 * 1024
MAX_OUTPUT_BYTES = 512 * 1024
BASE_IRI = "https://ontology.local/rdf/"


def main():
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    # macOS의 RLIMIT_AS 지원은 플랫폼별로 달라 Linux 실행 환경에서만 제한한다.
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
    import rdflib
    from rdflib import OWL, RDF, RDFS, BNode, Graph, URIRef

    rdflib.NORMALIZE_LITERALS = False

    class TripleLimit(Exception):
        pass

    class BoundedGraph(Graph):
        def __init__(self):
            super().__init__()
            self.iris = set()
            self.iri_bytes = 0

        def add(self, triple):
            for term in triple:
                if not isinstance(term, URIRef) or term in self.iris:
                    continue
                size = len(str(term).encode("utf-8"))
                if size > MAX_IRI_BYTES or self.iri_bytes + size > MAX_TOTAL_IRI_BYTES:
                    raise TripleLimit()
                self.iris.add(term)
                self.iri_bytes += size
            if len(self) >= MAX_TRIPLES and triple not in self:
                raise TripleLimit()
            return super().add(triple)

    raw = sys.stdin.buffer.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        result = {"error": "limit"}
    else:
        try:
            graph = BoundedGraph()
            graph.parse(data=raw.decode("utf-8"), format="turtle", publicID=BASE_IRI)
            iris = sorted(
                {str(term) for triple in graph for term in triple if isinstance(term, URIRef)}
            )
            if any(
                not iri.startswith(("https://", "http://", "urn:"))
                or any(c.isspace() or ord(c) < 32 for c in iri)
                for iri in iris
            ):
                raise ValueError("invalid absolute IRI")
            if any(isinstance(term, BNode) for triple in graph for term in triple):
                sys.stdout.buffer.write(b'{"error": "blank"}')
                return

            def term(value):
                if isinstance(value, URIRef):
                    return {"type": "iri", "value": str(value)}
                result = {
                    "type": "literal",
                    "value": str(value),
                    "datatype": str(
                        value.datatype
                        or (
                            RDF.langString
                            if value.language
                            else URIRef("http://www.w3.org/2001/XMLSchema#string")
                        )
                    ),
                }
                if value.language:
                    result["language"] = value.language.lower()
                return result

            triples = sorted(
                [{"subject": str(s), "predicate": str(p), "object": term(o)} for s, p, o in graph],
                key=lambda t: json.dumps(t, sort_keys=True),
            )
            predicates = sorted({str(p) for _, p, _ in graph})
            classes = sorted(
                {
                    str(o)
                    for _, _, o in graph.triples((None, RDF.type, None))
                    if isinstance(o, URIRef)
                }
            )
            defined = sorted(
                {
                    str(s)
                    for s, _, o in graph.triples((None, RDF.type, None))
                    if isinstance(s, URIRef)
                    and o
                    in {
                        RDF.Property,
                        RDFS.Class,
                        OWL.Class,
                        OWL.ObjectProperty,
                        OWL.DatatypeProperty,
                    }
                }
            )
            result = {
                "triples": triples,
                "tripleCount": len(graph),
                "iris": iris,
                "predicates": predicates,
                "classes": classes,
                "definedTerms": defined,
            }
        except (TripleLimit, MemoryError, RecursionError):
            result = {"error": "limit"}
        except Exception:
            result = {"error": "syntax"}
    output = json.dumps(result, ensure_ascii=False).encode("utf-8")
    if len(output) > MAX_OUTPUT_BYTES:
        output = b'{"error": "limit"}'
    sys.stdout.buffer.write(output)


if __name__ == "__main__":
    main()
