"""Local, incremental VIH semantic index for the TAPRepo MCP adapter."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import hashlib
import heapq
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import threading
from typing import Any

from rag_core.normalization import normalize_search_text


MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
MIN_SEMANTIC_COSINE = 0.42
CORROBORATED_SEMANTIC_COSINE = 0.47
STRONG_SEMANTIC_COSINE = 0.65
MIN_WEAK_SEMANTIC_LEAD = 0.10
_EVIDENCE_TERM = re.compile(r"[^\W_]{3,}")
EXPORT_ENDPOINT = "/api/v1/vih/rag/export/"
EXPORT_PAGE_SIZE = 2
EMBED_BATCH_SIZE = 256
SCAN_BATCH_SIZE = 512
EMBEDDING_DIMENSIONS = 384
MAX_EMBED_TOKENS = 112
MAX_EMBED_WINDOW_WORDS = 96
EMBED_WINDOW_OVERLAP_WORDS = 16
MAX_QUERY_CHARACTERS = 512
INDEX_SCHEMA_VERSION = "2"
_LOCK = threading.RLock()
_EMBEDDER = None
_NUMPY = None
_MODEL_FINGERPRINT: str | None = None


class VihSemanticError(RuntimeError):
    """A bounded error safe to return through an MCP tool."""


def _index_path(*, archive: bool = False) -> Path:
    configured = os.environ.get("TAPREPO_VIH_INDEX_PATH", "").strip()
    path = Path(configured).expanduser() if configured else (
        Path.home() / ".local" / "share" / "taprepo" / "vih-semantic.sqlite3"
    )
    if not path.is_absolute():
        raise VihSemanticError("TAPREPO_VIH_INDEX_PATH must be an absolute path.")
    if archive:
        path = path.with_name(path.name + ".archive")
    parent = path.parent
    try:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent_info = parent.lstat()
    except OSError:
        raise VihSemanticError("Could not prepare the private local VIH index directory.") from None
    if parent.is_symlink() or not stat.S_ISDIR(parent_info.st_mode):
        raise VihSemanticError("The local VIH index parent must be a real directory.")
    if hasattr(os, "geteuid") and parent_info.st_uid != os.geteuid():
        raise VihSemanticError("The local VIH index directory must be owned by this user.")
    if stat.S_IMODE(parent_info.st_mode) & 0o077:
        try:
            os.chmod(parent, 0o700)
        except OSError:
            raise VihSemanticError("Could not secure the local VIH index directory.") from None
    try:
        file_info = path.lstat()
    except FileNotFoundError:
        return path
    except OSError:
        raise VihSemanticError("Could not inspect the local VIH index file.") from None
    if path.is_symlink() or not stat.S_ISREG(file_info.st_mode):
        raise VihSemanticError("The local VIH index must be a regular file, not a symlink.")
    if hasattr(os, "geteuid") and file_info.st_uid != os.geteuid():
        raise VihSemanticError("The local VIH index must be owned by this user.")
    return path


def archive_version(record: dict[str, Any]) -> None:
    """Commit a received version before changing the disposable index."""
    key = (record["article_id"], record["record_sha256"], record["chunker_version"])
    version = {name: value for name, value in record.items() if name != "updated_at"}
    payload = json.dumps(version, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    with closing(sqlite3.connect(_index_path(archive=True), timeout=30)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("""
            CREATE TABLE IF NOT EXISTS versions (
                article_id TEXT, revision TEXT, chunker TEXT,
                payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL,
                PRIMARY KEY (article_id, revision, chunker)
            )
        """)
        db.execute("INSERT OR IGNORE INTO versions VALUES (?, ?, ?, ?, ?)", (*key, payload, digest))
        saved = db.execute(
            "SELECT payload, payload_sha256 FROM versions WHERE article_id=? AND revision=? AND chunker=?", key
        ).fetchone()
        if saved != (payload, digest):
            raise VihSemanticError("Archive already contains conflicting data for this revision.")


def load_archived_version(article_id: str, record_sha256: str, chunker_version: str) -> dict[str, Any]:
    """Resolve an exact archived export without FastEmbed or network access."""
    path = _index_path(archive=True)
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute(
                "SELECT payload, payload_sha256 FROM versions WHERE article_id=? AND revision=? AND chunker=?",
                (article_id, record_sha256, chunker_version),
            ).fetchone()
    except sqlite3.Error as exc:
        raise VihSemanticError("The local VIH archive is unavailable.") from exc
    if row is None:
        raise VihSemanticError("The requested version is absent from the local VIH archive.")
    payload, digest = row
    if hashlib.sha256(payload.encode("utf-8")).hexdigest() != digest:
        raise VihSemanticError("Archived payload failed verification.")
    return json.loads(payload)


def search_archived_versions(query: str, *, limit: int = 5) -> dict[str, Any]:
    """Search verified version snapshots entirely offline with a bounded FTS5 index."""
    from rag_core.retrieval import build_fts5_query

    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit must be between 1 and 20")
    match = build_fts5_query(query, max_characters=512, max_terms=40)
    path = _index_path(archive=True)
    rows_by_id = {}
    payload_bytes = 0
    truncated = False
    try:
        with (
            closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as archive,
            closing(sqlite3.connect(":memory:")) as index,
        ):
            index.execute("CREATE VIRTUAL TABLE version_search USING fts5(title, body)")
            for rowid, payload, digest in archive.execute(
                "SELECT rowid, payload, payload_sha256 FROM versions ORDER BY rowid DESC"
            ):
                encoded = payload.encode("utf-8")
                if len(rows_by_id) >= 20_000 or payload_bytes + len(encoded) > 64 * 1024 * 1024:
                    truncated = True
                    break
                if hashlib.sha256(encoded).hexdigest() != digest:
                    raise VihSemanticError("Archived payload failed verification.")
                record = json.loads(payload)
                title = record.get("title", "")
                body = "\n".join(chunk["text"] for chunk in record["chunks"])
                index.execute(
                    "INSERT INTO version_search(rowid, title, body) VALUES (?, ?, ?)",
                    (rowid, normalize_search_text(title), normalize_search_text(body)),
                )
                rows_by_id[rowid] = {
                    key: record[key] for key in ("article_id", "record_sha256", "chunker_version")
                }
                rows_by_id[rowid]["title"] = title
                payload_bytes += len(encoded)
            results = [
                {**rows_by_id[rowid], "score": score}
                for rowid, score in index.execute(
                    """SELECT rowid, bm25(version_search) AS score FROM version_search
                       WHERE version_search MATCH ? ORDER BY score, rowid DESC LIMIT ?""",
                    (match, limit),
                )
            ]
    except (sqlite3.Error, ValueError, TypeError, KeyError) as exc:
        raise VihSemanticError("The local VIH archive cannot be searched.") from exc
    return {"retrieval_mode": "archive_local_fts5", "scanned_versions": len(rows_by_id),
            "truncated": truncated, "results": results}


def _cache_path() -> Path:
    path = Path.home() / ".cache" / "taprepo" / "fastembed"
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = path.lstat()
    except OSError:
        raise VihSemanticError("Could not prepare FastEmbed's private model cache.") from None
    if path.is_symlink() or not stat.S_ISDIR(info.st_mode):
        raise VihSemanticError("FastEmbed's model cache must be a real directory.")
    if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
        raise VihSemanticError("FastEmbed's model cache must be owned by this user.")
    if stat.S_IMODE(info.st_mode) & 0o077:
        try:
            os.chmod(path, 0o700)
        except OSError:
            raise VihSemanticError("Could not secure FastEmbed's model cache.") from None
    return path


def _open_index() -> sqlite3.Connection:
    path = _index_path()
    try:
        connection = sqlite3.connect(path, timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=NORMAL")
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS vih_index_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS vih_index_articles (
                article_id TEXT PRIMARY KEY,
                record_sha256 TEXT NOT NULL,
                chunker_version TEXT NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                url TEXT NOT NULL,
                published_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS vih_index_chunks (
                vector_id TEXT PRIMARY KEY,
                chunk_id TEXT NOT NULL,
                article_id TEXT NOT NULL REFERENCES vih_index_articles(article_id) ON DELETE CASCADE,
                chunker_version TEXT NOT NULL,
                ordinal INTEGER NOT NULL,
                segment_ordinal INTEGER NOT NULL,
                char_start INTEGER NOT NULL,
                char_end INTEGER NOT NULL,
                chunk_text TEXT NOT NULL,
                embedding BLOB NOT NULL,
                UNIQUE(chunk_id, segment_ordinal)
            );
            """
        )
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(vih_index_chunks)").fetchall()
        }
        if not {"vector_id", "segment_ordinal"}.issubset(columns):
            connection.execute("DROP TABLE IF EXISTS vih_index_chunks")
            connection.execute(
                """CREATE TABLE vih_index_chunks (
                       vector_id TEXT PRIMARY KEY,
                       chunk_id TEXT NOT NULL,
                       article_id TEXT NOT NULL REFERENCES vih_index_articles(article_id) ON DELETE CASCADE,
                       chunker_version TEXT NOT NULL,
                       ordinal INTEGER NOT NULL,
                       segment_ordinal INTEGER NOT NULL,
                       char_start INTEGER NOT NULL,
                       char_end INTEGER NOT NULL,
                       chunk_text TEXT NOT NULL,
                       embedding BLOB NOT NULL,
                       UNIQUE(chunk_id, segment_ordinal)
                   )"""
            )
            with connection:
                connection.execute("DELETE FROM vih_index_articles")
                connection.execute(
                    "DELETE FROM vih_index_state WHERE key IN ('model_fingerprint', 'last_sync')"
                )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS vih_index_chunks_article_idx "
            "ON vih_index_chunks(article_id, ordinal, segment_ordinal)"
        )
        version_row = connection.execute(
            "SELECT value FROM vih_index_state WHERE key='schema_version'"
        ).fetchone()
        stored_schema = str(version_row["value"]) if version_row else ""
        has_articles = connection.execute(
            "SELECT 1 FROM vih_index_articles LIMIT 1"
        ).fetchone() is not None
        if has_articles and stored_schema != INDEX_SCHEMA_VERSION:
            with connection:
                connection.execute("DELETE FROM vih_index_articles")
                connection.execute(
                    "DELETE FROM vih_index_state WHERE key IN ('model_fingerprint', 'last_sync')"
                )
        os.chmod(path, 0o600)
        return connection
    except (OSError, sqlite3.Error):
        raise VihSemanticError("Could not open the private local VIH semantic index.") from None


