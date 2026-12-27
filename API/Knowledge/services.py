import hashlib
import json
from django.db import connection, transaction
from django.db.models import F
from django.db.utils import DatabaseError
from rag_core.normalization import normalize_search_text
from rag_core.retrieval import build_fts5_query, extract_query_terms

from .models import Document, DocumentRevision, MethodologyProposal


MAX_DOCUMENT_BYTES = 256 * 1024
MAX_TITLE_LENGTH = 255
MAX_QUERY_LENGTH = 512
MAX_QUERY_TERMS = 32
MAX_SEARCH_RESULTS = 50
FALLBACK_MAX_DOCUMENTS = 128
FALLBACK_MAX_BYTES = 4 * 1024 * 1024
FTS_TABLE = "taprepo_knowledge_fts"
FTS_META_TABLE = "taprepo_knowledge_fts_meta"
FTS_INDEX_VERSION = 2


class SearchUnavailable(RuntimeError):
    """The bounded lexical fallback cannot safely serve this request."""


def _validate_document(title, content, source_type, source_label):
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > MAX_TITLE_LENGTH:
        raise ValueError(f"title must contain 1–{MAX_TITLE_LENGTH} characters")
    if not isinstance(content, str):
        raise ValueError("content must be UTF-8 text")
    if "\x00" in content:
        raise ValueError("content must not contain NUL characters")
    if len(content.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise ValueError(f"content exceeds the {MAX_DOCUMENT_BYTES}-byte limit")
    if source_type not in Document.SourceType.values:
        raise ValueError("source_type must be 'note' or 'report'")
    if not isinstance(source_label, str) or len(source_label) > 512:
        raise ValueError("source_label must be at most 512 characters")
    return title.strip()


def _fts_table_exists() -> bool:
    if connection.vendor != "sqlite":
        return False
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=%s", [FTS_TABLE])
        return cursor.fetchone() is not None


def _insert_revision(cursor, document, revision):
    cursor.execute(
        f"""INSERT INTO {FTS_TABLE}
            (rowid, workspace_id, document_id, revision_id, title, body)
            VALUES (%s, %s, %s, %s, %s, %s)""",
        [
            revision.pk,
            str(document.workspace_id),
            str(document.pk),
            str(revision.pk),
            normalize_search_text(document.title),
            normalize_search_text(revision.content),
        ],
    )


def _fts_index_version() -> int | None:
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"""SELECT meta.value
                    FROM sqlite_master AS schema
                    LEFT JOIN {FTS_META_TABLE} AS meta ON meta.name=%s
                    WHERE schema.type='table' AND schema.name=%s""",
                ["index_version", FTS_TABLE],
            )
            row = cursor.fetchone()
    except DatabaseError:
        # A missing metadata table identifies the previous, unversioned index.
        return None
    try:
        return int(row[0]) if row is not None and row[0] is not None else None
    except (TypeError, ValueError):
        return None


def ensure_fts_index() -> bool:
    """Initialize an empty index. Populated indexes require maintenance."""
    if _fts_index_version() == FTS_INDEX_VERSION:
        return True
    if DocumentRevision.objects.exists():
        return False
    return _rebuild_fts_schema(force=False)


def _rebuild_fts_schema(*, force: bool) -> bool:
    if connection.vendor != "sqlite":
        return False
    try:
        with transaction.atomic():
            if not force and _fts_index_version() == FTS_INDEX_VERSION:
                return True
            with connection.cursor() as cursor:
                cursor.execute(f"DROP TABLE IF EXISTS {FTS_TABLE}")
                cursor.execute(f"DROP TABLE IF EXISTS {FTS_META_TABLE}")
                cursor.execute(
                    f"""CREATE VIRTUAL TABLE {FTS_TABLE} USING fts5(
                        workspace_id UNINDEXED,
                        document_id UNINDEXED,
                        revision_id UNINDEXED,
                        title,
                        body,
                        tokenize='unicode61'
                    )"""
                )
                current_revisions = (
                    DocumentRevision.objects.filter(number=F("document__current_revision"))
                    .select_related("document")
                    .order_by("pk")
                )
                for revision in current_revisions.iterator(chunk_size=100):
                    _insert_revision(cursor, revision.document, revision)
                cursor.execute(
                    f"""CREATE TABLE {FTS_META_TABLE} (
                        name TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    )"""
                )
                cursor.execute(
                    f"INSERT INTO {FTS_META_TABLE} (name, value) VALUES (%s, %s)",
                    ["index_version", str(FTS_INDEX_VERSION)],
                )
        return True
    except DatabaseError:
        return False


