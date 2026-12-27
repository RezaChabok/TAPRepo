"""Authenticated VIH ingestion and FTS5 retrieval in TAPRepo's own database."""

from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urlsplit, urlunsplit

from django.db import DatabaseError, connection, transaction
from rag_core.chunking import WHITESPACE_CHUNKER_VERSION, chunk_text
from rag_core.normalization import normalize_search_text
from rag_core.retrieval import build_fts5_query

from .models import VihArticle, VihArticleChunk, VihArticleEvent, VihArticleRevision


MAX_ARTICLE_BYTES = 256 * 1024
MAX_INGEST_ITEMS = 4
MAX_INGEST_BYTES = 1024 * 1024
MAX_ARTICLE_WORDS = 100_000
MAX_WORD_CHARACTERS = 16_384
MAX_CHUNKS_PER_ARTICLE = 512
MAX_SEARCH_RESULTS = 20
MAX_SEARCH_QUERY_CHARACTERS = 512
MAX_SEARCH_TERMS = 40
MAX_CITATIONS = 10
MAX_EXCERPT_CHARACTERS = 8_000
FTS_TABLE = "taprepo_vih_fts"
FTS_META_TABLE = "taprepo_vih_fts_meta"
FTS_INDEX_VERSION = 1
ARTICLE_ID_PATTERN = re.compile(r"[A-Za-z0-9._:-]{1,128}")


class VihRAGStoreError(RuntimeError):
    """The central VIH corpus is configured but cannot be searched safely."""


def canonicalize_article_url(value: str) -> str:
    try:
        parts = urlsplit(value)
        scheme = parts.scheme.lower()
        hostname = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise ValueError("url must be a valid HTTP(S) URL") from exc
    if scheme not in {"http", "https"} or not hostname or parts.username is not None or parts.password is not None:
        raise ValueError("url must be an HTTP(S) URL without embedded credentials")
    try:
        host = hostname.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise ValueError("url hostname is invalid") from exc
    if not host:
        raise ValueError("url hostname is invalid")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    default_port = 80 if scheme == "http" else 443
    netloc = host if port in (None, default_port) else f"{host}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def _validate_article(record: dict) -> dict:
    required = {"article_id", "title", "source", "url", "text"}
    optional = {"published_at"}
    if not isinstance(record, dict) or not required.issubset(record) or not set(record).issubset(required | optional):
        raise ValueError("article must contain article_id, title, source, url, text, and optional published_at")

    article_id = record["article_id"]
    if not isinstance(article_id, str) or not ARTICLE_ID_PATTERN.fullmatch(article_id.strip()):
        raise ValueError("article_id must use 1–128 ASCII letters, digits, dot, underscore, colon, or hyphen")

    title = record["title"]
    source = record["source"]
    text = record["text"]
    if not isinstance(title, str) or not title.strip() or len(title) > 500 or "\x00" in title:
        raise ValueError("title must contain 1–500 characters")
    if not isinstance(source, str) or not source.strip() or len(source) > 200 or any(c in source for c in "\r\n\t"):
        raise ValueError("source must contain 1–200 single-line characters")
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        raise ValueError("text must be non-empty UTF-8 text without NUL characters")
    try:
        encoded_text = text.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise ValueError("text must be valid UTF-8") from exc
    if len(encoded_text) > MAX_ARTICLE_BYTES:
        raise ValueError(f"text exceeds the {MAX_ARTICLE_BYTES}-byte limit")

    published_at = record.get("published_at", "")
    if published_at is None:
        published_at = ""
    if (
        not isinstance(published_at, str)
        or len(published_at) > 64
        or any(not character.isprintable() and character not in "\t" for character in published_at)
    ):
        raise ValueError("published_at must be at most 64 printable characters")

    return {
        "article_id": article_id.strip(),
        "title": title.strip(),
        "source": source.strip(),
        "url": canonicalize_article_url(record["url"] if isinstance(record["url"], str) else ""),
        "published_at": published_at.strip(),
        "text": text,
    }


def _prepare_article(record: dict) -> dict:
    article = _validate_article(record)
    try:
        chunks = chunk_text(
            article["text"],
            target_words=400,
            overlap_words=60,
            max_chunks=MAX_CHUNKS_PER_ARTICLE,
            max_words=MAX_ARTICLE_WORDS,
            max_word_characters=MAX_WORD_CHARACTERS,
        )
    except ValueError as exc:
        raise ValueError("article text could not be chunked within the configured limits") from exc
    payload = json.dumps(article, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {
        "article": article,
        "record_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
        "chunks": chunks,
    }


def _index_version() -> int | None:
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT value FROM {FTS_META_TABLE} WHERE name = %s",
                ["index_version"],
            )
            row = cursor.fetchone()
    except DatabaseError:
        return None
    try:
        return int(row[0]) if row is not None else None
    except (TypeError, ValueError):
        return None


