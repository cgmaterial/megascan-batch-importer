"""Temporary EEVEE studio shared by the assets in one output file."""
from math import atan2, hypot, pi

import bmesh
import bpy
from mathutils import Quaternion, Vector


def build_sphere(mesh):
    """Project a quad grid onto a sphere viewed from +Z."""
    bm = bmesh.new()
    try:
        bmesh.ops.create_cube(bm, size=2)
        bmesh.ops.subdivide_edges(bm, edges=list(bm.edges), cuts=31, use_grid_fill=True)
        uv = bm.loops.layers.uv.new('UVMap')
        for vert in bm.verts:
            vert.co.normalize()
        # Azimuthal equidistant mapping keeps the visible hemisphere continuous.
        # Only the hidden south pole needs a separate UV for each adjacent face.
        for face in bm.faces:
            face.smooth = True
            for loop in face.loops:
                x, y, z = loop.vert.co
                radius = hypot(x, y)
                angle = atan2(radius, z)
                if not radius and z < 0:
                    x, y, _ = face.calc_center_median()
                    radius = hypot(x, y)
                scale = angle / (pi * radius) if radius else 0
                loop[uv].uv = (.5 + x * scale, .5 + y * scale)
        bm.to_mesh(mesh)
    finally:
        bm.free()


class Studio:
    def __init__(self, with_materials):
        self.ids = []
        try:
            self.scene = self.new(bpy.data.scenes)
            scene = self.scene
            render = scene.render
            render.engine = 'BLENDER_EEVEE'
            render.resolution_x = render.resolution_y = 312
            render.resolution_percentage = 100
            render.image_settings.file_format = 'PNG'
            render.image_settings.color_mode = 'RGBA'
            render.film_transparent = True
            if hasattr(scene.eevee, 'use_raytracing'):
                scene.eevee.use_raytracing = False
            if hasattr(scene.eevee, 'render_samples'):
                scene.eevee.render_samples = 4
            else:
                scene.eevee.taa_render_samples = 4
            view = scene.view_settings
            view.view_transform = 'AgX'
            view.look = 'None'
            view.exposure, view.gamma = 0.25, 1

            scene.world = self.new(bpy.data.worlds)
            scene.world.use_nodes = True
            tree = scene.world.node_tree
            background = next(node for node in tree.nodes if node.type == 'BACKGROUND')
            background.inputs['Color'].default_value = (.24, .24, .24, 1)

            self.camera = self.object(self.new(bpy.data.cameras))
            self.camera.data.type = 'ORTHO'
            scene.camera = self.camera
            self.lights = []
            for offset, power, size, shadows in (
                ((-1.4, 1.8, 1.6), 105, 1.6, True),
                ((1.6, .3, 1.4), 24, 2.0, False),
                ((1.2, 1.4, -1.3), 75, 1.2, False),
            ):
                light = self.object(self.new(bpy.data.lights, 'AREA'))
                light.data.use_shadow = shadows
                self.lights.append((light, Vector(offset), power, size))

            if with_materials:
                mesh = self.new(bpy.data.meshes)
                build_sphere(mesh)
                self.sphere = self.new(bpy.data.objects, mesh)
        except Exception:
            self.close()
            raise

    def new(self, collection, *args):
        block = collection.new('Megascans Preview', *args)
        self.ids.append(block)
        return block

    def object(self, data):
        obj = self.new(bpy.data.objects, data)
        self.scene.collection.objects.link(obj)
        return obj

    def close(self):
        if self.ids:
            bpy.data.batch_remove(ids=self.ids)
            self.ids.clear()

    def frame(self, target, category, plant):
        rotation = Quaternion()
        if category == 'Meshes':
            direction = Vector((1, -1, .38 if plant else .75))
            rotation = direction.to_track_quat('Z', 'Y')
        if category == 'Materials':
            center, span, depth = Vector((0, 0, 0)), 2, 2
        else:
            # Fit in camera axes, including depth for near/far clipping.
            transform = rotation.inverted().to_matrix().to_4x4() @ target.matrix_world
            points = [transform @ Vector(corner) for corner in target.bound_box]
            low = Vector(tuple(map(min, zip(*points))))
            high = Vector(tuple(map(max, zip(*points))))
            center = rotation @ ((low + high) * .5)
            extent = high - low
            span = max(extent.x, extent.y, .001)
            depth = extent.z
        distance = max(span, depth, .01)
        camera = self.camera
        camera.rotation_euler = rotation.to_euler()
        camera.location = center + rotation @ Vector((0, 0, distance * 3))
        camera.data.ortho_scale = span / .84
        camera.data.clip_start = distance * .05
        camera.data.clip_end = distance * 6

        for light, offset, power, size in self.lights:
            delta = rotation @ offset * distance
            light.location = center + delta
            light.rotation_euler = delta.to_track_quat('Z', 'Y').to_euler()
            light.data.size = size * distance
            light.data.energy = power * distance ** 2

    def render(self, asset, target, category, plant, path):
        material = category == 'Materials'
        if material:
            target = self.sphere
        self.frame(target, category, plant)
        objects = self.scene.collection.objects
        objects.link(target)
        try:
            if material:
                target.data.materials.append(asset)
            self.scene.render.filepath = str(path)
            result = bpy.ops.render.render(scene=self.scene.name, write_still=True)
            if 'FINISHED' not in result or not path.is_file():
                raise RuntimeError('Preview render did not produce an image')
            with bpy.context.temp_override(id=asset):
                if 'FINISHED' not in bpy.ops.ed.lib_id_load_custom_preview(filepath=str(path)):
                    raise RuntimeError('Preview could not be assigned')
        finally:
            objects.unlink(target)
            if material:
                target.data.materials.clear()
