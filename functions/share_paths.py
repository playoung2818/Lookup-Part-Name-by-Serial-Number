"""Translate Windows UNC paths stored in the database to local mount points.

Configured with RECEIVING_SHARE_MOUNTS, e.g. '\\\\quickbook2024\\d=/mnt/quickbook2024/d'
(semicolon-separated pairs). Unmapped paths are returned unchanged.
"""
import os


def parse_mounts(value):
    mounts = {}
    for pair in (value or '').split(';'):
        unc, sep, local = pair.partition('=')
        if sep and unc.strip() and local.strip():
            mounts[unc.strip().replace('/', '\\').rstrip('\\').lower()] = local.strip().rstrip('/') or '/'
    return mounts


def mount_for(path, mounts):
    """(unc_prefix, local_mount) for a mapped UNC path, else (None, None)."""
    normalized = str(path).replace('/', '\\').lower()
    for unc, local in mounts.items():
        if normalized == unc or normalized.startswith(unc + '\\'):
            return unc, local
    return None, None


def to_local(path, mounts):
    if not path:
        return path
    unc, local = mount_for(path, mounts)
    if not unc:
        return path
    rest = str(path).replace('/', '\\')[len(unc):].strip('\\')
    return os.path.join(local, *rest.split('\\')) if rest else local
