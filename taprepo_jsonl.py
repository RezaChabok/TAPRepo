import hashlib
import json
import os
import stat
import tempfile
from collections import Counter
from pathlib import Path

from django.db import transaction
from django.db.models import F
from rest_framework.exceptions import ValidationError as DRFValidationError

from taprepo_filesystem import secure_output_path

MAX_IMPORT_BYTES = 16 * 1024 * 1024
MAX_IMPORT_RECORDS = 10000
MAX_EXPORT_BYTES = MAX_IMPORT_BYTES
MAX_EXPORT_RECORDS = MAX_IMPORT_RECORDS
MAX_JSONL_LINE_BYTES = 512 * 1024
MAX_RELATIONS_PER_TARGET = 2000


class ImportExportError(ValueError):
    """An invalid, unsafe, or conflicting portable data operation."""


def _workspace_is_usable(workspace):
    if workspace is None or workspace.is_quarantined:
        raise ImportExportError("Select a non-quarantined workspace.")


def _source_data(record):
    return {
        "name": record.name,
        "attack_vector": record.attack_vector,
        "description": record.description,
        "cvss": record.cvss,
        "write_up": record.write_up,
        "report": record.report,
    }


def _json_string_size(value, limit):
    size = 2
    for character in value:
        codepoint = ord(character)
        if character in {'"', "\\", "\b", "\f", "\n", "\r", "\t"}:
            size += 2
        elif codepoint < 0x20:
            size += 6
        else:
            size += len(character.encode("utf-8"))
        if size > limit:
            return limit + 1
    return size


def _json_value_size(value, limit):
    if limit < 0:
        return limit + 1
    if isinstance(value, str):
        return _json_string_size(value, limit)
    if value is None:
        return 4 if limit >= 4 else limit + 1
    if value is True:
        return 4 if limit >= 4 else limit + 1
    if value is False:
        return 5 if limit >= 5 else limit + 1
    if isinstance(value, int):
        size = len(str(value))
        return size if size <= limit else limit + 1
    if isinstance(value, float):
        encoded = json.dumps(value, separators=(",", ":"))
        return len(encoded) if len(encoded) <= limit else limit + 1
    if isinstance(value, (list, tuple)):
        size = 2
        for index, item in enumerate(value):
            remaining = limit - size - (1 if index else 0)
            item_size = _json_value_size(item, remaining)
            if item_size > remaining:
                return limit + 1
            size += item_size + (1 if index else 0)
        return size
    if isinstance(value, dict):
        size = 2
        for index, (key, item) in enumerate(value.items()):
            separator = 1 if index else 0
            remaining = limit - size - separator
            key_size = _json_string_size(str(key), remaining)
            if key_size > remaining:
                return limit + 1
            remaining -= key_size + 1
            item_size = _json_value_size(item, remaining)
            if item_size > remaining:
                return limit + 1
            size += separator + key_size + 1 + item_size
        return size
    return _json_string_size(str(value), limit)


class _JsonlSizeBudget:
    def __init__(self, row):
        self.used = _json_value_size(row, MAX_JSONL_LINE_BYTES - 1) + 1
        if self.used > MAX_JSONL_LINE_BYTES:
            raise ImportExportError(
                "An exported record exceeds the maximum JSONL line size."
            )

    def _reserve(self, size):
        if size > MAX_JSONL_LINE_BYTES - self.used:
            raise ImportExportError(
                "An exported record exceeds the maximum JSONL line size."
            )
        self.used += size

    def add_list(
        self, data, key, values, *, transform=lambda value: value, max_items=None
    ):
        remaining = MAX_JSONL_LINE_BYTES - self.used
        field_size = (1 if data else 0) + _json_string_size(key, remaining) + 1 + 2
        self._reserve(field_size)
        result = []
        data[key] = result
        for value in values:
            if max_items is not None and len(result) >= max_items:
                raise ImportExportError(
                    "Target has too many associated sites for one portable record."
                )
            self.append_value(result, transform(value))
        return result

    def append_value(self, values, value):
        separator = 1 if values else 0
        value_size = _json_value_size(
            value, MAX_JSONL_LINE_BYTES - self.used - separator
        )
        self._reserve(separator + value_size)
        values.append(value)


def _base_record_data(record):
    return {
        "address": record.address,
        "name": record.name,
        "behind_cdn": record.behind_cdn,
    }


