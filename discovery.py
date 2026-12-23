"""Local Megascans package discovery shared by ZIP and launcher imports."""
from dataclasses import dataclass
import json
from pathlib import Path
import re

IMAGES = {'.jpg', '.jpeg', '.png', '.tga', '.tif', '.tiff', '.bmp', '.exr'}
OTHER_MODELS = {
    '.glb', '.gltf', '.obj', '.usd', '.usdz', '.usda', '.usdc', '.abc', '.blend',
    '.3ds', '.max', '.c4d', '.ma', '.mb', '.dae', '.stl', '.ply', '.3mf', '.x3d',
    '.dxf', '.lwo', '.wrl', '.skp', '.step', '.stp', '.uasset', '.smd', '.3dm',
}
MODEL_FOLDERS = {ext[1:] for ext in OTHER_MODELS} | {'model', 'mesh', 'geometry'}
MEMBER_FOLDERS = {'textures', 'maps', 'fbx', 'meshes', 'models'}
LOD = re.compile(r'(?i)(?:^|[_ .-])lod[_ -]?(\d+)(?=$|[_ .-])')
VAR = re.compile(r'(?i)(?:^|[_ .-])var(?:iation)?[_ -]?([a-z]|\d+)(?=$|[_ .-])')
ROLES = {
    'color': 'basecolor basecolour albedo diffuse color colour',
    'ao': 'ao ambientocclusion occlusion',
    'rough': 'roughness rough', 'gloss': 'glossiness gloss',
    'metal': 'metalness metallic metal', 'spec': 'specular spec',
    'normal': 'normal normals normalmap normalgl normaldx normalopengl normaldirectx',
    'alpha': 'opacity alpha cutout opacitymask',
    'leaf': 'translucency translucent', 'transmission': 'transmission',
    'height': 'displacement height disp heightmap',
    'orm': 'orm occlusionroughnessmetallic', 'fuzz': 'fuzz sheen',
    'emission': 'emission emissive',
}
ALIASES = {word: role for role, words in ROLES.items() for word in words.split()}


@dataclass
class Task:
    name: str
    uid: str
    kind: str
    meta: dict
    sets: dict
    model: Path | None = None


def metadata(root):
    for file in sorted(root.iterdir()):
        if file.suffix.lower() == '.json' and file.is_file():
            data = json.loads(file.read_text(encoding='utf-8-sig'))
            if isinstance(data, dict) and any(k in data for k in ('semanticTags', 'assetCategories', 'maps', 'id')):
                return data
    return {}


def textures(files):
    sets, ranks = {}, {}
    for p in sorted(files):
        if p.suffix.lower() not in IMAGES or 'billboard' in p.stem.lower():
            continue
        words = re.split(r'[_ .-]+', p.stem.lower())
        size = max((int(w[:-1]) for w in words if re.fullmatch(r'\d+k', w)), default=0)
        words = [w for w in words if w and not re.fullmatch(r'(\d+k|lod\d+|\d+bit|raw|high|mid|low)', w)]
        for n in range(min(3, len(words)), 0, -1):
            alias = ''.join(words[-n:])
            if alias in ALIASES:
                break
        else:
            continue
        role = ALIASES[alias]
        key = '_'.join(words[:-n])
        rank = (alias != 'diffuse', size, p.suffix.lower() == '.exr', alias.endswith('gl'))
        if rank > ranks.get((key, role), ()):
            sets.setdefault(key, {})[role] = p
            ranks[key, role] = rank
    return sets


def choose_set(task, mesh, slot):
    if len(task.sets) == 1:
        return next(iter(task.sets.values()))

    def tokens(name):
        return set(re.findall('[a-z0-9]+', re.sub(r'\.\d{3}$', '', name.lower())))

    def score(key):
        words = tokens(key)
        return (len(words & tokens(slot)), len(words & tokens(mesh)), len(words & tokens(task.model.stem)))

    key = max(task.sets, key=score)
    if not any(score(key)) or sum(score(k) == score(key) for k in task.sets) != 1:
        raise ValueError(f'Cannot distinguish texture sets for {mesh} / {slot}')
    return task.sets[key]


def dimensions(meta, pixels):
    sizes = [meta.get('physicalSize')]
    sizes.extend(m.get('value') for m in meta.get('meta') or [] if m.get('key') in ('physicalSize', 'scanArea'))
    sizes.extend(m.get('physicalSize') for m in meta.get('maps') or [])
    for size in sizes:
        m = re.fullmatch(r'\s*([\d.]+)\s*[x×]\s*([\d.]+)\s*m?\s*', str(size), re.I)
        if m and min(float(m[1]), float(m[2])) > 0:
            return float(m[1]), float(m[2])
    return tuple(2 * v / max(pixels) for v in pixels)


