"""ontology_search의 Pod 로컬 검색 색인(AGENT-414). 단일 Pod용 임시 구현이다.

정본은 Oracle 트리플·메타데이터다. 이 색인은 Pod 안의 SQLite 파일 하나이며 시작할 때와
graphVersion이 바뀔 때 정본에서 다시 만든다(replica마다 따로). 키워드는 FTS5 BM25, 의미 검색은
sqlite-vec(vec0)로 찾는다. 서비스는 `SearchIndex` 경계만 쓰므로 나중에 다른 색인(예: Milvus)으로
바꿀 때 이 모듈만 갈아 끼운다.
"""

import sqlite3
import struct
from pathlib import Path
from threading import Lock
from typing import Protocol
from uuid import uuid4


class SearchIndex(Protocol):
    """검색 색인 경계. 문서 id는 build가 받은 문서 순서(0부터)다.

    build는 지금 색인을 건드리지 않고 새 색인을 만들고, install이 그것으로 바꿔 끼운다.
    """

    def graph_version(self) -> str | None: ...

    def fingerprint(self) -> str | None: ...

    def doc_count(self) -> int: ...

    def vector_dims(self) -> int | None: ...

    def vector_model(self) -> str | None: ...

    def cached_vectors(self, model: str) -> dict[str, bytes]: ...

    def build(self, graph_version: str, fingerprint: str, docs: list[dict], vectors, model): ...

    def install(self, built) -> None: ...

    def set_vectors(self, model: str, vectors: dict[str, bytes]) -> bool: ...

    def texts(self) -> list[tuple[str, str]]: ...

    def exact(self, key: str, kinds) -> list[tuple[int, bool]]: ...

    def raw_names(self, key: str, doc_ids) -> dict[int, list[str]]: ...

    def contains(self, key: str, kinds, limit: int) -> list[tuple[int, bool]]: ...

    def keyword(self, tokens, key: str, kinds, limit: int) -> tuple[int, list[int]]: ...

    def semantic(self, vector: bytes, kinds, limit: int) -> list[int]: ...

    def docs(self, ids) -> dict[int, dict]: ...


def pack(vector):
    """float32 벡터를 저장 형식(bytes)으로. 메모리를 아끼려고 받은 즉시 바꾼다."""
    return struct.pack(f"{len(vector)}f", *vector)


def _marks(values):
    return ",".join("?" for _ in values)


