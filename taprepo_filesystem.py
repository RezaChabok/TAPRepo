"""Filesystem guards shared by private, no-overwrite output operations."""

from __future__ import annotations

import os
import stat
from pathlib import Path


def secure_output_path(value: str | os.PathLike) -> Path:
    """Return a canonical output path only under a trusted directory chain.

    Non-sticky group/world-writable ancestors let other users replace a
    temporary pathname between creation and later use. A sticky bit only blocks
    peers; the directory owner can still replace entries, so a shared sticky
    directory is trusted only when owned by root or the current user. Final
    publication still uses no-overwrite hard links.
    """
    path = Path(value).expanduser().absolute()
    try:
        parent = path.parent.resolve(strict=True)
        parent_stat = parent.stat(follow_symlinks=False)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Output parent must be an existing directory.") from exc
    if not stat.S_ISDIR(parent_stat.st_mode):
        raise ValueError("Output parent must be an existing directory.")

    current_uid = os.geteuid() if hasattr(os, "geteuid") else None
    trusted_directory_owners = {0}
    if current_uid is not None:
        trusted_directory_owners.add(current_uid)
    directory = parent
    is_parent = True
    while True:
        try:
            info = directory.stat(follow_symlinks=False)
        except OSError as exc:
            raise ValueError("Output directory chain could not be validated.") from exc
        mode = info.st_mode
        writable_by_other_users = bool(mode & (stat.S_IWGRP | stat.S_IWOTH))
        sticky = bool(mode & stat.S_ISVTX)
        if writable_by_other_users:
            if not sticky:
                raise ValueError(
                    "Output directory chain contains a non-sticky shared-writable directory."
                )
            if info.st_uid not in trusted_directory_owners:
                raise ValueError(
                    "Output directory chain contains a sticky shared-writable directory "
                    "owned by an untrusted user."
                )
        if (
            is_parent
            and current_uid is not None
            and info.st_uid != current_uid
            and not sticky
        ):
            raise ValueError(
                "Output parent must be owned by the current user or be a sticky directory."
            )
        if directory.parent == directory:
            break
        directory = directory.parent
        is_parent = False

    return parent / path.name
