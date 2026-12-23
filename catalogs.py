"""Assign only populated catalogs, leaving existing paths and UUIDs alone."""
from collections import Counter
from pathlib import Path
import os
import re
import uuid


def read_catalogs(path):
    content = path.read_bytes() if path.exists() else b''
    ids = {}
    for line in content.decode('utf-8-sig').splitlines():
        parts = line.split(':', 2)
        if len(parts) == 3 and not line.startswith('#'):
            ids.setdefault(parts[1], parts[0])
    return content, ids


def assign(directory, assets, group):
    path = Path(directory) / 'blender_assets.cats.txt'
    _, ids = read_catalogs(path)
    required = {}
    assignments = []
    counts = Counter(category for category, _ in assets)
    group = re.sub(r'[:/\\\r\n]', '_', group).strip()
    for category, asset in assets:
        if category not in required:
            required[category] = ids.get(category) or str(uuid.uuid4())
        key = f'{category}/{group}' if group and counts[category] > 1 else category
        if key not in required:
            required[key] = ids.get(key) or str(uuid.uuid4())
        asset.asset_data.catalog_id = required[key]
        assignments.append((key, asset))
    return path, required, assignments


def publish(path, required, assignments):
    """Merge into Blender's latest catalog. Return False if the blend needs resaving."""
    for _ in range(3):
        original, ids = read_catalogs(path)
        staged = required.copy()
        occupied = set(ids.values())
        additions = []
        for key, proposed in required.items():
            if key in ids:
                required[key] = ids[key]
                continue
            if proposed in occupied:
                proposed = required[key] = str(uuid.uuid4())
            occupied.add(proposed)
            additions.append(f"{proposed}:{key}:{key.split('/')[-1]}")

        # A catalog created during save may use a different UUID from the
        # staged file. Rebind the affected assets before publishing either.
        changed = False
        for key, asset in assignments:
            if staged[key] != required[key] or asset.asset_data.catalog_id != required[key]:
                asset.asset_data.catalog_id = required[key]
                changed = True
        if changed:
            return False
        if not additions:
            return True

        content = original or b'# Blender Asset Catalog Definition File\nVERSION 1\n'
        if not content.endswith(b'\n'):
            content += b'\n'
        temp = path.with_name(f'.catalog-{uuid.uuid4().hex}.tmp')
        try:
            temp.write_bytes(content + ('\n'.join(additions) + '\n').encode('utf8'))
            if (path.read_bytes() if path.exists() else b'') != original:
                continue
            os.replace(temp, path)
            return True
        finally:
            temp.unlink(missing_ok=True)
    raise RuntimeError('Catalog file kept changing during the merge')
