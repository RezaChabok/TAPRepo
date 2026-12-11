#!/usr/bin/env python3
"""Sync large-file references and safely resolve them on a local agent host.

No file bytes are sent to TAPRepo. Local paths are always relative to a named,
explicitly configured root, and the resolver rejects traversal and symlink
escapes from that root.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import sys
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


MAX_UPLOAD_BYTES = 20 * 1024 * 1024
EXCLUDED_PARTS = {".git", ".env", "__pycache__"}
EXCLUDED_NAMES = {".secrets.env", ".gw_token_live"}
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
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "X-TAPRepo-Workspace": workspace,
    }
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
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8"))
            if isinstance(body, dict):
                detail = str(body.get("detail") or body)[:800]
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass
        raise RuntimeError(f"TAPRepo returned HTTP {exc.code}: {detail}") from None
    except URLError as exc:
        raise RuntimeError(f"Could not reach TAPRepo: {exc.reason}") from None
    if len(data) > 1_000_000:
        raise RuntimeError("TAPRepo response exceeded the 1 MB client limit.")
    try:
        return json.loads(data.decode("utf-8")) if data else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("TAPRepo returned a non-JSON response.") from None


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


def _eligible_files(root: Path, minimum_bytes: int):
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part in EXCLUDED_PARTS for part in relative.parts):
            continue
        if path.name in EXCLUDED_NAMES or path.name.lower().endswith((".env", ".token", ".secret")):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > minimum_bytes:
            yield path, relative.as_posix(), size


def _sync(args) -> int:
    root = Path(args.root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise SystemExit("The configured local root is not a directory.")
    token = os.environ.get("TAPREPO_ACCESS_TOKEN", "").strip()
    workspace = os.environ.get("TAPREPO_WORKSPACE_ID", "").strip()
    if not token or not workspace:
        raise SystemExit("Set TAPREPO_ACCESS_TOKEN and TAPREPO_WORKSPACE_ID in the local environment.")
    base_url = _base_url()
    engagement_ids = json.loads(os.environ.get("TAPREPO_ENGAGEMENT_IDS", "{}"))
    target_ids = json.loads(os.environ.get("TAPREPO_TARGET_IDS", "{}"))
    if not isinstance(engagement_ids, dict) or not isinstance(target_ids, dict):
        raise SystemExit("Engagement and target ID maps must be JSON objects.")

    minimum_bytes = args.minimum_mib * 1024 * 1024
    entries = list(_eligible_files(root, minimum_bytes))
    print(f"Found {len(entries)} local-only files over {args.minimum_mib} MiB under {root}.")
    if args.dry_run:
        for _path, relative, size in entries:
            print(f"{size:>12} bytes  {relative}")
        return 0

    endpoint = f"{base_url}/api/v1/artifacts/"
    for path, relative, size in entries:
        project = PurePosixPath(relative).parts[0]
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        payload = {
            "storage_mode": "local",
            "title": relative,
            "kind": _kind_for(relative),
            "sensitivity": "restricted",
            "original_filename": path.name,
            "sha256": _sha256(path),
            "size_bytes": size,
            "content_type": content_type,
            "local_root": args.root_id,
            "local_path": relative,
            "machine_label": args.machine_label,
        }
        if project in engagement_ids:
            payload["engagement"] = engagement_ids[project]
        if project in target_ids:
            payload["target"] = target_ids[project]
        result = _request_json(endpoint, token=token, workspace=workspace, payload=payload)
        record_id = result.get("id", "?") if isinstance(result, dict) else "?"
        print(f"Registered local reference {record_id}: {relative}")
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
    token = os.environ.get("TAPREPO_ACCESS_TOKEN", "").strip()
    workspace = os.environ.get("TAPREPO_WORKSPACE_ID", "").strip()
    if not token or not workspace:
        raise SystemExit("Set TAPREPO_ACCESS_TOKEN and TAPREPO_WORKSPACE_ID in the local environment.")
    roots = json.loads(os.environ.get("TAPREPO_LOCAL_ROOTS", "{}"))
    if not isinstance(roots, dict):
        raise SystemExit("TAPREPO_LOCAL_ROOTS must be a JSON object of root IDs to local directories.")
    query = urlencode({"storage_mode": "local"})
    endpoint = f"{_base_url()}/api/v1/artifacts/{args.artifact_id}/?{query}"
    reference = _request_json(endpoint, token=token, workspace=workspace)
    path = resolve_local_artifact(
        reference,
        roots,
        expected_machine=os.environ.get("TAPREPO_MACHINE_LABEL", "main-laptop").strip(),
        verify_sha256=args.verify_sha256,
    )
    print(path)
    return 0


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


def _list_knowledge_documents(endpoint, *, token, workspace, engagement=None):
    offset = 0
    while True:
        params = {"limit": 100, "offset": offset}
        if engagement is not None:
            params["engagement"] = engagement
        query = urlencode(params)
        page = _request_json(
            f"{endpoint}?{query}",
            token=token,
            workspace=workspace,
        )
        results = page.get("results", []) if isinstance(page, dict) else []
        for document in results:
            yield document
        if not results or page.get("next") is None:
            break
        offset += len(results)


def _sync_knowledge(args) -> int:
    root = Path(args.root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise SystemExit("The configured local root is not a directory.")
    token = os.environ.get("TAPREPO_ACCESS_TOKEN", "").strip()
    workspace = os.environ.get("TAPREPO_WORKSPACE_ID", "").strip()
    if not token or not workspace:
        raise SystemExit("Set TAPREPO_ACCESS_TOKEN and TAPREPO_WORKSPACE_ID in the local environment.")
    base_url = _base_url()
    engagement_ids = json.loads(os.environ.get("TAPREPO_ENGAGEMENT_IDS", "{}"))
    target_ids = json.loads(os.environ.get("TAPREPO_TARGET_IDS", "{}"))
    if not isinstance(engagement_ids, dict) or not isinstance(target_ids, dict):
        raise SystemExit("Engagement and target ID maps must be JSON objects.")

    endpoint = f"{base_url}/api/v1/knowledge/documents/"
    existing = {}
    for item in _list_knowledge_documents(endpoint, token=token, workspace=workspace):
        label = str(item.get("source_label") or "")
        if label.startswith("local-pentest:"):
            existing[label] = item
    for engagement_id in sorted(set(engagement_ids.values()), key=str):
        for item in _list_knowledge_documents(
            endpoint,
            token=token,
            workspace=workspace,
            engagement=engagement_id,
        ):
            label = str(item.get("source_label") or "")
            if label.startswith("local-pentest:"):
                existing[label] = item
    entries = []
    for path, relative, project in _knowledge_files(root):
        if path.stat().st_size == 0:
            continue
        content = path.read_text(encoding="utf-8", errors="replace")
        content = PRIVATE_KEY_BLOCK.sub("[PRIVATE KEY REDACTED]", content)
        content = BEARER_ASSIGNMENT.sub(r"\1[REDACTED]", content)
        content = SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", content)
        content_bytes = content.encode("utf-8")
        if len(content_bytes) > 256 * 1024:
            print(f"Skipped over-limit RAG document: {relative} ({len(content_bytes)} bytes)")
            continue
        engagement_id = engagement_ids.get(project) if project else None
        if project and engagement_id is None:
            print(f"Skipped until an engagement ID is configured for {project}: {relative}")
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
        if project:
            payload["engagement"] = engagement_id
            if project in target_ids:
                payload["target"] = target_ids[project]
        entries.append((relative, label, payload))

    print(f"Prepared {len(entries)} RAG documents and {len(existing)} existing local-pentest documents.")
    if args.dry_run:
        for relative, _label, _payload in entries:
            print(relative)
        return 0

    for relative, label, payload in entries:
        current = existing.get(label)
        if current:
            url = f"{endpoint}{current['id']}/"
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
            existing[label] = result
            print(f"Synced RAG document {result.get('id', '?')}: {relative}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    sync = commands.add_parser("sync", help="Register files larger than the upload cap without sending their bytes.")
    sync.add_argument("--root", default=os.environ.get("TAPREPO_LOCAL_ROOT", "~/pentest"))
    sync.add_argument("--root-id", default="pentest")
    sync.add_argument("--machine-label", default=os.environ.get("TAPREPO_MACHINE_LABEL", "main-laptop"))
    sync.add_argument("--minimum-mib", type=int, default=MAX_UPLOAD_BYTES // (1024 * 1024))
    sync.add_argument("--dry-run", action="store_true")
    sync.set_defaults(handler=_sync)

    knowledge = commands.add_parser("sync-knowledge", help="Index scoped notes and Markdown reports in TAPRepo Knowledge.")
    knowledge.add_argument("--root", default=os.environ.get("TAPREPO_LOCAL_ROOT", "~/pentest"))
    knowledge.add_argument("--dry-run", action="store_true")
    knowledge.set_defaults(handler=_sync_knowledge)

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
