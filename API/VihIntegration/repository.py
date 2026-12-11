"""Access the central VIH corpus with a read-only legacy-store fallback.

The dashboard deliberately does not import VIH's scraper, database bootstrap,
Telegram, or analysis modules. The central article store serves feed and RAG
reads; legacy SQLite/PostgreSQL stores remain read-only development fallbacks.
"""

from __future__ import annotations

from contextlib import closing
from functools import lru_cache
import os
import sqlite3
from pathlib import Path
from urllib.parse import quote, urlsplit

from decouple import config
from django.db import DatabaseError, connection
from django.db.models import Q
from rag_core.retrieval import build_fts5_query
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError


FEED_URL_ENV = "VIH_DATABASE_URL"
FEED_PATH_ENV = "VIH_DB_PATH"
RAG_ENV = "VIH_RAG_DB_PATH"
PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
MAX_CITATIONS = 10


class VihStoreError(Exception):
    """Base error that is safe to show without leaking paths or credentials."""


class VihStoreNotConfigured(VihStoreError):
    pass


class VihStoreUnavailable(VihStoreError):
    pass


class VihInvalidQuery(VihStoreError):
    pass


def _configured_path(variable: str) -> Path:
    raw_path = str(config(variable, default="")).strip()
    if not raw_path:
        raise VihStoreNotConfigured
    return _validated_file_path(raw_path)


def _validated_file_path(raw_path: str) -> Path:
    path = Path(raw_path).expanduser()
    try:
        info = path.lstat()
    except OSError as exc:
        raise VihStoreUnavailable from exc
    if path.is_symlink() or not path.is_file():
        raise VihStoreUnavailable
    if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
        raise VihStoreUnavailable
    return path.resolve(strict=True)


@lru_cache(maxsize=2)
def _feed_engine(raw_url: str, raw_path: str):
    if not raw_url and not raw_path:
        raise VihStoreNotConfigured
    try:
        url = make_url(raw_url) if raw_url else URL.create("sqlite+pysqlite", database=raw_path)
        backend = url.get_backend_name()
        if backend == "sqlite":
            database = url.database or ""
            if database.startswith("file:"):
                database = database.removeprefix("file:").split("?", 1)[0]
            path = _validated_file_path(database)
            readonly_url = URL.create(
                "sqlite+pysqlite",
                database=f"file:{path.as_posix()}",
                query={"mode": "ro", "uri": "true"},
            )
            return create_engine(readonly_url, pool_pre_ping=True)
        if backend == "postgresql":
            return create_engine(
                url,
                connect_args={"options": "-c default_transaction_read_only=on"},
                pool_pre_ping=True,
            )
        raise VihStoreUnavailable
    except VihStoreError:
        raise
    except Exception as exc:
        raise VihStoreUnavailable from exc


def _get_feed_engine():
    raw_url = str(config(FEED_URL_ENV, default="")).strip()
    raw_path = str(config(FEED_PATH_ENV, default="")).strip()
    return _feed_engine(raw_url, raw_path)


def _connect_readonly(variable: str) -> sqlite3.Connection:
    path = _configured_path(variable)
    uri = f"file:{quote(str(path), safe='/')}?mode=ro"
    connection = None
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=2.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA busy_timeout = 2000")
        return connection
    except sqlite3.Error as exc:
        if connection is not None:
            connection.close()
        raise VihStoreUnavailable from exc


def _require_columns(connection: sqlite3.Connection, table: str, required: set[str]) -> None:
    try:
        columns = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error as exc:
        raise VihStoreUnavailable from exc
    if not required.issubset(columns):
        raise VihStoreUnavailable


def _feed_connection():
    connection = None
    try:
        connection = _get_feed_engine().connect()
        connection.execute(text("SELECT id, text FROM tweets LIMIT 0"))
        connection.execute(text("SELECT link, title FROM posts LIMIT 0"))
        return connection
    except VihStoreError:
        if connection is not None:
            connection.close()
        raise
    except SQLAlchemyError as exc:
        if connection is not None:
            connection.close()
        raise VihStoreUnavailable from exc


