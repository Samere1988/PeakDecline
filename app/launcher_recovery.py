"""Explicit, launcher-only repair for installed clients predating session transport."""
import hashlib
import json
import re

from flask import g, request

MAX_RECOVERY_BYTES = 1024 * 1024
MAX_RECOVERY_OBJECTS = 4096
PLATFORMS = frozenset(('linux-x64', 'windows-x64'))
DIGEST = re.compile(r'[a-f0-9]{64}')


def read_regular(path, root):
    """Reject links, escapes and unbounded local recovery configuration."""
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Recovery path outside update store')
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError('Linked recovery path')
    with path.open('rb') as stream:
        raw = stream.read(MAX_RECOVERY_BYTES + 1)
    if len(raw) > MAX_RECOVERY_BYTES:
        raise ValueError('Recovery file too large')
    return raw


def recovery_policy(root):
    """The deployment explicitly pins catalogs and the repair's object allowlist."""
    value = json.loads(read_regular(root / 'launcher-recovery.json', root))
    if not isinstance(value, dict) or set(value) != {'catalogs', 'objects'}:
        raise ValueError('Invalid recovery policy')
    catalogs, objects = value['catalogs'], value['objects']
    if not isinstance(catalogs, dict) or not catalogs or not catalogs.keys() <= PLATFORMS:
        raise ValueError('Invalid recovery platforms')
    if not isinstance(objects, list) or not 1 <= len(objects) <= MAX_RECOVERY_OBJECTS:
        raise ValueError('Invalid recovery objects')
    if any(not isinstance(item, str) or not DIGEST.fullmatch(item)
           for item in [*catalogs.values(), *objects]):
        raise ValueError('Invalid recovery digest')
    return catalogs, objects


def recovery_allowed(root):
    """Only explicit old-client requests without a session can use the narrow repair."""
    if (request.method not in ('GET', 'HEAD') or
            request.headers.get('X-PeakDecline-Updater') != '3' or
            'X-PeakDecline-Session' in request.headers):
        return False
    try:
        catalogs, objects = recovery_policy(root)
        arguments = request.view_args or {}
        if request.endpoint == 'launcher_updates.object_download':
            return arguments.get('digest') in objects
        if request.endpoint != 'launcher_updates.package_catalog':
            return False
        platform = arguments.get('platform')
        if platform not in catalogs:
            return False
        raw = read_regular(root / ('recovery-' + platform + '.json'), root)
        if hashlib.sha256(raw).hexdigest() != catalogs[platform]:
            return False
        g.launcher_recovery_catalog = raw
        return True
    except (OSError, ValueError):
        return False
