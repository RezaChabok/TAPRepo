#!/usr/bin/env python3
"""Small standard-library client for agents using TAPRepo's VIH APIs."""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class _ClientHTTPError(Exception):
    def __init__(self, code: int, detail: str = ""):
        super().__init__(detail)
        self.code = code
        self.detail = detail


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


def _open(request: Request):
    opener = build_opener(_NoRedirect)
    try:
        return opener.open(request, timeout=20)
    except HTTPError as exc:
        detail = ""
        try:
            data = json.loads(exc.read().decode("utf-8"))
            detail = data.get("detail") or data.get("code") or ""
            if not detail and isinstance(data, dict):
                detail = json.dumps(data, ensure_ascii=False)[:1000]
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            pass
        suffix = f": {detail}" if detail else ""
        raise _ClientHTTPError(exc.code, detail) from None
    except URLError as exc:
        raise SystemExit(f"Could not reach TAPRepo: {exc.reason}") from None


def _json_request(url: str, *, method: str = "GET", payload=None, token: str = "", workspace: str = ""):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if workspace:
        headers["X-TAPRepo-Workspace"] = workspace
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, headers=headers, method=method)
    with _open(request) as response:
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise SystemExit("TAPRepo response exceeded the 2 MB client limit.")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SystemExit("TAPRepo returned a non-JSON response.") from None