def _rag_connection() -> sqlite3.Connection:
    connection = _connect_readonly(RAG_ENV)
    try:
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
            )
        }
        if not {"articles", "chunks", "chunks_fts", "schema_meta"}.issubset(tables):
            raise VihStoreUnavailable
        _require_columns(connection, "articles", {"article_id", "title", "source", "url", "published_at"})
        _require_columns(connection, "chunks", {"id", "chunk_id", "article_id", "chunk_text", "char_start", "char_end", "chunker_version", "ordinal"})
    except VihStoreError:
        connection.close()
        raise
    except sqlite3.Error as exc:
        connection.close()
        raise VihStoreUnavailable from exc
    return connection


def _feed_summary() -> dict:
    feed_configured = bool(
        str(config(FEED_URL_ENV, default="")).strip()
        or str(config(FEED_PATH_ENV, default="")).strip()
    )
    if not feed_configured:
        feed = {"configured": False, "available": False}
    else:
        feed = {"configured": True, "available": False}
        try:
            with closing(_feed_connection()) as connection:
                feed["tweets"] = int(connection.execute(text("SELECT COUNT(*) FROM tweets")).scalar_one())
                feed["posts"] = int(connection.execute(text("SELECT COUNT(*) FROM posts")).scalar_one())
            feed["available"] = True
        except (SQLAlchemyError, VihStoreError):
            feed = {"configured": True, "available": False}
    return feed


def _rag_summary() -> dict:
    if not str(config(RAG_ENV, default="")).strip():
        return {"configured": False, "available": False}
    try:
        with closing(_rag_connection()) as connection:
            articles = int(connection.execute("SELECT COUNT(*) FROM articles").fetchone()[0])
            chunks = int(connection.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])
        return {"configured": True, "available": True, "articles": articles, "chunks": chunks}
    except (sqlite3.Error, VihStoreError):
        return {"configured": True, "available": False}


def _central_feed_summary() -> dict | None:
    if not _central_rag_tables_present():
        return None
    from .models import VihArticle

    try:
        return {
            "configured": True,
            "available": True,
            "tweets": VihArticle.objects.filter(source="X/Twitter").count(),
            "posts": VihArticle.objects.filter(source="Medium").count(),
        }
    except DatabaseError:
        return {"configured": True, "available": False}


def get_summary() -> dict:
    """Return feed and RAG counts, never creating or changing either database."""
    central_feed = _central_feed_summary()
    central_rag = _central_rag_summary()
    return {
        "feed": central_feed if central_feed is not None else _feed_summary(),
        "rag": central_rag if central_rag is not None else _rag_summary(),
    }


def _normalize_page(limit: int, offset: int) -> tuple[int, int]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_PAGE_SIZE:
        raise VihInvalidQuery("limit must be between 1 and 100")
    if isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 10_000_000:
        raise VihInvalidQuery("offset must be between 0 and 10000000")
    return limit, offset


def _safe_http_url(value: str | None) -> str:
    if not value:
        return ""
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            return ""
        if parts.username is not None or parts.password is not None:
            return ""
    except ValueError:
        return ""
    return value


def _like_query(query: str) -> tuple[str, str]:
    if not isinstance(query, str) or len(query) > 200:
        raise VihInvalidQuery("q must be at most 200 characters")
    value = query.strip().lower()
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return (" WHERE lower(COALESCE({column}, '')) LIKE :pattern ESCAPE '\\'" if value else "", f"%{escaped}%")


