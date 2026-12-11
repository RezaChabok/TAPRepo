"""Validation helpers for metadata that points to files outside TAPRepo."""

import re


LOCAL_ROOT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_ARTIFACT_BYTES = 20 * 1024 * 1024


def normalize_local_path(value):
    """Return a safe POSIX path relative to a configured local root."""
    if not isinstance(value, str):
        raise ValueError("Enter a relative path under the configured local root.")
    candidate = value.replace("\\", "/")
    if (
        not candidate
        or candidate.startswith("/")
        or any(ord(char) < 32 or ord(char) == 127 for char in candidate)
    ):
        raise ValueError("Enter a relative path under the configured local root.")
    parts = candidate.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("The local path must not contain empty, dot, or parent-directory segments.")
    if re.match(r"^[A-Za-z]:", candidate):
        raise ValueError("Drive-qualified paths are not allowed; use a path relative to the local root.")
    return "/".join(parts)
