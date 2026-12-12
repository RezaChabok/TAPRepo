#!/usr/bin/env python3
"""Idempotent, scope-aware TAPRepo client for local agents (standard library only)."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode


SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from taprepo_local_artifacts import (  # noqa: E402
    BEARER_ASSIGNMENT,
    PRIVATE_KEY_BLOCK,
    SECRET_ASSIGNMENT,
    _access_token,
    _base_url,
    _paginated_records,
    _request_json,
    _workspace_id,
)


AGENT_STATE_KEY = "taprepo_agent"
FINDING_LABEL_PREFIX = "agent-finding:"
PROJECT_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
MAX_INPUT_BYTES = 256 * 1024
MAX_KNOWLEDGE_BYTES = 256 * 1024


def _read_json(path: str) -> dict:
    try:
        if path == "-":
            raw = sys.stdin.read(MAX_INPUT_BYTES + 1)
        else:
            with Path(path).open("r", encoding="utf-8") as handle:
                raw = handle.read(MAX_INPUT_BYTES + 1)
    except OSError as exc:
        raise SystemExit(f"Could not read agent input JSON: {exc}") from None
    if len(raw.encode("utf-8")) > MAX_INPUT_BYTES:
        raise SystemExit("Agent input JSON exceeds the 256 KiB limit.")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Agent input JSON is invalid at line {exc.lineno}.") from None
    if not isinstance(value, dict):
        raise SystemExit("Agent input JSON must be an object.")
    return value


def _required_text(data: dict, key: str, max_length: int) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise SystemExit(f"{key} must be a string.")
    value = value.strip()
    if not value or len(value) > max_length or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise SystemExit(f"{key} must be non-empty, at most {max_length} characters, and contain no control characters.")
    return value


def _optional_text(data: dict, key: str, max_length: int, default: str = "") -> str:
    value = data.get(key, default)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise SystemExit(f"{key} must be a string.")
    if len(value) > max_length:
        raise SystemExit(f"{key} exceeds {max_length} characters.")
    return value


def _project_key(data: dict) -> str:
    key = _required_text(data, "project_key", 128)
    if not PROJECT_KEY_RE.fullmatch(key):
        raise SystemExit("project_key must be a stable ASCII slug (letters, digits, dot, underscore, colon, or dash).")
    return key


def _clean_text(value: str) -> str:
    value = PRIVATE_KEY_BLOCK.sub("[PRIVATE KEY REDACTED]", value)
    value = BEARER_ASSIGNMENT.sub(r"\1[REDACTED]", value)
    return SECRET_ASSIGNMENT.sub(r"\1[REDACTED]", value)


def _print_json(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def _api_context():
    base = _base_url()
    token = _access_token(base)
    workspace = _workspace_id(base, token)
    return base, token, workspace


def _url(base: str, path: str, params=None) -> str:
    query = urlencode(params or {})
    return f"{base}{path}" + (f"?{query}" if query else "")


def _records(base, path, *, token, workspace, params=None):
    yield from _paginated_records(
        _url(base, path), token=token, workspace=workspace, extra_params=params
    )


@contextmanager
def _write_lock():
    directory = Path.home() / ".cache" / "taprepo"
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
    except OSError:
        raise SystemExit("Could not prepare TAPRepo's private agent lock directory.") from None
    if directory.is_symlink() or not stat.S_ISDIR(info.st_mode):
        raise SystemExit("TAPRepo agent lock directory must be a real directory.")
    if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
        raise SystemExit("TAPRepo agent lock directory must be owned by the current user.")
    if stat.S_IMODE(info.st_mode) & 0o077:
        os.chmod(directory, 0o700)
    lock_path = directory / "agent-writes.lock"
    try:
        descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError:
        raise SystemExit("Could not securely open TAPRepo's local agent lock.") from None
    try:
        os.fchmod(descriptor, 0o600)
        lock_info = os.fstat(descriptor)
        if not stat.S_ISREG(lock_info.st_mode):
            raise SystemExit("TAPRepo agent lock must be a regular file.")
        if hasattr(os, "geteuid") and lock_info.st_uid != os.geteuid():
            raise SystemExit("TAPRepo agent lock must be owned by the current user.")
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _engagements(base, token, workspace):
    return list(_records(base, "/api/v1/engagements/", token=token, workspace=workspace))


def _engagements_list(_args):
    base, token, workspace = _api_context()
    rows = _engagements(base, token, workspace)
    results = []
    for row in rows:
        state = row.get("state") if isinstance(row.get("state"), dict) else {}
        marker = state.get(AGENT_STATE_KEY) if isinstance(state, dict) else {}
        results.append(
            {
                "id": row.get("id"),
                "title": row.get("title", ""),
                "project_key": marker.get("project_key", "") if isinstance(marker, dict) else "",
                "status": row.get("status", ""),
            }
        )
    _print_json({"engagements": results})
    return 0


def _project_matches(rows, project_key: str, legacy_title: str = ""):
    key_matches = []
    for row in rows:
        state = row.get("state") if isinstance(row.get("state"), dict) else {}
        marker = state.get(AGENT_STATE_KEY) if isinstance(state, dict) else None
        if isinstance(marker, dict) and marker.get("project_key") == project_key:
            key_matches.append(row)
    if key_matches:
        if len(key_matches) != 1:
            raise SystemExit(f"More than one engagement has project_key {project_key!r}; resolve duplicates in TAPRepo first.")
        return key_matches[0]
    if legacy_title:
        title_matches = [row for row in rows if row.get("title") == legacy_title]
        if len(title_matches) > 1:
            raise SystemExit(f"More than one engagement is titled {legacy_title!r}; set a unique project_key mapping first.")
        if title_matches:
            return title_matches[0]
    return None


def _target_by_address(base, token, workspace, address):
    matches = list(
        _records(
            base,
            "/api/v1/targets/",
            token=token,
            workspace=workspace,
            params={"address": address},
        )
    )
    if len(matches) > 1:
        raise SystemExit(f"TAPRepo contains multiple workspace targets for {address!r}.")
    return matches[0] if matches else None


def _upsert_target(data: dict, *, base: str, token: str, workspace: str):
    target_key = _required_text(data, "target_key", 128)
    if not PROJECT_KEY_RE.fullmatch(target_key):
        raise SystemExit("target_key must be a stable ASCII folder slug.")
    address = _required_text(data, "address", 512)
    name = _optional_text(data, "name", 255, target_key).strip() or target_key
    payload = {"address": address, "name": name, "relationship_mode": "add"}
    if "subdomains" in data:
        subdomains = data["subdomains"]
        if not isinstance(subdomains, list):
            raise SystemExit("subdomains must be a JSON array of hostnames.")
        clean_subdomains = []
        for value in subdomains:
            if not isinstance(value, str):
                raise SystemExit("Each subdomain must be a string.")
            value = value.strip()
            if not value or len(value) > 253 or any(ord(char) < 33 or ord(char) == 127 for char in value):
                raise SystemExit("Subdomain entries must be hostnames up to 253 characters without control characters.")
            if value not in clean_subdomains:
                clean_subdomains.append(value)
        payload["subdomains"] = clean_subdomains

    target = _target_by_address(base, token, workspace, address)
    if target is None:
        target = _request_json(
            _url(base, "/api/v1/targets/"),
            token=token,
            workspace=workspace,
            payload=payload,
        )
        action = "created"
    else:
        target = _request_json(
            _url(base, f"/api/v1/targets/{target['id']}/"),
            token=token,
            workspace=workspace,
            payload=payload,
            method="PATCH",
        )
        action = "updated"
    return {
        "action": action,
        "target_id": target.get("id"),
        "target_key": target_key,
        "address": address,
        "name": target.get("name") or name,
    }


def _targets_upsert(args):
    data = _read_json(args.file)
    targets = data.get("targets") if isinstance(data.get("targets"), list) else [data]
    if not targets or any(not isinstance(item, dict) for item in targets):
        raise SystemExit("Provide one target object or a non-empty `targets` array.")
    base, token, workspace = _api_context()
    results = [_upsert_target(item, base=base, token=token, workspace=workspace) for item in targets]
    _print_json({"targets": results})
    return 0


def _project_upsert(args):
    data = _read_json(args.file)
    project_key = _project_key(data)
    title = _required_text(data, "title", 200)
    legacy_title = _optional_text(data, "legacy_title", 200)
    targets = data.get("targets", [])
    if not isinstance(targets, list):
        raise SystemExit("targets must be a JSON array.")
    normalized_targets = []
    seen = set()
    for item in targets:
        if not isinstance(item, dict):
            raise SystemExit("Each target must be an object with address and optional name.")
        address = _required_text(item, "address", 512)
        if address in seen:
            continue
        seen.add(address)
        name = _optional_text(item, "name", 255)
        normalized_targets.append({"address": address, **({"name": name} if name else {})})

    base, token, workspace = _api_context()
    rows = _engagements(base, token, workspace)
    engagement = _project_matches(rows, project_key, legacy_title)
    state = dict(engagement.get("state") or {}) if engagement else {}
    marker = dict(state.get(AGENT_STATE_KEY) or {})
    marker.update({"project_key": project_key, "managed_by": "taprepo-agent-client"})
    state[AGENT_STATE_KEY] = marker

    if engagement is None:
        engagement = _request_json(
            _url(base, "/api/v1/engagements/"),
            token=token,
            workspace=workspace,
            payload={"title": title, "status": "planned", "state": state},
        )
        action = "created"
    else:
        patch = {}
        if engagement.get("title") != title:
            patch["title"] = title
        if engagement.get("state") != state:
            patch["state"] = state
        if patch:
            engagement = _request_json(
                _url(base, f"/api/v1/engagements/{engagement['id']}/"),
                token=token,
                workspace=workspace,
                payload=patch,
                method="PATCH",
            )
        action = "updated" if patch else "unchanged"

    engagement_id = engagement.get("id")
    if engagement_id is None:
        raise SystemExit("TAPRepo did not return an engagement ID.")

    result_targets = []
    for target_data in normalized_targets:
        target = _target_by_address(base, token, workspace, target_data["address"])
        if target is None:
            target = _request_json(
                _url(base, "/api/v1/targets/"),
                token=token,
                workspace=workspace,
                payload=target_data,
            )
        target_id = target.get("id")
        if target_id is None:
            raise SystemExit(f"TAPRepo did not return an ID for target {target_data['address']!r}.")

        links = list(
            _records(
                base,
                "/api/v1/engagement-targets/",
                token=token,
                workspace=workspace,
                params={"engagement": engagement_id, "target": target_id},
            )
        )
        if len(links) > 1:
            raise SystemExit(f"TAPRepo contains duplicate links for target {target_id} and engagement {engagement_id}.")
        if links:
            link = links[0]
            link_action = "existing"
        else:
            link = _request_json(
                _url(base, "/api/v1/engagement-targets/"),
                token=token,
                workspace=workspace,
                payload={
                    "engagement": engagement_id,
                    "target": target_id,
                    "scope_status": "pending_review",
                    "scope_notes": "Added by an agent; a human must verify written authorization and scope.",
                },
            )
            link_action = "linked_pending_review"
        result_targets.append(
            {
                "id": target_id,
                "address": target_data["address"],
                "engagement_target_id": link.get("id"),
                "scope_status": link.get("scope_status"),
                "link_action": link_action,
            }
        )

    _print_json(
        {
            "action": action,
            "engagement_id": engagement_id,
            "project_key": project_key,
            "status": engagement.get("status"),
            "targets": result_targets,
        }
    )
    return 0


def _finding_payload(data, project_key: str, engagement_id: int, target_id: int):
    payload = {
        "engagement": engagement_id,
        "primary_target": target_id,
        "name": _required_text(data, "name", 255),
        "attack_vector": _required_text(data, "attack_vector", 100),
    }
    for key, limit in (
        ("description", 50_000),
        ("remediation", 50_000),
        ("write_up", 50_000),
        ("report", 50_000),
    ):
        if key in data:
            payload[key] = _clean_text(_optional_text(data, key, limit))
    severity = data.get("severity", "info")
    if not isinstance(severity, str) or severity not in {"info", "low", "medium", "high", "critical"}:
        raise SystemExit("severity must be info, low, medium, high, or critical.")
    payload["severity"] = severity
    if "confidence" in data:
        try:
            confidence = float(data["confidence"])
        except (TypeError, ValueError):
            raise SystemExit("confidence must be a number from 0 to 1.") from None
        if not 0 <= confidence <= 1:
            raise SystemExit("confidence must be a number from 0 to 1.")
        payload["confidence"] = f"{confidence:.3f}"
    if "cvss" in data and data["cvss"] is not None:
        try:
            cvss = float(data["cvss"])
        except (TypeError, ValueError):
            raise SystemExit("cvss must be a number from 0 to 10.") from None
        if not 0 <= cvss <= 10:
            raise SystemExit("cvss must be a number from 0 to 10.")
        payload["cvss"] = str(cvss)
    if not any(key in payload for key in ("description", "write_up")):
        payload["description"] = f"Recorded by the TAPRepo agent integration for project {project_key}."
    return payload


def _finding_knowledge_content(data, payload: dict) -> str:
    provided = data.get("knowledge_content")
    if provided is not None and not isinstance(provided, str):
        raise SystemExit("knowledge_content must be a string when supplied.")
    if isinstance(provided, str) and provided.strip():
        content = _clean_text(provided.strip())
    else:
        sections = [
            f"Finding: {payload['name']}",
            f"Attack vector: {payload['attack_vector']}",
        ]
        for key, label in (("description", "Summary"), ("write_up", "Validation notes"), ("remediation", "Remediation")):
            if payload.get(key):
                sections.append(f"{label}:\n{payload[key]}")
        content = "\n\n".join(sections)
    if len(content.encode("utf-8")) > MAX_KNOWLEDGE_BYTES:
        raise SystemExit("knowledge_content exceeds the 256 KiB Knowledge limit.")
    return content


def _finding_upsert(args):
    data = _read_json(args.file)
    project_key = _project_key(data)
    source_ref = _required_text(data, "source_ref", 128)
    if not PROJECT_KEY_RE.fullmatch(source_ref):
        raise SystemExit("source_ref must be a stable ASCII identifier using letters, digits, dot, underscore, colon, or dash.")
    target_address = _required_text(data, "target_address", 512)

    base, token, workspace = _api_context()
    engagement_rows = _engagements(base, token, workspace)
    requested_engagement_id = data.get("engagement_id")
    if requested_engagement_id is not None:
        if isinstance(requested_engagement_id, bool):
            raise SystemExit("engagement_id must be a positive workspace evaluation ID.")
        try:
            requested_engagement_id = int(requested_engagement_id)
        except (TypeError, ValueError):
            raise SystemExit("engagement_id must be a positive workspace evaluation ID.") from None
        if requested_engagement_id <= 0:
            raise SystemExit("engagement_id must be a positive workspace evaluation ID.")
        engagement = next(
            (row for row in engagement_rows if str(row.get("id")) == str(requested_engagement_id)),
            None,
        )
        if engagement is None:
            raise SystemExit(f"Evaluation ID {requested_engagement_id} is not accessible in the selected workspace.")
    else:
        engagement = _project_matches(engagement_rows, project_key)
    if engagement is None:
        raise SystemExit(
            f"No engagement is registered for project_key {project_key!r}; "
            "run project-upsert or provide engagement_id for an existing evaluation."
        )
    engagement_id = engagement["id"]
    target = _target_by_address(base, token, workspace, target_address)
    if target is None:
        raise SystemExit(f"Target {target_address!r} is not registered; run project-upsert with this target first.")
    target_id = target["id"]

    links = list(
        _records(
            base,
            "/api/v1/engagement-targets/",
            token=token,
            workspace=workspace,
            params={"engagement": engagement_id, "target": target_id},
        )
    )
    if len(links) != 1:
        raise SystemExit("The target must have exactly one link to this engagement before findings can be recorded.")
    scope_status = links[0].get("scope_status")
    if scope_status != "in_scope":
        raise SystemExit(f"Refusing to record a finding: target scope is {scope_status!r}; a human must approve it as in_scope first.")

    finding_payload = _finding_payload(data, project_key, engagement_id, target_id)
    content = _finding_knowledge_content(data, finding_payload)
    target_key = hashlib.sha256(target_address.encode("utf-8")).hexdigest()[:16]
    label = f"{FINDING_LABEL_PREFIX}{project_key}:{target_key}:{source_ref}"
    docs_path = "/api/v1/knowledge/documents/"
    existing_docs = [
        row
        for row in _records(
            base,
            docs_path,
            token=token,
            workspace=workspace,
            params={"engagement": engagement_id, "target": target_id},
        )
        if row.get("source_label") == label
    ]
    if len(existing_docs) > 1:
        raise SystemExit(f"Duplicate Knowledge documents already use source_ref {source_ref!r}; resolve them before retrying.")
    document = existing_docs[0] if existing_docs else None

    finding = None
    if document and document.get("finding"):
        finding = _request_json(
            _url(base, f"/api/v1/findings/{document['finding']}/"),
            token=token,
            workspace=workspace,
        )

    if finding is None:
        natural_matches = [
            row
            for row in _records(
                base,
                "/api/v1/findings/",
                token=token,
                workspace=workspace,
                params={
                    "engagement": engagement_id,
                    "primary_target": target_id,
                },
            )
            if row.get("name") == finding_payload["name"]
            and row.get("attack_vector") == finding_payload["attack_vector"]
        ]
        if len(natural_matches) > 1:
            raise SystemExit(
                "Multiple findings match this title and attack vector but no stable Knowledge link exists; "
                "link the intended finding manually before retrying."
            )
        if natural_matches:
            finding = natural_matches[0]

    document_payload = {
        "title": f"Finding: {finding_payload['name']}",
        "content": content,
        "source_type": "note",
        "source_label": label,
        "engagement": engagement_id,
        "target": target_id,
    }
    if finding is not None:
        document_payload["finding"] = finding["id"]
    if document is None:
        document = _request_json(
            _url(base, docs_path),
            token=token,
            workspace=workspace,
            payload=document_payload,
        )
        document_action = "created"
    else:
        document_patch = {
            "title": document_payload["title"],
            "content": content,
            "source_type": "note",
            "source_label": label,
        }
        if document.get("engagement") != engagement_id:
            document_patch["engagement"] = engagement_id
        if document.get("target") != target_id:
            document_patch["target"] = target_id
        if finding is not None and document.get("finding") != finding["id"]:
            document_patch["finding"] = finding["id"]
        document = _request_json(
            _url(base, f"{docs_path}{document['id']}/"),
            token=token,
            workspace=workspace,
            payload=document_patch,
            method="PATCH",
        )
        document_action = "updated"

    if finding is None:
        finding_payload["status"] = "new"
        finding = _request_json(
            _url(base, "/api/v1/findings/"),
            token=token,
            workspace=workspace,
            payload=finding_payload,
        )
        finding_action = "created"
    else:
        finding = _request_json(
            _url(base, f"/api/v1/findings/{finding['id']}/"),
            token=token,
            workspace=workspace,
            payload=finding_payload,
            method="PATCH",
        )
        finding_action = "updated"

    if document.get("finding") != finding.get("id"):
        document = _request_json(
            _url(base, f"{docs_path}{document['id']}/"),
            token=token,
            workspace=workspace,
            payload={"finding": finding["id"]},
            method="PATCH",
        )

    _print_json(
        {
            "finding_action": finding_action,
            "finding_id": finding.get("id"),
            "knowledge_document_action": document_action,
            "knowledge_document_id": document.get("id"),
            "knowledge_source_label": label,
            "scope_status": scope_status,
        }
    )
    return 0


def _search(args):
    base, token, workspace = _api_context()
    params = {"q": args.query, "limit": args.limit}
    if args.engagement is not None or args.project_key:
        if args.engagement is not None:
            engagement_id = args.engagement
        else:
            project_key = args.project_key
            engagement = _project_matches(_engagements(base, token, workspace), project_key)
            if engagement is None:
                raise SystemExit(f"No engagement is registered for project_key {project_key!r}.")
            engagement_id = engagement["id"]
        params["engagement"] = engagement_id
        if args.target is not None:
            params["target"] = args.target
        elif args.target_address:
            target = _target_by_address(base, token, workspace, args.target_address)
            if target is None:
                raise SystemExit(f"Target {args.target_address!r} is not registered.")
            params["target"] = target["id"]
    elif args.target is not None:
        params["target"] = args.target
    elif args.target_address:
        target = _target_by_address(base, token, workspace, args.target_address)
        if target is None:
            raise SystemExit(f"Target {args.target_address!r} is not registered.")
        params["target"] = target["id"]
    result = _request_json(
        _url(base, "/api/v1/knowledge/search/", params),
        token=token,
        workspace=workspace,
    )
    _print_json(result)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    project = commands.add_parser("project-upsert", help="Create or update a planned project and link targets for human scope review.")
    project.add_argument("--file", required=True, help="JSON file path, or - for standard input")
    project.set_defaults(handler=_project_upsert, write=True)

    engagements = commands.add_parser(
        "engagements-list",
        help="List workspace evaluation IDs and titles for explicit target mapping.",
    )
    engagements.set_defaults(handler=_engagements_list, write=False)

    targets = commands.add_parser("targets-upsert", help="Create or update Target records without creating engagements.")
    targets.add_argument("--file", required=True, help="One target object or an object containing a `targets` array")
    targets.set_defaults(handler=_targets_upsert, write=True)

    finding = commands.add_parser("finding-upsert", help="Upsert an in-scope finding and its Knowledge RAG document.")
    finding.add_argument("--file", required=True, help="JSON file path, or - for standard input")
    finding.set_defaults(handler=_finding_upsert, write=True)

    search = commands.add_parser("search", help="Search workspace, target, or engagement-scoped Knowledge with citations.")
    search.add_argument("--query", required=True)
    search.add_argument("--limit", type=int, default=5)
    search.add_argument("--engagement", type=int)
    search.add_argument("--target", type=int)
    search.add_argument("--project-key", default="")
    search.add_argument("--target-address", default="")
    search.set_defaults(handler=_search, write=False)

    args = parser.parse_args(argv)
    limit = getattr(args, "limit", None)
    if limit is not None and not 1 <= limit <= 20:
        raise SystemExit("limit must be between 1 and 20.")
    if getattr(args, "project_key", ""):
        if not PROJECT_KEY_RE.fullmatch(args.project_key):
            raise SystemExit("project_key must be a stable ASCII project slug.")
    if args.write:
        try:
            with _write_lock():
                return args.handler(args)
        except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as exc:
            print(str(exc), file=sys.stderr)
            return 1
    try:
        return args.handler(args)
    except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
