"""ontology_search: 온톨로지에 등록된 어휘만 키워드·의미 검색으로 함께 찾는다(AGENT-414).

- 키워드: Kiwi 형태소 분석(명사·동사/형용사 어간·영어·숫자, 조사·어미와 짧은 불용어 제외) 뒤
  FTS5 BM25. 어휘 이름·동의어는 Kiwi 사용자 사전에 넣어 분절에 쓴다. 이름 일부 일치(AGENT-403
  contains)도 키워드 쪽으로 함께 찾는다.
- 의미: OpenAI 호환 임베딩 + sqlite-vec. 모델을 쓸 수 없으면 키워드만으로 답하고 semantic=false.
- 동의어는 온톨로지의 altLabel만 쓴다. 병합은 이름 전체 일치가 먼저, 나머지는 순위 융합(RRF)이다.
- kinds가 기본값(class·relation·property)이면 속성·관계 hit을 소속 개념(속성은 domain, 관계는
  출발 개념) 한 건으로 묶어 보인다(AGENT-420). kinds로 종류를 좁히면 종류별 hit 그대로다.
- 색인은 Pod 로컬 임시본이며 시작할 때와 graphVersion이 바뀔 때 정본에서 다시 만든다.
"""

import hashlib
import json
import logging
import re
import sqlite3
import urllib.request
from difflib import get_close_matches
from threading import Event, Lock, Thread
from time import monotonic
from urllib.parse import unquote

from pydantic import Field, field_validator

from app.config.settings import get_settings
from app.db.ontology_rdf_triple_repository import name_key
from app.db.ontology_search_index import pack
from app.db.store_protocols import VocabularyRepository
from app.service.ontology_common import DefinitionError
from app.service.ontology_common_models import DefinitionModel
from app.service.ontology_rdf import (
    AIP,
    DECLARATION_TYPES,
    DISPLAY_PREDICATES,
    RDFS,
    _classify,
    _declaration_parts,
    _declared_entry,
    _decorate,
    _table_summary,
)

logger = logging.getLogger(__name__)

KINDS = ("class", "relation", "property", "table", "column")
DEFAULT_KINDS = ("class", "relation", "property")
PAGE = 2000  # 색인을 만들 때 한 번에 읽는 선언 행 수
DECORATE_CHUNK = 500  # 이름·설명을 한 번에 채우는 어휘 수
RRF_K = 60
MEMBER_LIMIT = 5  # 묶은 개념 hit에 보일 속성·관계 이름 수(각각)
CANDIDATES = 50  # 질의 하나에서 목록마다 볼 후보 상한
EMBED_BATCH = 32
EMBED_RETRY_SECONDS = 60
TEXT_LIMIT = 2000  # 임베딩·형태소 분석에 넣는 문서 글자 상한
SUMMARY_LIMIT = 200
EXTRA_PREDICATES = (RDFS + "domain", RDFS + "range", AIP + "mappedTable")

NOUN_TAGS = {"NNG", "NNP", "NR", "XR", "SL", "SN", "SH"}
STEM_TAGS = {"VV", "VA"}
# 하다·있다·되다·이다의 어간. 이다(VCP)는 원래 남기지 않는다.
STOP_STEMS = {"하", "있", "되", "이"}
HANGUL = re.compile(r"[가-힣]")
SENTENCE = re.compile(r"^(.+?[.!?。])(?:\s|$)")


class OntologySearch(DefinitionModel):
    """어휘 검색 조건. queries는 구·문장 1~5개, top_k는 질의마다 돌려줄 수다."""

    queries: list[str] = Field(min_length=1, max_length=5)
    kinds: list[str] = Field(default_factory=lambda: list(DEFAULT_KINDS), min_length=1)
    top_k: int = Field(default=5, ge=1, le=20, alias="top_k")

    @field_validator("queries")
    @classmethod
    def clean_queries(cls, values):
        cleaned = [" ".join(value.split()) for value in values]
        if any(not value for value in cleaned):
            raise ValueError("빈 검색어는 보낼 수 없습니다")
        if any(len(value) > 500 for value in cleaned):
            raise ValueError("검색어는 500자 이하로 보냅니다")
        return cleaned

    @field_validator("kinds")
    @classmethod
    def known_kinds(cls, values):
        for value in values:
            if value not in KINDS:
                similar = get_close_matches(value, KINDS, n=3, cutoff=0) or list(KINDS[:3])
                raise ValueError(
                    f"알 수 없는 kind입니다: {value}. 비슷한 값: {', '.join(similar[:3])}"
                )
        return list(dict.fromkeys(values))


