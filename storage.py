"""Texture destinations and cleanup of ZIP sources owned by a completed job."""
from contextlib import contextmanager
import hashlib
import os
import json
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import uuid
import zipfile
import zlib

import bpy

from . import discovery, launcher

ARCHIVE_ERRORS = (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error)


def stamp(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def inspect_zip(archive):
    """Use central-directory CRCs and sizes without inflating FBX or image data."""
    with zipfile.ZipFile(archive) as package:
        entries = {}
        digest = hashlib.sha256()
        for entry in package.infolist():
            if entry.is_dir():
                continue
            path = PurePosixPath(entry.filename.replace('\\', '/'))
            if path.is_absolute() or '..' in path.parts or not path.name:
                raise ValueError('invalid archive path')
            entries[path] = entry
            digest.update(repr((str(path), entry.file_size, entry.CRC)).encode())

        def read_metadata(root):
            for path, entry in entries.items():
                if path.parent == root and path.suffix.lower() == '.json':
                    data = json.loads(package.read(entry).decode('utf-8-sig'))
                    if isinstance(data, dict) and any(k in data for k in ('semanticTags', 'assetCategories', 'maps', 'id')):
                        return data
            return {}

        kind = discovery.candidate(PurePosixPath('.'), entries, read_metadata)
        return digest.hexdigest(), kind


def prepare_archives(job):
    path = job['path']
    archives = [path] if job['type'] == 'ROOT_ZIP' else sorted(
        p for p in path.iterdir() if p.is_file() and not p.is_symlink()
        and p.suffix.lower() == '.zip')
    job['archives'] = {}
    job['issues'] = []
    signatures = {}
    for archive in archives:
        try:
            original = stamp(archive)
            signature, kind = inspect_zip(archive)
            if stamp(archive) != original:
                raise ValueError('changed during inspection')
            if not kind:
                raise ValueError('no supported FBX or standalone texture set')
        except ARCHIVE_ERRORS as exc:
            job['issues'].append(f'{archive.name}: {exc}')
            continue
        signatures[archive.name] = signature
        job['archives'][archive] = original

    if not signatures:
        raise launcher.Skip('no usable ZIPs')
    record = job['blend'].with_suffix('.megascans.json')
    state = dict(archives=signatures, source_type=job['type'], lod=job['lod'],
                 storage=job['storage'], compress=job['compress'])
    if job['storage'] == 'ORIGINAL':
        state['source'] = str(path.resolve())
    if job['blend'].exists():
        if not record.is_file():
            raise launcher.Skip('existing blend has no import record, keeping it')
        previous = json.loads(record.read_text(encoding='utf8'))
        if previous.get('source_type') != job['type']:
            raise launcher.Skip('output belongs to a different import source')
        job['previous_members'] = previous.pop('members', [])
        if previous == state and not job['issues']:
            raise launcher.Skip('unchanged')
        if not job['update']:
            raise launcher.Skip('enable Update Changed Assets to retry or rebuild')
        if not set(previous['archives']).issubset(signatures):
            raise launcher.Skip('missing or unreadable ZIP from previous import, keeping existing output')
    job.update(record=record, state=state)


def extract_archives(job):
    """Runs on the extraction thread, without accessing Blender data."""
    try:
        prepare_archives(job)
        job['roots'] = []
        job['archive_names'] = {}
        job['created'] = {}
        for archive, original in job['archives'].items():
            target = archive.with_suffix('')
            if target.is_symlink() or target.resolve() != target:
                raise ValueError(f'Unsafe extraction path: {target}')
            # Never overwrite or reuse old files. An earlier library may
            # still have live texture links into that exact directory.
            if target.exists():
                target = archive.parent / f'{archive.stem}-{uuid.uuid4().hex[:8]}'
            try:
                with tempfile.TemporaryDirectory(dir=archive.parent) as staging:
                    with zipfile.ZipFile(archive) as package:
                        package.extractall(staging)
                    if stamp(archive) != original:
                        raise ValueError('changed during extraction')
                    os.rename(staging, target)
            except ARCHIVE_ERRORS as exc:
                job['issues'].append(f'{archive.name}: {exc}')
                continue
            job['roots'].append(target)
            job['archive_names'][target] = archive.stem
            if job['remove_extracted']:
                job['created'][target] = tree_stamp(target)
    except launcher.Skip as exc:
        job['skip'] = str(exc)
    except Exception as exc:
        job['error'] = str(exc)


def tree_stamp(root):
    if root.is_symlink() or root.resolve() != root:
        raise ValueError(f'Extraction folder moved: {root}')
    return {p: stamp(p) for p in (root, *root.rglob('*'))}


def cleanup_archives(job, warn):
    if not (job['remove_archives'] or job['remove_extracted']):
        return
    if job.get('partial'):
        warn(f"{job['name']}: kept sources after partial import")
        return
    try:
        for archive, original in job['archives'].items():
            if archive.is_symlink() or stamp(archive) != original:
                raise ValueError(f'Archive changed: {archive}')
        for root, original in job['created'].items():
            if tree_stamp(root) != original:
                raise ValueError(f'Extraction changed: {root}')
        if job['remove_extracted'] and job['storage'] != 'ORIGINAL':
            for root in job['created']:
                shutil.rmtree(root)
        if job['remove_archives']:
            for archive in job['archives']:
                archive.unlink()
    except (OSError, ValueError) as exc:
        warn(f"{job['name']}: cleanup stopped ({exc})")


def texture_images(assets):
    """Follow only materials assigned to successful assets, including FBX slots."""
    mats = set()
    for category, asset in assets:
        if category == 'Materials':
            mats.add(asset)
        else:
            mats.update(slot.material for slot in asset.material_slots if slot.material)
    return {node.image for mat in mats if mat.node_tree for node in mat.node_tree.nodes
            if node.type == 'TEX_IMAGE' and node.image and node.image.source == 'FILE'}


def copy_texture(source, folder):
    # Different pack members can use identical filenames. Never overwrite an
    # earlier library's textures, even during a cancelled quality upgrade.
    with source.open('rb') as src:
        suffix = hashlib.file_digest(src, 'sha256').hexdigest()[:16]
    target = folder / f'{source.stem}_{suffix}{source.suffix}'
    if target.is_symlink():
        raise ValueError(f'Unexpected link in texture folder: {target}')
    if target.exists():
        with target.open('rb') as existing:
            if hashlib.file_digest(existing, 'sha256').hexdigest()[:16] != suffix:
                raise ValueError(f'Existing texture differs: {target}')
        return target
    temporary = folder / f'.{uuid.uuid4().hex}.tmp'
    try:
        shutil.copyfile(source, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


@contextmanager
def texture_paths(job, assets):
    """Save relative to the final blend, even when Blender saves a staged copy."""
    output = job['blend'].parent
    folder = output / 'Textures' / job['name']
    mode = job['storage']
    restored = {}
    try:
        for image in texture_images(assets):
            if mode == 'PACKED':
                if not image.packed_file:
                    image.pack()
                if not image.packed_file:
                    raise RuntimeError(f'Cannot pack {image.name}')
                continue
            if image.packed_file:  # An embedded FBX image may have no source file.
                continue
            source = Path(bpy.path.abspath(image.filepath)).resolve(strict=True)
            if mode == 'ORIGINAL':
                image.filepath_raw = str(source)
                continue
            if folder.resolve() != folder or any(
                    folder == root or root in folder.parents for root in job.get('roots', [])):
                raise ValueError('Choose an output folder outside the extracted texture directories')
            folder.mkdir(parents=True, exist_ok=True)
            target = copy_texture(source, folder)
            restored[image] = (str(source), str(target))
            image.filepath_raw = '//' + target.relative_to(output).as_posix()
        yield
    except Exception:
        for image, (source, _) in restored.items():
            image.filepath_raw = source
        raise
    else:
        # The open processing scene has a different base directory.
        for image, (_, target) in restored.items():
            image.filepath_raw = target
