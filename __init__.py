bl_info = {
    "name": "Megascan Batch Importer",
    "author": "CGMaterial",
    "version": (2, 0, 0),
    "blender": (5, 2, 0),
    "location": "View3D > N-Panel > Import Megascans",
    "description": "Batch import megascan assets to blender and mark as assets",
    "category": "Import-Export",
}

import bpy
import os
import uuid
import mathutils
import tempfile
import threading
import re
import time
import traceback
from collections import deque
from pathlib import Path

from . import catalogs, discovery, launcher, materials, storage


def file_stamp(path):
    if not path.exists():
        return None
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def refresh_asset_browsers():
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != 'FILE_BROWSER' or area.ui_type != 'ASSETS':
                continue
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if region:
                with bpy.context.temp_override(window=window, area=area, region=region):
                    if bpy.ops.asset.library_refresh.poll():
                        try:
                            bpy.ops.asset.library_refresh()
                        except RuntimeError as exc:
                            print(f'Megascans: asset refresh unavailable ({exc})')


def finish_in_empty_file(scene):
    # Keep plain values only. Loading the startup file invalidates the old
    # operator and scene, and changes the base directory of // paths.
    settings = {name: getattr(scene, name) for name in (
        'megascan_source', 'megascan_lod', 'megascan_update', 'megascan_status',
        'megascan_zip_storage', 'megascan_fab_storage', 'megascan_compress')}
    if scene.is_property_set('megascan_library_name'):
        settings['megascan_library_name'] = scene.megascan_library_name
    for name in ('megascan_folder_path', 'megascan_launcher_path', 'megascan_output_path',
                 'megascan_zip_output'):
        value = getattr(scene, name)
        settings[name] = str(Path(bpy.path.abspath(value)).resolve()) if value else ''

    def open_empty_file():
        result = bpy.ops.wm.read_homefile(load_ui=False, use_factory_startup=False, use_empty=True)
        if 'FINISHED' in result:
            current = bpy.context.scene or bpy.context.window_manager.windows[0].scene
            for name, value in settings.items():
                setattr(current, name, value)
            current.megascan_is_running = False
            current.megascan_delete_zips = False
            current.megascan_delete_extracted = False
            current.megascan_progress = 100
            print(f"Megascans: opened empty file. {settings['megascan_status']}")
            refresh_asset_browsers()
        else:
            print(f'Megascans: library saved, opening an empty file returned {result}')

    # Let the modal operator return FINISHED before replacing the scene.
    bpy.app.timers.register(open_empty_file, first_interval=0.0)


def clear_scene_data():
    """Cleans out old meshes, materials, and textures before processing a new zip."""
    if bpy.context.view_layer.objects.active and bpy.context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')

    bpy.ops.object.select_all(action='SELECT')
    bpy.ops.object.delete(use_global=False)

    data_blocks = [
        bpy.data.meshes, bpy.data.materials, bpy.data.images,
        bpy.data.cameras, bpy.data.textures, bpy.data.curves
    ]
    for block in data_blocks:
        for item in list(block):
            if item.library is None:
                block.remove(item, do_unlink=True)

    for col in list(bpy.data.collections):
        if col != bpy.context.scene.collection and col.library is None:
            bpy.data.collections.remove(col)