def _token_cache_file() -> Path:
    configured = os.environ.get("TAPREPO_TOKEN_CACHE", "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise SystemExit("TAPREPO_TOKEN_CACHE must be an absolute path.")
        directory = path.parent
    else:
        directory = Path.home() / ".cache" / "taprepo"
        path = directory / "vih-agent-token.json"

    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
    except OSError:
        raise SystemExit("Could not prepare the private TAPRepo token cache directory.") from None
    if directory.is_symlink() or not stat.S_ISDIR(info.st_mode):
        raise SystemExit("TAPRepo token cache directory must be a real private directory.")
    if hasattr(os, "geteuid") and info.st_uid != os.geteuid():
        raise SystemExit("TAPRepo token cache directory must be owned by the current user.")
    if stat.S_IMODE(info.st_mode) & 0o077:
        if configured:
            raise SystemExit("TAPREPO_TOKEN_CACHE parent directory must have mode 0700.")
        try:
            os.chmod(directory, 0o700)
        except OSError:
            raise SystemExit("Could not secure the TAPRepo token cache directory.") from None
    try:
        file_info = path.lstat()
    except FileNotFoundError:
        return path
    except OSError:
        raise SystemExit("Could not inspect the TAPRepo token cache file.") from None
    if path.is_symlink() or not stat.S_ISREG(file_info.st_mode):
        raise SystemExit("TAPRepo token cache must be a regular file, not a symlink.")
    if hasattr(os, "geteuid") and file_info.st_uid != os.geteuid():
        raise SystemExit("TAPRepo token cache file must be owned by the current user.")
    if stat.S_IMODE(file_info.st_mode) & 0o077:
        raise SystemExit("TAPRepo token cache file must have mode 0600.")
    return path


def _read_token_cache(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError:
        raise SystemExit("Could not read the TAPRepo token cache.") from None
    if len(raw) > 8192:
        raise SystemExit("TAPRepo token cache has an unexpected size.")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise SystemExit("TAPRepo token cache is invalid; remove it and authenticate again.") from None
    if not isinstance(data, dict):
        raise SystemExit("TAPRepo token cache is invalid; remove it and authenticate again.")
    return data


def _write_token_cache(path: Path, base: str, username: str, access: str, refresh: str):
    temporary_path = None
    try:
        descriptor, temporary_path = tempfile.mkstemp(prefix=".vih-token-", dir=path.parent)
        if hasattr(os, "fchmod"):
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(
                {"base_url": base, "username": username, "access": access, "refresh": refresh},
                handle,
            )
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
        temporary_path = None
        if hasattr(os, "chmod"):
            os.chmod(path, 0o600)
    except OSError:
        raise SystemExit("Could not securely write the TAPRepo token cache.") from None
    finally:
        if temporary_path:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass


def _jwt_expiry(token: str) -> int:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        decoded = base64.urlsafe_b64decode(payload.encode("ascii"))
        data = json.loads(decoded.decode("utf-8"))
        return int(data.get("exp", 0)) if isinstance(data, dict) else 0
    except (IndexError, TypeError, ValueError, UnicodeDecodeError, binascii.Error):
        return 0


def _access_token(base: str) -> str:
    token = os.environ.get("TAPREPO_ACCESS_TOKEN", "").strip()
    if token:
        return token
    username = os.environ.get("TAPREPO_USERNAME", "")
    password = os.environ.get("TAPREPO_PASSWORD", "")
    cache_path = _token_cache_file()
    cached = _read_token_cache(cache_path)
    if cached.get("base_url") != base or (username and cached.get("username") != username):
        cached = {}
    access = cached.get("access", "")
    refresh = cached.get("refresh", "")
    if isinstance(access, str) and _jwt_expiry(access) > int(time.time()) + 60:
        return access

    if isinstance(refresh, str) and refresh:
        try:
            pair = _json_request(
                f"{base}/api/token/refresh/",
                method="POST",
                payload={"refresh": refresh},
            )
            next_access = pair.get("access") if isinstance(pair, dict) else None
            next_refresh = pair.get("refresh", refresh) if isinstance(pair, dict) else ""
            if isinstance(next_access, str) and next_access and isinstance(next_refresh, str) and next_refresh:
                _write_token_cache(cache_path, base, username or cached.get("username", ""), next_access, next_refresh)
                return next_access
        except _ClientHTTPError as exc:
            if exc.code not in {400, 401}:
                raise SystemExit(f"TAPRepo token refresh returned HTTP {exc.code}.") from None

    if not username or not password:
        raise SystemExit(
            "Set TAPREPO_ACCESS_TOKEN or TAPREPO_USERNAME and TAPREPO_PASSWORD; the cached session needs a fresh login."
        )
    try:
        pair = _json_request(
            f"{base}/api/token/",
            method="POST",
            payload={"username": username, "password": password},
        )
    except _ClientHTTPError as exc:
        suffix = f": {exc.detail}" if exc.detail else ""
        raise SystemExit(f"TAPRepo login returned HTTP {exc.code}{suffix}") from None
    access = pair.get("access") if isinstance(pair, dict) else None
    refresh = pair.get("refresh") if isinstance(pair, dict) else None
    if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
        raise SystemExit("TAPRepo did not return a JWT pair.")
    _write_token_cache(cache_path, base, username, access, refresh)
    return access


def _read_proposal(path: str):
    try:
        if path == "-":
            raw = sys.stdin.read(100_001)
        else:
            with open(path, "r", encoding="utf-8") as handle:
                raw = handle.read(100_001)
    except OSError as exc:
        raise SystemExit(f"Could not read proposal JSON: {exc}") from None
    if len(raw.encode("utf-8")) > 100_000:
        raise SystemExit("Proposal JSON exceeds the 100 KB client limit.")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Proposal JSON is invalid at line {exc.lineno}.") from None
    if not isinstance(data, dict):
        raise SystemExit("Proposal JSON must be an object.")
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    context = subparsers.add_parser("context", help="Retrieve VIH evidence for an in-scope target")
    context.add_argument("--engagement", type=int, required=True)
    context.add_argument("--target", type=int, required=True)
    context.add_argument("--query", required=True)
    context.add_argument("--limit", type=int, default=5)
    context.add_argument("--workspace", default="")

    proposals = subparsers.add_parser("proposals", help="List workspace methodology proposals")
    proposals.add_argument("--status", choices=("pending", "accepted", "rejected", "all"), default="pending")
    proposals.add_argument("--workspace", default="")

    propose = subparsers.add_parser("propose", help="Submit an evidence-backed methodology proposal")
    propose.add_argument("--file", required=True, help="JSON file path, or - to read standard input")
    propose.add_argument("--workspace", default="")

    args = parser.parse_args(argv)
    try:
        base = _base_url()
        token = _access_token(base)

        if args.command == "context":
            query = urlencode(
                {
                    "engagement": args.engagement,
                    "target": args.target,
                    "q": args.query,
                    "limit": args.limit,
                }
            )
            result = _json_request(
                f"{base}/api/v1/vih/agent-context/?{query}",
                token=token,
                workspace=args.workspace,
            )
        elif args.command == "proposals":
            query = urlencode({"status": args.status, "limit": 100})
            result = _json_request(
                f"{base}/api/v1/vih/methodology-proposals/?{query}",
                token=token,
                workspace=args.workspace,
            )
        else:
            result = _json_request(
                f"{base}/api/v1/vih/methodology-proposals/",
                method="POST",
                payload=_read_proposal(args.file),
                token=token,
                workspace=args.workspace,
            )
    except _ClientHTTPError as exc:
        suffix = f": {exc.detail}" if exc.detail else ""
        raise SystemExit(f"TAPRepo returned HTTP {exc.code}{suffix}") from None
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
