"""Read launcher downloads. Store import records only in the output library."""
import hashlib
import json
import re
import time
import uuid

from . import discovery


class Skip(Exception):
    pass


def quality(folder):
    parts = folder.name.lower().split('_')
    ranks = {'low': 1, 'mid': 2, 'medium': 2, 'high': 3, 'raw': 4}
    tier = max((ranks.get(p, 0) for p in parts), default=0)
    size = max((int(p[:-1]) for p in parts if re.fullmatch(r'\d+k', p)), default=0)
    return [tier, size]


def signature(folder):
    digest = hashlib.sha256()
    for path in sorted(folder.rglob('*')):
        if not path.is_file():
            continue
        if path.suffix.lower() in {'.part', '.tmp', '.partial', '.download', '.crdownload'}:
            raise Skip('download in progress')
        stat = path.stat()
        if not stat.st_size or time.time() - stat.st_mtime < 2:
            raise Skip('empty or recently modified file')
        digest.update(repr((path.relative_to(folder).as_posix(), stat.st_size, stat.st_mtime_ns)).encode())
    return digest.hexdigest()


def prepare(job, lod, update):
    options = []
    for folder in sorted(job['path'].iterdir()):
        if not folder.is_dir() or folder.is_symlink() or folder.name.startswith('.'):
            continue
        if re.search(r'(?i)(^|_)ue(_|$)', folder.name):
            continue
        paths = (p for p in folder.rglob('*') if p.is_file())
        kind = discovery.candidate(folder, paths, discovery.metadata)
        if kind:
            options.append((kind == 'FBX', quality(folder), folder))
    if not options:
        raise Skip('no supported FBX or standalone texture set')
    _, rank, folder = max(options)
    record = job['blend'].with_suffix('.megascans.json')
    state = dict(folder=folder.name, quality=rank, signature=signature(folder), lod=lod,
                 storage=job['storage'], compress=job['compress'])
    if job['storage'] == 'ORIGINAL':
        state['source'] = str(folder.resolve())
    if job['blend'].exists():
        if not record.is_file():
            raise Skip('existing file without import record, use a fresh library')
        previous = json.loads(record.read_text(encoding='utf8'))
        if 'archives' in previous:
            raise Skip('this output belongs to a ZIP import')
        previous.setdefault('storage', 'PACKED')
        previous.setdefault('compress', False)
        if previous == state:
            raise Skip('unchanged')
        if previous['quality'] > rank:
            raise Skip('keeping higher quality')
        if not update:
            if previous.get('partial'):
                raise Skip('previous import was partial, enable Update Changed Assets to retry')
            raise Skip('update available, enable Update Changed Assets')
    job.update(work_dir=folder, record=record, state=state)


def save_record(job):
    path = job['record']
    temp = path.with_suffix(f'.{uuid.uuid4().hex}.tmp')
    try:
        temp.write_text(json.dumps(job['state']), encoding='utf8')
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