class SqliteSearchIndex:
    """SearchIndex의 SQLite(FTS5 + sqlite-vec) 구현. 연결 하나를 잠금으로 나눠 쓴다."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.lock = Lock()
        self.connection = None
        self.path = None
        # 이전 프로세스가 남긴 색인 파일을 지운다(정본에서 다시 만든다). 디렉터리는 프로세스마다
        # 따로 쓴다는 전제다.
        for item in self.directory.glob("ontology-search-*.sqlite*"):
            item.unlink(missing_ok=True)

    # --- 파일 ------------------------------------------------------------------

    @staticmethod
    def _open(path):
        import sqlite_vec

        connection = sqlite3.connect(path, check_same_thread=False)
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
        connection.enable_load_extension(False)
        return connection

    def _meta(self, key):
        if self.connection is None:
            return None
        row = self.connection.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def graph_version(self):
        with self.lock:
            return self._meta("graph_version")

    def fingerprint(self):
        """색인을 만든 정본 지문(graphVersion + 메타데이터 지문)."""
        with self.lock:
            return self._meta("fingerprint")

    def doc_count(self):
        with self.lock:
            return int(self._meta("doc_count") or 0)

    def vector_dims(self):
        with self.lock:
            value = self._meta("dims")
            return int(value) if value else None

    def vector_model(self):
        """모든 문서의 벡터가 있는 임베딩 모델 id. 없거나 일부만 있으면 None."""
        with self.lock:
            return self._meta("vector_model")

    def cached_vectors(self, model):
        """다시 만들 때 같은 글의 벡터를 재사용하려고 지금 색인의 벡터를 글 해시로 준다."""
        with self.lock:
            if self.connection is None or self._meta("embedding_model") != model:
                return {}
            rows = self.connection.execute("SELECT text_hash, vector FROM embeddings")
            return dict(rows)

    def build(self, graph_version, fingerprint, docs, vectors, model):
        """새 파일에 색인을 만든다. 지금 색인은 그대로 읽힌다. install로 바꿔 끼운다."""
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"ontology-search-{uuid4().hex}.sqlite"
        connection = self._open(str(path))
        try:
            connection.executescript(
                """
                CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE docs(
                    id INTEGER PRIMARY KEY, iri TEXT NOT NULL, kind TEXT NOT NULL,
                    label TEXT NOT NULL, summary TEXT, table_name TEXT, from_name TEXT,
                    to_name TEXT, text TEXT NOT NULL, text_hash TEXT NOT NULL,
                    label_tokens TEXT NOT NULL, alt_tokens TEXT NOT NULL,
                    desc_tokens TEXT NOT NULL, owner_id INTEGER);
                CREATE TABLE names(doc_id INTEGER NOT NULL, key TEXT NOT NULL,
                    synonym INTEGER NOT NULL, raw TEXT NOT NULL);
                CREATE INDEX ix_names_key ON names(key);
                CREATE VIRTUAL TABLE doc_fts USING fts5(
                    label, alt, body, tokenize='unicode61 remove_diacritics 0');
                CREATE TABLE embeddings(text_hash TEXT PRIMARY KEY, vector BLOB NOT NULL);
                """
            )
            # 속성·관계를 소속 개념으로 묶을 때 쓰는 개념 문서 id(AGENT-420)
            classes = {doc["iri"]: i for i, doc in enumerate(docs) if doc["kind"] == "class"}
            for doc_id, doc in enumerate(docs):
                connection.execute(
                    "INSERT INTO docs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        doc_id,
                        doc["iri"],
                        doc["kind"],
                        doc["label"],
                        doc.get("summary"),
                        doc.get("table"),
                        doc.get("from"),
                        doc.get("to"),
                        doc["text"],
                        doc["textHash"],
                        " ".join(doc["labelTokens"]),
                        " ".join(doc["altTokens"]),
                        " ".join(doc["descTokens"]),
                        classes.get(doc.get("ownerIri")),
                    ),
                )
                connection.executemany(
                    "INSERT INTO names VALUES (?,?,?,?)",
                    [(doc_id, key, int(synonym), raw) for key, synonym, raw in doc["names"]],
                )
                connection.execute(
                    "INSERT INTO doc_fts(rowid, label, alt, body) VALUES (?,?,?,?)",
                    (
                        doc_id,
                        " ".join(doc["labelTokens"]),
                        " ".join(doc["altTokens"]),
                        " ".join(doc["bodyTokens"]),
                    ),
                )
            connection.executemany(
                "INSERT INTO meta VALUES (?,?)",
                [
                    ("graph_version", graph_version),
                    ("fingerprint", fingerprint),
                    ("doc_count", str(len(docs))),
                ],
            )
            if vectors is not None:
                self._write_vectors(connection, model, vectors)
            connection.commit()
        except BaseException:
            connection.close()
            path.unlink(missing_ok=True)
            raise
        return connection, path

    def install(self, built):
        """build 결과로 바꿔 끼우고 이전 색인 파일을 지운다."""
        with self.lock:
            old, old_path = self.connection, self.path
            self.connection, self.path = built
        if old is not None:
            old.close()
            Path(old_path).unlink(missing_ok=True)

    @staticmethod
    def _write_vectors(connection, model, vectors):
        """벡터를 쓰고 모든 문서에 벡터가 있으면 vector_model을 기록한다."""
        docs = connection.execute("SELECT id, kind, text_hash FROM docs ORDER BY id").fetchall()
        connection.execute("DROP TABLE IF EXISTS vectors")
        connection.execute("DELETE FROM embeddings")
        connection.execute(
            "DELETE FROM meta WHERE key IN ('vector_model','embedding_model','dims')"
        )
        wanted = {text_hash for _id, _kind, text_hash in docs}
        vectors = {key: value for key, value in vectors.items() if key in wanted}
        if not vectors:
            return False
        # 같은 모델 id라도 차원이 바뀐 벡터가 섞이면 마지막(새로 받은) 벡터 차원만 남긴다.
        dims = len(list(vectors.values())[-1]) // 4
        vectors = {key: value for key, value in vectors.items() if len(value) == dims * 4}
        complete = len(vectors) == len(wanted)
        connection.executemany("INSERT OR REPLACE INTO embeddings VALUES (?,?)", vectors.items())
        connection.execute("INSERT INTO meta VALUES ('embedding_model', ?)", (model,))
        if not complete:
            return False
        connection.execute(
            "CREATE VIRTUAL TABLE vectors USING vec0("
            f"doc_id INTEGER PRIMARY KEY, kind TEXT, embedding float[{dims}] "
            "distance_metric=cosine)"
        )
        connection.executemany(
            "INSERT INTO vectors(doc_id, kind, embedding) VALUES (?,?,?)",
            [(doc_id, kind, vectors[text_hash]) for doc_id, kind, text_hash in docs],
        )
        connection.executemany(
            "INSERT INTO meta VALUES (?,?)", [("vector_model", model), ("dims", str(dims))]
        )
        return True

    def set_vectors(self, model, vectors):
        """나중에 받은 벡터를 지금 색인에 넣는다. 모든 문서가 채워지면 True."""
        with self.lock:
            if self.connection is None:
                return False
            done = self._write_vectors(self.connection, model, vectors)
            self.connection.commit()
            return done

    def texts(self):
        """(글 해시, 임베딩할 글) 목록. 같은 글은 한 번만."""
        with self.lock:
            if self.connection is None:
                return []
            return self.connection.execute(
                "SELECT text_hash, MIN(text) FROM docs GROUP BY text_hash ORDER BY text_hash"
            ).fetchall()

    # --- 검색 ------------------------------------------------------------------

    def exact(self, key, kinds):
        """이름 검색 키 전체 일치 [(문서 id, 동의어 여부)]. 이름(label) 일치가 앞이다."""
        with self.lock:
            rows = self.connection.execute(
                "SELECT n.doc_id, MIN(n.synonym) FROM names n JOIN docs d ON d.id=n.doc_id "
                f"WHERE n.key=? AND d.kind IN ({_marks(kinds)}) GROUP BY n.doc_id "
                "ORDER BY MIN(n.synonym), n.doc_id",
                (key, *kinds),
            ).fetchall()
        return [(doc_id, bool(synonym)) for doc_id, synonym in rows]

    def raw_names(self, key, doc_ids):
        """{문서 id: [원래 이름·동의어]} 중 검색 키가 key인 것(대소문자까지 같은지 판단용)."""
        ids = sorted(set(doc_ids))
        if not ids:
            return {}
        with self.lock:
            rows = self.connection.execute(
                f"SELECT doc_id, raw FROM names WHERE key=? AND doc_id IN ({_marks(ids)})",
                (key, *ids),
            ).fetchall()
        found = {}
        for doc_id, raw in rows:
            found.setdefault(doc_id, []).append(raw)
        return found

    def contains(self, key, kinds, limit):
        """이름 검색 키에 key가 든 문서(AGENT-403 이름 일부 검색). 짧은 이름이 앞이다."""
        with self.lock:
            rows = self.connection.execute(
                "SELECT n.doc_id, MIN(n.synonym), MIN(length(n.key)) FROM names n "
                f"JOIN docs d ON d.id=n.doc_id WHERE instr(n.key, ?)>0 AND d.kind IN "
                f"({_marks(kinds)}) GROUP BY n.doc_id ORDER BY 3, 2, n.doc_id LIMIT ?",
                (key, *kinds, limit),
            ).fetchall()
        return [(doc_id, bool(synonym)) for doc_id, synonym, _length in rows]

    def keyword(self, tokens, key, kinds, limit):
        """키워드 쪽의 (일치 문서 수, 순위 순 문서 id).

        일치 수는 형태소 토큰 OR 검색(FTS5)과 이름 일부 일치(key)의 합집합이다. 순위는 걸린 질의
        토큰이 많은 문서가 먼저이고(AGENT-420), 같으면 이름 열에 무게를 더 준 FTS5 BM25 순이다.
        """
        match = " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)
        kind_in = f"d.kind IN ({_marks(kinds)})"
        with self.lock:
            parts, binds = [], []
            if match:
                parts.append(
                    "SELECT f.rowid id FROM doc_fts f JOIN docs d ON d.id=f.rowid "
                    f"WHERE doc_fts MATCH ? AND {kind_in}"
                )
                binds += [match, *kinds]
            if key:
                parts.append(
                    "SELECT n.doc_id id FROM names n JOIN docs d ON d.id=n.doc_id "
                    f"WHERE instr(n.key, ?)>0 AND {kind_in}"
                )
                binds += [key, *kinds]
            if not parts:
                return 0, []
            total = self.connection.execute(
                f"SELECT COUNT(*) FROM ({' UNION '.join(parts)})", binds
            ).fetchone()[0]
            if not match:
                return total, []
            covered = {}
            for token in dict.fromkeys(tokens):
                for (doc_id,) in self.connection.execute(
                    "SELECT f.rowid FROM doc_fts f JOIN docs d ON d.id=f.rowid "
                    f"WHERE doc_fts MATCH ? AND {kind_in}",
                    ('"' + token.replace('"', '""') + '"', *kinds),
                ):
                    covered[doc_id] = covered.get(doc_id, 0) + 1
            rows = self.connection.execute(
                "SELECT f.rowid FROM doc_fts f JOIN docs d ON d.id=f.rowid "
                f"WHERE doc_fts MATCH ? AND {kind_in} "
                "ORDER BY bm25(doc_fts, 10.0, 6.0, 1.0), f.rowid",
                (match, *kinds),
            ).fetchall()
        ranked = [row[0] for row in rows]
        order = {doc_id: rank for rank, doc_id in enumerate(ranked)}
        ranked.sort(key=lambda doc_id: (-covered.get(doc_id, 0), order[doc_id]))
        return total, ranked[:limit]

    def semantic(self, vector, kinds, limit):
        """질의 벡터(bytes)와 가까운 문서 id(코사인 거리 순). 종류마다 KNN 한 번씩 찾아 합친다."""
        found = []
        with self.lock:
            for kind in kinds:
                found += self.connection.execute(
                    "SELECT doc_id, distance FROM vectors WHERE embedding MATCH ? AND k=? "
                    "AND kind=? ORDER BY distance",
                    (vector, limit, kind),
                ).fetchall()
        return [doc_id for doc_id, _distance in sorted(found, key=lambda row: (row[1], row[0]))][
            :limit
        ]

    def docs(self, ids):
        ids = sorted(set(ids))
        if not ids:
            return {}
        with self.lock:
            rows = self.connection.execute(
                "SELECT id, iri, kind, label, summary, table_name, from_name, to_name, "
                f"label_tokens, alt_tokens, desc_tokens, owner_id FROM docs "
                f"WHERE id IN ({_marks(ids)})",
                ids,
            ).fetchall()
        keys = "id iri kind label summary table from to labelTokens altTokens descTokens owner"
        keys = keys.split()
        found = {}
        for row in rows:
            doc = dict(zip(keys, row, strict=True))
            doc["labelTokens"] = set(doc["labelTokens"].split())
            doc["altTokens"] = set(doc["altTokens"].split())
            doc["descTokens"] = set(doc["descTokens"].split())
            found[doc["id"]] = doc
        return found

    def close(self):
        with self.lock:
            if self.connection is not None:
                self.connection.close()
                Path(self.path).unlink(missing_ok=True)
                self.connection = self.path = None