def _sync_document_index(
    document: Document,
    revision: DocumentRevision | None,
    *,
    index_ready: bool | None = None,
    replace_existing: bool = True,
) -> None:
    if index_ready is None:
        index_ready = ensure_fts_index()
    if not index_ready:
        return
    with connection.cursor() as cursor:
        if replace_existing:
            cursor.execute(
                f"DELETE FROM {FTS_TABLE} WHERE document_id=%s",
                [str(document.pk)],
            )
        if revision is not None:
            _insert_revision(cursor, document, revision)


def _create_document_in_transaction(
    *,
    workspace,
    title: str,
    content: str,
    source_type: str = Document.SourceType.NOTE,
    source_label: str = "",
    index_ready: bool | None = None,
) -> Document:
    """Create a document inside the caller's existing transaction."""
    if not connection.in_atomic_block:
        raise RuntimeError("_create_document_in_transaction requires an active transaction")
    title = _validate_document(title, content, source_type, source_label)
    if index_ready is None:
        index_ready = ensure_fts_index()
    document = Document.objects.create(
        workspace=workspace,
        title=title,
        source_type=source_type,
        source_label=source_label,
        current_revision=1,
    )
    revision = DocumentRevision.objects.create(
        document=document,
        number=1,
        content=content,
        content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
    )
    _sync_document_index(
        document,
        revision,
        index_ready=index_ready,
        replace_existing=False,
    )
    return document


@transaction.atomic
def create_document(
    *,
    workspace,
    title: str,
    content: str,
    source_type: str = Document.SourceType.NOTE,
    source_label: str = "",
) -> Document:
    return _create_document_in_transaction(
        workspace=workspace,
        title=title,
        content=content,
        source_type=source_type,
        source_label=source_label,
    )


@transaction.atomic
def update_document(
    document: Document,
    *,
    title: str | None = None,
    content: str | None = None,
    source_type: str | None = None,
    source_label: str | None = None,
) -> DocumentRevision:
    document = Document.objects.select_for_update().get(pk=document.pk, workspace_id=document.workspace_id)
    current = document.revisions.get(number=document.current_revision)
    next_title = document.title if title is None else title
    next_content = current.content if content is None else content
    next_source_type = document.source_type if source_type is None else source_type
    next_source_label = document.source_label if source_label is None else source_label
    next_title = _validate_document(next_title, next_content, next_source_type, next_source_label)

    content_hash = hashlib.sha256(next_content.encode("utf-8")).hexdigest()
    if content_hash != current.content_sha256:
        revision = DocumentRevision.objects.create(
            document=document,
            number=document.current_revision + 1,
            content=next_content,
            content_sha256=content_hash,
            parser_version=current.parser_version,
        )
        document.current_revision = revision.number
    else:
        revision = current

    document.title = next_title
    document.source_type = next_source_type
    document.source_label = next_source_label
    document.save(update_fields=["title", "source_type", "source_label", "current_revision", "updated_at"])
    _sync_document_index(document, revision)
    return revision


@transaction.atomic
def delete_document(document: Document) -> None:
    document = Document.objects.select_for_update().get(pk=document.pk, workspace_id=document.workspace_id)
    if _fts_table_exists():
        with connection.cursor() as cursor:
            cursor.execute(f"DELETE FROM {FTS_TABLE} WHERE document_id=%s", [str(document.pk)])
    document.delete()


@transaction.atomic
def publish_accepted_methodology_proposal(proposal: MethodologyProposal) -> Document:
    """Publish an approved change as versioned, searchable workspace knowledge."""
    original_proposal = proposal
    proposal = MethodologyProposal.objects.select_for_update().get(pk=proposal.pk)
    if proposal.status != MethodologyProposal.Status.ACCEPTED:
        raise ValueError("Only accepted methodology proposals can be published.")
    if proposal.accepted_document_id:
        original_proposal.accepted_document_id = proposal.accepted_document_id
        return proposal.accepted_document

    references = []
    for citation in proposal.citations:
        reference = {
            "article_id": citation.get("article_id", ""),
            "chunk_id": citation.get("chunk_id", ""),
            "citation": citation.get("citation", ""),
        }
        references.append(json.dumps(reference, ensure_ascii=False, sort_keys=True))
    content = (
        f"Methodology key: {proposal.methodology_key}\n"
        f"Change type: {proposal.get_change_type_display()}\n"
        f"Change summary:\n{proposal.change_summary}\n\n"
        f"Rationale:\n{proposal.rationale}\n\n"
        f"Proposed checks:\n{proposal.proposed_checks}\n\n"
        f"Affected technologies: {', '.join(proposal.affected_technologies) or 'Unspecified'}\n"
        f"Reviewer confidence: {proposal.confidence}\n"
        "Evidence pointers (retrieve the untrusted source text from VIH before relying on it):\n"
        + "\n".join(f"- {reference}" for reference in references)
    )
    document = _create_document_in_transaction(
        workspace=proposal.workspace,
        title=f"Methodology: {proposal.methodology_key} — {proposal.title}"[:MAX_TITLE_LENGTH],
        content=content,
        source_type=Document.SourceType.NOTE,
        source_label=f"approved-methodology:proposal-{proposal.pk}",
    )
    proposal.accepted_document = document
    proposal.save(update_fields=("accepted_document", "updated_at"))
    original_proposal.accepted_document = document
    original_proposal.accepted_document_id = document.pk
    return document