def _add_base_associations(data, record, budget):
    associations = (
        (
            "subdomains",
            record.subdomains.order_by("address")
            .values_list("address", flat=True)
            .iterator(chunk_size=100),
        ),
        (
            "ips",
            record.ips.order_by("ip")
            .values_list("ip", flat=True)
            .iterator(chunk_size=100),
        ),
        (
            "cidrs",
            record.cidrs.order_by("ip")
            .values_list("ip", flat=True)
            .iterator(chunk_size=100),
        ),
        (
            "asns",
            record.asns.order_by("ip")
            .values_list("ip", flat=True)
            .iterator(chunk_size=100),
        ),
        (
            "vulnerabilities",
            record.vulnerabilities.order_by("pk").iterator(chunk_size=100),
        ),
    )
    for field_name, values in associations:
        transform = (
            _source_data if field_name == "vulnerabilities" else (lambda value: value)
        )
        budget.add_list(data, field_name, values, transform=transform)


def _jsonl_row(record_type, data):
    return {"schema_version": 1, "record_type": record_type, "data": data}


def _safe_new_output(path: Path) -> Path:
    try:
        path = secure_output_path(path)
    except ValueError as exc:
        raise ImportExportError(
            "Output directory is not safe for private file creation."
        ) from exc
    if path.exists() or path.is_symlink():
        raise ImportExportError(
            f"Refusing to overwrite an existing output file: {path.name}"
        )
    return path


def _write_atomic_jsonl(output_path: Path, rows):
    output_path = _safe_new_output(output_path)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.taprepo-", dir=output_path.parent
    )
    temp_path = Path(temp_name)
    descriptor_is_open = True
    count = 0
    total_bytes = 0
    published = False
    try:
        os.fchmod(descriptor, 0o600)
        file = os.fdopen(descriptor, "wb")
        descriptor_is_open = False
        with file:
            for row in rows:
                if count >= MAX_EXPORT_RECORDS:
                    raise ImportExportError(
                        f"Export exceeds the {MAX_EXPORT_RECORDS}-record limit."
                    )
                remaining_total = MAX_EXPORT_BYTES - total_bytes
                if remaining_total <= 0:
                    raise ImportExportError(
                        f"Export exceeds the {MAX_EXPORT_BYTES}-byte limit."
                    )
                max_json_bytes = min(
                    MAX_JSONL_LINE_BYTES - 1,
                    remaining_total - 1,
                )
                if max_json_bytes < 0:
                    raise ImportExportError(
                        "Export exceeds the configured JSONL byte limits."
                    )
                json_size = _json_value_size(row, max_json_bytes)
                if json_size > max_json_bytes:
                    raise ImportExportError(
                        "An exported record exceeds the JSONL line or file size limit."
                    )
                encoded = (
                    json.dumps(
                        row, ensure_ascii=False, separators=(",", ":"), default=str
                    )
                    + "\n"
                ).encode("utf-8")
                if len(encoded) != json_size + 1:
                    raise ImportExportError(
                        "Export record size could not be verified safely."
                    )
                file.write(encoded)
                total_bytes += len(encoded)
                count += 1
            file.flush()
            os.fsync(file.fileno())
        os.link(temp_path, output_path)
        published = True
        temp_path.unlink()
        return {"output": str(output_path), "records": count, "schema_version": 1}
    except Exception:
        if published:
            output_path.unlink(missing_ok=True)
        raise
    finally:
        if descriptor_is_open:
            os.close(descriptor)
        temp_path.unlink(missing_ok=True)


