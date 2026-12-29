# SPDX-License-Identifier: MIT
"""由 render_daemon 用 Blender -b -P 启动。所有场景改动仅在本进程内生效。"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import statistics
import sys
import time
import traceback

import bpy
from mathutils import Vector


DEVICES = ("OPTIX", "CUDA", "CPU")
GROUND = ("车行道", "人行道", "慢行带", "连通路径", "入口铺地", "铺面层", "铺装",
          "路面", "车道缘面", "桥面", "五山地貌", "地形网格", "terrain", "ground",
          "sidewalk", "pavement", "road", "asphalt")
OBSTACLES = ("屋顶", "天台", "雨棚", "顶棚", "树", "冠层", "林下", "林缘", "草簇",
             "路灯", "灯杆", "栏杆", "箭头", "标牌", "roof", "tree", "canopy", "leaf")


def emit(**message):
    # Blender 日志可能没有以换行结束。
    print("\nSVJSON:" + json.dumps(message, ensure_ascii=True), flush=True)


def select_device(scene, start=0):
    for backend in DEVICES[start:]:
        if backend == "CPU":
            scene.cycles.device = "CPU"
            scene.cycles.denoiser = "OPENIMAGEDENOISE"
            return backend
        try:
            prefs = bpy.context.preferences.addons["cycles"].preferences
            prefs.compute_device_type = backend
            prefs.refresh_devices()
            for device in prefs.devices:
                device.use = device.type == backend
            if any(device.use for device in prefs.devices):
                scene.cycles.device = "GPU"
                scene.cycles.denoiser = "OPTIX" if backend == "OPTIX" else "OPENIMAGEDENOISE"
                return backend
        except (KeyError, TypeError, ValueError, RuntimeError, AttributeError):
            traceback.print_exc()


def is_ground(obj):
    name = obj.name.lower()
    return (any(tag in name for tag in GROUND)
            and not any(tag in name for tag in OBSTACLES))


def ground_at(scene, x, y):
    """沿射线穿过屋顶和树冠。R74 有负高程的下穿路，优先相信具名地表。"""
    depsgraph = bpy.context.evaluated_depsgraph_get()
    down = Vector((0.0, 0.0, -1.0))

    def sample(px, py):
        origin = Vector((px, py, 200.0))
        fallback = None
        for _ in range(48):
            hit, point, normal, _, obj, _ = scene.ray_cast(depsgraph, origin, down)
            if not hit or point.z < -30:
                break
            origin.z = point.z - 0.02
            if obj.hide_render or normal.z < 0.55 or point.z > 60:
                continue
            if is_ground(obj):
                return point.z, obj.name
            if (-5 <= point.z <= 60
                    and not any(tag in obj.name.lower() for tag in OBSTACLES)):
                fallback = point.z, obj.name
        return fallback

    hit = sample(x, y)
    if hit:
        return hit
    for radius in (1, 3):
        heights = []
        for i in range(8):
            angle = i * math.pi / 4
            nearby = sample(x + radius * math.cos(angle), y + radius * math.sin(angle))
            if nearby:
                heights.append(nearby[0])
        if heights:
            return statistics.median(heights), f"周边 {radius} m"
    return 0.0, None


def clip_modifier(obj):
    """在大网格和散布点的上游按距离裁切。原始顶点、属性与实例保持不变。"""
    group = bpy.data.node_groups.new("街景范围", "GeometryNodeTree")
    for direction in ("INPUT", "OUTPUT"):
        group.interface.new_socket(name="Geometry", in_out=direction, socket_type="NodeSocketGeometry")
    source = group.nodes.new("NodeGroupInput")
    target = group.nodes.new("NodeGroupOutput")
    position = group.nodes.new("GeometryNodeInputPosition")
    distance = group.nodes.new("ShaderNodeVectorMath")
    distance.operation = "DISTANCE"
    outside = group.nodes.new("ShaderNodeMath")
    outside.operation = "GREATER_THAN"
    outside.inputs[1].default_value = 550 / min(abs(v) for v in obj.matrix_world.to_scale())
    delete = group.nodes.new("GeometryNodeDeleteGeometry")
    delete.domain = "POINT"
    group.links.new(position.outputs[0], distance.inputs[0])
    group.links.new(distance.outputs["Value"], outside.inputs[0])
    group.links.new(outside.outputs[0], delete.inputs["Selection"])
    group.links.new(source.outputs[0], delete.inputs["Geometry"])
    group.links.new(delete.outputs["Geometry"], target.inputs[0])
    modifier = obj.modifiers.new("街景范围", "NODES")
    modifier.node_group = group
    obj.modifiers.move(len(obj.modifiers) - 1, 0)
    return distance.inputs[1], obj.matrix_world.inverted_safe()


class CampusRegion:
    """R74 以整校网格保存道路、地貌及植被。相邻机位共用同一片 Cycles 数据。"""

    def __init__(self, scene):
        self.bounds, self.centers = [], []
        self.cell = None
        if "校园车行道" not in scene.objects or len(scene.objects) < 10000:
            return
        # 释放其余季节和巡看工程独有的资源。只操作后台副本，不保存文件。
        bpy.data.batch_remove(ids=[s for s in bpy.data.scenes if s != scene])
        bpy.data.orphans_purge(do_recursive=True)
        bpy.context.view_layer.update()
        for obj in scene.objects:
            if obj.hide_render or obj.type == "CAMERA" or obj.name.startswith("母株"):
                continue
            if obj.type == "LIGHT" and obj.data.type == "SUN":
                continue
            if obj.type in ("MESH", "FONT", "CURVE", "CURVES"):
                a, b = Vector(obj.bound_box[0]), Vector(obj.bound_box[6])
                center = obj.matrix_world @ ((a + b) * 0.5)
                radius = obj.dimensions.length * 0.5
                if radius > 220 and obj.type == "MESH" and len(obj.data.vertices) > 100:
                    self.centers.append(clip_modifier(obj))
            else:
                center, radius = obj.matrix_world.translation, 25
            if radius < 450:
                self.bounds.append((obj, center.x, center.y, radius + (500 if radius > 5 else 250)))
            # 仅用原始铺装、道路与地貌构建视口射线索引，避免为每棵树建立 BVH。
            if not is_ground(obj):
                obj.hide_viewport = True

    def update(self, x, y):
        cell = (round(x / 100) * 100, round(y / 100) * 100)
        if cell == self.cell:
            return
        cx, cy = cell
        for obj, ox, oy, limit in self.bounds:
            hidden = math.hypot(ox - cx, oy - cy) > limit
            if obj.hide_render != hidden:
                obj.hide_render = hidden
        for socket, inverse in self.centers:
            socket.default_value = inverse @ Vector((cx, cy, 0))
        bpy.context.view_layer.update()
        self.cell = cell


class Streetview:
    def __init__(self):
        scene = self.scene = bpy.context.scene
        render = scene.render
        render.engine = "CYCLES"
        render.use_persistent_data = True
        render.use_border = render.use_crop_to_border = render.use_motion_blur = False
        render.film_transparent = render.use_sequencer = render.use_compositing = False
        render.resolution_percentage = 100
        render.pixel_aspect_x = render.pixel_aspect_y = 1
        render.image_settings.file_format = "JPEG"
        render.image_settings.color_mode = "RGB"
        render.image_settings.quality = 92
        render.use_simplify = True
        cycles = scene.cycles
        cycles.texture_limit_render = "2048"
        cycles.use_denoising = True
        cycles.use_adaptive_sampling = True
        cycles.adaptive_threshold = 0.06
        cycles.max_bounces = 6
        cycles.diffuse_bounces = 2
        cycles.glossy_bounces = 2
        cycles.transmission_bounces = 4
        cycles.transparent_max_bounces = 12
        cycles.volume_bounces = 0
        cycles.sample_clamp_indirect = 6
        self.region = CampusRegion(scene)
        self.device = select_device(scene)
        self.daylight = scene.world or bpy.data.worlds.new("街景日光")
        if not scene.world:
            self.daylight.color = (0.6, 0.75, 1.0)
        self.night = bpy.data.worlds.new("街景夜空")
        self.night.color = (0.012, 0.024, 0.065)
        self.suns = [(o, o.data.energy) for o in scene.objects
                     if o.type == "LIGHT" and o.data.type == "SUN"]
        self.exposure = scene.view_settings.exposure
        self.lighting = None
        # 巡看文件的时间线标记绑定了原相机，不能让渲染重新切回巡看机位。
        for marker in scene.timeline_markers:
            marker.camera = None
        camera = bpy.data.cameras.new("街景相机")
        camera.type = "PERSP"
        camera.sensor_fit = "HORIZONTAL"
        camera.lens_unit = "FOV"
        camera.clip_start, camera.clip_end = 0.04, 450
        self.camera = bpy.data.objects.new("街景相机", camera)
        scene.collection.objects.link(self.camera)
        scene.camera = self.camera

    def render(self, request):
        scene = self.scene
        x, y = request["x"], request["y"]
        self.region.update(x, y)
        ground_z, surface = ground_at(scene, x, y)
        z = ground_z + request.get("eye_height", 1.6)
        yr = math.radians(request["yaw_deg"])
        pr = math.radians(request.get("pitch_deg", -4.0))
        look = Vector((math.cos(yr) * math.cos(pr), math.sin(yr) * math.cos(pr), math.sin(pr)))
        self.camera.location = (x, y, z)
        self.camera.rotation_euler = look.to_track_quat("-Z", "Y").to_euler()
        self.camera.data.angle = math.radians(request.get("fov_deg", 68.0))
        tod = request.get("time_of_day", "day")
        if self.lighting != tod:
            night = tod == "night"
            scene.world = self.night if night else self.daylight
            scene.view_settings.exposure = self.exposure - (0.7 if night else 0)
            for sun, energy in self.suns:
                sun.data.energy = energy * (0.01 if night else 1)
            self.lighting = tod
        scene.render.resolution_x = request.get("width", 960)
        scene.render.resolution_y = request.get("height", 540)
        scene.cycles.samples = request.get("samples", 24)
        path = Path(request["out_path"]).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(f".{os.getpid()}.tmp.jpg")
        scene.render.filepath = str(temp)
        try:
            while True:
                try:
                    if "FINISHED" not in bpy.ops.render.render(write_still=True):
                        raise RuntimeError("Cycles 渲染取消")
                    break
                except RuntimeError:
                    if self.device == "CPU":
                        raise
                    traceback.print_exc()
                    self.device = select_device(scene, DEVICES.index(self.device) + 1)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
        return {"z": z, "ground_z": ground_z, "ground_object": surface}


def main():
    worker = Streetview()
    emit(event="ready", device=worker.device)
    for line in sys.stdin:
        started = time.monotonic()
        request_id = None
        try:
            request = json.loads(line)
            if request.get("cmd") == "quit":
                break
            request_id = request["id"]
            result = dict(ok=True, **worker.render(request))
        except Exception:
            traceback.print_exc()
            result = {"ok": False, "error": "街景渲染失败，请核对机位及缓存目录"}
        emit(event="done", id=request_id, device=worker.device,
             elapsed_ms=round((time.monotonic() - started) * 1000), **result)


if __name__ == "__main__":
    main()
