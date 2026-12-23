"""Megascans shaders for both local import sources."""
import re
import bpy
from .discovery import calibration


def build(task, maps, warn):
    mat = bpy.data.materials.new('Mat_' + task.name)
    mat.use_nodes = True
    tree = mat.node_tree
    tree.nodes.clear()
    link = tree.links.new

    def node(kind, x, y, label=''):
        n = tree.nodes.new('ShaderNode' + kind)
        n.location = x, y
        n.label = label
        return n

    shader = node('BsdfPrincipled', 0, 450)
    output = node('OutputMaterial', 1050, 450)
    mapping = node('Mapping', -1650, 500)
    link(node('TexCoord', -1850, 500).outputs['UV'], mapping.inputs['Vector'])
    textures = {}

    def texture(role, color=False):
        path = maps[role]
        image = bpy.data.images.load(str(path), check_existing=True)
        if not image.size[0]:
            raise ValueError(f'Cannot read {path.name}')
        if not color:
            image.colorspace_settings.name = 'Non-Color'
        elif path.suffix.lower() != '.exr':
            image.colorspace_settings.name = 'sRGB'
        n = node('TexImage', -1350, 600 - 340 * len(textures), role.title())
        textures[role] = n
        n.image = image
        link(mapping.outputs[0], n.inputs['Vector'])
        return n.outputs['Color']

    def separate(socket):
        n = node('SeparateColor', -1000, socket.node.location.y)
        link(socket, n.inputs[0])
        return n.outputs

    def scalar(key):
        return separate(texture(key))[0]

    def invert(socket):
        n = node('Math', -790, socket.node.location.y)
        n.operation = 'SUBTRACT'
        n.inputs[0].default_value = 1
        link(socket, n.inputs[1])
        return n.outputs[0]

    color = texture('color', True)
    packed = None
    if 'orm' in maps and not {'ao', 'metal', 'rough'} <= maps.keys():
        packed = separate(texture('orm'))
    ao = scalar('ao') if 'ao' in maps else packed[0] if packed else None
    if ao is not None:
        mix = node('Mix', -350, 600, 'Ambient Occlusion')
        mix.data_type = 'RGBA'
        mix.blend_type = 'MULTIPLY'
        mix.inputs[0].default_value = .5
        # Mix also has scalar and vector sockets named A/B.
        inputs = [s for s in mix.inputs if s.type == 'RGBA']
        link(color, inputs[0])
        link(ao, inputs[1])
        link(next(s for s in mix.outputs if s.type == 'RGBA'), shader.inputs['Base Color'])
    else:
        link(color, shader.inputs['Base Color'])

    if 'rough' in maps:
        link(scalar('rough'), shader.inputs['Roughness'])
    elif packed:
        link(packed[1], shader.inputs['Roughness'])
    elif 'gloss' in maps:
        link(invert(scalar('gloss')), shader.inputs['Roughness'])
    if 'metal' in maps:
        link(scalar('metal'), shader.inputs['Metallic'])
    elif packed:
        link(packed[2], shader.inputs['Metallic'])
    if 'spec' in maps:
        link(texture('spec', 'metal' not in maps and not packed), shader.inputs['Specular IOR Level'])
    if 'fuzz' in maps:
        link(scalar('fuzz'), shader.inputs['Sheen Weight'])
        link(color, shader.inputs['Sheen Tint'])
    if 'emission' in maps:
        link(texture('emission', True), shader.inputs['Emission Color'])
        shader.inputs['Emission Strength'].default_value = 5

    if 'normal' in maps:
        normal = texture('normal')
        if task.meta.get('flipnmapgreenchannel') is True or re.search(r'normal[_ -]?(dx|directx)', maps['normal'].stem, re.I):
            channels = separate(normal)
            combine = node('CombineColor', -550, normal.node.location.y)
            link(channels[0], combine.inputs[0])
            link(invert(channels[1]), combine.inputs[1])
            link(channels[2], combine.inputs[2])
            normal = combine.outputs[0]
        n = node('NormalMap', -280, normal.node.location.y)
        link(normal, n.inputs['Color'])
        link(n.outputs[0], shader.inputs['Normal'])

    if 'height' in maps and task.kind in ('mesh', 'surface'):
        scale, bias = calibration(task.meta, maps['height'])
        displacement = node('Displacement', 380, -700, 'Displacement' if scale else 'Unverified height')
        displacement.inputs['Scale'].default_value = scale
        displacement.inputs['Midlevel'].default_value = bias
        link(scalar('height'), displacement.inputs['Height'])
        link(displacement.outputs[0], output.inputs['Displacement'])
        if scale:
            mat.displacement_method = 'BOTH'
        else:
            warn(f'{task.name}: displacement scale left at zero')

    surface = shader.outputs[0]
    alpha = scalar('alpha') if 'alpha' in maps else None
    if alpha is not None:
        mat.surface_render_method = 'BLENDED' if task.kind == 'decal' else 'DITHERED'
    if task.kind == 'plant' and alpha is not None and 'leaf' in maps:
        leaf = node('BsdfTranslucent', 300, -180)
        link(texture('leaf', True), leaf.inputs['Color'])
        add = node('AddShader', 540, 80)
        link(surface, add.inputs[0])
        link(leaf.outputs[0], add.inputs[1])
        cutoff = node('Math', 305, 700, 'Leaf cutoff')
        cutoff.operation = 'GREATER_THAN'
        cutoff.inputs[1].default_value = .2
        link(alpha, cutoff.inputs[0])
        mask = node('MixShader', 790, 450)
        link(cutoff.outputs[0], mask.inputs[0])
        link(node('BsdfTransparent', 550, 350).outputs[0], mask.inputs[1])
        link(add.outputs[0], mask.inputs[2])
        surface = mask.outputs[0]
    else:
        if alpha is not None:
            link(alpha, shader.inputs['Alpha'])
        if 'leaf' in maps:
            link(texture('leaf', True), shader.inputs['Transmission Weight'])
        elif 'transmission' in maps:
            link(scalar('transmission'), shader.inputs['Transmission Weight'])
    link(surface, output.inputs['Surface'])
    return mat, tuple(textures['color'].image.size)