def _fts_query(query: str) -> str:
    return build_fts5_query(
        query, max_characters=MAX_QUERY_LENGTH, max_terms=MAX_QUERY_TERMS
    )


def _source_offset(text: str, normalized_offset: int) -> int:
    """Map a normalized-text position back to its original character offset."""
    low, high = 0, len(text)
    while low < high:
        middle = (low + high) // 2
        prefix_length = len(normalize_search_text(text[:middle]).casefold())
        if prefix_length <= normalized_offset:
            low = middle + 1
        else:
            high = middle
    return max(0, low - 1)


def _document_context_sql(*, engagement=None, target=None, source_label_prefix=None):
    clauses = []
    params = []
    if engagement is not None:
        clauses.append("AND (d.engagement_id IS NULL OR d.engagement_id=%s)")
        params.append(engagement.pk)
    else:
        clauses.append("AND d.engagement_id IS NULL")
    if target is not None:
        clauses.append("AND (d.target_id IS NULL OR d.target_id=%s)")
        params.append(target.pk)
    elif engagement is None:
        clauses.append("AND d.target_id IS NULL")
    if source_label_prefix is not None:
        clauses.append("AND d.source_label LIKE %s")
        params.append(f"{source_label_prefix}%")
    return " ".join(clauses), params


@transaction.atomic
def _bounded_fallback(
    workspace,
    terms: list[str],
    limit: int,
    *,
    engagement=None,
    target=None,
    source_label_prefix=None,
) -> list[dict]:
    context_sql, context_params = _document_context_sql(
        engagement=engagement, target=target, source_label_prefix=source_label_prefix
    )
    with connection.cursor() as cursor:
        cursor.execute(
            """SELECT COUNT(*), COALESCE(SUM(LENGTH(CAST(r.content AS BLOB))), 0)
               FROM taprepo_document AS d
               JOIN taprepo_document_revision AS r
                 ON r.document_id=d.id AND r.number=d.current_revision
               WHERE d.workspace_id=%s """ + context_sql,
            [workspace.pk, *context_params],
        )
        document_count, total_bytes = cursor.fetchone()
        if document_count > FALLBACK_MAX_DOCUMENTS:
            raise SearchUnavailable("FTS5 is unavailable and this workspace exceeds the bounded text-search limit.")
        if total_bytes > FALLBACK_MAX_BYTES:
            raise SearchUnavailable("FTS5 is unavailable and the workspace text exceeds the bounded fallback budget.")

        cursor.execute(
            """SELECT d.id, d.title, d.source_type, d.source_label,
                      d.engagement_id, d.target_id, d.finding_id,
                      r.id, r.number, r.content
               FROM taprepo_document AS d
               JOIN taprepo_document_revision AS r
                 ON r.document_id=d.id AND r.number=d.current_revision
               WHERE d.workspace_id=%s
               """ + context_sql + """
               ORDER BY d.id
               LIMIT %s""",
            [workspace.pk, *context_params, FALLBACK_MAX_DOCUMENTS + 1],
        )
        rows = []
        while batch := cursor.fetchmany(16):
            rows.extend(batch)
    if len(rows) > FALLBACK_MAX_DOCUMENTS:
        raise SearchUnavailable("FTS5 is unavailable and this workspace exceeds the bounded text-search limit.")

    matches = []
    normalized_terms = [term.casefold() for term in terms]
    for (
        document_id,
        title,
        source_type,
        source_label,
        engagement_id,
        target_id,
        finding_id,
        revision_id,
        number,
        content,
    ) in rows:
        normalized_title = normalize_search_text(title).casefold()
        normalized_content = normalize_search_text(content).casefold()
        searchable = f"{normalized_title}\n{normalized_content}"
        if not all(term in searchable for term in normalized_terms):
            continue
        occurrences = sum(searchable.count(term) for term in normalized_terms)
        body_positions = [normalized_content.find(term) for term in normalized_terms]
        body_positions = [position for position in body_positions if position >= 0]
        if body_positions:
            source_position = _source_offset(content, min(body_positions))
            excerpt = content[max(0, source_position - 100): source_position + 240]
        else:
            title_positions = [normalized_title.find(term) for term in normalized_terms]
            title_positions = [position for position in title_positions if position >= 0]
            source_position = _source_offset(title, min(title_positions)) if title_positions else 0
            excerpt = title[max(0, source_position - 60): source_position + 180]
        matches.append({
            "document_id": document_id,
            "revision_id": revision_id,
            "revision": number,
            "title": title,
            "source_type": source_type,
            "source_label": source_label,
            "engagement_id": engagement_id,
            "target_id": target_id,
            "finding_id": finding_id,
            "excerpt": excerpt,
            "rank": 0,
            "score_type": "bounded_text_fallback",
            "score": occurrences,
        })
    matches.sort(key=lambda result: (-result["score"], result["document_id"]))
    for rank, result in enumerate(matches[:limit], 1):
        result["rank"] = rank
    return matches[:limit]