def list_feed(kind: str, *, query: str = "", limit: int = PAGE_SIZE, offset: int = 0) -> dict:
    """Return a bounded central-corpus page or a legacy read-only feed page."""
    limit, offset = _normalize_page(limit, offset)
    _like_query(query)  # Validate the shared query contract before either adapter.
    if _central_rag_tables_present():
        from .models import VihArticle

        if kind == "tweets":
            records = VihArticle.objects.filter(source="X/Twitter")
            if query.strip():
                records = records.filter(text__icontains=query.strip())
        elif kind == "posts":
            records = VihArticle.objects.filter(source="Medium")
            if query.strip():
                records = records.filter(Q(title__icontains=query.strip()) | Q(url__icontains=query.strip()))
        else:
            raise VihInvalidQuery("kind must be tweets or posts")
        try:
            count = records.count()
            page = records.order_by("-created_at", "article_id")[offset : offset + limit]
            if kind == "tweets":
                results = [
                    {
                        "id": record.article_id.removeprefix("x:"),
                        "text": record.text[:20000],
                        "url": record.url,
                    }
                    for record in page
                ]
            else:
                results = [
                    {"url": _safe_http_url(record.url), "title": record.title}
                    for record in page
                ]
        except DatabaseError as exc:
            raise VihStoreUnavailable from exc
        return {
            "count": count,
            "limit": limit,
            "offset": offset,
            "next_offset": offset + limit if offset + limit < count else None,
            "previous_offset": max(0, offset - limit) if offset else None,
            "results": results,
        }

    if kind == "tweets":
        table, value_column = "tweets", "text"
        select = "SELECT id, substr(COALESCE(text, ''), 1, 20000) AS text FROM tweets"
        order = " ORDER BY id DESC"
    elif kind == "posts":
        table, value_column = "posts", "title"
        select = "SELECT link, title FROM posts"
        order = " ORDER BY link DESC"
    else:
        raise VihInvalidQuery("kind must be tweets or posts")
    where, pattern = _like_query(query)
    where_sql = where.format(column=value_column)
    params = {"limit": limit, "offset": offset}
    if query.strip():
        params["pattern"] = pattern
    try:
        with closing(_feed_connection()) as connection:
            count = int(connection.execute(text(f"SELECT COUNT(*) FROM {table}{where_sql}"), params).scalar_one())
            rows = connection.execute(
                text(f"{select}{where_sql}{order} LIMIT :limit OFFSET :offset"),
                params,
            ).fetchall()
    except VihStoreError:
        raise
    except SQLAlchemyError as exc:
        raise VihStoreUnavailable from exc

    if kind == "tweets":
        results = [
            {"id": str(row._mapping["id"]), "text": row._mapping["text"] or "", "url": f"https://x.com/i/status/{row._mapping['id']}"}
            for row in rows
        ]
    else:
        results = [{"url": _safe_http_url(row._mapping["link"]), "title": row._mapping["title"] or ""} for row in rows]
    return {
        "count": count,
        "limit": limit,
        "offset": offset,
        "next_offset": offset + limit if offset + limit < count else None,
        "previous_offset": max(0, offset - limit) if offset else None,
        "results": results,
    }


def _search_external_rag(query: str, *, limit: int = 5) -> list[dict]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise VihInvalidQuery("limit must be between 1 and 20")
    try:
        match_query = build_fts5_query(query, max_characters=512, max_terms=40)
    except (TypeError, ValueError) as exc:
        raise VihInvalidQuery(str(exc)) from exc
    sql = (
        "WITH matching AS ("
        "SELECT c.chunk_id, c.article_id, c.chunker_version, c.ordinal, c.char_start, c.char_end, c.chunk_text, "
        "a.title, a.source, a.url, a.published_at, bm25(chunks_fts) AS score "
        "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
        "JOIN articles a ON a.article_id = c.article_id WHERE chunks_fts MATCH ?), ranked AS ("
        "SELECT matching.*, ROW_NUMBER() OVER (PARTITION BY article_id "
        "ORDER BY score ASC, ordinal ASC) AS article_rank FROM matching) "
        "SELECT chunk_id, article_id, chunker_version, char_start, char_end, chunk_text, title, source, url, "
        "published_at, score FROM ranked WHERE article_rank = 1 ORDER BY score ASC, article_id ASC LIMIT ?"
    )
    try:
        with closing(_rag_connection()) as connection:
            rows = connection.execute(sql, (match_query, limit)).fetchall()
    except VihStoreError:
        raise
    except sqlite3.Error as exc:
        raise VihStoreUnavailable from exc
    return [
        {
            "article_id": row["article_id"],
            "chunk_id": row["chunk_id"],
            "chunker_version": row["chunker_version"],
            "citation": f"[{row['chunk_id']}]",
            "title": row["title"],
            "source": row["source"],
            "published_at": row["published_at"],
            "url": _safe_http_url(row["url"]),
            "excerpt": row["chunk_text"],
            "char_start": row["char_start"],
            "char_end": row["char_end"],
            "score": float(row["score"]),
        }
        for row in rows
    ]