def export_jsonl(workspace, output_path: Path) -> dict:
    _workspace_is_usable(workspace)
    from Knowledge.models import DocumentRevision
    from Parameter.models import Parameter
    from django.db.models import Q
    from Target.models import EngagementTarget, EvidenceArtifact, Vulnerability
    from Target.models import Site as TargetSite
    from Target.models import Target
    from Workspace.models import Engagement

    has_scoped_documents = DocumentRevision.objects.filter(
        document__workspace=workspace,
        number=F("document__current_revision"),
    ).filter(
        Q(document__engagement__isnull=False)
        | Q(document__target__isnull=False)
        | Q(document__finding__isnull=False)
    ).exists()
    has_extended_findings = Vulnerability.objects.filter(
        target__workspace=workspace
    ).filter(
        Q(engagement__isnull=False)
        | Q(primary_target__isnull=False)
        | ~Q(status=Vulnerability.Status.NEW)
        | ~Q(severity="")
        | Q(confidence__isnull=False)
        | ~Q(remediation="")
    ).exists()
    if (
        Engagement.objects.filter(workspace=workspace).exists()
        or EngagementTarget.objects.filter(engagement__workspace=workspace).exists()
        or EvidenceArtifact.objects.filter(workspace=workspace).exists()
        or has_scoped_documents
        or has_extended_findings
    ):
        raise ImportExportError(
            "JSONL schema v1 cannot preserve engagements, scope links, evidence files, or engagement-scoped findings. "
            "Use `taprepo backup` for a complete local database and artifact backup."
        )

    def rows():
        targets = Target.objects.filter(workspace=workspace).order_by("pk")
        for target in targets.iterator(chunk_size=50):
            site_ids = list(
                target.SubSite.filter(workspace=workspace)
                .order_by("pk")
                .values_list("pk", flat=True)[: MAX_RELATIONS_PER_TARGET + 1]
            )
            if len(site_ids) > MAX_RELATIONS_PER_TARGET:
                raise ImportExportError(
                    "Target has too many associated sites for one portable record."
                )

            data = _base_record_data(target)
            row = _jsonl_row("target", data)
            budget = _JsonlSizeBudget(row)
            _add_base_associations(data, target, budget)
            site_data_list = budget.add_list(data, "sites", ())
            sites = TargetSite.objects.filter(
                workspace=workspace,
                pk__in=site_ids,
            ).order_by("pk")
            for site in sites.iterator(chunk_size=50):
                site_data = _base_record_data(site)
                budget.append_value(site_data_list, site_data)
                _add_base_associations(site_data, site, budget)
            yield row

        parameters = Parameter.objects.filter(workspace=workspace).order_by("pk")
        for parameter in parameters.iterator(chunk_size=100):
            data = {"name": parameter.name}
            row = _jsonl_row("parameter", data)
            budget = _JsonlSizeBudget(row)
            budget.add_list(
                data,
                "sites",
                parameter.site.filter(workspace=workspace)
                .order_by("address")
                .values_list("address", flat=True)
                .iterator(chunk_size=100),
            )
            budget.add_list(
                data,
                "types",
                parameter.type.order_by("name")
                .values_list("name", flat=True)
                .iterator(chunk_size=100),
            )
            yield row

        revisions = (
            DocumentRevision.objects.filter(
                document__workspace=workspace,
                number=F("document__current_revision"),
            )
            .select_related("document")
            .order_by("document_id")
        )
        for revision in revisions.iterator(chunk_size=50):
            document = revision.document
            yield _jsonl_row(
                "document",
                {
                    "title": document.title,
                    "source_type": document.source_type,
                    "source_label": document.source_label,
                    "content": revision.content,
                },
            )

    return _write_atomic_jsonl(output_path, rows())


def _validate_target(data, *, is_site=False):
    from Target.serializers import TargetWriteSerializer

    allowed = {
        "address",
        "name",
        "behind_cdn",
        "subdomains",
        "ips",
        "cidrs",
        "asns",
        "vulnerabilities",
    }
    if not isinstance(data, dict) or set(data) - allowed - (
        {"sites"} if not is_site else set()
    ):
        raise ImportExportError("Target record has an invalid shape.")
    payload = {key: value for key, value in data.items() if key != "sites"}
    serializer = TargetWriteSerializer(data=payload)
    try:
        serializer.is_valid(raise_exception=True)
    except DRFValidationError as exc:
        raise ImportExportError("Target record failed validation.") from exc
    return serializer.validated_data


def _validate_parameter(data):
    from Parameter.serializers import ParameterBatchItemSerializer

    if not isinstance(data, dict) or set(data) != {"name", "sites", "types"}:
        raise ImportExportError("Parameter record has an invalid shape.")
    if not isinstance(data["sites"], list) or not isinstance(data["types"], list):
        raise ImportExportError("Parameter sites and types must be arrays.")
    serializer = ParameterBatchItemSerializer(data={"name": data["name"]})
    try:
        serializer.is_valid(raise_exception=True)
        name = serializer.validated_data["name"]
        for address in data["sites"]:
            if (
                not isinstance(address, str)
                or not address.strip()
                or len(address) > 512
            ):
                raise ImportExportError("Parameter site association is invalid.")
        for type_name in data["types"]:
            if (
                not isinstance(type_name, str)
                or not type_name.strip()
                or len(type_name) > 128
            ):
                raise ImportExportError("Parameter type association is invalid.")
    except DRFValidationError as exc:
        raise ImportExportError("Parameter record failed validation.") from exc
    return {
        "name": name,
        "sites": [value.strip() for value in dict.fromkeys(data["sites"])],
        "types": [value.strip() for value in dict.fromkeys(data["types"])],
    }