def _state_get(connection: sqlite3.Connection, key: str) -> str:
    row = connection.execute(
        "SELECT value FROM vih_index_state WHERE key=?", (key,)
    ).fetchone()
    return str(row["value"]) if row else ""


def _state_set(connection: sqlite3.Connection, key: str, value: str) -> None:
    connection.execute(
        "INSERT INTO vih_index_state(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def _load_embedder():
    global _EMBEDDER, _NUMPY, _MODEL_FINGERPRINT
    if _EMBEDDER is not None and _NUMPY is not None and _MODEL_FINGERPRINT:
        return _EMBEDDER, _NUMPY, _MODEL_FINGERPRINT
    try:
        import numpy as np
        from fastembed import TextEmbedding

        thread_count = max(1, min(4, os.cpu_count() or 1))
        embedder = TextEmbedding(
            model_name=MODEL_NAME,
            cache_dir=str(_cache_path()),
            threads=thread_count,
            cuda=False,
        )
        package_version = importlib.metadata.version("fastembed")
    except ImportError:
        raise VihSemanticError(
            "Semantic search needs the optional package. Install "
            "integrations/mcp-server/requirements-semantic.txt in the MCP virtualenv."
        ) from None
    except importlib.metadata.PackageNotFoundError:
        raise VihSemanticError("Could not determine the installed FastEmbed version.") from None
    except Exception as exc:
        detail = " ".join(str(exc).split())[:500]
        raise VihSemanticError(
            f"Could not load the local embedding model {MODEL_NAME}: {detail or 'model setup failed'}"
        ) from None
    _EMBEDDER = embedder
    _NUMPY = np
    _MODEL_FINGERPRINT = (
        f"{MODEL_NAME}:{package_version}:d{EMBEDDING_DIMENSIONS}:s{INDEX_SCHEMA_VERSION}"
    )
    return _EMBEDDER, _NUMPY, _MODEL_FINGERPRINT


def _passage(title: str, text: str) -> str:
    return f"{title.strip()}\n{text.strip()}".strip()


def _token_count(text: str) -> int:
    embedder, _np, _fingerprint = _load_embedder()
    try:
        return int(embedder.token_count(text))
    except Exception as exc:
        detail = " ".join(str(exc).split())[:400]
        raise VihSemanticError(
            f"Could not count local embedding tokens: {detail or 'tokenizer failed'}"
        ) from None


@lru_cache(maxsize=2048)
def _embedding_title(title: str) -> str:
    value = title.strip()
    while value and _token_count(value) > 24:
        value = value[: max(1, len(value) * 3 // 4)].rstrip()
    return value


def _semantic_windows(title: str, chunk: dict[str, Any]) -> list[dict[str, Any]]:
    """Split source chunks below the model token limit while preserving offsets."""
    text = chunk["text"]
    words = list(re.finditer(r"\S+", text))
    if not words:
        return []

    windows: list[dict[str, Any]] = []

    def add_window(start: int, end: int) -> None:
        segment_ordinal = len(windows)
        windows.append(
            {
                "chunk_id": chunk["chunk_id"],
                "chunker_version": chunk["chunker_version"],
                "ordinal": chunk["ordinal"],
                "segment_ordinal": segment_ordinal,
                "char_start": chunk["char_start"] + start,
                "char_end": chunk["char_start"] + end,
                "text": text[start:end],
            }
        )

    start_word = 0
    while start_word < len(words):
        end_word = min(start_word + MAX_EMBED_WINDOW_WORDS, len(words))
        while end_word > start_word:
            start_char = words[start_word].start()
            end_char = words[end_word - 1].end()
            candidate = text[start_char:end_char]
            if _token_count(_passage(title, candidate)) <= MAX_EMBED_TOKENS:
                break
            if end_word - start_word == 1:
                end_word = start_word
                break
            end_word = start_word + max(1, (end_word - start_word) // 2)

        if end_word == start_word:
            # A minified or otherwise long token can exceed the model limit by
            # itself. Split only that token by character and keep exact offsets.
            start_char = words[start_word].start()
            end_char = words[start_word].end()
            char_cursor = start_char
            while char_cursor < end_char:
                low, high, best = char_cursor + 1, end_char, char_cursor
                while low <= high:
                    midpoint = (low + high) // 2
                    candidate = text[char_cursor:midpoint]
                    if _token_count(_passage(title, candidate)) <= MAX_EMBED_TOKENS:
                        best = midpoint
                        low = midpoint + 1
                    else:
                        high = midpoint - 1
                if best == char_cursor:
                    raise VihSemanticError(
                        "A VIH text token cannot fit within the local model's input limit."
                    )
                add_window(char_cursor, best)
                char_cursor = best
            start_word += 1
            continue

        add_window(start_char, end_char)
        if end_word == len(words):
            break
        overlap = min(EMBED_WINDOW_OVERLAP_WORDS, max(0, end_word - start_word - 1))
        start_word = end_word - overlap

    return windows


def _embed_texts(texts: list[str]):
    embedder, np, _fingerprint = _load_embedder()
    if not texts:
        return np.empty((0, EMBEDDING_DIMENSIONS), dtype=np.float32)
    try:
        vectors = np.asarray(
            list(embedder.embed(texts, batch_size=EMBED_BATCH_SIZE)),
            dtype=np.float32,
        )
    except Exception as exc:
        detail = " ".join(str(exc).split())[:500]
        raise VihSemanticError(
            f"Local embedding failed: {detail or 'model inference failed'}"
        ) from None
    if vectors.ndim != 2 or vectors.shape != (len(texts), EMBEDDING_DIMENSIONS):
        raise VihSemanticError("The local embedding model returned an unexpected vector shape.")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    vectors = vectors / norms
    return np.ascontiguousarray(vectors, dtype=np.dtype("<f4"))


def _ensure_model_fingerprint(connection: sqlite3.Connection) -> int:
    _embedder, _np, fingerprint = _load_embedder()
    stored = _state_get(connection, "model_fingerprint")
    if stored == fingerprint:
        return 0

    last_vector_id = ""
    rewritten = 0
    while True:
        rows = connection.execute(
            """SELECT c.vector_id, c.chunk_text, a.title
               FROM vih_index_chunks AS c
               JOIN vih_index_articles AS a ON a.article_id=c.article_id
               WHERE c.vector_id>? ORDER BY c.vector_id LIMIT ?""",
            (last_vector_id, EMBED_BATCH_SIZE),
        ).fetchall()
        if not rows:
            break
        texts = [
            _passage(_embedding_title(row["title"]), row["chunk_text"])
            for row in rows
        ]
        vectors = _embed_texts(texts)
        connection.executemany(
            "UPDATE vih_index_chunks SET embedding=? WHERE vector_id=?",
            [(vector.tobytes(), row["vector_id"]) for row, vector in zip(rows, vectors)],
        )
        connection.commit()
        rewritten += len(rows)
        last_vector_id = str(rows[-1]["vector_id"])

    with connection:
        _state_set(connection, "model_fingerprint", fingerprint)
        _state_set(connection, "schema_version", INDEX_SCHEMA_VERSION)
    return rewritten


def _parse_aware_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise VihSemanticError("The VIH export returned an invalid updated_at timestamp.") from None
    if parsed.tzinfo is None:
        raise VihSemanticError("The VIH export returned a timestamp without a timezone.")
    return parsed.astimezone(timezone.utc)


def _validate_article(record: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not isinstance(record, dict):
        raise VihSemanticError("TAPRepo returned a malformed VIH article export.")
    string_fields = (
        "article_id",
        "record_sha256",
        "chunker_version",
        "title",
        "source",
        "url",
        "published_at",
        "updated_at",
    )
    if any(not isinstance(record.get(field), str) for field in string_fields):
        raise VihSemanticError("TAPRepo returned incomplete VIH article metadata.")
    chunks = record.get("chunks")
    if not isinstance(chunks, list) or not chunks:
        raise VihSemanticError("A VIH article export had no indexable chunks.")
    for chunk in chunks:
        if (
            not isinstance(chunk, dict)
            or any(not isinstance(chunk.get(field), str) for field in ("chunk_id", "chunker_version", "text"))
            or not chunk.get("text", "").strip()
            or any(
                isinstance(chunk.get(field), bool) or not isinstance(chunk.get(field), int)
                for field in ("ordinal", "char_start", "char_end")
            )
            or chunk.get("ordinal", -1) < 0
            or chunk.get("char_start", -1) < 0
            or chunk.get("char_end", 0) <= chunk.get("char_start", 0)
        ):
            raise VihSemanticError("TAPRepo returned a malformed VIH chunk export.")
    return record, chunks


def _replace_article(
    connection: sqlite3.Connection,
    record: dict[str, Any],
    windows: list[dict[str, Any]],
    vectors,
) -> None:
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """INSERT INTO vih_index_articles(
                   article_id, record_sha256, chunker_version, title, source,
                   url, published_at, updated_at
               ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(article_id) DO UPDATE SET
                   record_sha256=excluded.record_sha256,
                   chunker_version=excluded.chunker_version,
                   title=excluded.title,
                   source=excluded.source,
                   url=excluded.url,
                   published_at=excluded.published_at,
                   updated_at=excluded.updated_at""",
            (
                record["article_id"],
                record["record_sha256"],
                record["chunker_version"],
                record["title"],
                record["source"],
                record["url"],
                record["published_at"],
                record["updated_at"],
            ),
        )
        connection.execute(
            "DELETE FROM vih_index_chunks WHERE article_id=?", (record["article_id"],)
        )
        connection.executemany(
            """INSERT INTO vih_index_chunks(
                   vector_id, chunk_id, article_id, chunker_version, ordinal,
                   segment_ordinal, char_start, char_end, chunk_text, embedding
               ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    hashlib.sha256(
                        f"{window['chunk_id']}\0{window['segment_ordinal']}".encode("utf-8")
                    ).hexdigest(),
                    window["chunk_id"],
                    record["article_id"],
                    window["chunker_version"],
                    window["ordinal"],
                    window["segment_ordinal"],
                    window["char_start"],
                    window["char_end"],
                    window["text"],
                    vector.tobytes(),
                )
                for window, vector in zip(windows, vectors)
            ],
        )
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        raise VihSemanticError("Could not update the local VIH semantic index.") from None


def sync_index(api_client, *, force_full_scan: bool = False) -> dict[str, Any]:
    """Fetch changed articles, embed changed chunks, then advance a safe watermark."""
    if not isinstance(force_full_scan, bool):
        raise ValueError("force_full_scan must be a boolean.")
    with _LOCK:
        connection = _open_index()
        try:
            watermark: datetime | None = None
            previous = _state_get(connection, "last_sync")
            updated_since = ""
            if previous and not force_full_scan:
                updated_since = (
                    _parse_aware_datetime(previous) - timedelta(minutes=10)
                ).isoformat()

            cursor = ""
            stats = {
                "articles_inserted": 0,
                "articles_updated": 0,
                "articles_unchanged": 0,
                "articles_deleted": 0,
                "chunks_indexed": 0,
                "vectors_indexed": 0,
            }
            model_reembedded = 0
            model_fingerprint_checked = False
            if force_full_scan:
                connection.execute(
                    "CREATE TEMP TABLE vih_sync_seen (article_id TEXT PRIMARY KEY)"
                )
            while True:
                params: dict[str, Any] = {"limit": EXPORT_PAGE_SIZE}
                if cursor:
                    params["after"] = cursor
                if updated_since:
                    params["updated_since"] = updated_since
                page = api_client.request(EXPORT_ENDPOINT, params=params)
                if not isinstance(page, dict) or not isinstance(page.get("results"), list):
                    raise VihSemanticError("TAPRepo returned an unexpected VIH export page.")
                if watermark is None:
                    exported_at = page.get("exported_at")
                    if not isinstance(exported_at, str):
                        raise VihSemanticError("TAPRepo returned no server export timestamp.")
                    watermark = _parse_aware_datetime(exported_at)
                records = page["results"]
                changed: list[tuple[dict[str, Any], list[dict[str, Any]], str]] = []
                for raw_record in records:
                    record, chunks = _validate_article(raw_record)
                    archive_version(record)
                    if force_full_scan:
                        connection.execute(
                            "INSERT OR IGNORE INTO vih_sync_seen(article_id) VALUES(?)",
                            (record["article_id"],),
                        )
                    existing = connection.execute(
                        "SELECT record_sha256, chunker_version FROM vih_index_articles WHERE article_id=?",
                        (record["article_id"],),
                    ).fetchone()
                    if (
                        existing is not None
                        and existing["record_sha256"] == record["record_sha256"]
                        and existing["chunker_version"] == record["chunker_version"]
                    ):
                        stats["articles_unchanged"] += 1
                        continue
                    action = "articles_updated" if existing is not None else "articles_inserted"
                    changed.append((record, chunks, action))
                if force_full_scan:
                    connection.commit()

                windowed_changes = []
                for record, chunks, action in changed:
                    embedding_title = _embedding_title(record["title"])
                    windows = [
                        window
                        for chunk in chunks
                        for window in _semantic_windows(embedding_title, chunk)
                    ]
                    if not windows:
                        raise VihSemanticError("A changed VIH article produced no semantic windows.")
                    windowed_changes.append(
                        (record, chunks, action, embedding_title, windows)
                    )
                all_texts = [
                    _passage(embedding_title, window["text"])
                    for _record, _chunks, _action, embedding_title, windows in windowed_changes
                    for window in windows
                ]
                if all_texts and not model_fingerprint_checked:
                    model_reembedded = _ensure_model_fingerprint(connection)
                    model_fingerprint_checked = True
                vectors = _embed_texts(all_texts) if all_texts else []
                vector_offset = 0
                for record, chunks, action, _title, windows in windowed_changes:
                    next_offset = vector_offset + len(windows)
                    article_vectors = vectors[vector_offset:next_offset]
                    if len(article_vectors) != len(windows):
                        raise VihSemanticError("The embedding model returned an incomplete vector batch.")
                    _replace_article(connection, record, windows, article_vectors)
                    stats[action] += 1
                    stats["chunks_indexed"] += len(chunks)
                    stats["vectors_indexed"] += len(windows)
                    vector_offset = next_offset

                next_cursor = page.get("next_cursor")
                if next_cursor is None:
                    break
                if (
                    not isinstance(next_cursor, str)
                    or not records
                    or next_cursor != records[-1].get("article_id")
                    or next_cursor == cursor
                ):
                    raise VihSemanticError("TAPRepo returned an invalid VIH export cursor.")
                cursor = next_cursor

            if watermark is None:
                raise VihSemanticError("TAPRepo returned no VIH export pages.")
            with connection:
                if force_full_scan:
                    deleted = connection.execute(
                        "DELETE FROM vih_index_articles "
                        "WHERE article_id NOT IN (SELECT article_id FROM vih_sync_seen)"
                    )
                    stats["articles_deleted"] = max(0, deleted.rowcount)
                _state_set(connection, "last_sync", watermark.isoformat())
                _state_set(connection, "schema_version", INDEX_SCHEMA_VERSION)
            status = _status_from_connection(connection)
            return {
                "ok": True,
                "model": MODEL_NAME,
                **stats,
                "vectors_reembedded_for_model_update": model_reembedded,
                "indexed_articles": status["articles"],
                "indexed_chunks": status["chunks"],
                "indexed_vectors": status["vectors"],
                "last_sync": status["last_sync"],
            }
        finally:
            connection.close()


def _status_from_connection(connection: sqlite3.Connection) -> dict[str, Any]:
    article_count = connection.execute(
        "SELECT COUNT(*) AS count FROM vih_index_articles"
    ).fetchone()["count"]
    vector_count = connection.execute(
        "SELECT COUNT(*) AS count FROM vih_index_chunks"
    ).fetchone()["count"]
    chunk_count = connection.execute(
        "SELECT COUNT(DISTINCT chunk_id) AS count FROM vih_index_chunks"
    ).fetchone()["count"]
    return {
        "ready": vector_count > 0,
        "model": MODEL_NAME,
        "articles": int(article_count),
        "chunks": int(chunk_count),
        "vectors": int(vector_count),
        "last_sync": _state_get(connection, "last_sync") or None,
    }


def index_status() -> dict[str, Any]:
    with _LOCK:
        connection = _open_index()
        try:
            return _status_from_connection(connection)
        finally:
            connection.close()


def _has_semantic_evidence(
    score: float, *, clear_leader: bool, query_terms: set[str], passage: str
) -> bool:
    if score < MIN_SEMANTIC_COSINE:
        return False
    if score >= STRONG_SEMANTIC_COSINE or clear_leader:
        return True
    if score < CORROBORATED_SEMANTIC_COSINE:
        return False
    # Require most terms for compact keyword queries, which often specify several facets.
    min_shared_terms = 3 if len(query_terms) == 4 else 2
    normalized = normalize_search_text(passage).casefold()
    shared = query_terms.intersection(_EVIDENCE_TERM.findall(normalized))
    return len(shared) >= min_shared_terms


def semantic_search(query: str, *, limit: int = 20) -> dict[str, Any]:
    query = query.strip() if isinstance(query, str) else ""
    if not 2 <= len(query) <= MAX_QUERY_CHARACTERS:
        raise ValueError(f"query must contain 2–{MAX_QUERY_CHARACTERS} characters.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100.")

    with _LOCK:
        connection = _open_index()
        try:
            state = _status_from_connection(connection)
            if not state["ready"]:
                raise VihSemanticError(
                    "The local VIH semantic index is empty. Run sync_vih_semantic_index first."
                )
            _ensure_model_fingerprint(connection)
            if _token_count(query) > MAX_EMBED_TOKENS:
                raise ValueError(
                    f"query exceeds the local model's {MAX_EMBED_TOKENS}-token input limit."
                )
            query_vector = _embed_texts([query])[0]
            candidate_count = min(max(limit * 4, 20), 100)
            heap: list[tuple[float, str, str]] = []
            current_chunk_id: str | None = None
            current_best: tuple[float, str] | None = None

            def keep_candidate(chunk_id: str, best: tuple[float, str]) -> None:
                item = (best[0], chunk_id, best[1])
                if len(heap) < candidate_count:
                    heapq.heappush(heap, item)
                elif item > heap[0]:
                    heapq.heapreplace(heap, item)

            cursor = connection.execute(
                """SELECT c.vector_id, c.chunk_id, c.embedding
                   FROM vih_index_chunks AS c
                   ORDER BY c.chunk_id, c.segment_ordinal"""
            )
            while rows := cursor.fetchmany(SCAN_BATCH_SIZE):
                try:
                    packed = b"".join(bytes(row["embedding"]) for row in rows)
                    matrix = _NUMPY.frombuffer(packed, dtype=_NUMPY.dtype("<f4")).reshape(
                        len(rows), EMBEDDING_DIMENSIONS
                    )
                except (TypeError, ValueError):
                    raise VihSemanticError("The local VIH semantic index contains an invalid vector.") from None
                scores = matrix @ query_vector
                for row_index, raw_score in enumerate(scores):
                    row = rows[int(row_index)]
                    score = float(raw_score)
                    if not math.isfinite(score):
                        continue
                    chunk_id = str(row["chunk_id"])
                    vector_id = str(row["vector_id"])
                    if chunk_id != current_chunk_id:
                        if current_chunk_id is not None and current_best is not None:
                            keep_candidate(current_chunk_id, current_best)
                        current_chunk_id = chunk_id
                        current_best = (score, vector_id)
                    elif current_best is None or score > current_best[0]:
                        current_best = (score, vector_id)
            if current_chunk_id is not None and current_best is not None:
                keep_candidate(current_chunk_id, current_best)

            ranked = sorted(heap, key=lambda item: (-item[0], item[1]))
            # Compare the leader against the runner-up even if the latter is below the floor.
            leader_has_clear_margin = len(ranked) == 1 or (
                len(ranked) > 1 and ranked[0][0] - ranked[1][0] >= MIN_WEAK_SEMANTIC_LEAD
            )
            ranked = [item for item in ranked if item[0] >= MIN_SEMANTIC_COSINE]
            if not ranked:
                return {
                    "query": query,
                    "model": MODEL_NAME,
                    "retrieval_mode": "semantic_local",
                    "semantic_available": True,
                    "index_articles": state["articles"],
                    "index_chunks": state["chunks"],
                    "index_vectors": state["vectors"],
                    "index_last_sync": state["last_sync"],
                    "results": [],
                }
            vector_ids = [vector_id for _score, _chunk_id, vector_id in ranked]
            placeholders = ",".join("?" for _ in vector_ids)
            rows_by_vector = {
                row["vector_id"]: row
                for row in connection.execute(
                    f"""SELECT c.vector_id, c.article_id, c.chunk_id,
                               c.chunker_version, c.char_start, c.char_end,
                               c.chunk_text, a.title, a.source, a.published_at, a.url, a.record_sha256
                        FROM vih_index_chunks AS c
                        JOIN vih_index_articles AS a ON a.article_id=c.article_id
                        WHERE c.vector_id IN ({placeholders})""",
                    vector_ids,
                ).fetchall()
            }
            query_terms = set(_EVIDENCE_TERM.findall(normalize_search_text(query).casefold()))
            results = []
            for position, (score, chunk_id, vector_id) in enumerate(ranked):
                row = rows_by_vector.get(vector_id)
                if row is None:
                    raise VihSemanticError("A local VIH citation disappeared during search.")
                if not _has_semantic_evidence(
                    score,
                    clear_leader=position == 0 and leader_has_clear_margin,
                    query_terms=query_terms,
                    passage=f"{row['title']} {row['chunk_text']}",
                ):
                    continue
                results.append(
                    {
                        "article_id": row["article_id"],
                        "record_sha256": row["record_sha256"],
                        "chunk_id": chunk_id,
                        "chunker_version": row["chunker_version"],
                        "citation": f"[{chunk_id}]",
                        "title": row["title"],
                        "source": row["source"],
                        "published_at": row["published_at"],
                        "url": row["url"],
                        "excerpt": row["chunk_text"][:8_000],
                        "char_start": row["char_start"],
                        "char_end": row["char_end"],
                        "semantic_score": score,
                        "semantic_rank": len(results) + 1,
                        "retrieval_source": "semantic_local",
                    }
                )
            return {
                "query": query,
                "model": MODEL_NAME,
                "retrieval_mode": "semantic_local",
                "semantic_available": True,
                "index_articles": state["articles"],
                "index_chunks": state["chunks"],
                "index_vectors": state["vectors"],
                "index_last_sync": state["last_sync"],
                "results": results[:limit],
            }
        finally:
            connection.close()