def render_custom_thumbnail(id_block, target_obj, save_path, is_material=False):
    """Isolates target asset and performs a high-speed optimized preview render snapshot."""
    scene = bpy.context.scene
    eevee = getattr(scene, "eevee", None)

    orig_settings = {
        "engine": scene.render.engine, "res_x": scene.render.resolution_x, "res_y": scene.render.resolution_y,
        "percentage": scene.render.resolution_percentage, "format": scene.render.image_settings.file_format,
        "filepath": scene.render.filepath, "camera": scene.camera, "transparent": scene.render.film_transparent,
        "world": scene.world,
        "passes": {key: getattr(scene.render, key) for key in ('use_compositing', 'use_sequencer')
                   if hasattr(scene.render, key)},
        "raytracing": getattr(eevee, "use_raytracing", False), "gtao": getattr(eevee, "use_gtao", False),
        "samples": getattr(eevee, "render_samples", getattr(eevee, "taa_render_samples", 64))
    }

    cam = track_empty = temp_world = None
    hidden_objects = []
    try:
        scene.render.engine = 'BLENDER_EEVEE'
        scene.render.resolution_x, scene.render.resolution_y = 256, 256
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = 'PNG'
        scene.render.film_transparent = True
        for key in orig_settings["passes"]:
            setattr(scene.render, key, False)

        if eevee:
            if hasattr(eevee, "use_raytracing"): eevee.use_raytracing = False
            if hasattr(eevee, "use_gtao"): eevee.use_gtao = False
            if hasattr(eevee, "render_samples"):
                eevee.render_samples = 1
            elif hasattr(eevee, "taa_render_samples"):
                eevee.taa_render_samples = 1

        temp_world = bpy.data.worlds.new("Temp_Thumbnail_World")
        scene.world = temp_world
        temp_world.use_nodes = True
        bg_node = temp_world.node_tree.nodes.get('Background')
        if bg_node:
            bg_node.inputs['Color'].default_value = (1.0, 1.0, 1.0, 1.0)
            bg_node.inputs['Strength'].default_value = 1.2

        for o in scene.objects:
            if o != target_obj and not o.hide_render:
                hidden_objects.append((o, o.hide_viewport))
                o.hide_render, o.hide_viewport = True, True

        bbox_corners = [target_obj.matrix_world @ mathutils.Vector(corner) for corner in target_obj.bound_box]
        center = sum(bbox_corners, mathutils.Vector()) / 8.0
        max_dim = max(target_obj.dimensions) or 1.0

        bpy.ops.object.camera_add()
        cam = bpy.context.active_object
        scene.camera = cam

        if is_material:
            cam.location = center + mathutils.Vector((0.0, 0.0, max_dim * 1.1))
            cam.rotation_euler = (0.0, 0.0, 0.0)
        else:
            cam.location = center + mathutils.Vector((max_dim * 1.2, -max_dim * 1.2, max_dim * 0.8))
            track_empty = bpy.data.objects.new("TrackTarget", None)
            scene.collection.objects.link(track_empty)
            track_empty.location = center
            track_constraint = cam.constraints.new(type='TRACK_TO')
            track_constraint.target, track_constraint.track_axis, track_constraint.up_axis = track_empty, 'TRACK_NEGATIVE_Z', 'UP_Y'

        bpy.context.view_layer.update()
        scene.render.filepath = save_path
        if 'FINISHED' not in bpy.ops.render.render(write_still=True) or not os.path.isfile(save_path):
            raise RuntimeError("Preview render did not produce an image")

        with bpy.context.temp_override(id=id_block):
            if 'FINISHED' not in bpy.ops.ed.lib_id_load_custom_preview(filepath=save_path):
                raise RuntimeError("Preview could not be assigned")

    finally:
        if cam is not None:
            bpy.data.objects.remove(cam, do_unlink=True)
        if track_empty is not None:
            bpy.data.objects.remove(track_empty, do_unlink=True)
        if temp_world is not None:
            bpy.data.worlds.remove(temp_world)
        for o, hidden in hidden_objects:
            o.hide_render, o.hide_viewport = False, hidden

        scene.render.engine = orig_settings["engine"]
        scene.render.resolution_x, scene.render.resolution_y = orig_settings["res_x"], orig_settings["res_y"]
        scene.render.resolution_percentage = orig_settings["percentage"]
        scene.render.image_settings.file_format = orig_settings["format"]
        scene.render.filepath, scene.camera = orig_settings["filepath"], orig_settings["camera"]
        scene.render.film_transparent, scene.world = orig_settings["transparent"], orig_settings["world"]
        for key, value in orig_settings["passes"].items():
            setattr(scene.render, key, value)

        if eevee:
            if hasattr(eevee, "use_raytracing"): eevee.use_raytracing = orig_settings["raytracing"]
            if hasattr(eevee, "use_gtao"): eevee.use_gtao = orig_settings["gtao"]
            if hasattr(eevee, "render_samples"):
                eevee.render_samples = orig_settings["samples"]
            elif hasattr(eevee, "taa_render_samples"):
                eevee.taa_render_samples = orig_settings["samples"]