def _validate_document(data):
    from Knowledge.models import Document
    from Knowledge.services import MAX_DOCUMENT_BYTES

    if not isinstance(data, dict) or set(data) != {
        "title",
        "source_type",
        "source_label",
        "content",
    }:
        raise ImportExportError("Document record has an invalid shape.")
    title, source_type, source_label, content = (
        data["title"],
        data["source_type"],
        data["source_label"],
        data["content"],
    )
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 255:
        raise ImportExportError("Document title is invalid.")
    if source_type not in Document.SourceType.values:
        raise ImportExportError("Document source type is invalid.")
    if not isinstance(source_label, str) or len(source_label) > 512:
        raise ImportExportError("Document source label is invalid.")
    if not isinstance(content, str) or "\x00" in content:
        raise ImportExportError("Document content must be NUL-free UTF-8 text.")
    if len(content.encode("utf-8")) > MAX_DOCUMENT_BYTES:
        raise ImportExportError("Document content exceeds the import limit.")
    return {
        "title": title.strip(),
        "source_type": source_type,
        "source_label": source_label,
        "content": content,
    }


def _iter_import_records(input_path: Path):
    input_path = input_path.expanduser().absolute()
    if input_path.is_symlink():
        raise ImportExportError(
            "Import input must be an existing regular file, not a symlink."
        )
    try:
        descriptor = os.open(
            input_path,
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0),
        )
    except OSError as exc:
        raise ImportExportError(
            "Import input must be an existing regular file, not a symlink."
        ) from exc
    total_bytes = 0
    count = 0
    with os.fdopen(descriptor, "rb") as file:
        file_stat = os.fstat(file.fileno())
        if not stat.S_ISREG(file_stat.st_mode):
            raise ImportExportError("Import input must be a regular file.")
        if file_stat.st_size > MAX_IMPORT_BYTES:
            raise ImportExportError(
                f"Import file exceeds the {MAX_IMPORT_BYTES}-byte limit."
            )
        line_number = 0
        while True:
            remaining_bytes = MAX_IMPORT_BYTES - total_bytes
            read_limit = min(MAX_JSONL_LINE_BYTES, remaining_bytes)
            raw_line = file.readline(read_limit + 1)
            if not raw_line:
                break
            line_number += 1
            if len(raw_line) > read_limit:
                if remaining_bytes <= MAX_JSONL_LINE_BYTES:
                    raise ImportExportError(
                        "Import file exceeded the bounded read limit."
                    )
                raise ImportExportError(
                    f"Line {line_number} exceeds the JSONL line-size limit."
                )
            total_bytes += len(raw_line)
            if not raw_line.strip():
                continue
            count += 1
            if count > MAX_IMPORT_RECORDS:
                raise ImportExportError(
                    f"Import has more than {MAX_IMPORT_RECORDS} records."
                )
            try:
                row = json.loads(raw_line.decode("utf-8"))
                if not isinstance(row, dict) or set(row) != {
                    "schema_version",
                    "record_type",
                    "data",
                }:
                    raise ValueError
                if type(row["schema_version"]) is not int or row["schema_version"] != 1:
                    raise ValueError
                record_type = row["record_type"]
                if record_type == "target":
                    if not isinstance(row["data"], dict):
                        raise ValueError
                    data = dict(row["data"])
                    sites_present = "sites" in data
                    sites = data.pop("sites", [])
                    if (
                        not isinstance(sites, list)
                        or len(sites) > MAX_RELATIONS_PER_TARGET
                    ):
                        raise ValueError
                    validated = {
                        "target": _validate_target(data),
                        "sites": [
                            _validate_target(site, is_site=True) for site in sites
                        ],
                        "sites_present": sites_present,
                    }
                elif record_type == "parameter":
                    validated = _validate_parameter(row["data"])
                elif record_type == "document":
                    validated = _validate_document(row["data"])
                else:
                    raise ValueError
                yield record_type, validated
            except (
                UnicodeDecodeError,
                json.JSONDecodeError,
                ValueError,
                TypeError,
                DRFValidationError,
            ) as exc:
                raise ImportExportError(
                    f"Invalid JSONL record at line {line_number}."
                ) from exc
    if count == 0:
        raise ImportExportError("Import file contains no records.")


