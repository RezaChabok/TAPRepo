#!/usr/bin/env python3
"""Sync bounded private uploads and safely resolve large local-only files.

Files up to 20 MiB are stored in TAPRepo's private artifact storage. Larger files
send metadata only. Local paths are relative to a named root, and the resolver
rejects traversal and symlink escapes from that root.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import mimetypes
import os
import re
import sys
import uuid
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_ASSOCIATION_BATCH = 20
EXCLUDED_PARTS = {
    ".git", ".env", "__pycache__", ".venv", "venv", "node_modules",
    ".cache", ".tox", ".pytest_cache", ".mypy_cache", "site-packages",
}
EXCLUDED_NAMES = {
    ".secrets.env", ".gw_token_live", ".netrc", ".npmrc", ".pypirc",
    "credentials.json", "secrets.json", "service_account.json", "id_rsa",
    "id_ecdsa", "id_ed25519", "id_dsa", "known_hosts",
}
EXCLUDED_NAMES_LOWER = {name.lower() for name in EXCLUDED_NAMES}
SECRET_FILE_SUFFIXES = (".env", ".token", ".secret", ".pem", ".key")
HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")
SECRET_ASSIGNMENT = re.compile(
    r"(?im)(\b(?:password|passwd|secret|client[_-]?secret|access[_-]?token|"
    r"refresh[_-]?token|api[_-]?key|token|authorization|cookie|session(?:id)?|csrf(?:token)?)"
    r"\b[\"']?\s*[:=]\s*[\"']?)([^\s,;\"']+)"
)
BEARER_ASSIGNMENT = re.compile(
    r"(?im)(\bauthorization\b[\"']?\s*[:=]\s*[\"']?)(?:Bearer\s+)?[^\s,;\"']+"
)
PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----.*?-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    re.DOTALL,
)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _base_url() -> str:
    value = os.environ.get("TAPREPO_BASE_URL", "").strip().rstrip("/")
    parsed = urlsplit(value)
    if (
        not value
        or parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise SystemExit("Set TAPREPO_BASE_URL to the trusted TAPRepo server URL.")
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise SystemExit("Use HTTPS for TAPRepo hosts outside localhost.")
    return value


def _request_json(url: str, *, token: str, workspace: str, payload=None, method=None):
    if not os.environ.get("TAPREPO_ACCESS_TOKEN", "").strip():
        token = _access_token(_base_url())
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    if workspace:
        headers["X-TAPRepo-Workspace"] = str(workspace)
    body = None
    method = method or ("POST" if payload is not None else "GET")
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, headers=headers, method=method)
    opener = build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=30) as response:
            data = response.read(1_000_001)
    except HTTPError as exc:
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8"))
            if isinstance(body, dict):
                detail = str(body.get("detail") or body)[:800]
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
        retry_hint = f" (Retry-After: {retry_after} seconds)" if retry_after else ""
        raise RuntimeError(f"TAPRepo returned HTTP {exc.code}{retry_hint}: {detail}") from None
    except URLError as exc:
        raise RuntimeError(f"Could not reach TAPRepo: {exc.reason}") from None
    if len(data) > 1_000_000:
        raise RuntimeError("TAPRepo response exceeded the 1 MB client limit.")
    try:
        return json.loads(data.decode("utf-8")) if data else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("TAPRepo returned a non-JSON response.") from None


def _request_upload(url: str, *, token: str, workspace: str, fields: dict, path: Path, content=None):
    """Upload one bounded file using the private artifact API."""
    if not os.environ.get("TAPREPO_ACCESS_TOKEN", "").strip():
        token = _access_token(_base_url())
    if content is None:
        with path.open("rb") as stream:
            content = stream.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise RuntimeError(f"Refusing to upload an artifact over 20 MiB: {path.name}")
    if not content:
        raise RuntimeError(f"The artifact API does not accept empty files: {path.name}")

    boundary = f"----TAPRepo{uuid.uuid4().hex}"
    chunks = []
    for name, value in fields.items():
        if value is None:
            continue
        chunks.extend((
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n".encode("ascii"),
            str(value).encode("utf-8"),
            b"\r\n",
        ))
    filename = path.name.replace("\\", "_").replace('"', "'").replace("\r", "").replace("\n", "")
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    chunks.extend((
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n".encode("utf-8"),
        f"Content-Type: {content_type}\r\n\r\n".encode("ascii"),
        content,
        b"\r\n",
        f"--{boundary}--\r\n".encode("ascii"),
    ))
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }
    if workspace:
        headers["X-TAPRepo-Workspace"] = str(workspace)
    request = Request(url, data=b"".join(chunks), headers=headers, method="POST")
    opener = build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=120) as response:
            data = response.read(1_000_001)
    except HTTPError as exc:
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8"))
            if isinstance(body, dict):
                detail = str(body.get("detail") or body)[:800]
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
        retry_hint = f" (Retry-After: {retry_after} seconds)" if retry_after else ""
        raise RuntimeError(f"TAPRepo returned HTTP {exc.code}{retry_hint}: {detail}") from None
    except URLError as exc:
        raise RuntimeError(f"Could not reach TAPRepo: {exc.reason}") from None
    if len(data) > 1_000_000:
        raise RuntimeError("TAPRepo response exceeded the 1 MB client limit.")
    try:
        return json.loads(data.decode("utf-8")) if data else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("TAPRepo returned a non-JSON response.") from None


def _access_token(base_url: str) -> str:
    token = os.environ.get("TAPREPO_ACCESS_TOKEN", "").strip()
    if token:
        return token
    try:
        from vih_client import _access_token as cached_access_token
    except ImportError:
        raise SystemExit("Could not load TAPRepo's secure rotating-token helper.") from None

    try:
        return cached_access_token(base_url)
    except SystemExit as exc:
        needs_login = "the cached session needs a fresh login" in str(exc)
        if not needs_login or not sys.stdin.isatty():
            raise

    username = os.environ.get("TAPREPO_USERNAME", "").strip()
    if not username:
        username = input("TAPRepo username: ").strip()
    if not username:
        raise SystemExit("A TAPRepo username is required.")
    password = os.environ.get("TAPREPO_PASSWORD", "")
    if not password:
        password = getpass.getpass("TAPRepo password: ")
    if not password:
        raise SystemExit("A TAPRepo password is required.")

    previous_username = os.environ.get("TAPREPO_USERNAME")
    previous_password = os.environ.get("TAPREPO_PASSWORD")
    os.environ["TAPREPO_USERNAME"] = username
    os.environ["TAPREPO_PASSWORD"] = password
    try:
        return cached_access_token(base_url)
    finally:
        if previous_username is None:
            os.environ.pop("TAPREPO_USERNAME", None)
        else:
            os.environ["TAPREPO_USERNAME"] = previous_username
        if previous_password is None:
            os.environ.pop("TAPREPO_PASSWORD", None)
        else:
            os.environ["TAPREPO_PASSWORD"] = previous_password


def _workspace_id(base_url: str, token: str) -> str:
    configured = os.environ.get("TAPREPO_WORKSPACE_ID", "").strip()
    if configured:
        return configured
    page = _request_json(
        f"{base_url}/api/v1/workspaces/?limit=20&offset=0",
        token=token,
        workspace="",
    )
    rows = page.get("results", []) if isinstance(page, dict) else []
    if len(rows) == 1 and rows[0].get("id") is not None:
        return str(rows[0]["id"])
    if len(rows) > 1:
        raise SystemExit("Set TAPREPO_WORKSPACE_ID because this account has multiple workspaces.")
    raise SystemExit("The authenticated TAPRepo account has no accessible workspace.")


def _paginated_records(endpoint: str, *, token: str, workspace: str, extra_params=None, limit=20):
    offset = 0
    params = dict(extra_params or {})
    while True:
        query = urlencode({"limit": limit, "offset": offset, **params})
        page = _request_json(f"{endpoint}?{query}", token=token, workspace=workspace)
        results = page.get("results", []) if isinstance(page, dict) else []
        yield from results
        if not results or page.get("next") is None:
            break
        offset += len(results)


def _engagement_ids(base_url: str, token: str, workspace: str, projects):
    configured = os.environ.get("TAPREPO_ENGAGEMENT_IDS", "").strip()
    if configured:
        mapping = json.loads(configured)
        if not isinstance(mapping, dict):
            raise SystemExit("TAPREPO_ENGAGEMENT_IDS must be a JSON object.")
        return mapping

    if not projects:
        return {}
    rows = list(
        _paginated_records(
            f"{base_url}/api/v1/engagements/",
            token=token,
            workspace=workspace,
        )
    )
    by_project_key = {}
    by_title = {}
    by_archive_target = {}
    for row in rows:
        engagement_id = row.get("id")
        if engagement_id is None:
            continue
        state = row.get("state") if isinstance(row.get("state"), dict) else {}
        marker = state.get("taprepo_agent") if isinstance(state, dict) else {}
        project_key = marker.get("project_key") if isinstance(marker, dict) else None
        if isinstance(project_key, str) and project_key:
            by_project_key.setdefault(project_key.casefold(), []).append(row)
        title = row.get("title")
        if isinstance(title, str) and title.strip():
            normalized_title = title.strip().casefold()
            by_title.setdefault(normalized_title, []).append(row)
            prefix, separator, target_label = title.strip().partition("—")
            if separator and prefix.strip().casefold() == "pentest archive" and target_label.strip():
                by_archive_target.setdefault(target_label.strip().casefold(), []).append(row)

    mapping = {}
    unmatched = []
    for project in projects:
        matches = (
            by_project_key.get(project.casefold())
            or by_title.get(project.casefold())
            or by_archive_target.get(project.casefold(), [])
        )
        unique = {str(row["id"]): row for row in matches}
        if len(unique) == 1:
            engagement_id = next(iter(unique))
            mapping[project] = engagement_id
            print(f"Matched existing evaluation {engagement_id} to target folder {project}.")
        elif len(unique) > 1:
            print(f"Multiple evaluations match {project}; set TAPREPO_ENGAGEMENT_IDS explicitly.")
        else:
            print(f"No exact evaluation match for {project}; records will attach to the Target only.")
            unmatched.append(project)
    if unmatched and rows:
        print("Available evaluations for explicit mapping (ID | title | project_key):")
        for row in rows[:20]:
            state = row.get("state") if isinstance(row.get("state"), dict) else {}
            marker = state.get("taprepo_agent") if isinstance(state, dict) else {}
            project_key = marker.get("project_key", "") if isinstance(marker, dict) else ""
            print(f"{row.get('id')} | {row.get('title', '')} | {project_key}")
        if len(rows) > 20:
            print(f"Omitted {len(rows) - 20} more evaluations; use the dashboard to inspect the rest.")
    return mapping


def _ensure_engagement_target_link(
    base_url: str,
    token: str,
    workspace: str,
    engagement_id,
    target_id,
    *,
    label: str,
    cache: dict,
):
    key = (str(engagement_id), str(target_id))
    if key in cache:
        return cache[key]

    endpoint = f"{base_url}/api/v1/engagement-targets/"
    links = list(
        _paginated_records(
            endpoint,
            token=token,
            workspace=workspace,
            extra_params={"engagement": engagement_id, "target": target_id},
        )
    )
    if len(links) > 1:
        raise RuntimeError(f"Duplicate evaluation-to-target links found for {label}.")
    if links:
        link = links[0]
    else:
        link = _request_json(
            endpoint,
            token=token,
            workspace=workspace,
            payload={
                "engagement": engagement_id,
                "target": target_id,
                "scope_status": "pending_review",
                "scope_notes": (
                    "Linked from the pentest directory structure. This link does not approve scope; "
                    "a human must review the applicable authorization."
                ),
            },
        )
        print(f"Linked evaluation {engagement_id} to Target {target_id} as pending review ({label}).")

    scope_status = link.get("scope_status") if isinstance(link, dict) else None
    cache[key] = scope_status
    return scope_status


def _ensure_engagement_target_links(
    base_url: str,
    token: str,
    workspace: str,
    projects,
    engagement_ids: dict,
    target_ids: dict,
    *,
    cache: dict | None = None,
):
    cache = cache if cache is not None else {}
    safe_engagement_ids = {}
    for project in projects:
        engagement_id = engagement_ids.get(project)
        target_id = target_ids.get(project)
        if engagement_id is None or target_id is None:
            continue
        scope_status = _ensure_engagement_target_link(
            base_url,
            token,
            workspace,
            engagement_id,
            target_id,
            label=project,
            cache=cache,
        )
        if scope_status in {"pending_review", "in_scope"}:
            safe_engagement_ids[project] = engagement_id
        else:
            print(
                f"Kept evaluation detached for {project}: its target link is "
                f"{scope_status!r}; review scope before attaching assessment records."
            )
    return safe_engagement_ids, cache


def _send_artifact_association_batches(endpoint: str, *, token: str, workspace: str, updates: list[dict]):
    if not updates:
        return 0
    updated = 0
    for offset in range(0, len(updates), MAX_ASSOCIATION_BATCH):
        batch = updates[offset:offset + MAX_ASSOCIATION_BATCH]
        result = _request_json(
            f"{endpoint}bulk-associate/",
            token=token,
            workspace=workspace,
            payload={"items": batch},
            method="POST",
        )
        count = result.get("updated", len(batch)) if isinstance(result, dict) else len(batch)
        updated += int(count)
        print(f"Associated {count} existing artifacts (batch {offset // MAX_ASSOCIATION_BATCH + 1}).")
        errors = result.get("errors", []) if isinstance(result, dict) else []
        if errors:
            print(
                f"Skipped {len(errors)} artifact association(s) that failed server validation in "
                f"batch {offset // MAX_ASSOCIATION_BATCH + 1}; check the returned API details."
            )
    return updated


def _target_ids(base_url: str, token: str, workspace: str, projects):
    configured = os.environ.get("TAPREPO_TARGET_IDS", "{}").strip() or "{}"
    mapping = json.loads(configured)
    if not isinstance(mapping, dict):
        raise SystemExit("TAPREPO_TARGET_IDS must be a JSON object.")
    if not projects:
        return mapping

    targets = _paginated_records(
        f"{base_url}/api/v1/targets/",
        token=token,
        workspace=workspace,
    )
    by_alias = {}
    for row in targets:
        target_id = row.get("id")
        if target_id is None:
            continue
        for value in (row.get("address"), row.get("name")):
            if isinstance(value, str) and value.strip():
                by_alias.setdefault(value.strip().casefold(), set()).add(target_id)
    for project in projects:
        if project in mapping:
            continue
        matches = by_alias.get(project.casefold(), set())
        if len(matches) == 1:
            mapping[project] = next(iter(matches))
        elif len(matches) > 1:
            print(f"Multiple targets match the pentest directory {project}; set TAPREPO_TARGET_IDS explicitly.")
        else:
            print(f"No Target matches the pentest directory {project}; its records will remain unassociated.")
    return mapping


def _artifact_title(relative: str) -> str:
    if len(relative) <= 255:
        return relative
    path_hash = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:12]
    filename = PurePosixPath(relative).name
    prefix_size = max(1, 255 - len(filename) - len(path_hash) - 6)
    return f"{relative[:prefix_size]}…/{filename} [{path_hash}]"


def _project_for(relative: str, root: Path) -> str | None:
    parts = PurePosixPath(relative).parts
    if len(parts) > 1 and parts[0] != "docs":
        return parts[0]
    if not parts or parts[0] == "docs":
        return None
    filename = PurePosixPath(relative).name
    directories = [item.name for item in root.iterdir() if item.is_dir() and not item.is_symlink()]
    for project in sorted(directories, key=len, reverse=True):
        if filename == project or filename.startswith(f"{project}."):
            return project
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _kind_for(relative_path: str) -> str:
    parts = PurePosixPath(relative_path).parts
    if "burp" in parts or "evidence" in parts or "artifacts" in parts:
        return "evidence"
    if "pocs" in parts:
        return "poc"
    if "reports" in parts:
        return "report"
    if "scripts" in parts:
        return "script"
    if "recon" in parts:
        return "recon"
    if PurePosixPath(relative_path).name.lower() in {"scope.md", "engagement.md"}:
        return "scope"
    if PurePosixPath(relative_path).name.lower() == "state.md":
        return "state"
    return "other"


def _selected_path(root: Path, relative_path: str | None) -> Path:
    if not relative_path:
        return root
    candidate = Path(relative_path)
    if candidate.is_absolute() or any(part in {"", ".", ".."} for part in candidate.parts):
        raise SystemExit("--path must be a safe relative path inside --root.")
    unresolved = root / candidate
    cursor = root
    for part in candidate.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise SystemExit("--path cannot traverse symbolic links.")
    try:
        selected = unresolved.resolve(strict=True)
    except OSError:
        raise SystemExit("--path does not exist inside --root.") from None
    if not selected.is_relative_to(root) or not (selected.is_file() or selected.is_dir()):
        raise SystemExit("--path must select a file or directory inside --root.")
    return selected


def _eligible_files(root: Path, selected: Path | None = None):
    selected = selected or root
    candidates = sorted(selected.rglob("*")) if selected.is_dir() else [selected]
    for path in candidates:
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part in EXCLUDED_PARTS for part in relative.parts):
            continue
        lowered_name = path.name.lower()
        if (
            lowered_name in EXCLUDED_NAMES_LOWER
            or lowered_name.startswith((".env.", "id_rsa", "id_ecdsa", "id_ed25519", "id_dsa"))
            or lowered_name.endswith(SECRET_FILE_SUFFIXES)
        ):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size == 0:
            continue
        yield path, relative.as_posix(), size


def _sync(args) -> int:
    root = Path(args.root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise SystemExit("The configured local root is not a directory.")
    selected = _selected_path(root, args.path)
    entries = list(_eligible_files(root, selected))
    upload_entries = [(path, relative, size) for path, relative, size in entries if 0 < size <= MAX_UPLOAD_BYTES]
    local_entries = [(path, relative, size) for path, relative, size in entries if size == 0 or size > MAX_UPLOAD_BYTES]
    upload_bytes = sum(size for _path, _relative, size in upload_entries)
    local_bytes = sum(size for _path, _relative, size in local_entries)
    print(
        f"Found {len(entries)} eligible files under {root}: "
        f"{len(upload_entries)} private uploads ({upload_bytes} bytes), "
        f"{len(local_entries)} local references ({local_bytes} bytes)."
    )
    if args.dry_run:
        for _path, relative, size in entries:
            mode = "LOCAL" if size == 0 or size > MAX_UPLOAD_BYTES else "UPLOAD"
            print(f"{mode:>6} {size:>12} bytes  {relative}")
        return 0

    base_url = _base_url()
    token = _access_token(base_url)
    workspace = _workspace_id(base_url, token)
    projects = sorted({project for _path, relative, _size in entries if (project := _project_for(relative, root))})
    engagement_ids = _engagement_ids(base_url, token, workspace, projects)
    target_ids = _target_ids(base_url, token, workspace, projects)
    engagement_ids, link_cache = _ensure_engagement_target_links(
        base_url,
        token,
        workspace,
        projects,
        engagement_ids,
        target_ids,
    )
    endpoint = f"{base_url}/api/v1/artifacts/"
    existing_uploads = {}
    for row in _paginated_records(
        endpoint,
        token=token,
        workspace=workspace,
        extra_params={"storage_mode": "upload"},
    ):
        key = (
            str(row.get("title") or ""),
            str(row.get("sha256") or ""),
            int(row.get("size_bytes") or 0),
        )
        existing_uploads.setdefault(key, []).append(row)
    existing_local_refs = {}
    for row in _paginated_records(
        endpoint,
        token=token,
        workspace=workspace,
        extra_params={"storage_mode": "local"},
    ):
        key = (str(row.get("local_root") or ""), str(row.get("local_path") or ""))
        existing_local_refs.setdefault(key, []).append(row)
    completed_uploads = 0
    completed_references = 0
    skipped_new = 0
    association_updates = []
    association_only = getattr(args, "association_only", False)
    for path, relative, size in entries:
        project = _project_for(relative, root)
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        title = _artifact_title(relative)
        association = {}
        if project in engagement_ids:
            association["engagement"] = engagement_ids[project]
        if project in target_ids:
            association["target"] = target_ids[project]

        if 0 < size <= MAX_UPLOAD_BYTES:
            with path.open("rb") as stream:
                content = stream.read(MAX_UPLOAD_BYTES + 1)
            if len(content) != size or len(content) > MAX_UPLOAD_BYTES:
                print(f"Skipped file changed during sync: {relative}")
                continue
            digest = hashlib.sha256(content).hexdigest()
            key = (title, digest, size)
            if key in existing_uploads:
                outcome_reported = False
                for existing in existing_uploads[key]:
                    existing_association = dict(association)
                    blocked = False
                    if (
                        project in target_ids
                        and existing.get("engagement") is not None
                        and "engagement" not in existing_association
                    ):
                        scope_status = _ensure_engagement_target_link(
                            base_url,
                            token,
                            workspace,
                            existing["engagement"],
                            target_ids[project],
                            label=relative,
                            cache=link_cache,
                        )
                        if scope_status in {"pending_review", "in_scope"}:
                            existing_association["engagement"] = existing["engagement"]
                        else:
                            blocked = True
                    if blocked:
                        print(f"Kept existing artifact association unchanged: {relative} (evaluation scope is {scope_status!r})")
                        outcome_reported = True
                        continue
                    patch = {}
                    conflict = False
                    for field, value in existing_association.items():
                        current_value = existing.get(field)
                        if current_value is None:
                            if field == "target" and existing.get("engagement") is not None and existing_association.get("engagement") != existing.get("engagement"):
                                conflict = True
                                break
                            patch[field] = value
                        elif str(current_value) != str(value):
                            conflict = True
                            break
                    if conflict:
                        print(f"Kept existing artifact association unchanged: {relative} (review target mapping)")
                        outcome_reported = True
                        continue
                    if patch:
                        if not args.associate_existing:
                            print(f"Already synced: {relative} (existing association unchanged; use --associate-existing to attach its target)")
                            outcome_reported = True
                            continue
                        association_updates.append({"id": existing["id"], **patch})
                        existing.update(patch)
                        outcome_reported = True
                if not outcome_reported:
                    print(f"Already synced: {relative}")
                continue
            if association_only:
                skipped_new += 1
                print(f"Skipped new file during association-only reconciliation: {relative}")
                continue
            fields = {
                "title": title,
                "kind": _kind_for(relative),
                "sensitivity": "restricted",
                "storage_mode": "upload",
                **association,
            }
            result = _request_upload(
                endpoint,
                token=token,
                workspace=workspace,
                fields=fields,
                path=path,
                content=content,
            )
            record_id = result.get("id", "?") if isinstance(result, dict) else "?"
            existing_uploads.setdefault(key, []).append(result if isinstance(result, dict) else {})
            completed_uploads += 1
            print(f"Uploaded private artifact {record_id}: {relative}")
            continue

        before_hash = path.stat()
        digest = _sha256(path)
        after_hash = path.stat()
        if (
            after_hash.st_size != size
            or before_hash.st_size != after_hash.st_size
            or before_hash.st_mtime_ns != after_hash.st_mtime_ns
        ):
            print(f"Skipped file changed during sync: {relative}")
            continue
        payload = {
            "storage_mode": "local",
            "title": title,
            "kind": _kind_for(relative),
            "sensitivity": "restricted",
            "original_filename": path.name,
            "sha256": digest,
            "size_bytes": size,
            "content_type": content_type,
            "local_root": args.root_id,
            "local_path": relative,
            "machine_label": args.machine_label,
            **association,
        }
        reference_key = (args.root_id, relative)
        existing_references = existing_local_refs.get(reference_key, [])
        if len(existing_references) > 1:
            print(f"Skipped ambiguous duplicate local references: {relative}")
            continue
        if existing_references:
            existing = existing_references[0]
            existing_association = dict(association)
            blocked = False
            if (
                project in target_ids
                and existing.get("engagement") is not None
                and "engagement" not in existing_association
            ):
                scope_status = _ensure_engagement_target_link(
                    base_url,
                    token,
                    workspace,
                    existing["engagement"],
                    target_ids[project],
                    label=relative,
                    cache=link_cache,
                )
                if scope_status in {"pending_review", "in_scope"}:
                    existing_association["engagement"] = existing["engagement"]
                else:
                    blocked = True
            if blocked:
                print(f"Kept existing local reference unchanged: {relative} (evaluation scope is {scope_status!r})")
                continue
            patch = {}
            conflict = False
            for field, value in existing_association.items():
                current_value = existing.get(field)
                if current_value is None:
                    if field == "target" and existing.get("engagement") is not None and existing_association.get("engagement") != existing.get("engagement"):
                        conflict = True
                        break
                    patch[field] = value
                elif str(current_value) != str(value):
                    conflict = True
                    break
            if conflict:
                print(f"Kept existing local reference association unchanged: {relative} (review target mapping)")
                continue
            if patch:
                if not args.associate_existing:
                    print(f"Already synced: {relative} (existing association unchanged; use --associate-existing to attach it)")
                    continue
                association_updates.append({"id": existing["id"], **patch})
                existing.update(patch)
            else:
                print(f"Already synced: {relative}")
            continue
        if association_only:
            skipped_new += 1
            print(f"Skipped new local reference during association-only reconciliation: {relative}")
            continue
        result = _request_json(endpoint, token=token, workspace=workspace, payload=payload)
        record_id = result.get("id", "?") if isinstance(result, dict) else "?"
        completed_references += 1
        print(f"Registered local reference {record_id}: {relative}")
    associated = _send_artifact_association_batches(
        endpoint,
        token=token,
        workspace=workspace,
        updates=association_updates,
    )
    print(
        f"Sync complete: {completed_uploads} uploads, {completed_references} local references, "
        f"{associated} existing artifact associations updated, {skipped_new} unsynced files skipped."
    )
    return 0


def resolve_local_artifact(reference, roots, *, expected_machine="", verify_sha256=False) -> Path:
    """Resolve one API artifact object to a file safely inside a configured root."""
    if not isinstance(reference, dict) or reference.get("storage_mode") != "local":
        raise ValueError("The artifact is not a local-only reference.")
    machine = str(reference.get("machine_label") or "")
    if expected_machine and machine != expected_machine:
        raise ValueError("This local reference belongs to a different registered device.")
    root_id = str(reference.get("local_root") or "")
    if root_id not in roots:
        raise ValueError("No local directory is configured for this reference's root ID.")
    root = Path(roots[root_id]).expanduser().resolve(strict=True)
    relative = str(reference.get("local_path") or "").replace("\\", "/")
    parts = relative.split("/")
    if (
        not relative
        or relative.startswith("/")
        or any(part in {"", ".", ".."} for part in parts)
        or any(ord(char) < 32 or ord(char) == 127 for char in relative)
    ):
        raise ValueError("The stored local path is not a safe relative path.")
    path = (root / Path(*parts)).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("The local file is missing or resolves outside its approved root.")
    if path.stat().st_size != int(reference.get("size_bytes", -1)):
        raise ValueError("The local file size differs from the TAPRepo reference.")
    if verify_sha256:
        expected = str(reference.get("sha256") or "").lower()
        if not HEX_SHA256.fullmatch(expected) or _sha256(path) != expected:
            raise ValueError("The local file does not match the SHA-256 recorded in TAPRepo.")
    return path


def _resolve(args) -> int:
    base_url = _base_url()
    token = _access_token(base_url)
    workspace = _workspace_id(base_url, token)
    roots = json.loads(os.environ.get("TAPREPO_LOCAL_ROOTS", "{}"))
    if not isinstance(roots, dict):
        raise SystemExit("TAPREPO_LOCAL_ROOTS must be a JSON object of root IDs to local directories.")
    query = urlencode({"storage_mode": "local"})
    endpoint = f"{base_url}/api/v1/artifacts/{args.artifact_id}/?{query}"
    reference = _request_json(endpoint, token=token, workspace=workspace)
    path = resolve_local_artifact(
        reference,
        roots,
        expected_machine=os.environ.get("TAPREPO_MACHINE_LABEL", "main-laptop").strip(),
        verify_sha256=args.verify_sha256,
    )
    print(path)
    return 0


def _reconcile(args) -> int:
    """Repair Target links on existing artifacts and Knowledge documents."""
    artifact_args = argparse.Namespace(
        root=args.root,
        root_id=args.root_id,
        machine_label=args.machine_label,
        path=args.path,
        associate_existing=True,
        association_only=True,
        dry_run=args.dry_run,
    )
    result = _sync(artifact_args)
    if result != 0:
        return result
    knowledge_args = argparse.Namespace(
        root=args.root,
        path=args.path,
        association_only=True,
        dry_run=args.dry_run,
    )
    return _sync_knowledge(knowledge_args)


def _knowledge_files(root: Path):
    global_docs = root / "docs"
    if global_docs.is_dir():
        for path in sorted(global_docs.glob("*.md")):
            if path.is_file() and not path.is_symlink():
                yield path, path.relative_to(root).as_posix(), None

    project_roots = [
        path for path in sorted(root.iterdir())
        if path.is_dir() and path.name != "docs"
        and any((path / name).is_file() for name in ("ENGAGEMENT.md", "README.md", "scope.md", "state.md"))
    ]
    for project_root in project_roots:
        project = project_root.name
        candidates = []
        for name in ("ENGAGEMENT.md", "README.md", "scope.md", "state.md"):
            candidate = project_root / name
            if candidate.is_file() and not candidate.is_symlink():
                candidates.append(candidate)
        for folder in ("findings", "reports"):
            base = project_root / folder
            if base.is_dir():
                candidates.extend(
                    path for path in base.rglob("*.md")
                    if path.is_file() and not path.is_symlink() and "orginal" not in path.parts
                )
        for path in sorted(set(candidates)):
            yield path, path.relative_to(root).as_posix(), project


def _selected_knowledge_files(root: Path, selected: Path):
    if selected == root:
        yield from _knowledge_files(root)
        return
    entries = {}
    candidates = sorted(selected.rglob("*.md")) if selected.is_dir() else [selected]
    for path in candidates:
        if path.is_symlink() or not path.is_file() or path.suffix.lower() != ".md":
            continue
        relative = path.relative_to(root).as_posix()
        parts = PurePosixPath(relative).parts
        if any(part in EXCLUDED_PARTS for part in parts):
            continue
        if path not in entries:
            project = parts[0] if len(parts) > 1 and parts[0] != "docs" else None
            entries[path] = (path, relative, project)
    yield from sorted(entries.values(), key=lambda item: item[1])


def _list_knowledge_documents(
    endpoint,
    *,
    token,
    workspace,
    engagement=None,
    target=None,
    include_all_scopes=False,
    source_label_prefix=None,
):
    params = {}
    if engagement is not None:
        params["engagement"] = engagement
    if target is not None:
        params["target"] = target
    if include_all_scopes:
        params["include_all_scopes"] = "true"
    if source_label_prefix:
        params["source_label_prefix"] = source_label_prefix
    yield from _paginated_records(
        endpoint,
        token=token,
        workspace=workspace,
        extra_params=params or None,
        limit=20,
    )


def _knowledge_document_url(endpoint: str, document: dict) -> str:
    """Keep detail requests inside the API's engagement/target queryset scope."""
    params = {
        field: document[field]
        for field in ("engagement", "target")
        if document.get(field) is not None
    }
    url = f"{endpoint}{document['id']}/"
    return f"{url}?{urlencode(params)}" if params else url