class WM_OT_megascan_batch_processor(bpy.types.Operator):
    bl_idname = "wm.megascan_batch_processor"
    bl_label = "Batch Process Megascans"
    bl_description = "Clear the working scene and build the asset library. Use a dedicated Blender session"

    _timer = None
    jobs = []
    current_index = 0
    processing_state = 'START_ARCHIVE'

    # Non-blocking context state variables
    _extract_thread = None
    _task_queue = []
    grid_x = 0
    grid_y = 0
    spacing = 6.0
    items_per_row = 6

    @classmethod
    def poll(cls, context):
        return not context.scene.megascan_is_running

    def warn(self, message):
        self._warnings += 1
        print(f'Megascans: {message}')

    def reject_asset(self, reason):
        self._rejected += 1
        job = self.jobs[self.current_index]
        job['partial'] = True
        print(f"Megascans: skipped asset in {job['name']}: {reason}")

    def modal(self, context, event):
        scene = context.scene
        if event.type == 'ESC':
            self.cancel_cleanup(scene)
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'RUNNING_MODAL'}
        if self.current_index >= len(self.jobs):
            self.success_finalize(scene)
            return {'FINISHED'}

        job = self.jobs[self.current_index]
        try:
            if not self.process_tick(scene, job):
                return {'RUNNING_MODAL'}
        except launcher.Skip as exc:
            self._skipped += 1
            print(f"Skipped {job['name']}: {exc}")
            if str(exc) != 'unchanged':
                self.report({'WARNING'}, f"{job['name']}: {exc}")
        except Exception as exc:
            self._failed += 1
            traceback.print_exc()
            self.report({'WARNING'}, f"{job['name']}: {exc}")

        if self._needs_save and self.processing_state in {'PROCESS_QUEUE', 'SAVE_ARCHIVE'}:
            # Never clear a scene whose save or per-asset cleanup failed.
            self.cleanup(scene)
            scene.megascan_status = f"Could not finish saving {job['name']}. Working scene kept open."
            self.report({'ERROR'}, scene.megascan_status)
            return {'CANCELLED'}

        self.current_index += 1
        scene.megascan_progress = int(self.current_index / len(self.jobs) * 100)
        self.processing_state = 'START_ARCHIVE'
        return {'RUNNING_MODAL'}

    def process_tick(self, scene, job):
        if self.processing_state == 'START_ARCHIVE':
            self._started = time.perf_counter()
            self._preview_time = 0.0
            if job['type'] == 'FAB':
                scene.megascan_status = f"Reading {job['name']}"
                launcher.prepare(job, self._lod, self._update)
                self.processing_state = 'PREPARE_SCENE'
            else:
                scene.megascan_status = f"Checking ZIPs: {job['name']}"
                self._extract_thread = threading.Thread(target=storage.extract_archives, args=(job,))
                self._extract_thread.start()
                self.processing_state = 'CHECK_EXTRACT'

        elif self.processing_state == 'CHECK_EXTRACT':
            if self._extract_thread.is_alive():
                return False
            for issue in job.get('issues', []):
                self.reject_asset(issue)
            if 'skip' in job:
                raise launcher.Skip(job['skip'])
            if 'error' in job:
                raise RuntimeError(job['error'])
            self.processing_state = 'PREPARE_SCENE'

        elif self.processing_state == 'PREPARE_SCENE':
            self._task_queue = deque()
            for root in job.get('roots', [job['work_dir']]):
                count = len(self._task_queue)
                rejected = self._rejected
                archive_name = job.get('archive_names', {}).get(root)
                self._task_queue.extend(discovery.discover(
                    root, self._lod, self.warn, self.reject_asset, archive_name))
                if len(self._task_queue) == count and rejected == self._rejected:
                    self.reject_asset(f'{root.name}: no recognized assets')
            if not self._task_queue:
                raise launcher.Skip('no recognized assets')
            self._assets = []
            self._materials = {}
            self._needs_save = True
            clear_scene_data()
            self.grid_x, self.grid_y = 0, 0
            self.processing_state = 'PROCESS_QUEUE'

        elif self.processing_state == 'PROCESS_QUEUE':
            if self._task_queue:
                task = self._task_queue.popleft()
                scene.megascan_status = f"[{job['name']}] {task.name}"
                self.import_asset(task, job['type'] == 'FAB')
            elif not self._assets:
                self._needs_save = False
                raise launcher.Skip('no usable assets, existing output left untouched')
            else:
                if job['type'] != 'FAB':
                    members = sorted((category, asset['megascans_id'], asset.name)
                                     for category, asset in self._assets)
                    if job.get('partial') and any(tuple(old) not in members
                                                  for old in job.get('previous_members', [])):
                        self._needs_save = False
                        raise launcher.Skip('partial retry would lose existing assets, kept previous library')
                    job['state']['members'] = members
                self.processing_state = 'SAVE_ARCHIVE'

        elif self.processing_state == 'SAVE_ARCHIVE':
            scene.megascan_status = f"Saving {job['name']}.blend"
            self.save_job(job)
            self._needs_save = False
            print(f"Megascans: {job['name']} | {len(self._assets)} assets | "
                  f"{time.perf_counter() - self._started:.2f}s total | {self._preview_time:.2f}s previews")
            return True
        return False

    def import_asset(self, task, fab):
        if fab and not task.sets:
            self.reject_asset(f'{task.name}: no recognized textures')
            return
        if task.sets and not any('color' in maps for maps in task.sets.values()):
            self.reject_asset(f'{task.name}: no recognized base color')
            return

        # A failed FBX or shader build can leave objects and materials behind.
        # Only remove data created for this task, including partial asset marks.
        groups = (bpy.data.objects, bpy.data.collections, bpy.data.meshes,
                  bpy.data.materials, bpy.data.images, bpy.data.armatures,
                  bpy.data.actions, bpy.data.lights, bpy.data.cameras)
        before = [set(group) for group in groups]
        asset_count = len(self._assets)
        cached = set(self._materials)
        try:
            self.process_single_task_item(task, before[0])
        except Exception as exc:
            self.reject_asset(f'{task.name}: {exc}')
            del self._assets[asset_count:]
            for key in self._materials.keys() - cached:
                del self._materials[key]
            created = [block for group, original in zip(groups, before)
                       for block in group if block not in original
                       and not (isinstance(block, bpy.types.Image) and block.source == 'VIEWER')]
            if created:
                bpy.data.batch_remove(ids=created)

    def material(self, task, maps):
        if 'color' not in maps:
            raise ValueError(f'{task.name}: missing base color')
        key = (task.kind, tuple(sorted(maps.items())))
        if key not in self._materials:
            result = materials.build(task, maps, self.warn)
            if self.jobs[self.current_index]['storage'] == 'PACKED':
                for node in result[0].node_tree.nodes:
                    if node.type == 'TEX_IMAGE' and node.image and not node.image.packed_file:
                        node.image.pack()
                        if not node.image.packed_file:
                            raise RuntimeError(f'Cannot pack {node.image.name}')
            self._materials[key] = result
        return self._materials[key]

    def mark(self, asset, target, category, task):
        asset.asset_mark()
        asset['megascans_id'] = task.uid
        if task.model:
            asset['megascans_variant'] = discovery.LOD.sub('', task.model.stem)
        self._assets.append((category, asset))
        # Never reuse a path, even for identical asset names in different files.
        path = Path(self._thumbs.name) / f'{category}_{uuid.uuid4().hex}.png'
        bpy.context.view_layer.update()
        start = time.perf_counter()
        try:
            render_custom_thumbnail(asset, target, str(path), is_material=category != 'Meshes')
        except Exception as exc:
            self.warn(f'{asset.name}: automatic preview fallback ({exc})')
            asset.asset_generate_preview()
        finally:
            self._preview_time += time.perf_counter() - start

    def process_single_task_item(self, task, existing_objects):
        position = mathutils.Vector((self.grid_x * self.spacing, self.grid_y * self.spacing, 0))
        if task.model:
            bpy.ops.object.select_all(action='DESELECT')
            try:
                bpy.ops.wm.fbx_import(filepath=str(task.model))
            except AttributeError:
                bpy.ops.import_scene.fbx(filepath=str(task.model))
            imported = [obj for obj in bpy.context.scene.objects if obj not in existing_objects]
            meshes = [obj for obj in imported if obj.type == 'MESH']
            if not meshes:
                raise ValueError(f'{task.model.name}: no mesh imported')
            roots = [obj for obj in imported if obj.parent is None]
            offset = position - roots[0].location if len(roots) == 1 else position
            for obj in roots:
                obj.location += offset

            # An individual mesh asset must retain the FBX root's unit and axis
            # conversion even when the parent isn't dragged into the new scene.
            if any(obj.parent for obj in meshes) and all(
                obj.type in {'EMPTY', 'MESH'} and not obj.animation_data and not obj.constraints
                for obj in imported
            ):
                bpy.context.view_layer.update()
                worlds = [(obj, obj.matrix_world.copy()) for obj in meshes if obj.parent]
                for obj, world in worlds:
                    obj.parent = None
                    obj.matrix_world = world
                bpy.context.view_layer.update()

            bpy.ops.object.select_all(action='DESELECT')
            for obj in meshes:
                obj.select_set(True)
            bpy.context.view_layer.objects.active = meshes[0]
            bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
            for obj in meshes:
                if task.sets:
                    if not obj.material_slots:
                        maps = discovery.choose_set(task, obj.name, '')
                        obj.data.materials.append(self.material(task, maps)[0])
                    else:
                        for slot in obj.material_slots:
                            maps = discovery.choose_set(task, obj.name, slot.name)
                            slot.material = self.material(task, maps)[0]
                obj.name = task.name if len(meshes) == 1 else f'{task.name} {obj.name}'
            for obj in meshes:
                self.mark(obj, obj, 'Meshes', task)
        else:
            mat, pixels = self.material(task, next(iter(task.sets.values())))
            bpy.ops.mesh.primitive_plane_add(size=2)
            plane = bpy.context.active_object
            plane.location = position
            plane.name = f'Plane_{task.name}'
            plane.data.materials.append(mat)
            if task.kind == 'decal':
                width, height = discovery.dimensions(task.meta, pixels)
                for v in plane.data.vertices:
                    v.co.x *= width / 2
                    v.co.y *= height / 2
                plane.data.update()
                plane.name = task.name
                plane.visible_shadow = False
                self.mark(plane, plane, 'Decals', task)
            else:
                mat.name = task.name
                self.mark(mat, plane, 'Materials', task)

        self.grid_x += 1
        if self.grid_x >= self.items_per_row:
            self.grid_x = 0
            self.grid_y += 1

    def save_job(self, job):
        if not self._assets:
            raise launcher.Skip('no assets to save')
        if job['type'] == 'FAB':
            if launcher.signature(job['work_dir']) != job['state']['signature']:
                raise launcher.Skip('download changed while processing')
        else:
            for archive, original in job['archives'].items():
                if storage.stamp(archive) != original:
                    raise launcher.Skip(f'{archive.name} changed during processing')
        target = job['blend']
        if file_stamp(target) != job['stamp']:
            raise launcher.Skip('output changed while processing')
        with storage.texture_paths(job, self._assets):
            self.save_library(job, target)
        if job.get('partial'):
            job['state']['partial'] = True
        launcher.save_record(job)
        if job['type'] != 'FAB':
            storage.cleanup_archives(job, self.warn)
        self._saved += len(self._assets)

    def save_library(self, job, target):
        catalog_changes = catalogs.assign(self.output, self._assets, job['group'])
        # Keep the previous blend intact until the entire replacement is saved.
        with tempfile.TemporaryDirectory(dir=self.output, prefix='.megascans-') as folder:
            scene = bpy.context.scene
            scene.megascan_is_running = False
            # Never carry destructive options into a generated blend file.
            scene.megascan_delete_zips = False
            scene.megascan_delete_extracted = False
            try:
                for attempt in range(3):
                    staged = Path(folder) / (target.name if not attempt else f'retry-{attempt}.blend')
                    if 'FINISHED' not in bpy.ops.wm.save_as_mainfile(
                            filepath=str(staged), copy=True, relative_remap=False, compress=job['compress']):
                        raise RuntimeError('Save cancelled')
                    if file_stamp(target) != job['stamp']:
                        raise launcher.Skip('output changed while saving')
                    if catalogs.publish(*catalog_changes):
                        break
                else:
                    raise RuntimeError('Catalog IDs kept changing during save')
            finally:
                scene.megascan_is_running = True
                scene.megascan_delete_zips = job['remove_archives']
                scene.megascan_delete_extracted = job['remove_extracted']
            os.replace(staged, target)

    def invoke(self, context, event):
        scene = context.scene
        message = "This clears the current scene and its data. Use a dedicated Blender session."
        if scene.megascan_source == 'ZIP':
            cleanup = []
            if scene.megascan_delete_zips:
                cleanup.append("original ZIPs")
            if scene.megascan_delete_extracted and scene.megascan_zip_storage != 'ORIGINAL':
                cleanup.append("new extraction folders")
            if cleanup:
                message += " After saving, permanently delete " + " and ".join(cleanup) + "."
        return context.window_manager.invoke_confirm(
            self, event, title="Process Megascans in this session?",
            message=message,
            confirm_text="Clear Scene and Process")

    def execute(self, context):
        scene = context.scene
        if scene.megascan_is_running:
            return {'CANCELLED'}
        fab = scene.megascan_source == 'FAB'
        raw = scene.megascan_launcher_path if fab else scene.megascan_folder_path
        mode = scene.megascan_fab_storage if fab else scene.megascan_zip_storage
        destination = scene.megascan_output_path if fab else (scene.megascan_zip_output.strip() or raw)
        if not raw.strip() or not destination.strip():
            self.report({'ERROR'}, 'Select the required folders first.')
            return {'CANCELLED'}
        source = Path(bpy.path.abspath(raw)).resolve()
        self.output = Path(bpy.path.abspath(destination)).resolve()
        if not source.is_dir():
            self.report({'ERROR'}, 'Source folder does not exist.')
            return {'CANCELLED'}
        if fab and (source == self.output or source in self.output.parents or self.output in source.parents):
            self.report({'ERROR'}, 'Choose separate non-overlapping source and output folders.')
            return {'CANCELLED'}

        self.jobs = []
        self._needs_save = False
        self._saved = self._warnings = self._failed = self._skipped = self._rejected = 0
        self._lod = scene.megascan_lod
        self._update = scene.megascan_update
        try:
            self.output.mkdir(parents=True, exist_ok=True)
            for path in sorted(source.iterdir()):
                if path.is_symlink() or path.name.startswith('.') or path == self.output:
                    continue
                if fab and path.is_dir():
                    kind = 'FAB'
                    name = path.name
                    group = re.sub(r'-[0-9a-fA-F]{8}$', '', name)
                elif not fab and path.is_file() and path.suffix.lower() == '.zip':
                    kind = 'ROOT_ZIP'
                    name = path.stem
                    group = name
                elif not fab and path.is_dir() and any(
                        p.is_file() and p.suffix.lower() == '.zip' for p in path.iterdir()):
                    kind = 'SUBFOLDER'
                    name = group = path.name
                else:
                    continue
                target = self.output / (name + '.blend')
                if target.is_symlink() or (not fab and target.exists() and not self._update):
                    continue
                if bpy.data.filepath and Path(bpy.data.filepath).resolve() == target:
                    self.report({'ERROR'}, 'Open a dedicated empty session before rebuilding this library.')
                    return {'CANCELLED'}
                self.jobs.append(dict(
                    type=kind, name=name, group=group, path=path, blend=target,
                    stamp=file_stamp(target), work_dir=source / name,
                    storage=mode, compress=scene.megascan_compress, lod=self._lod, update=self._update,
                    remove_archives=not fab and scene.megascan_delete_zips,
                    remove_extracted=not fab and mode != 'ORIGINAL' and scene.megascan_delete_extracted))
        except OSError as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}

        if not self.jobs:
            self.report({'INFO'}, 'No new packages found.')
            return {'CANCELLED'}

        libraries = context.preferences.filepaths.asset_libraries
        library_name = scene.megascan_library_name.strip() or 'Megascans'
        library = next((lib for lib in libraries if lib.path and
                        Path(bpy.path.abspath(lib.path)).resolve() == self.output), None)
        if library is None:
            libraries.new(name=library_name).path = str(self.output)
        elif (scene.is_property_set('megascan_library_name') and
              scene.megascan_library_name.strip() and library.name != library_name):
            library.name = library_name
        self._thumbs = tempfile.TemporaryDirectory(prefix='megascans-previews-')
        self.current_index = 0
        self.processing_state = 'START_ARCHIVE'
        scene.megascan_is_running, scene.megascan_progress = True, 0
        self._timer = context.window_manager.event_timer_add(0.02, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def cleanup(self, scene):
        self._thumbs.cleanup()
        if self._timer:
            bpy.context.window_manager.event_timer_remove(self._timer)
        scene.megascan_is_running = False

    def cancel_cleanup(self, scene):
        self.cleanup(scene)
        scene.megascan_status = "Cancelled Operations"
        self.report({'WARNING'}, "Process stopped by user request.")

    def success_finalize(self, scene):
        self.cleanup(scene)
        scene.megascan_progress = 100
        scene.megascan_status = (f'{self._saved} assets saved, {self._rejected} skipped | '
                                 f'{self._skipped} packages skipped, {self._failed} failed | '
                                 f'{self._warnings} warnings')
        if self._saved and not self._needs_save:
            finish_in_empty_file(scene)
        elif self._saved:
            refresh_asset_browsers()
        self.report({'WARNING' if self._failed or self._warnings or self._rejected else 'INFO'},
                    scene.megascan_status)


class VIEW3D_PT_megascan_batch_panel(bpy.types.Panel):
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Megascans'
    bl_label = "Megascan Batch Importer"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        running = scene.megascan_is_running
        fab = scene.megascan_source == 'FAB'

        source = layout.row(align=True)
        source.enabled = not running
        source.scale_y = 1.15
        source.prop(scene, "megascan_source", expand=True)

        paths = layout.column(align=True)
        paths.enabled = not running
        paths.label(text="Fab Library Folder" if fab else "ZIP Folder")
        paths.prop(scene, "megascan_launcher_path" if fab else "megascan_folder_path", text="")
        paths.separator(factor=0.5)
        paths.label(text="Output Folder" if fab else "Output Folder (optional)")
        paths.prop(scene, "megascan_output_path" if fab else "megascan_zip_output", text="")

        layout.separator()
        if running:
            layout.label(text=scene.megascan_status)
            layout.progress(factor=scene.megascan_progress / 100.0,
                            text=f"{scene.megascan_progress}%    Esc to cancel")
        else:
            action = layout.row()
            action.scale_y = 1.35
            action.operator("wm.megascan_batch_processor", text="Start Batch Process", icon='PLAY')

        header, body = layout.panel("MEGASCAN_import_settings", default_closed=True)
        header.label(text="Settings")
        if body is None:
            return

        body.enabled = not running
        fields = body.column()
        fields.use_property_split = True
        fields.use_property_decorate = False
        fields.prop(scene, "megascan_library_name")
        fields.prop(scene, "megascan_fab_storage" if fab else "megascan_zip_storage", text="Textures")
        fields.prop(scene, "megascan_lod", text="LOD")

        options = body.column(align=True)
        options.prop(scene, "megascan_compress")
        options.prop(scene, "megascan_update")
        if not fab:
            body.separator()
            cleanup = body.column(align=True)
            cleanup.label(text="Cleanup")
            cleanup.prop(scene, "megascan_delete_zips")
            row = cleanup.row()
            row.enabled = scene.megascan_zip_storage != 'ORIGINAL'
            row.prop(scene, "megascan_delete_extracted")


classes = (WM_OT_megascan_batch_processor, VIEW3D_PT_megascan_batch_panel)


STORAGE_MODES = (
    ('PACKED', "Packed", "Embed used textures in each blend file"),
    ('ORIGINAL', "External – Original", "Link directly to extracted or launcher textures"),
    ('ORGANIZED', "External – Organized", "Copy used textures to the output Textures folder with relative links"),
)


def storage_changed(scene, context):
    if scene.megascan_zip_storage == 'ORIGINAL':
        scene.megascan_delete_extracted = False


def register():
    for cls in classes:
        bpy.utils.register_class(cls)

    bpy.types.Scene.megascan_zip_output = bpy.props.StringProperty(
        name="ZIP Output Folder", description="Leave empty to save alongside the ZIPs", subtype='DIR_PATH')
    bpy.types.Scene.megascan_library_name = bpy.props.StringProperty(
        name="Library Name", default="Megascans",
        description="Name in the Asset Browser. Edit to rename the library at the output folder")
    bpy.types.Scene.megascan_compress = bpy.props.BoolProperty(
        name="Compress Blend Files", description="Use Blender file compression when saving", default=False)
    bpy.types.Scene.megascan_delete_zips = bpy.props.BoolProperty(
        name="Delete Original ZIPs", description="Permanently delete ZIPs after a complete successful import",
        default=False, options={'SKIP_SAVE'})
    bpy.types.Scene.megascan_delete_extracted = bpy.props.BoolProperty(
        name="Delete Extracted Folders", description="Delete folders extracted by this run after saving. External Original requires these folders",
        default=False, options={'SKIP_SAVE'})
    bpy.types.Scene.megascan_zip_storage = bpy.props.EnumProperty(
        name="Texture Storage", items=STORAGE_MODES, default='ORIGINAL', update=storage_changed)
    bpy.types.Scene.megascan_fab_storage = bpy.props.EnumProperty(
        name="Texture Storage", items=STORAGE_MODES, default='PACKED')
    bpy.types.Scene.megascan_source = bpy.props.EnumProperty(
        name="Source", items=[('ZIP', "ZIP Archives", "Import ZIP archives from the selected folder"),
                              ('FAB', "Fab Library", "Read Epic launcher downloads")], default='ZIP')
    bpy.types.Scene.megascan_launcher_path = bpy.props.StringProperty(
        name="Fab Library Folder", description="Read downloads from the Epic Games Launcher FabLibrary folder",
        subtype='DIR_PATH')
    bpy.types.Scene.megascan_output_path = bpy.props.StringProperty(
        name="Output Folder", description="Save the Blender asset library outside the Fab Library folder",
        subtype='DIR_PATH')
    bpy.types.Scene.megascan_update = bpy.props.BoolProperty(
        name="Update Changed Assets", default=False, options={'SKIP_SAVE'},
        description="Retry partial imports and rebuild changed packages, replacing local edits to their blend files")
    bpy.types.Scene.megascan_lod = bpy.props.IntProperty(
        name="Preferred LOD", default=0, min=0, max=9,
        description="Choose one level per variation, using the most detailed available as fallback")
    bpy.types.Scene.megascan_folder_path = bpy.props.StringProperty(
        name="Source Folder", description="Path to directory containing asset archives",
        default=r"", subtype='DIR_PATH'
    )
    bpy.types.Scene.megascan_progress = bpy.props.IntProperty(name="Progress Percentage", default=0, min=0, max=100)
    bpy.types.Scene.megascan_status = bpy.props.StringProperty(name="Current Status", default="Idle")
    bpy.types.Scene.megascan_is_running = bpy.props.BoolProperty(name="Engine Running Status State", default=False, options={'SKIP_SAVE'})


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)

    del bpy.types.Scene.megascan_zip_storage
    del bpy.types.Scene.megascan_fab_storage
    del bpy.types.Scene.megascan_zip_output
    del bpy.types.Scene.megascan_library_name
    del bpy.types.Scene.megascan_compress
    del bpy.types.Scene.megascan_delete_zips
    del bpy.types.Scene.megascan_delete_extracted
    del bpy.types.Scene.megascan_source
    del bpy.types.Scene.megascan_launcher_path
    del bpy.types.Scene.megascan_output_path
    del bpy.types.Scene.megascan_update
    del bpy.types.Scene.megascan_lod
    del bpy.types.Scene.megascan_folder_path
    del bpy.types.Scene.megascan_progress
    del bpy.types.Scene.megascan_status
    del bpy.types.Scene.megascan_is_running


if __name__ == "__main__":
    register()