def import_jsonl(
    input_path: Path, workspace, *, dry_run=False, on_conflict="error"
) -> dict:
    _workspace_is_usable(workspace)
    if on_conflict not in {"error", "skip", "replace"}:
        raise ImportExportError("on_conflict must be error, skip, or replace.")
    if dry_run:
        counts = Counter()
        for record_type, _ in _iter_import_records(input_path):
            counts[record_type] += 1
        return {
            "status": "valid",
            "records": sum(counts.values()),
            "by_type": dict(counts),
            "written": False,
        }

    from Knowledge.models import Document
    from Knowledge.services import (
        _create_document_in_transaction,
        ensure_fts_index,
        update_document,
    )
    from Parameter.models import Parameter as ParameterModel
    from Parameter.services import store_parameters
    from Target.models import Target as TargetModel
    from Target.services import save_site, save_target

    imported = Counter()
    skipped_records = 0
    skipped_documents = 0
    record_count = 0
    index_ready = None
    with transaction.atomic():
        for record_type, data in _iter_import_records(input_path):
            record_count += 1
            if record_type == "target":
                target_address = data["target"]["address"]
                existing_target = (
                    TargetModel.objects.select_for_update()
                    .filter(
                        workspace=workspace,
                        address=target_address,
                    )
                    .first()
                )
                if existing_target is not None and on_conflict == "error":
                    raise ImportExportError(
                        "A target with this address already exists."
                    )
                if existing_target is not None and on_conflict == "skip":
                    skipped_records += 1
                    continue

                target_data = dict(data["target"])
                if existing_target is not None:
                    target_data["relationship_mode"] = "replace"
                target, _ = save_target(target_data, workspace=workspace)
                if data["sites_present"] and existing_target is not None:
                    owned_site_ids = list(
                        target.SubSite.filter(workspace=workspace).values_list(
                            "pk", flat=True
                        )
                    )
                    if owned_site_ids:
                        target.SubSite.remove(*owned_site_ids)
                for site_data in data["sites"]:
                    replacement_site_data = {
                        **site_data,
                        "relationship_mode": "replace",
                    }
                    site, _ = save_site(replacement_site_data, workspace=workspace)
                    target.SubSite.add(site)
                imported[record_type] += 1
            elif record_type == "parameter":
                name = data["name"]
                existing_parameter = (
                    ParameterModel.objects.select_for_update()
                    .filter(
                        workspace=workspace,
                        name=name,
                    )
                    .first()
                )
                if existing_parameter is not None and on_conflict == "error":
                    raise ImportExportError(
                        "A parameter with this name already exists."
                    )
                if existing_parameter is not None and on_conflict == "skip":
                    skipped_records += 1
                    continue
                if existing_parameter is not None:
                    owned_site_ids = list(
                        existing_parameter.site.filter(workspace=workspace).values_list(
                            "pk", flat=True
                        )
                    )
                    if owned_site_ids:
                        existing_parameter.site.remove(*owned_site_ids)
                    existing_parameter.type.clear()
                store_parameters([name], workspace=workspace)
                for address in data["sites"]:
                    store_parameters([name], workspace=workspace, site_address=address)
                for type_name in data["types"]:
                    store_parameters([name], workspace=workspace, type_name=type_name)
                imported[record_type] += 1
            else:
                document = (
                    Document.objects.filter(
                        workspace=workspace,
                        title=data["title"],
                        source_type=data["source_type"],
                        source_label=data["source_label"],
                    )
                    .order_by("pk")
                    .first()
                )
                if document is None:
                    if index_ready is None:
                        index_ready = ensure_fts_index()
                    _create_document_in_transaction(
                        workspace=workspace,
                        index_ready=index_ready,
                        **data,
                    )
                    imported[record_type] += 1
                    continue
                current = document.revisions.get(number=document.current_revision)
                incoming_hash = hashlib.sha256(
                    data["content"].encode("utf-8")
                ).hexdigest()
                if current.content_sha256 == incoming_hash:
                    skipped_records += 1
                    skipped_documents += 1
                    continue
                if on_conflict == "skip":
                    skipped_records += 1
                    skipped_documents += 1
                    continue
                if on_conflict == "error":
                    raise ImportExportError(
                        "A document with the same title and source label has different content."
                    )
                update_document(document, content=data["content"])
                imported[record_type] += 1

    return {
        "status": "imported",
        "records": record_count,
        "written_by_type": dict(imported),
        "skipped_records": skipped_records,
        "skipped_documents": skipped_documents,
        "workspace_id": workspace.pk,
    }