def calibration(meta, path):
    # Resolve the downloaded map first. EXR and JPEG can have different biases.
    scale = meta.get('displacementScale', meta.get('displacement_scale'))
    bias = meta.get('displacementBias', meta.get('displacement_bias', .5))
    for row in meta.get('maps') or []:
        uri = row.get('uri')
        if uri and row.get('type') == 'displacement' and path.name.lower().endswith(Path(uri).name.lower()):
            scale, bias = row.get('scale', scale), row.get('bias', bias)
            break
    if scale is None:
        for tier, label in enumerate(('raw', 'high', 'mid', 'low')):
            if label in path.stem.lower().split('_'):
                scale = meta.get(f'displacement_scale_tier{tier}')
                bias = meta.get(f'displacement_bias_tier{tier}', bias)
    # Use the physical scan height to disambiguate centimeters and meters.
    for row in meta.get('meta') or []:
        if row.get('key') != 'height' or scale is None:
            continue
        m = re.fullmatch(r'\s*([\d.]+)\s*(mm|cm|m)\s*', str(row.get('value')))
        if m:
            height = float(m[1]) * {'mm': .001, 'cm': .01, 'm': 1}[m[2]]
            for unit in (.01, 1, .001):
                meters = float(scale) * unit
                if height > 0 and abs(meters - height) < height * .15:
                    return meters, float(bias)
    return 0.0, float(bias or 0)


def inventory(folder, paths):
    """Use the same member boundaries for ZIP entries and files on disk."""
    members = {}
    unsupported = set()
    sibling_models = set()
    metadata_dirs = set()
    for path in paths:
        if '__MACOSX' in path.parts or path.name.startswith('.'):
            continue
        ext = path.suffix.lower()
        if ext == '.json':
            metadata_dirs.add(path.parent)
            continue
        if ext not in IMAGES and ext not in OTHER_MODELS and ext != '.fbx':
            continue
        root = path.parent
        while root != folder and root.name.lower() in MEMBER_FOLDERS:
            root = root.parent
        if ext in OTHER_MODELS:
            unsupported.add(root)
            # Models may be one level below a sibling Textures directory.
            if root != folder and root.name.lower() in MODEL_FOLDERS:
                sibling_models.add(root.parent)
        members.setdefault(root, []).append(path)

    for root, files in members.items():
        fbx = any(p.suffix.lower() == '.fbx' and 'billboard' not in p.stem.lower() for p in files)
        blocked = not fbx and (root in sibling_models or root in unsupported
                               or any(parent in unsupported for parent in root.parents))
        yield root, files, fbx, blocked, root in metadata_dirs


def standalone(data):
    tags = data.get('semanticTags') or {}
    categories = data.get('assetCategories') or {}
    kind = str(tags.get('asset_type') or next(iter(categories), '')).lower()
    return kind in {'surface', 'material', 'decal'} or (not kind and 'decal' in (data.get('tags') or []))


def candidate(folder, paths, read_metadata):
    """Reject only packages with no usable FBX or independent texture set."""
    surface = False
    for root, files, fbx, blocked, has_meta in inventory(folder, paths):
        if fbx:
            return 'FBX'
        if not textures(files):
            continue
        if blocked:
            if not has_meta:
                continue
            try:
                if not standalone(read_metadata(root)):
                    continue
            except (ValueError, OSError, AttributeError, TypeError):
                continue
        surface = True
    return 'TEXTURES' if surface else None


def discover(folder, lod, warn, reject, archive_name=None):
    paths = (p for p in sorted(folder.rglob('*')) if p.is_file())
    for root, files, _, blocked, has_meta in inventory(folder, paths):
        try:
            if blocked and not (has_meta and textures(files) and standalone(metadata(root))):
                reject(f'{root.name}: unsupported model or associated textures (FBX only)')
                continue
            # A fresh retry directory may have a unique suffix. Keep that out
            # of fallback names and asset identifiers.
            fallback = archive_name if root == folder and archive_name else root.name
            yield from discover_member(root, files, lod, warn, reject, fallback)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            reject(f'{root.name}: {exc}')


def discover_member(root, files, lod, warn, reject, fallback):
    models = [p for p in files if p.suffix.lower() == '.fbx' and 'billboard' not in p.stem.lower()]
    sets = textures(files)
    if not sets and not models:
        return
    data = metadata(root)
    tags = data.get('semanticTags') or {}
    kind = str(tags.get('asset_type') or next(iter(data.get('assetCategories') or {}), '')).lower()
    name = str(tags.get('name') or data.get('name') or fallback)
    uid = str(data.get('id') or fallback)
    plant = 'plant' in kind or any('billboard' in p.stem.lower() for p in files)
    if models:
        families = {}
        for path in models:
            match = LOD.search(path.stem)
            family = LOD.sub('', path.stem).lower()
            families.setdefault(family, {})[int(match[1]) if match else 0] = path
        for levels in families.values():
            path = levels.get(lod, levels[min(levels)])
            variant = VAR.search(path.stem)
            label = name
            if variant:
                label += ' Var' + variant[1]
            elif len(families) > 1:
                label = LOD.sub('', path.stem)
            yield Task(label, uid, 'plant' if plant else 'mesh', data, sets, path)
    elif plant or kind in ('3d asset', '3d', '3d model'):
        raise ValueError(f'{name}: missing FBX')
    else:
        for key, maps in sets.items():
            if 'color' not in maps:
                reject(f'{name}: missing base color for {key}')
                continue
            decal = kind == 'decal' or (not kind and 'decal' in (data.get('tags') or []))
            if decal and 'alpha' not in maps:
                reject(f'{name}: missing decal opacity')
                continue
            if not kind and not decal and 'alpha' in maps:
                warn(f'{name}: uncertain asset type, kept as a masked material')
            label = name if len(sets) == 1 else f'{name} {key}'
            yield Task(label, uid, 'decal' if decal else 'surface', data, {key: maps})