def _resolve_external_rag_citations(references: list[dict]) -> list[dict]:
    """Resolve agent-supplied article/chunk IDs to canonical VIH evidence snapshots."""
    if not isinstance(references, list) or not 1 <= len(references) <= MAX_CITATIONS:
        raise VihInvalidQuery(f"citations must contain between 1 and {MAX_CITATIONS} items")

    normalized = []
    seen = set()
    for reference in references:
        if not isinstance(reference, dict):
            raise VihInvalidQuery("each citation must contain article_id and chunk_id")
        article_id = reference.get("article_id")
        chunk_id = reference.get("chunk_id")
        if (
            not isinstance(article_id, str)
            or not article_id.strip()
            or len(article_id) > 255
            or not isinstance(chunk_id, str)
            or not chunk_id.strip()
            or len(chunk_id) > 255
        ):
            raise VihInvalidQuery("each citation must contain valid article_id and chunk_id values")
        key = (article_id.strip(), chunk_id.strip())
        if key in seen:
            raise VihInvalidQuery("citations must be unique")
        seen.add(key)
        normalized.append(key)

    results = []
    try:
        with closing(_rag_connection()) as connection:
            for article_id, chunk_id in normalized:
                row = connection.execute(
                    "SELECT c.chunk_id, c.article_id, c.chunker_version, c.char_start, c.char_end, "
                    "substr(c.chunk_text, 1, 8000) AS excerpt, a.title, a.source, a.url, a.published_at "
                    "FROM chunks c JOIN articles a ON a.article_id = c.article_id "
                    "WHERE c.article_id = ? AND c.chunk_id = ? LIMIT 1",
                    (article_id, chunk_id),
                ).fetchone()
                if row is None:
                    raise VihInvalidQuery("a citation does not match the current VIH RAG index")
                results.append(
                    {
                        "article_id": row["article_id"],
                        "chunk_id": row["chunk_id"],
                        "chunker_version": row["chunker_version"],
                        "citation": f"[{row['chunk_id']}]",
                        "title": row["title"] or "",
                        "source": row["source"] or "",
                        "published_at": row["published_at"] or "",
                        "url": _safe_http_url(row["url"]),
                        "excerpt": row["excerpt"] or "",
                        "char_start": row["char_start"],
                        "char_end": row["char_end"],
                    }
                )
    except VihStoreError:
        raise
    except sqlite3.Error as exc:
        raise VihStoreUnavailable from exc
    return results


def _central_rag_tables_present() -> bool:
    from .models import VihArticle, VihArticleChunk

    try:
        tables = set(connection.introspection.table_names())
    except DatabaseError:
        return False
    return {VihArticle._meta.db_table, VihArticleChunk._meta.db_table}.issubset(tables)


def _central_rag_summary() -> dict | None:
    if not _central_rag_tables_present():
        return None
    from .models import VihArticle, VihArticleChunk

    try:
        return {
            "configured": True,
            "available": True,
            "articles": VihArticle.objects.count(),
            "chunks": VihArticleChunk.objects.count(),
        }
    except DatabaseError:
        return {"configured": True, "available": False}


def search_rag(query: str, *, limit: int = 5) -> list[dict]:
    """Prefer the central TAPRepo corpus; keep the local read-only adapter for development."""
    if not _central_rag_tables_present():
        return _search_external_rag(query, limit=limit)

    from .ingest import VihRAGStoreError, search_articles

    try:
        return search_articles(query, limit=limit)
    except ValueError as exc:
        raise VihInvalidQuery(str(exc)) from exc
    except VihRAGStoreError as exc:
        raise VihStoreUnavailable from exc


def resolve_rag_citations(references: list[dict]) -> list[dict]:
    """Resolve citations against the active central or legacy VIH index."""
    if not _central_rag_tables_present():
        return _resolve_external_rag_citations(references)

    from .ingest import VihRAGStoreError, resolve_citations

    try:
        return resolve_citations(references)
    except ValueError as exc:
        raise VihInvalidQuery(str(exc)) from exc
    except VihRAGStoreError as exc:
        raise VihStoreUnavailable from exc


def dashboard_feed_count():
    """Return a visible count when configured, otherwise a setup marker."""
    status = _central_feed_summary() or _feed_summary()
    if not status.get("available"):
        return "—"
    return status.get("tweets", 0) + status.get("posts", 0)