def _fts_values(chunk: VihArticleChunk) -> tuple:
    article = chunk.article
    return (
        chunk.pk,
        article.article_id,
        chunk.chunk_id,
        normalize_search_text(article.title),
        normalize_search_text(article.source),
        normalize_search_text(article.published_at),
        normalize_search_text(chunk.chunk_text),
    )


def _insert_fts(cursor, chunk: VihArticleChunk) -> None:
    cursor.execute(
        f"""INSERT INTO {FTS_TABLE}
            (rowid, article_id, chunk_id, title, source, published_at, body)
            VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        _fts_values(chunk),
    )


def ensure_fts_index() -> None:
    """Initialize an empty corpus and require explicit maintenance otherwise."""
    if _index_version() == FTS_INDEX_VERSION:
        return
    if VihArticleChunk.objects.exists():
        raise VihRAGStoreError("VIH index needs maintenance. Run rebuild_vih_fts.")
    rebuild_fts_index(force=False)


def rebuild_fts_index(*, force: bool = True) -> None:
    """Rebuild the central index in a transaction."""
    if connection.vendor != "sqlite":
        raise VihRAGStoreError("The central VIH FTS5 index requires SQLite.")
    try:
        with transaction.atomic():
            if not force and _index_version() == FTS_INDEX_VERSION:
                return
            with connection.cursor() as cursor:
                cursor.execute(f"DROP TABLE IF EXISTS {FTS_TABLE}")
                cursor.execute(f"DROP TABLE IF EXISTS {FTS_META_TABLE}")
                cursor.execute(
                    f"""CREATE VIRTUAL TABLE {FTS_TABLE} USING fts5(
                        article_id UNINDEXED,
                        chunk_id UNINDEXED,
                        title,
                        source,
                        published_at,
                        body,
                        tokenize='unicode61'
                    )"""
                )
                cursor.execute(
                    f"CREATE TABLE {FTS_META_TABLE} (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
                )
            with connection.cursor() as cursor:
                chunks = VihArticleChunk.objects.select_related("article").order_by("pk")
                for chunk in chunks.iterator(chunk_size=100):
                    _insert_fts(cursor, chunk)
                cursor.execute(
                    f"INSERT INTO {FTS_META_TABLE} (name, value) VALUES (%s, %s)",
                    ["index_version", str(FTS_INDEX_VERSION)],
                )
    except DatabaseError as exc:
        raise VihRAGStoreError("The central VIH FTS5 index is unavailable.") from exc


@transaction.atomic
def ingest_articles(records: list[dict], *, versioned: bool = False) -> dict:
    """Idempotently insert or update a batch, keyed by VIH's stable article_id."""
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_INGEST_ITEMS:
        raise ValueError(f"articles must contain between 1 and {MAX_INGEST_ITEMS} items")
    prepared = [_prepare_article(record) for record in records]
    seen = set()
    total_bytes = 0
    for item in prepared:
        article_id = item["article"]["article_id"]
        if article_id in seen:
            raise ValueError("article_id values must be unique within a batch")
        seen.add(article_id)
        total_bytes += len(item["article"]["text"].encode("utf-8"))
    if total_bytes > MAX_INGEST_BYTES:
        raise ValueError(f"batch text exceeds the {MAX_INGEST_BYTES}-byte limit")

    ensure_fts_index()
    if not versioned and VihArticleEvent.objects.filter(article_id__in=seen).exists():
        raise ValueError("versioned articles require versioned events")
    statuses = {"inserted": 0, "updated": 0, "unchanged": 0}
    for item in prepared:
        values = item["article"]
        article = VihArticle.objects.select_for_update().filter(pk=values["article_id"]).first()
        if (
            article is not None
            and article.record_sha256 == item["record_sha256"]
            and article.chunker_version == WHITESPACE_CHUNKER_VERSION
        ):
            statuses["unchanged"] += 1
            continue

        if article is None:
            article = VihArticle.objects.create(
                article_id=values["article_id"],
                title=values["title"],
                source=values["source"],
                url=values["url"],
                published_at=values["published_at"],
                text=values["text"],
                record_sha256=item["record_sha256"],
                chunker_version=WHITESPACE_CHUNKER_VERSION,
            )
            result_status = "inserted"
        else:
            _archive_current_revision(article)
            _delete_article_index(article.pk)
            article.title = values["title"]
            article.source = values["source"]
            article.url = values["url"]
            article.published_at = values["published_at"]
            article.text = values["text"]
            article.record_sha256 = item["record_sha256"]
            article.chunker_version = WHITESPACE_CHUNKER_VERSION
            article.save(
                update_fields=(
                    "title",
                    "source",
                    "url",
                    "published_at",
                    "text",
                    "record_sha256",
                    "chunker_version",
                    "updated_at",
                )
            )
            article.chunks.all().delete()
            result_status = "updated"

        chunks = [
            VihArticleChunk(
                article=article,
                chunk_id=f"{values['article_id']}#chunk-{chunk.ordinal + 1}",
                chunker_version=WHITESPACE_CHUNKER_VERSION,
                ordinal=chunk.ordinal,
                char_start=chunk.char_start,
                char_end=chunk.char_end,
                chunk_text=chunk.text,
            )
            for chunk in item["chunks"]
        ]
        VihArticleChunk.objects.bulk_create(chunks, batch_size=100)
        with connection.cursor() as cursor:
            for chunk in VihArticleChunk.objects.filter(article=article).select_related("article").order_by("ordinal"):
                _insert_fts(cursor, chunk)
        statuses[result_status] += 1

    return {"received": len(prepared), **statuses}


def _archive_current_revision(article: VihArticle) -> None:
    VihArticleRevision.objects.get_or_create(
        article_id=article.pk,
        record_sha256=article.record_sha256,
        chunker_version=article.chunker_version,
        defaults={"excerpts": {chunk.chunk_id: _result_from_chunk(chunk, article)
                               for chunk in article.chunks.all()}},
    )


def _delete_article_index(article_id: str) -> None:
    with connection.cursor() as cursor:
        cursor.execute(f"DELETE FROM {FTS_TABLE} WHERE article_id = %s", [article_id])


@transaction.atomic
def ingest_events(events: list[dict]) -> list[str]:
    """Accept ordered events from the one authenticated VIH publisher."""
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_INGEST_ITEMS:
        raise ValueError("invalid event batch size")
    results = []
    total_bytes = 0
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("each event must be an object")
        article_id = event.get("article_id")
        sequence = event.get("sequence")
        operation = event.get("operation")
        if (event.get("source") != "vih" or not isinstance(article_id, str)
                or not ARTICLE_ID_PATTERN.fullmatch(article_id)
                or type(sequence) is not int or not 1 <= sequence <= 2**63 - 1
                or operation not in ("upsert", "delete")):
            raise ValueError("invalid VIH event identity")
        article = event.get("article")
        if operation == "upsert":
            article = _validate_article(article)
            if article["article_id"] != article_id:
                raise ValueError("article ID differs from event")
            total_bytes += len(article["text"].encode("utf-8"))
            if total_bytes > MAX_INGEST_BYTES:
                raise ValueError("event batch exceeds text limit")
        elif article is not None:
            raise ValueError("delete events cannot contain an article")
        payload = json.dumps([operation, article], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        receipts = VihArticleEvent.objects.filter(article_id=article_id)
        existing = receipts.filter(sequence=sequence).first()
        if existing:
            if existing.payload_digest != digest:
                raise ValueError("event sequence already has a different payload")
            results.append("applied")
            continue
        if receipts.filter(sequence__gt=sequence).exists():
            results.append("stale")
            continue
        VihArticleEvent.objects.create(
            article_id=article_id, sequence=sequence, operation=operation, payload_digest=digest
        )
        if operation == "upsert":
            ingest_articles([article], versioned=True)
        else:
            current = VihArticle.objects.filter(pk=article_id).first()
            if current is not None:
                ensure_fts_index()
                _archive_current_revision(current)
                _delete_article_index(article_id)
                current.delete()
        results.append("applied")
    return results


def _result_from_row(row: dict) -> dict:
    return {
        "article_id": row["article_id"],
        "chunk_id": row["chunk_id"],
        "chunker_version": row["chunker_version"],
        "citation": f"[{row['chunk_id']}]",
        "record_sha256": row["record_sha256"],
        "title": row["title"],
        "source": row["source"],
        "published_at": row["published_at"],
        "url": row["url"],
        "excerpt": row["chunk_text"][:MAX_EXCERPT_CHARACTERS],
        "char_start": row["char_start"],
        "char_end": row["char_end"],
    }


def search_articles(query: str, *, limit: int = 5) -> list[dict]:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_SEARCH_RESULTS:
        raise ValueError(f"limit must be between 1 and {MAX_SEARCH_RESULTS}")
    try:
        match_query = build_fts5_query(
            query,
            max_characters=MAX_SEARCH_QUERY_CHARACTERS,
            max_terms=MAX_SEARCH_TERMS,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(str(exc)) from exc
    ensure_fts_index()
    chunk_table = connection.ops.quote_name(VihArticleChunk._meta.db_table)
    article_table = connection.ops.quote_name(VihArticle._meta.db_table)
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""WITH matching AS MATERIALIZED (
                    SELECT c.id, c.article_id, c.ordinal, bm25({FTS_TABLE}) AS score
                    FROM {FTS_TABLE}
                    JOIN {chunk_table} AS c ON c.id = {FTS_TABLE}.rowid
                    WHERE {FTS_TABLE} MATCH %s
                    ), ranked AS (
                        SELECT matching.*, ROW_NUMBER() OVER (
                            PARTITION BY article_id ORDER BY score, ordinal
                        ) AS article_rank FROM matching
                    ), selected AS (
                        SELECT id, score FROM ranked WHERE article_rank = 1
                        ORDER BY score, article_id LIMIT %s
                    )
                    SELECT c.chunk_id, a.article_id, c.chunker_version, c.char_start, c.char_end,
                           c.chunk_text, a.title, a.source, a.url, a.published_at, selected.score,
                           a.record_sha256
                    FROM selected
                    JOIN {chunk_table} AS c ON c.id = selected.id
                    JOIN {article_table} AS a ON a.article_id = c.article_id
                    ORDER BY selected.score, a.article_id""",
                [match_query, limit],
            )
            rows = cursor.fetchall()
    except DatabaseError as exc:
        raise VihRAGStoreError("The central VIH FTS5 search failed.") from exc

    results = []
    for row in rows:
        record = {
            "chunk_id": row[0],
            "article_id": row[1],
            "chunker_version": row[2],
            "char_start": row[3],
            "char_end": row[4],
            "chunk_text": row[5],
            "title": row[6] or "",
            "source": row[7] or "",
            "url": row[8] or "",
            "published_at": row[9] or "",
            "score": float(row[10]),
            "record_sha256": row[11],
        }
        results.append({**_result_from_row(record), "score": record["score"]})
    return results


def resolve_citations(references: list[dict]) -> list[dict]:
    if not isinstance(references, list) or not 1 <= len(references) <= MAX_CITATIONS:
        raise ValueError(f"citations must contain between 1 and {MAX_CITATIONS} items")
    normalized = []
    seen = set()
    for reference in references:
        if not isinstance(reference, dict):
            raise ValueError("each citation must contain article_id and chunk_id")
        article_id = reference.get("article_id")
        chunk_id = reference.get("chunk_id")
        if (
            not isinstance(article_id, str)
            or not article_id.strip()
            or len(article_id) > 128
            or not isinstance(chunk_id, str)
            or not chunk_id.strip()
            or len(chunk_id) > 160
        ):
            raise ValueError("each citation must contain valid article_id and chunk_id values")
        digest, chunker = reference.get("record_sha256"), reference.get("chunker_version")
        if digest is not None or chunker is not None:
            if (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
                    or not isinstance(chunker, str) or not 1 <= len(chunker) <= 64):
                raise ValueError("versioned citations require record_sha256 and chunker_version")
        key = (article_id.strip(), chunk_id.strip(), digest, chunker)
        if key in seen:
            raise ValueError("citations must be unique")
        seen.add(key)
        normalized.append(key)

    rows = VihArticleChunk.objects.filter(
        article_id__in={article_id for article_id, _, _, _ in normalized},
        chunk_id__in={chunk_id for _, chunk_id, _, _ in normalized},
    ).select_related("article")
    by_reference = {(chunk.article_id, chunk.chunk_id): chunk for chunk in rows}
    results = []
    for article_id, chunk_id, digest, chunker in normalized:
        chunk = by_reference.get((article_id, chunk_id))
        if digest is not None:
            if chunk is not None and (digest, chunker) == (
                chunk.article.record_sha256, chunk.chunker_version
            ):
                results.append(_result_from_chunk(chunk, chunk.article))
                continue
            revision = VihArticleRevision.objects.filter(
                article_id=article_id, record_sha256=digest, chunker_version=chunker
            ).first()
            if revision and chunk_id in revision.excerpts:
                results.append(revision.excerpts[chunk_id])
                continue
            raise ValueError("the requested citation version is unavailable")
        if chunk is None or VihArticleRevision.objects.filter(article_id=article_id).exists():
            raise ValueError("citation version is unknown; provide record_sha256 and chunker_version")
        results.append(_result_from_chunk(chunk, chunk.article))
    return results


def _result_from_chunk(chunk: VihArticleChunk, article: VihArticle) -> dict:
    return _result_from_row({
        "article_id": article.pk,
        "chunk_id": chunk.chunk_id,
        "chunker_version": chunk.chunker_version,
        "record_sha256": article.record_sha256,
        "char_start": chunk.char_start,
        "char_end": chunk.char_end,
        "chunk_text": chunk.chunk_text,
        "title": article.title,
        "source": article.source,
        "url": article.url,
        "published_at": article.published_at,
    })