def _redact_text(content: str) -> str:
    content = PRIVATE_KEY_BLOCK.sub("[PRIVATE KEY REDACTED]", content)
    content = BEARER_ASSIGNMENT.sub(r"\1[REDACTED]", content)
    return SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", content)


def _sync_knowledge(args) -> int:
    root = Path(args.root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise SystemExit("The configured local root is not a directory.")
    selected = _selected_path(root, args.path)
    entries = []
    for path, relative, project in _selected_knowledge_files(root, selected):
        if path.stat().st_size == 0:
            continue
        content = _redact_text(path.read_text(encoding="utf-8", errors="replace"))
        content_bytes = content.encode("utf-8")
        if len(content_bytes) > 256 * 1024:
            print(f"Skipped over-limit RAG document: {relative} ({len(content_bytes)} bytes)")
            continue
        label = f"local-pentest:{relative}"
        if len(label) > 512:
            print(f"Skipped path label over the TAPRepo limit: {relative}")
            continue
        title = Path(relative).name
        source_type = "report" if "/reports/" in f"/{relative}/" else "note"
        payload = {
            "title": title[:255],
            "content": content,
            "source_type": source_type,
            "source_label": label,
        }
        entries.append((relative, project, label, payload))

    print(f"Prepared {len(entries)} selected Markdown documents for Knowledge.")
    if args.dry_run:
        for relative, project, _label, _payload in entries:
            scope = f" — target folder: {project}" if project else " — workspace note"
            print(f"{relative}{scope}")
        return 0

    base_url = _base_url()
    token = _access_token(base_url)
    workspace = _workspace_id(base_url, token)
    projects = sorted({project for _relative, project, _label, _payload in entries if project})
    engagement_ids = _engagement_ids(base_url, token, workspace, projects)
    target_ids = _target_ids(base_url, token, workspace, projects)
    engagement_ids, link_cache = _ensure_engagement_target_links(
        base_url,
        token,
        workspace,
        projects,
        engagement_ids,
        target_ids,
    )
    endpoint = f"{base_url}/api/v1/knowledge/documents/"
    existing_by_label = {}
    list_scopes = [{"include_all_scopes": True}]
    list_scopes.extend(
        {"engagement": engagement_id}
        for engagement_id in sorted(set(engagement_ids.values()), key=str)
    )
    list_scopes.extend(
        {"target": target_id}
        for target_id in sorted(set(target_ids.values()), key=str)
    )
    for scope in list_scopes:
        for item in _list_knowledge_documents(
            endpoint,
            token=token,
            workspace=workspace,
            source_label_prefix="local-pentest:",
            **scope,
        ):
            label = str(item.get("source_label") or "")
            document_id = item.get("id")
            if label.startswith("local-pentest:") and document_id is not None:
                existing_by_label.setdefault(label, {})[str(document_id)] = item
    existing = {label: list(rows.values()) for label, rows in existing_by_label.items()}

    synced = 0
    skipped_missing = 0
    for relative, project, label, payload in entries:
        if project:
            target_id = target_ids.get(project)
            if target_id is None:
                print(f"Skipped until the target directory {project} has a TAPRepo Target record: {relative}")
                continue
            payload["target"] = target_id
        matching = existing.get(label, [])
        if len(matching) > 1:
            print(
                f"Skipped ambiguous duplicate Knowledge documents for {relative}: "
                f"{len(matching)} records use the same source label."
            )
            continue
        current = matching[0] if matching else None
        if current is None and getattr(args, "association_only", False):
            skipped_missing += 1
            print(f"Skipped Markdown without an existing Knowledge record: {relative}")
            continue
        engagement_id = engagement_ids.get(project) if project else None
        if current and project:
            current_target = current.get("target")
            current_engagement = current.get("engagement")
            if current_target is not None and str(current_target) != str(target_id):
                print(f"Skipped conflicting Knowledge association for {relative}: review its existing Target mapping.")
                continue
            if (
                engagement_id is not None
                and current_engagement is not None
                and str(current_engagement) != str(engagement_id)
            ):
                print(f"Skipped conflicting Knowledge association for {relative}: review its existing Engagement mapping.")
                continue
        if engagement_id is None and project and current and current.get("engagement") is not None:
            engagement_id = current["engagement"]
            scope_status = _ensure_engagement_target_link(
                base_url,
                token,
                workspace,
                engagement_id,
                target_id,
                label=relative,
                cache=link_cache,
            )
            if scope_status not in {"pending_review", "in_scope"}:
                print(f"Skipped document association for {relative}: evaluation scope is {scope_status!r}.")
                continue
            engagement_ids[project] = engagement_id
        if engagement_id is not None:
            payload["engagement"] = engagement_id
        if current:
            url = _knowledge_document_url(endpoint, current)
            method = "PATCH"
        else:
            url = endpoint
            method = "POST"
        result = _request_json(
            url,
            token=token,
            workspace=workspace,
            payload=payload,
            method=method,
        )
        if isinstance(result, dict):
            existing[label] = [result]
            synced += 1
            print(f"Synced RAG document {result.get('id', '?')}: {relative}")
    print(f"Knowledge sync complete: {synced} documents updated, {skipped_missing} missing records skipped.")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    sync = commands.add_parser("sync", help="Upload files up to 20 MiB and register larger files as local references.")
    sync.add_argument("--root", default=os.environ.get("TAPREPO_LOCAL_ROOT", "~/pentest"))
    sync.add_argument("--root-id", default="pentest")
    sync.add_argument("--machine-label", default=os.environ.get("TAPREPO_MACHINE_LABEL", "main-laptop"))
    sync.add_argument("--path", default="", help="Sync one file or directory relative to --root; default is the whole root")
    sync.add_argument("--associate-existing", action="store_true", help="Attach matched uploads to the resolved target; needs artifact PATCH support on the TAPRepo server")
    sync.add_argument("--dry-run", action="store_true")
    sync.set_defaults(handler=_sync)

    knowledge = commands.add_parser("sync-knowledge", help="Index scoped notes and Markdown reports in TAPRepo Knowledge.")
    knowledge.add_argument("--root", default=os.environ.get("TAPREPO_LOCAL_ROOT", "~/pentest"))
    knowledge.add_argument("--path", default="", help="Index one file or directory relative to --root; default is the whole root")
    knowledge.add_argument("--dry-run", action="store_true")
    knowledge.set_defaults(handler=_sync_knowledge)

    reconcile = commands.add_parser(
        "reconcile",
        help="Attach existing artifacts and Knowledge documents to matching Targets.",
    )
    reconcile.add_argument("--root", default=os.environ.get("TAPREPO_LOCAL_ROOT", "~/pentest"))
    reconcile.add_argument("--root-id", default="pentest")
    reconcile.add_argument("--machine-label", default=os.environ.get("TAPREPO_MACHINE_LABEL", "main-laptop"))
    reconcile.add_argument("--path", default="", help="Repair one file or directory relative to --root")
    reconcile.add_argument("--dry-run", action="store_true")
    reconcile.set_defaults(handler=_reconcile)

    resolve = commands.add_parser("resolve", help="Resolve a local-only TAPRepo artifact ID on this device.")
    resolve.add_argument("artifact_id", type=int)
    resolve.add_argument("--verify-sha256", action="store_true")
    resolve.set_defaults(handler=_resolve)

    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