class EmbeddingError(Exception):
    """임베딩 모델을 쓸 수 없다(설정 없음·연결 실패·응답 형식 오류)."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Bearer 키가 다른 주소로 넘어가지 않게 리다이렉트를 따르지 않는다.
_opener = urllib.request.build_opener(_NoRedirect)


class EmbeddingClient:
    """OpenAI 호환 `/embeddings` 호출. 주소가 비어 있으면 꺼진 상태다."""

    def __init__(self, settings):
        self.url = settings.ontology_search_embedding_url.strip().rstrip("/")
        self.model = settings.ontology_search_embedding_model
        self.api_key = settings.ontology_search_embedding_api_key
        self.timeout = settings.ontology_search_embedding_timeout_seconds

    @property
    def enabled(self):
        return bool(self.url)

    def embed(self, texts):
        """글 목록의 벡터(bytes, float32) 목록. 실패하면 EmbeddingError."""
        if not self.enabled:
            raise EmbeddingError("임베딩 주소가 설정되지 않았습니다")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        request = urllib.request.Request(
            self.url + "/embeddings",
            data=json.dumps({"model": self.model, "input": list(texts)}).encode(),
            headers=headers,
            method="POST",
        )
        try:
            with _opener.open(request, timeout=self.timeout) as response:
                data = json.load(response)
            items = sorted(data["data"], key=lambda item: item["index"])
            vectors = [[float(value) for value in item["embedding"]] for item in items]
        except Exception as error:
            # 주소·키는 싣지 않는다. 원인 종류만 남긴다.
            raise EmbeddingError(type(error).__name__) from None
        if len(vectors) != len(texts) or not vectors or len({len(v) for v in vectors}) != 1:
            raise EmbeddingError("임베딩 응답 수나 차원이 맞지 않습니다")
        return [pack(vector) for vector in vectors]


class KiwiTokenizer:
    """Kiwi 형태소 분석기. 처음 쓸 때 한 번 올리고(수백 MB) 프로세스 안에서 나눠 쓴다."""

    def __init__(self):
        self.lock = Lock()
        self.kiwi = None
        self.words = set()

    def _load(self):
        if self.kiwi is None:
            from kiwipiepy import Kiwi

            # 여러 단어 고유명사 사전은 어휘 검색에 필요 없어 메모리를 줄이려고 뺀다.
            self.kiwi = Kiwi(load_multi_dict=False)
        return self.kiwi

    def add_words(self, names):
        """어휘 이름·동의어의 한글 단어를 사용자 사전(고유명사)에 넣는다. 넣은 단어는 남는다."""
        with self.lock:
            kiwi = self._load()
            for name in names:
                for word in name.split():
                    if len(word) >= 2 and HANGUL.search(word) and word not in self.words:
                        self.words.add(word)
                        kiwi.add_user_word(word, "NNP", 0)

    def tokens(self, text):
        """검색 토큰: 명사·어근·영어·숫자, 명사+접미사·이웃 명사 결합형, 동사·형용사 어간."""
        if not text:
            return []
        with self.lock:
            found = self._load().tokenize(text[:TEXT_LIMIT])
        out, run = [], []

        def flush():
            # 이웃 결합형은 한글 명사끼리만 만든다(영어 낱말끼리 붙이면 엉뚱한 토큰이 된다).
            out.extend(
                run[i - 1] + run[i]
                for i in range(1, len(run))
                if HANGUL.search(run[i - 1]) and HANGUL.search(run[i])
            )
            run.clear()

        for token in found:
            tag, form = token.tag.split("-")[0], token.form.casefold()
            if tag in NOUN_TAGS:
                out.append(form)
                run.append(form)
            elif tag == "XSN" and run:
                run[-1] += form
                out.append(run[-1])
            else:
                flush()
                if tag in STEM_TAGS and form not in STOP_STEMS:
                    out.append(form)
        flush()
        return list(dict.fromkeys(out))


def summary(description):
    """설명의 첫 문장(첫 줄 안에서)."""
    if not description:
        return None
    line = next((line.strip() for line in description.splitlines() if line.strip()), "")
    found = SENTENCE.match(line)
    return (found.group(1) if found else line)[:SUMMARY_LIMIT]


def _first(rows, predicate):
    found = [r for r in rows if r["predicate_iri"] == predicate]
    found.sort(key=lambda r: (r["kind"] == "metadata", r["triple_id"]))
    return found[0]["object_term"]["value"] if found else None


def _tail(iri):
    return unquote(iri.rstrip("/").rsplit("/", 1)[-1].rsplit("#", 1)[-1])


def collect_terms(scoped, relations):
    """색인할 어휘(class·relation·property·table·column)와 이름·동의어·설명·연결 정보.

    어휘 = 어휘 목록과 같은 선언 규칙(첫 선언 기준). relations: {관계 IRI: table_relations 정보}.
    """
    parts = [p for p in _declaration_parts(None, None) if _classify(p[1], p[2])[0] in KINDS]
    counts = scoped.declaration_counts(parts)
    entries, seen = [], set()
    for offset in range(0, sum(counts), PAGE):
        for row in scoped.declaration_page(parts, PAGE, offset, False, counts):
            if row["subject_iri"] not in seen:
                seen.add(row["subject_iri"])
                entries.append(_declared_entry(DECLARATION_TYPES[row["ord"]], row))
    links = {}
    for start in range(0, len(entries), DECORATE_CHUNK):
        chunk = entries[start : start + DECORATE_CHUNK]
        rows = scoped.rows_by_subject(
            [e["iri"] for e in chunk], (*DISPLAY_PREDICATES, *EXTRA_PREDICATES)
        )
        _decorate(scoped, chunk, rows)
        by_subject = {}
        for row in rows:
            by_subject.setdefault(row["subject_iri"], []).append(row)
        for entry in chunk:
            own = by_subject.get(entry["iri"], [])
            entry["description"] = _first(own, RDFS + "comment")
            links[entry["iri"]] = {
                "domain": _first(own, RDFS + "domain"),
                "range": _first(own, RDFS + "range"),
                "table": _table_summary(own).get("table"),
            }
    labels = {entry["iri"]: entry["label"] for entry in entries}

    def name(iri):
        return labels.get(iri) or _tail(iri) if iri else None

    for entry in entries:
        link = links[entry["iri"]]
        if entry["kind"] == "class" and link["table"]:
            entry["table"] = f"{link['table']['schema']}.{link['table']['table']}"
        elif entry["kind"] == "relation":
            info = relations.get(entry["iri"], {})
            entry["ownerIri"] = info.get("domain") or link["domain"]
            entry["from"] = name(entry["ownerIri"])
            entry["to"] = name(info.get("range") or link["range"])
        elif entry["kind"] == "property":
            entry["owner"] = name(link["domain"])
            entry["ownerIri"] = link["domain"]
    return entries


def document(entry, tokenizer):
    """어휘 하나의 색인 문서. 본문 = 이름·동의어·설명 + 클래스는 테이블, 관계는 양 끝 타입,
    속성은 소유 클래스 이름."""
    context = [
        value
        for value in (entry.get("table"), entry.get("from"), entry.get("to"), entry.get("owner"))
        if value
    ]
    alt = entry.get("altLabels") or []
    description = entry.get("description") or ""
    text = "\n".join(v for v in [entry["label"], *alt, description, *context] if v)[:TEXT_LIMIT]
    names = []
    for value, synonym in [(entry["label"], False), *((a, True) for a in alt)]:
        key = name_key(RDFS + "label", {"type": "literal", "value": value})
        if key:
            names.append((key, synonym, value))
    return {
        "iri": entry["iri"],
        "kind": entry["kind"],
        "label": entry["label"],
        "summary": summary(description),
        "table": entry.get("table"),
        "from": entry.get("from"),
        "to": entry.get("to"),
        "text": text,
        "textHash": hashlib.sha256(text.encode()).hexdigest(),
        "names": names,
        "labelTokens": tokenizer.tokens(entry["label"]),
        "altTokens": tokenizer.tokens(" ".join(alt)),
        "descTokens": tokenizer.tokens(description),
        "ownerIri": entry.get("ownerIri"),
        "bodyTokens": tokenizer.tokens("\n".join([description, *context])),
    }


class OntologySearchService:
    """색인을 정본에 맞춰 두고 검색한다. 프로세스(Pod)마다 하나다.

    - 재색인은 잠금 밖 백그라운드 스레드 하나에서만 하고, 그동안 검색은 기존 색인을 읽는다.
      색인이 아직 없을 때(첫 빌드)만 FIRST_BUILD_WAIT초까지 기다린다.
    - 정본 지문(graphVersion + 메타데이터 지문) 확인은 VERSION_CHECK_SECONDS 간격으로 한다.
    - 키워드 색인을 먼저 바꿔 끼우고, 빠진 문서 벡터는 뒤에서 채운다.
    """

    VERSION_CHECK_SECONDS = 5.0
    REBUILD_RETRY_SECONDS = 30.0
    FIRST_BUILD_WAIT = 20.0

    def __init__(
        self,
        vocabulary_repository: VocabularyRepository,
        relations,
        index,
        *,
        metadata_fingerprint=None,
        tokenizer=None,
        embedder=None,
        settings=None,
    ):
        self.settings = settings or get_settings()
        self.repository = vocabulary_repository
        self.relations = relations  # () -> table_relations 목록(메타데이터)
        # () -> 메타데이터 지문. 메타데이터만 바뀌어도 관계 끝·클래스 테이블을 다시 읽는다.
        self.metadata_fingerprint = metadata_fingerprint or (lambda: "")
        self.index = index
        self.tokenizer = tokenizer or KiwiTokenizer()
        self.embedder = embedder or EmbeddingClient(self.settings)
        self.read_lock = Lock()  # 검색 한 건의 여러 색인 조회 사이에 색인을 바꾸지 않는다
        self.state_lock = Lock()
        self.fill_lock = Lock()
        self.built = Event()
        self.building = False
        self.generation = 0
        self.next_check = 0.0
        self.rebuild_after = 0.0
        self.retry_after = 0.0
        self.build_error = None

    # --- 색인 ------------------------------------------------------------------

    def _fingerprint(self):
        deadline = monotonic() + self.settings.rdf_read_seconds
        version = self.repository.version(deadline=deadline)
        return f"{version}|{self.metadata_fingerprint()}"

    def refresh(self, wait=None):
        """정본 지문이 다르면 재색인을 시작하고 끝날 때까지(최대 wait초) 기다린다."""
        self.next_check = 0.0
        self.rebuild_after = 0.0
        self._check()
        if self.building:
            self.built.wait(
                wait if wait is not None else self.settings.ontology_search_build_seconds
            )

    def _check(self):
        """간격마다 정본 지문을 보고 다르면 재색인을 백그라운드로 시작한다."""
        now = monotonic()
        if now < self.next_check:
            return
        self.next_check = now + self.VERSION_CHECK_SECONDS
        fingerprint = self._fingerprint()
        if fingerprint == self.index.fingerprint() or now < self.rebuild_after:
            return
        with self.state_lock:
            if self.building:
                return
            self.building = True
            self.built.clear()
        try:
            Thread(target=self._rebuild_job, name="ontology-search-build", daemon=True).start()
        except RuntimeError:
            with self.state_lock:
                self.building = False
                self.built.set()
            raise

    def _rebuild_job(self):
        try:
            self._rebuild()
            self.build_error = None
        except Exception as error:
            self.build_error = error
            self.rebuild_after = monotonic() + self.REBUILD_RETRY_SECONDS
            logger.warning("ontology_search 색인을 만들지 못했습니다", exc_info=True)
        finally:
            with self.state_lock:
                self.building = False
                self.built.set()

    def _rebuild(self):
        fingerprint = self._fingerprint()
        relations = {item["iri"]: item for item in self.relations()}
        deadline = monotonic() + self.settings.ontology_search_build_seconds
        with self.repository.read_snapshot(deadline=deadline) as scoped:
            version = str(scoped.version())
            entries = collect_terms(scoped, relations)
        self.tokenizer.add_words(
            [entry["label"] for entry in entries]
            + [alt for entry in entries for alt in entry.get("altLabels") or []]
        )
        docs = [document(entry, self.tokenizer) for entry in entries]
        model = self.embedder.model
        # 같은 글·같은 모델의 기존 벡터만 바로 옮긴다. 나머지는 바꿔 끼운 뒤 뒤에서 채운다.
        vectors = self.index.cached_vectors(model) if self.embedder.enabled else None
        built = self.index.build(version, fingerprint, docs, vectors, model)
        with self.read_lock:
            self.index.install(built)
            self.generation += 1
        logger.info("ontology_search 색인 생성 graphVersion=%s 문서=%d", version, len(docs))
        self.retry_after = 0.0
        self._schedule_fill()

    def _ready(self, wait=True):
        """검색할 색인을 준비한다. 색인이 아직 없으면 첫 빌드를 제한 시간까지 기다린다.

        wait=False면 기다리지 않고 바로 ONTOLOGY_SEARCH_NOT_READY다(ontology_traverse 이름 찾기).
        """
        try:
            self._check()
        except Exception:
            if self.index.fingerprint() is None:
                raise
            # 정본을 확인하지 못해도 이미 있는 색인으로 답한다.
            logger.warning("ontology_search 정본 버전 확인 실패, 기존 색인을 씁니다", exc_info=True)
        if self.index.fingerprint() is None:
            if self.building and wait:
                self.built.wait(self.FIRST_BUILD_WAIT)
            if self.index.fingerprint() is None:
                raise DefinitionError(
                    503,
                    "ONTOLOGY_SEARCH_NOT_READY",
                    "검색 색인을 준비하고 있습니다. 잠시 후 다시 시도하세요",
                )

    def _embed_texts(self, items):
        """(받은 벡터, 오류). 일부 묶음이 실패해도 앞서 받은 묶음은 남긴다."""
        found = {}
        for start in range(0, len(items), EMBED_BATCH):
            batch = items[start : start + EMBED_BATCH]
            try:
                vectors = self.embedder.embed([text for _key, text in batch])
            except EmbeddingError as error:
                return found, error
            found.update(zip((key for key, _text in batch), vectors, strict=True))
        return found, None

    def _schedule_fill(self):
        """빠진 문서 벡터를 뒤에서 채운다(모델이 늦게 뜬 경우 포함, 재시도 간격을 둔다)."""
        if (
            not self.embedder.enabled
            or monotonic() < self.retry_after
            or self.index.doc_count() == 0
            or self.index.vector_model() == self.embedder.model
        ):
            return
        if not self.fill_lock.acquire(blocking=False):
            return
        self.retry_after = monotonic() + EMBED_RETRY_SECONDS

        def fill():
            try:
                model = self.embedder.model
                generation = self.generation
                cached = self.index.cached_vectors(model)
                missing = [(k, t) for k, t in self.index.texts() if k not in cached]
                found, error = self._embed_texts(missing)
                cached.update(found)
                with self.read_lock:
                    if generation == self.generation:
                        self.index.set_vectors(model, cached)
                    else:
                        # 그 사이 색인이 바뀌었다. 새 색인의 채우기가 다시 시작되게 간격을 푼다.
                        self.retry_after = 0.0
                if error is not None:
                    logger.warning("ontology_search 문서 임베딩 실패: %s", error)
            except Exception:
                logger.exception("ontology_search 문서 임베딩 실패")
            finally:
                self.fill_lock.release()

        Thread(target=fill, name="ontology-search-embed", daemon=True).start()

    # --- 검색 ------------------------------------------------------------------

    def search(self, body, group=None):
        """group: 개념 단위로 묶을지. None이면 kinds가 기본값일 때만 묶는다."""
        model = self.embedder.model
        self._ready()
        vectors = None
        # 질의 임베딩(네트워크)은 잠금 밖에서 한다.
        if self.embedder.enabled and self.index.vector_model() == model:
            try:
                vectors = self.embedder.embed(body.queries)
            except EmbeddingError as error:
                logger.warning("ontology_search 질의 임베딩 실패, 키워드만 씁니다: %s", error)
        with self.read_lock:
            version = self.index.graph_version()
            semantic = self._semantic(vectors, model, body.kinds)
            if group is None:
                group = set(body.kinds) == set(DEFAULT_KINDS)
            results = [
                self._query(query, semantic[i] if semantic else [], body.kinds, body.top_k, group)
                for i, query in enumerate(body.queries)
            ]
        self._schedule_fill()
        return {"graphVersion": version, "semantic": semantic is not None, "results": results}

    def exact_names(self, name, kinds):
        """이름·동의어 전체 일치(대소문자 무시) 어휘 [{iri, kind, label, exact}](traverse용).

        exact: 이름이나 동의어 하나가 대소문자까지 name과 같다.
        """
        self._ready(wait=False)
        key = name_key(RDFS + "label", {"type": "literal", "value": name}) or ""
        with self.read_lock:
            ids = [doc_id for doc_id, _synonym in self.index.exact(key, kinds)]
            docs = self.index.docs(ids)
            raws = self.index.raw_names(key, ids)
        return [
            {
                "iri": docs[i]["iri"],
                "kind": docs[i]["kind"],
                "label": docs[i]["label"],
                "exact": name in raws.get(i, ()),
            }
            for i in ids
        ]

    def similar(self, name, kinds, count=3):
        """이름이 맞지 않을 때 보일 비슷한 후보(키워드 검색 순위, 의미 검색 없이)."""
        self._ready(wait=False)
        with self.read_lock:
            hits = self._query(name, [], kinds, count)["hits"]
        return [{"iri": h["iri"], "kind": h["kind"], "label": h["label"]} for h in hits]

    def _semantic(self, vectors, model, kinds):
        """질의마다 의미 검색 후보. 쓸 수 없으면(벡터 없음·차원 불일치·SQLite 오류) None."""
        dims = self.index.vector_dims()
        if (
            vectors is None
            or self.index.vector_model() != model
            or any(len(vector) != (dims or 0) * 4 for vector in vectors)
        ):
            return None
        try:
            return [self.index.semantic(vector, kinds, CANDIDATES) for vector in vectors]
        except sqlite3.Error:
            logger.warning("ontology_search 의미 검색 실패, 키워드만 씁니다", exc_info=True)
            return None

    def _query(self, query, semantic, kinds, top_k, group=False):
        key = name_key(RDFS + "label", {"type": "literal", "value": query}) or ""
        tokens = self.tokenizer.tokens(query)
        exact = self.index.exact(key, kinds)
        contains = self.index.contains(key, kinds, CANDIDATES) if len(key) >= 2 else []
        total, keyword = self.index.keyword(tokens, key if len(key) >= 2 else "", kinds, CANDIDATES)
        exact_ids = [doc_id for doc_id, _synonym in exact]
        contains_ids = [doc_id for doc_id, _synonym in contains]
        scores = dict.fromkeys(exact_ids, 0.0)
        for ranked in (contains_ids, keyword, semantic):
            for rank, doc_id in enumerate(ranked, start=1):
                scores[doc_id] = scores.get(doc_id, 0.0) + 1.0 / (RRF_K + rank)
        synonyms = dict(exact)
        lexical = set(exact_ids) | set(contains_ids) | set(keyword)
        found = set(semantic)

        def match(doc_id):
            if doc_id in synonyms:
                return "synonym" if synonyms[doc_id] else "name"
            return "keyword" if doc_id in lexical else "semantic"

        def ranked(ids):
            return sorted(ids, key=lambda d: (-scores[d], d))

        if not group:
            shown = (exact_ids + ranked(set(scores) - set(exact_ids)))[:top_k]
            docs = self.index.docs(shown)
            hits = [_hit(docs[d], match(d), match(d) != "semantic" and d in found) for d in shown]
            # 의미 검색 KNN은 늘 k개를 채우므로 more는 키워드 쪽 근거로만 정한다.
            more = total > sum(doc_id in lexical for doc_id in shown)
            return {"query": query, "keywordMatches": total, "hits": hits, "more": more}

        docs = self.index.docs(scores)
        owners = {d: doc["owner"] for d, doc in docs.items() if doc["owner"] is not None}
        docs.update(self.index.docs(set(owners.values()) - set(docs)))
        members = {}
        for doc_id in scores:
            members.setdefault(owners.get(doc_id, doc_id), []).append(doc_id)
        best = {g: max(scores[d] for d in ids) for g, ids in members.items()}
        # 개념(또는 소속 없는 hit) 자신의 이름 일치만 맨 앞에 둔다. 구성원 일치는 순위로만 반영한다.
        pinned = [d for d in exact_ids if d in members]
        rest = sorted(set(members) - set(pinned), key=lambda g: (-best[g], g))
        shown = (pinned + rest)[:top_k]
        query_tokens = set(tokens)

        def words(doc_id):
            doc = docs[doc_id]
            return doc["labelTokens"] | doc["altTokens"] | doc["descTokens"]

        hits = []
        for g in shown:
            own = g in scores
            parts = ranked(d for d in members[g] if d != g)
            # 개념 자신에게 없는 검색어 낱말이 구성원 이름·설명에 있거나 이름이 일치할 때만 보인다.
            extra = query_tokens - words(g)
            listed = [d for d in parts if d in synonyms or d in contains_ids or extra & words(d)]
            # 개념 자신의 이름·키워드 일치가 먼저이고, 없으면 구성원의 키워드 일치를 keyword로 본다.
            # 개념이 의미 검색에만 걸렸어도 구성원이 키워드로 걸렸으면 keyword다.
            via_members = g not in lexical
            if not via_members:
                hit_match = match(g)
            elif lexical & set(members[g]):
                hit_match = "keyword"
            else:
                hit_match = "semantic"
                via_members = not own
            props = [d for d in listed if docs[d]["kind"] == "property"][:MEMBER_LIMIT]
            rels = [d for d in listed if docs[d]["kind"] == "relation"][:MEMBER_LIMIT]
            semantic_too = hit_match != "semantic" and any(
                d in found for d in ([g] if own else []) + props + rels
            )
            hit = _hit(docs[g], hit_match, semantic_too)
            if via_members:
                # 개념 자신은 걸리지 않고 묶인 속성·관계로만 올라왔다.
                hit["viaMembers"] = True
            names = [docs[d]["label"] for d in props]
            links = [docs[d]["label"] for d in rels]
            if names:
                hit["properties"] = names
            if links:
                hit["relations"] = links
            hits.append(hit)
        lexical_groups = {owners.get(d, d) for d in lexical}
        shown_lexical = sum(g in lexical_groups for g in shown)
        more = total > len(lexical) or len(lexical_groups) > shown_lexical
        return {"query": query, "keywordMatches": total, "hits": hits, "more": more}


def _hit(doc, match, semantic_too):
    """hit 하나. semantic_too: 이름·키워드로 걸렸고 의미 검색에도 걸렸다."""
    hit = {"iri": doc["iri"], "kind": doc["kind"], "label": doc["label"], "match": match}
    if semantic_too:
        hit["alsoSemantic"] = True
    if doc["summary"]:
        hit["description"] = doc["summary"]
    if doc["kind"] == "class" and doc["table"]:
        hit["table"] = doc["table"]
    if doc["kind"] == "relation":
        hit["from"], hit["to"] = doc["from"], doc["to"]
    return hit