def search_documents(
    workspace,
    query: str,
    *,
    limit: int = 5,
    engagement=None,
    target=None,
    source_label_prefix=None,
) -> list[dict]:
    if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_LENGTH:
        raise ValueError(f"query must contain 1–{MAX_QUERY_LENGTH} characters")
    if not 1 <= limit <= MAX_SEARCH_RESULTS:
        raise ValueError(f"limit must be between 1 and {MAX_SEARCH_RESULTS}")
    match_query = _fts_query(query)
    terms = extract_query_terms(
        query, max_characters=MAX_QUERY_LENGTH, max_terms=MAX_QUERY_TERMS
    )
    context_sql, context_params = _document_context_sql(
        engagement=engagement, target=target, source_label_prefix=source_label_prefix
    )
    if not ensure_fts_index():
        if connection.vendor == "sqlite" and _fts_table_exists() and _fts_index_version() != FTS_INDEX_VERSION:
            raise SearchUnavailable("Knowledge index needs maintenance. Run rebuild_knowledge_fts.")
        return _bounded_fallback(
            workspace,
            terms,
            limit,
            engagement=engagement,
            target=target,
            source_label_prefix=source_label_prefix,
        )

    with connection.cursor() as cursor:
        cursor.execute(
            f"""SELECT d.id, r.id, r.number, d.title, d.source_type, d.source_label,
                      d.engagement_id, d.target_id, d.finding_id,
                      snippet({FTS_TABLE}, -1, '‹', '›', ' … ', 22),
                      bm25({FTS_TABLE})
               FROM {FTS_TABLE}
               JOIN taprepo_document_revision AS r
                 ON r.id=CAST({FTS_TABLE}.revision_id AS INTEGER)
               JOIN taprepo_document AS d ON d.id=r.document_id
               WHERE {FTS_TABLE} MATCH %s
                 AND CAST({FTS_TABLE}.workspace_id AS INTEGER)=%s
                 AND d.workspace_id=%s
                 AND d.current_revision=r.number
                 {context_sql}
               ORDER BY bm25({FTS_TABLE}) ASC, d.id ASC, r.id ASC
               LIMIT %s""",
            [match_query, workspace.pk, workspace.pk, *context_params, limit],
        )
        rows = cursor.fetchall()
    return [
        {
            "document_id": row[0],
            "revision_id": row[1],
            "revision": row[2],
            "title": row[3],
            "source_type": row[4],
            "source_label": row[5],
            "engagement_id": row[6],
            "target_id": row[7],
            "finding_id": row[8],
            "excerpt": row[9],
            "rank": rank,
            "score_type": "bm25",
            "score": float(row[10]),
        }
        for rank, row in enumerate(rows, 1)
    ]


@transaction.atomic
@transaction.atomic
def rebuild_lexical_index(workspace=None) -> dict:
    if _fts_index_version() != FTS_INDEX_VERSION and _rebuild_fts_schema(force=True):
        return {"available": True, "indexed": Document.objects.count()}
    if not ensure_fts_index():
        return {"available": False, "indexed": 0}
    with connection.cursor() as cursor:
        if workspace is None:
            cursor.execute(f"DELETE FROM {FTS_TABLE}")
        else:
            cursor.execute(
                f"DELETE FROM {FTS_TABLE} WHERE CAST(workspace_id AS INTEGER)=%s",
                [workspace.pk],
            )

        revisions = (
            DocumentRevision.objects.filter(number=F("document__current_revision"))
            .select_related("document")
            .order_by("pk")
        )
        if workspace is not None:
            revisions = revisions.filter(document__workspace=workspace)
        count = 0
        for revision in revisions.iterator(chunk_size=100):
            _insert_revision(cursor, revision.document, revision)
            count += 1
    return {"available": True, "indexed": count}
