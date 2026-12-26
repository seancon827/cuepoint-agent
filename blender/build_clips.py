"""
Builds an original, stylized 2-deck DJ controller in Blender and renders one short
vertical (1080x1920) clip per DJ technique into a folder of PNG frames.
encode_clips.sh then turns the frames into the MP4s in assets/clips/ that the agent uses.

Run it on a Mac or PC with Blender 4.2 or newer (it is not run on GitHub):
    blender -b -P blender/build_clips.py -- --out build/clips
    blender -b -P blender/build_clips.py -- --out build/test --only eq_low,overview --frames 90 --scale 0.5
"""

import math
import sys
from contextlib import contextmanager

import bpy

FPS = 30
SECONDS = 6
N = FPS * SECONDS            # frames per clip
BPM = 124
BEAT = 60 / BPM * FPS        # frames per beat (~14.5)
TOP = 0.042                  # height of the controller's top surface
YELLOW = (1.0, 0.77, 0.09)
WHITE = (1.0, 1.0, 1.0)

# ---------------------------------------------------------------- arguments

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []


def arg(name, default=None):
    return argv[argv.index(name) + 1] if name in argv else default


OUT = arg("--out", "build/clips")
ONLY = arg("--only")
ONLY = set(ONLY.split(",")) if ONLY else None
SINGLE_FRAME = arg("--frames")          # render only this frame (for framing checks)
SCALE = float(arg("--scale", "1"))      # resolution scale for quick tests
SAMPLES = int(arg("--samples", "32"))
STILLS = "--stills" in argv             # carousel stills: two frames per clip + where the focus controls are
WIDTH = int(arg("--width", "1080"))
HEIGHT = int(arg("--height", "1920"))
LENS_MUL = float(arg("--lens-mul", "1"))  # >1 zooms in (stills are less tall than the 9:16 clips)

# ---------------------------------------------------------------- helpers

ANIMATED_OBJECTS = []   # (obj, rest location, rest rotation, rest scale)
ANIMATED_MATS = []      # (material, rest emission strength, rest mix factor)


@contextmanager
def linear_keys():
    prefs = bpy.context.preferences.edit
    old = prefs.keyframe_new_interpolation_type
    prefs.keyframe_new_interpolation_type = 'LINEAR'
    try:
        yield
    finally:
        prefs.keyframe_new_interpolation_type = old


def principled(m):
    if m.node_tree is None:
        try:
            m.use_nodes = True
        except Exception:
            pass
    for n in m.node_tree.nodes:
        if n.type == 'BSDF_PRINCIPLED':
            return n
    return m.node_tree.nodes.new("ShaderNodeBsdfPrincipled")


def material(name, base=(0.02, 0.02, 0.02), metal=0.0, rough=0.5, emit=(0, 0, 0), strength=0.0,
             animated=False):
    m = bpy.data.materials.new(name)
    b = principled(m)
    b.inputs["Base Color"].default_value = (*base, 1)
    b.inputs["Metallic"].default_value = metal
    b.inputs["Roughness"].default_value = rough
    b.inputs["Emission Color"].default_value = (*emit, 1)
    b.inputs["Emission Strength"].default_value = strength
    if animated:
        ANIMATED_MATS.append((m, strength, None))
    return m


def glow_ring_material(name, color):
    """Emission that fades to fully transparent (for the echo-out ripples)."""
    m = bpy.data.materials.new(name)
    principled(m)
    nt = m.node_tree
    for n in list(nt.nodes):
        if n.type != 'OUTPUT_MATERIAL':
            nt.nodes.remove(n)
    out = next(n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL')
    tr = nt.nodes.new("ShaderNodeBsdfTransparent")
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (*color, 1)
    em.inputs["Strength"].default_value = 6
    mix = nt.nodes.new("ShaderNodeMixShader")
    mix.inputs["Fac"].default_value = 0.0
    nt.links.new(tr.outputs[0], mix.inputs[1])
    nt.links.new(em.outputs[0], mix.inputs[2])
    nt.links.new(mix.outputs[0], out.inputs["Surface"])
    try:
        m.surface_render_method = 'BLENDED'
    except Exception:
        m.blend_method = 'BLEND'
    ANIMATED_MATS.append((m, None, 0.0))
    return m


def set_glow(m, value, frame):
    """Keyframe a material's glow (emission strength, or the mix factor for ripple rings)."""
    nodes = m.node_tree.nodes
    mix = next((n for n in nodes if n.type == 'MIX_SHADER'), None)
    if mix is not None:
        sock = mix.inputs["Fac"]
    else:
        sock = principled(m).inputs["Emission Strength"]
    sock.default_value = value
    sock.keyframe_insert("default_value", frame=frame)


def track(obj):
    ANIMATED_OBJECTS.append((obj, tuple(obj.location), tuple(obj.rotation_euler), tuple(obj.scale)))
    return obj


def smooth(obj, angle=0.6):
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    try:
        bpy.ops.object.shade_smooth_by_angle(angle=angle)
    except Exception:
        try:
            bpy.ops.object.shade_smooth()
        except Exception:
            pass
    obj.select_set(False)


def bevel(obj, width, segments=3):
    mod = obj.modifiers.new("bevel", 'BEVEL')
    mod.width = width
    mod.segments = segments
    mod.limit_method = 'ANGLE'
    return mod


def cylinder(name, r, depth, loc, mat, verts=48, parent=None, bev=0.0):
    bpy.ops.mesh.primitive_cylinder_add(vertices=verts, radius=r, depth=depth, location=loc)
    o = bpy.context.active_object
    o.name = name
    o.data.materials.append(mat)
    if bev:
        bevel(o, bev)
    smooth(o)
    if parent:
        o.parent = parent
        o.location = (loc[0] - parent.location[0], loc[1] - parent.location[1], loc[2] - parent.location[2])
    return o


def box(name, size, loc, mat, bev=0.0, parent=None):
    bpy.ops.mesh.primitive_cube_add(size=1, location=loc)
    o = bpy.context.active_object
    o.name = name
    o.scale = size
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    o.data.materials.append(mat)
    if bev:
        bevel(o, bev)
        smooth(o)
    if parent:
        o.parent = parent
        o.location = (loc[0] - parent.location[0], loc[1] - parent.location[1], loc[2] - parent.location[2])
    return o


def torus(name, major, minor, loc, mat):
    bpy.ops.mesh.primitive_torus_add(major_radius=major, minor_radius=minor, location=loc,
                                     major_segments=64, minor_segments=12)
    o = bpy.context.active_object
    o.name = name
    o.data.materials.append(mat)
    smooth(o)
    return o


def empty(name, loc):
    o = bpy.data.objects.new(name, None)
    o.location = loc
    bpy.context.collection.objects.link(o)
    return o


def label(text, loc, size=0.0055, color=(0.55, 0.55, 0.58), strength=0.6, align='CENTER'):
    cu = bpy.data.curves.new(f"lbl_{text}", 'FONT')
    cu.body = text
    cu.size = size
    cu.align_x = align
    cu.align_y = 'CENTER'
    cu.space_character = 1.12
    o = bpy.data.objects.new(f"lbl_{text}", cu)
    o.location = loc
    bpy.context.collection.objects.link(o)
    o.data.materials.append(material(f"lblmat_{text}", base=(0.2, 0.2, 0.2), emit=color, strength=strength))
    return o


# ---------------------------------------------------------------- the controller

def clear_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


class Controller:
    pass


def knob(name, x, y, r=0.011):
    """A knob: rotating group (cap + white pointer) plus a glow ring that lights up when it's the focus."""
    pivot = track(empty(f"{name}_pivot", (x, y, TOP)))
    cylinder(f"{name}_base", r, 0.012, (x, y, TOP + 0.006), M.knob, parent=pivot, bev=0.002)
    cylinder(f"{name}_cap", r * 0.78, 0.002, (x, y, TOP + 0.0125), M.knobcap, parent=pivot)
    box(f"{name}_ptr", (0.0014, r * 0.75, 0.0012), (x, y + r * 0.42, TOP + 0.0135), M.pointer, parent=pivot)
    ring_mat = material(f"{name}_ringmat", base=(0.02, 0.02, 0.02), emit=YELLOW, strength=0.0, animated=True)
    torus(f"{name}_ring", r + 0.0045, 0.0012, (x, y, TOP + 0.0008), ring_mat)
    return {"pivot": pivot, "ring": ring_mat, "loc": (x, y, TOP)}


def knob_value(k, v, frame):
    """v in [-1, 1]: -1 = fully counter-clockwise (cut), 0 = 12 o'clock, 1 = fully clockwise (boost)."""
    k["pivot"].rotation_euler[2] = -v * math.radians(150)
    k["pivot"].keyframe_insert("rotation_euler", index=2, frame=frame)


def build_controller():
    global M
    M = Controller()
    M.body = material("body", base=(0.010, 0.010, 0.011), rough=0.6)
    M.plate = material("plate", base=(0.022, 0.022, 0.025), metal=0.15, rough=0.62)
    M.knob = material("knob", base=(0.025, 0.025, 0.027), rough=0.42)
    M.knobcap = material("knobcap", base=(0.16, 0.16, 0.17), metal=0.9, rough=0.36)
    M.pointer = material("pointer", base=(1, 1, 1), emit=WHITE, strength=3.0)
    M.slot = material("slot", base=(0.004, 0.004, 0.004), rough=0.8)
    M.cap = material("fadercap", base=(0.5, 0.5, 0.52), metal=0.6, rough=0.34)
    M.jogmetal = material("jogmetal", base=(0.22, 0.22, 0.24), metal=1.0, rough=0.22)
    M.platter = material("platter", base=(0.012, 0.012, 0.014), rough=0.18)
    M.floor = material("floor", base=(0.002, 0.002, 0.0025), rough=0.75)

    c = Controller()
    # floor + body + top plate
    bpy.ops.mesh.primitive_plane_add(size=8, location=(0, 0, 0))
    bpy.context.active_object.data.materials.append(M.floor)
    box("body", (0.64, 0.36, 0.04), (0, 0, 0.02), M.body, bev=0.012)
    box("plate", (0.615, 0.335, 0.002), (0, 0, TOP - 0.0005), M.plate, bev=0.004)

    # logo
    logo = label("CUE POINT", (0, 0.158, TOP + 0.0006), size=0.014, color=YELLOW, strength=2.5)
    logo.data.extrude = 0.0004

    c.decks = {}
    for deck, dx, side in (("A", -0.19, -1), ("B", 0.19, 1)):
        d = {}
        # jog wheel
        jx, jy = dx, 0.012
        cylinder(f"jog{deck}_rim", 0.088, 0.010, (jx, jy, TOP + 0.005), M.jogmetal, verts=96, bev=0.002)
        platter = track(empty(f"jog{deck}_platter", (jx, jy, TOP + 0.011)))
        cylinder(f"jog{deck}_top", 0.079, 0.003, (jx, jy, TOP + 0.0115), M.platter, verts=96, parent=platter)
        for k in range(24):  # grip dimples, so the spin reads
            a = 2 * math.pi * k / 24
            cylinder(f"jog{deck}_dot{k}", 0.0022, 0.0008, (jx + 0.071 * math.cos(a), jy + 0.071 * math.sin(a),
                                                           TOP + 0.0132), M.knobcap, verts=12, parent=platter)
        box(f"jog{deck}_marker", (0.0035, 0.024, 0.0008), (jx, jy + 0.05, TOP + 0.0132), M.pointer, parent=platter)
        disp = material(f"jog{deck}_display", base=(0.02, 0.02, 0.02), emit=(1, 0.95, 0.85), strength=0.6,
                        animated=True)
        cylinder(f"jog{deck}_center", 0.027, 0.003, (jx, jy, TOP + 0.0135), disp, verts=64)
        jring = material(f"jog{deck}_ringmat", base=(0.02, 0.02, 0.02), emit=YELLOW, strength=1.2, animated=True)
        torus(f"jog{deck}_ring", 0.0835, 0.0016, (jx, jy, TOP + 0.0105), jring)
        d["platter"], d["display"], d["ring"] = platter, disp, jring
        d["jog_loc"] = (jx, jy, TOP + 0.012)

        # performance pads: 2 rows x 4
        pad_colors = [YELLOW, (0.2, 0.85, 1.0), (1.0, 0.3, 0.65), (1, 1, 1)]
        d["pads"] = []
        for row, py in enumerate((-0.113, -0.143)):
            for col, off in enumerate((-0.06, -0.02, 0.02, 0.06)):
                pm = material(f"pad{deck}{row}{col}", base=(0.025, 0.025, 0.028), rough=0.6,
                              emit=pad_colors[col], strength=0.05, animated=True)
                pad = track(box(f"pad{deck}{row}{col}", (0.033, 0.024, 0.006), (dx + off, py, TOP + 0.003), pm,
                                bev=0.002))
                d["pads"].append({"obj": pad, "mat": pm})
        d["pads_loc"] = (dx, -0.128, TOP)

        # cue + play buttons on the outside edge
        for nm, by, col in (("cue", -0.113, (1.0, 0.6, 0.1)), ("play", -0.143, (0.3, 1.0, 0.45))):
            bm = material(f"{nm}{deck}", base=(0.05, 0.05, 0.05), emit=col, strength=0.1, animated=True)
            b = track(cylinder(f"{nm}{deck}", 0.0115, 0.006, (dx + side * 0.103, by, TOP + 0.003), bm, bev=0.0015))
            d[nm] = {"obj": b, "mat": bm}
        label("CUE", (dx + side * 0.103, -0.098, TOP + 0.0009), size=0.0045)
        label("PLAY", (dx + side * 0.103, -0.128, TOP + 0.0009), size=0.0045)
        d["cueplay_loc"] = (dx + side * 0.103, -0.128, TOP)

        # tempo slider
        tx = dx + side * 0.112
        box(f"tempo{deck}_slot", (0.004, 0.15, 0.002), (tx, 0.012, TOP + 0.0006), M.slot)
        tcap = track(box(f"tempo{deck}_cap", (0.016, 0.008, 0.008), (tx, 0.012, TOP + 0.005), M.cap, bev=0.0015))
        tglow = material(f"tempo{deck}_glow", base=(0.02, 0.02, 0.02), emit=YELLOW, strength=0.0, animated=True)
        box(f"tempo{deck}_line", (0.0025, 0.154, 0.0008), (tx + side * 0.006, 0.012, TOP + 0.0008), tglow)
        label("TEMPO", (tx, 0.1, TOP + 0.0009), size=0.0042)
        d["tempo"] = {"obj": tcap, "glow": tglow, "loc": (tx, 0.012, TOP)}

        # FX buttons along the top of the deck
        d["fx"] = []
        for k, off in enumerate((-0.05, 0.0, 0.05)):
            fm = material(f"fx{deck}{k}", base=(0.05, 0.05, 0.05), emit=WHITE, strength=0.08, animated=True)
            fb = track(box(f"fx{deck}{k}", (0.022, 0.011, 0.005), (dx + off, 0.137, TOP + 0.0025), fm, bev=0.0015))
            d["fx"].append({"obj": fb, "mat": fm})
        label("ECHO", (dx, 0.152, TOP + 0.0009), size=0.0042)
        d["fx_loc"] = (dx, 0.137, TOP)

        # echo ripple rings (invisible until fx_echo)
        d["ripples"] = []
        for k in range(4):
            rm = glow_ring_material(f"ripple{deck}{k}", YELLOW)
            ro = track(torus(f"ripple{deck}{k}", 0.09, 0.0018, (jx, jy, TOP + 0.016), rm))
            d["ripples"].append({"obj": ro, "mat": rm})
        c.decks[deck] = d

    # mixer: two channels
    c.ch = {}
    rows = {"trim": 0.128, "high": 0.096, "mid": 0.066, "low": 0.036, "filter": 0.0}
    for ch, x in ((1, -0.04), (2, 0.04)):
        k = {}
        for nm, y in rows.items():
            k[nm] = knob(f"ch{ch}_{nm}", x, y, r=0.013 if nm == "filter" else 0.011)
        # headphone cue button
        hm = material(f"hp{ch}", base=(0.05, 0.05, 0.05), emit=(1.0, 0.6, 0.1), strength=0.08, animated=True)
        hb = track(box(f"hp{ch}", (0.018, 0.010, 0.005), (x, -0.033, TOP + 0.0025), hm, bev=0.0015))
        k["hp"] = {"obj": hb, "mat": hm, "loc": (x, -0.033, TOP)}
        # channel fader
        box(f"ch{ch}_slot", (0.004, 0.07, 0.002), (x, -0.093, TOP + 0.0006), M.slot)
        cap = track(box(f"ch{ch}_cap", (0.016, 0.009, 0.009), (x, -0.124, TOP + 0.0055), M.cap, bev=0.0015))
        fglow = material(f"ch{ch}_fglow", base=(0.02, 0.02, 0.02), emit=YELLOW, strength=0.0, animated=True)
        box(f"ch{ch}_fline", (0.0025, 0.074, 0.0008), (x + 0.0075, -0.093, TOP + 0.0008), fglow)
        k["fader"] = {"obj": cap, "glow": fglow, "loc": (x, -0.093, TOP)}
        # level meter: 12 LEDs on the outside of the channel
        mx = x + (-0.022 if ch == 1 else 0.022)
        leds = []
        for i in range(12):
            col = (1, 0.15, 0.1) if i >= 10 else (YELLOW if i >= 7 else (0.95, 0.95, 0.95))
            lm = material(f"led{ch}_{i}", base=(0.03, 0.03, 0.03), emit=col, strength=0.0, animated=True)
            box(f"led{ch}_{i}", (0.006, 0.006, 0.0015), (mx, -0.02 + i * 0.012, TOP + 0.0008), lm)
            leds.append(lm)
        k["leds"] = leds
        k["meter_loc"] = (mx, 0.05, TOP)
        c.ch[ch] = k
    for nm, y in rows.items():
        label(nm.upper() if nm != "high" else "HI", (0, y, TOP + 0.0009))
    label("CH 1", (-0.04, -0.051, TOP + 0.0009), size=0.0045)
    label("CH 2", (0.04, -0.051, TOP + 0.0009), size=0.0045)

    # crossfader
    box("xf_slot", (0.1, 0.004, 0.002), (0, -0.155, TOP + 0.0006), M.slot)
    xcap = track(box("xf_cap", (0.009, 0.016, 0.009), (0, -0.155, TOP + 0.0055), M.cap, bev=0.0015))
    xglow = material("xf_glow", base=(0.02, 0.02, 0.02), emit=YELLOW, strength=0.0, animated=True)
    box("xf_line", (0.104, 0.0025, 0.0008), (0, -0.1625, TOP + 0.0008), xglow)
    c.xf = {"obj": xcap, "glow": xglow, "loc": (0, -0.155, TOP)}
    return c


# ---------------------------------------------------------------- world, lights, camera

def build_world_and_lights():
    scene = bpy.context.scene
    world = bpy.data.worlds.new("World")
    scene.world = world
    try:
        world.use_nodes = True
    except Exception:
        pass
    bg = next((n for n in world.node_tree.nodes if n.type == 'BACKGROUND'), None)
    if bg is None:
        bg = world.node_tree.nodes.new("ShaderNodeBackground")
        out = next(n for n in world.node_tree.nodes if n.type == 'OUTPUT_WORLD')
        world.node_tree.links.new(bg.outputs[0], out.inputs[0])
    bg.inputs["Color"].default_value = (0.004, 0.004, 0.006, 1)
    bg.inputs["Strength"].default_value = 1.0

    def area(name, loc, color, power, size, aim=(0, 0, TOP)):
        data = bpy.data.lights.new(name, 'AREA')
        data.color = color
        data.energy = power
        data.size = size
        o = bpy.data.objects.new(name, data)
        o.location = loc
        bpy.context.collection.objects.link(o)
        t = o.constraints.new('TRACK_TO')
        t.target = empty(f"{name}_aim", aim)
        t.track_axis = 'TRACK_NEGATIVE_Z'
        t.up_axis = 'UP_Y'
        return o

    area("key", (0.0, 0.18, 1.1), (0.85, 0.9, 1.0), 14, 0.6)
    area("rim_back", (0.0, 0.55, 0.55), (0.7, 0.8, 1.0), 14, 0.5)
    area("fill_blue", (-0.85, -0.25, 0.3), (0.35, 0.5, 1.0), 14, 0.6)
    area("side_pink", (0.85, -0.05, 0.25), (1.0, 0.25, 0.6), 10, 0.5)


def build_camera():
    scene = bpy.context.scene
    data = bpy.data.cameras.new("cam")
    cam = bpy.data.objects.new("cam", data)
    bpy.context.collection.objects.link(cam)
    scene.camera = cam
    target = empty("cam_target", (0, 0, TOP))
    t = cam.constraints.new('TRACK_TO')
    t.target = target
    t.track_axis = 'TRACK_NEGATIVE_Z'
    t.up_axis = 'UP_Y'
    data.dof.use_dof = True
    data.dof.focus_object = target
    data.dof.aperture_fstop = 6.3
    data.shift_y = 0.11          # push the subject down; the top of the frame is for the on-screen text
    data.clip_start = 0.01
    track(cam)
    track(target)
    return cam, target


def orbit(target, dist, az, el):
    a, e = math.radians(az), math.radians(el)
    return (target[0] + dist * math.cos(e) * math.sin(a),
            target[1] - dist * math.cos(e) * math.cos(a),
            target[2] + dist * math.sin(e))


def camera_move(cam, target_obj, target, lens, start, end):
    """start/end = (distance, azimuth, elevation). Eased move across the whole clip."""
    cam.data.lens = lens
    target_obj.location = target
    target_obj.keyframe_insert("location", frame=1)
    for f, (d, az, el) in ((1, start), (N, end)):
        cam.location = orbit(target, d, az, el)
        cam.keyframe_insert("location", frame=f)


# ---------------------------------------------------------------- animation building blocks

def beat_env(f, decay=0.22):
    """1.0 on each beat, decaying until the next one."""
    t = ((f - 1) % BEAT) / BEAT
    return math.exp(-t / decay)


def meter(leds, level_fn, start=1, end=N):
    with linear_keys():
        for f in range(start, end + 1, 2):
            lvl = max(0.0, min(1.0, level_fn(f)))
            lit = lvl * len(leds)
            for i, m in enumerate(leds):
                on = max(0.0, min(1.0, lit - i))
                set_glow(m, 6.0 * on, f)


def music_level(f, base=0.62, swing=0.22):
    return base + swing * beat_env(f) + 0.04 * math.sin(f * 0.37)


def spin(platter, rpm, start=1, end=N, from_angle=0.0):
    rate = rpm / 60 * 2 * math.pi / FPS
    with linear_keys():
        platter.rotation_euler[2] = from_angle
        platter.keyframe_insert("rotation_euler", index=2, frame=start)
        platter.rotation_euler[2] = from_angle - rate * (end - start)
        platter.keyframe_insert("rotation_euler", index=2, frame=end)
    return from_angle - rate * (end - start)


def pulse_ring(m, start=1, end=N, low=0.6, high=4.0):
    with linear_keys():
        for f in range(start, end + 1, 2):
            set_glow(m, low + (high - low) * beat_env(f), f)


def hold_glow(m, value, start, end=N):
    set_glow(m, 0.0, max(1, start - 6))
    set_glow(m, value, start)
    set_glow(m, value, end)


def press(item, frame, glow=8.0, stay=None, depth=0.0025):
    """Push a pad/button down for a few frames and flash it."""
    o, m = item["obj"], item["mat"]
    z = o.location[2]
    o.keyframe_insert("location", index=2, frame=frame - 2)
    o.location[2] = z - depth
    o.keyframe_insert("location", index=2, frame=frame + 1)
    o.location[2] = z
    o.keyframe_insert("location", index=2, frame=frame + 5)
    set_glow(m, 0.05, frame - 1)
    set_glow(m, glow, frame + 1)
    set_glow(m, glow * 0.6 if stay is None else stay, frame + 8)


def slide(obj, axis, values, frames):
    for v, f in zip(values, frames):
        obj.location[axis] = v
        obj.keyframe_insert("location", index=axis, frame=f)


def ambient(c, decks=("A", "B"), rpm=33):
    """Idle life: jogs spinning, meters moving to the beat."""
    for d in decks:
        spin(c.decks[d]["platter"], rpm)
        pulse_ring(c.decks[d]["ring"], low=0.8, high=2.5)
    meter(c.ch[1]["leds"], lambda f: music_level(f))
    meter(c.ch[2]["leds"], lambda f: music_level(f, base=0.5))


# ---------------------------------------------------------------- the clips

def clip_overview(c, cam, tgt):
    camera_move(cam, tgt, (0, -0.01, TOP), 24, (0.52, -24, 54), (0.44, 16, 47))
    ambient(c)
    for i, p in enumerate(c.decks["B"]["pads"][:4] + c.decks["A"]["pads"][:4]):
        with linear_keys():
            for f in range(1, N + 1, 3):
                set_glow(p["mat"], 0.05 + 3.0 * max(0, math.sin((f / BEAT + i) * math.pi / 4)) ** 6, f)


def clip_eq_low(c, cam, tgt):
    camera_move(cam, tgt, (0, 0.036, TOP), 50, (0.36, -14, 58), (0.30, 10, 52))
    ambient(c)
    l1, l2 = c.ch[1]["low"], c.ch[2]["low"]
    for k in (l1, l2):
        hold_glow(k["ring"], 7.0, 12)
    knob_value(l1, 0, 1); knob_value(l2, -1, 1)
    knob_value(l1, 0, 58); knob_value(l2, -1, 58)
    knob_value(l1, -1, 96); knob_value(l2, 0, 96)      # the swap: one bassline at a time


def clip_eq_high(c, cam, tgt):
    camera_move(cam, tgt, (0, 0.096, TOP), 50, (0.36, 12, 58), (0.30, -10, 52))
    ambient(c)
    h1, h2 = c.ch[1]["high"], c.ch[2]["high"]
    for k in (h1, h2):
        hold_glow(k["ring"], 7.0, 12)
    knob_value(h1, 0, 1); knob_value(h2, -0.65, 1)
    knob_value(h1, 0, 30); knob_value(h2, -0.65, 30)
    knob_value(h1, -0.65, 150); knob_value(h2, 0, 150)  # trade the hats slowly


def clip_eq_mid(c, cam, tgt):
    camera_move(cam, tgt, (0, 0.066, TOP), 50, (0.34, -10, 60), (0.29, 12, 53))
    ambient(c)
    m1 = c.ch[1]["mid"]
    hold_glow(m1["ring"], 7.0, 12)
    knob_value(m1, 0, 1); knob_value(m1, 0, 50); knob_value(m1, -0.75, 92)


def clip_trim(c, cam, tgt):
    camera_move(cam, tgt, (-0.03, 0.08, TOP), 50, (0.40, -18, 58), (0.33, -4, 52))
    spin(c.decks["A"]["platter"], 33)
    t = c.ch[1]["trim"]
    hold_glow(t["ring"], 7.0, 12)
    knob_value(t, -0.5, 1); knob_value(t, -0.5, 25); knob_value(t, 0.35, 85)
    knob_value(t, 0.35, 112); knob_value(t, 0.05, 145)

    def lvl(f):
        gain = -0.5 + 0.85 * min(1, max(0, (f - 25) / 60))
        if f > 112:
            gain = 0.35 - 0.3 * min(1, (f - 112) / 33)
        return 0.45 + 0.5 * gain + 0.2 * beat_env(f)
    meter(c.ch[1]["leds"], lvl)
    meter(c.ch[2]["leds"], lambda f: 0.0)


def clip_filter(c, cam, tgt):
    camera_move(cam, tgt, (-0.04, 0.0, TOP), 50, (0.33, -16, 60), (0.28, 6, 54))
    ambient(c)
    fk = c.ch[1]["filter"]
    hold_glow(fk["ring"], 7.0, 12)
    knob_value(fk, 0, 1); knob_value(fk, 0, 22); knob_value(fk, 0.85, 150)
    meter(c.ch[1]["leds"], lambda f: music_level(f) - 0.35 * min(1, max(0, (f - 22) / 128)))


def clip_channel_fader(c, cam, tgt):
    camera_move(cam, tgt, (0, -0.093, TOP), 50, (0.34, -12, 55), (0.29, 12, 50))
    ambient(c)
    f1, f2 = c.ch[1]["fader"], c.ch[2]["fader"]
    hold_glow(f1["glow"], 5.0, 12); hold_glow(f2["glow"], 5.0, 12)
    lo, hi = -0.124, -0.062
    slide(f1["obj"], 1, (hi, hi, lo), (1, 100, 168))
    slide(f2["obj"], 1, (lo, lo, hi), (1, 28, 118))
    meter(c.ch[2]["leds"], lambda f: music_level(f, 0.5) * min(1, max(0, (f - 28) / 90)))
    meter(c.ch[1]["leds"], lambda f: music_level(f) * (1 - min(1, max(0, (f - 100) / 68))))


def clip_crossfader(c, cam, tgt):
    camera_move(cam, tgt, (0, -0.15, TOP), 50, (0.31, -14, 50), (0.27, 12, 46))
    ambient(c)
    x = c.xf
    hold_glow(x["glow"], 5.0, 12)
    slide(x["obj"], 0, (-0.042, -0.042, 0.042), (1, 32, 118))


def clip_hot_cue(c, cam, tgt):
    d = c.decks["B"]
    camera_move(cam, tgt, d["pads_loc"], 50, (0.38, 16, 58), (0.32, -6, 52))
    spin(d["platter"], 33)
    pulse_ring(d["ring"], low=0.8, high=3.0)
    for i, f in enumerate((28, 58, 88, 118)):
        press(d["pads"][i], f, glow=9.0, stay=2.0)
    meter(c.ch[2]["leds"], lambda f: music_level(f, 0.55))


def clip_loop(c, cam, tgt):
    d = c.decks["A"]
    camera_move(cam, tgt, d["pads_loc"], 50, (0.38, -16, 58), (0.32, 6, 52))
    spin(d["platter"], 33)
    press(d["pads"][4], 22, glow=9.0, stay=4.0)          # bottom-left pad = loop 4 beats
    with linear_keys():
        for f in range(30, N + 1, 2):                      # top row counts 1-2-3-4 inside the loop
            beat = int((f - 30) / BEAT) % 4
            for i in range(4):
                set_glow(d["pads"][i]["mat"], 7.0 * beat_env(f, 0.35) if i == beat else 0.05, f)
    pulse_ring(d["ring"], 30, N, low=1.0, high=5.0)
    meter(c.ch[1]["leds"], lambda f: music_level(f))


def clip_jog(c, cam, tgt):
    d = c.decks["A"]
    camera_move(cam, tgt, d["jog_loc"], 40, (0.52, -18, 62), (0.44, 8, 56))
    a = spin(d["platter"], 33, 1, 55)
    a = spin(d["platter"], 50, 55, 70, a)                  # nudge forward
    a = spin(d["platter"], 33, 70, 110, a)
    a = spin(d["platter"], 18, 110, 125, a)                # nudge back
    spin(d["platter"], 33, 125, N, a)
    pulse_ring(d["ring"], low=0.8, high=2.0)
    for f in (55, 110):
        set_glow(d["ring"], 2.0, f - 1); set_glow(d["ring"], 9.0, f + 2); set_glow(d["ring"], 2.0, f + 14)
    meter(c.ch[1]["leds"], lambda f: music_level(f))


def clip_tempo(c, cam, tgt):
    d = c.decks["B"]
    camera_move(cam, tgt, d["tempo"]["loc"], 50, (0.36, 24, 58), (0.30, 8, 52))
    spin(d["platter"], 33)
    hold_glow(d["tempo"]["glow"], 5.0, 12)
    slide(d["tempo"]["obj"], 1, (0.012, 0.012, 0.045), (1, 28, 150))
    meter(c.ch[2]["leds"], lambda f: music_level(f, 0.55))


def clip_fx_echo(c, cam, tgt):
    d = c.decks["A"]
    camera_move(cam, tgt, (d["jog_loc"][0], 0.05, TOP), 35, (0.62, -12, 62), (0.55, 10, 58))
    spin(d["platter"], 12, 40, N, spin(d["platter"], 33, 1, 40))
    press(d["fx"][1], 30, glow=8.0, stay=6.0)
    for k, r in enumerate(d["ripples"]):
        start = 34 + k * 15
        o = r["obj"]
        o.scale = (1, 1, 1)
        o.keyframe_insert("scale", frame=start)
        o.scale = (3.6, 3.6, 1)
        o.keyframe_insert("scale", frame=start + 70)
        set_glow(r["mat"], 0.0, start - 1)
        set_glow(r["mat"], 1.0, start + 2)
        set_glow(r["mat"], 0.0, start + 70)
    meter(c.ch[1]["leds"], lambda f: music_level(f) * (1 - min(1, max(0, (f - 34) / 120))))
    meter(c.ch[2]["leds"], lambda f: 0.0)


def clip_play_cue(c, cam, tgt):
    d = c.decks["B"]
    camera_move(cam, tgt, d["cueplay_loc"], 50, (0.32, 30, 58), (0.28, 12, 52))
    press(d["cue"], 30, glow=9.0, stay=3.0)
    press(d["play"], 88, glow=9.0, stay=5.0)
    spin(d["platter"], 33, 88, N)
    pulse_ring(d["play"]["mat"], 96, N, low=2.0, high=8.0)
    meter(c.ch[2]["leds"], lambda f: 0 if f < 88 else music_level(f, 0.55))


def clip_headphone_cue(c, cam, tgt):
    hp = c.ch[2]["hp"]
    camera_move(cam, tgt, (0.04, -0.02, TOP), 50, (0.32, 14, 58), (0.28, -6, 52))
    ambient(c)
    press(hp, 36, glow=8.0, stay=6.0)
    pulse_ring(hp["mat"], 46, N, low=4.0, high=8.0)


CLIPS = {
    "overview": clip_overview,
    "eq_low": clip_eq_low,
    "eq_high": clip_eq_high,
    "eq_mid": clip_eq_mid,
    "trim": clip_trim,
    "filter": clip_filter,
    "channel_fader": clip_channel_fader,
    "crossfader": clip_crossfader,
    "hot_cue": clip_hot_cue,
    "loop": clip_loop,
    "jog": clip_jog,
    "tempo": clip_tempo,
    "fx_echo": clip_fx_echo,
    "play_cue": clip_play_cue,
    "headphone_cue": clip_headphone_cue,
}


# ---------------------------------------------------------------- render loop

def reset():
    for o, loc, rot, sc in ANIMATED_OBJECTS:
        o.animation_data_clear()
        o.location, o.rotation_euler, o.scale = loc, rot, sc
    for m, strength, fac in ANIMATED_MATS:
        m.node_tree.animation_data_clear()
        if fac is not None:
            next(n for n in m.node_tree.nodes if n.type == 'MIX_SHADER').inputs["Fac"].default_value = fac
        else:
            principled(m).inputs["Emission Strength"].default_value = strength


def setup_render():
    s = bpy.context.scene
    for engine in ('BLENDER_EEVEE', 'BLENDER_EEVEE_NEXT'):
        try:
            s.render.engine = engine
            break
        except TypeError:
            continue
    s.render.resolution_x = int(WIDTH * SCALE)
    s.render.resolution_y = int(HEIGHT * SCALE)
    s.render.resolution_percentage = 100
    s.render.fps = FPS
    s.frame_start, s.frame_end = 1, N
    s.render.image_settings.file_format = 'PNG'
    s.render.image_settings.color_mode = 'RGB'
    ee = s.eevee
    for attr, val in (("taa_render_samples", SAMPLES), ("use_raytracing", True), ("use_shadows", True),
                      ("use_gtao", True)):
        try:
            setattr(ee, attr, val)
        except Exception:
            pass
    try:
        s.render.use_motion_blur = True
        s.render.motion_blur_shutter = 0.35
    except Exception:
        pass
    try:
        s.view_settings.view_transform = 'AgX'
        s.view_settings.look = 'AgX - Punchy'
        s.view_settings.exposure = -0.7
    except Exception:
        pass


# ---------------------------------------------------------------- carousel stills

# Two frames per clip: "a" near the start (one camera angle, the starting state) and "b" on the action.
STILL_FRAMES = {
    "overview": (12, 150), "eq_low": (20, 112), "eq_high": (20, 165), "eq_mid": (20, 110),
    "trim": (20, 98), "filter": (20, 160), "channel_fader": (20, 125), "crossfader": (20, 130),
    "hot_cue": (20, 128), "loop": (20, 70), "jog": (20, 60), "tempo": (20, 160),
    "fx_echo": (20, 80), "play_cue": (40, 100), "headphone_cue": (20, 70),
}


def focus_parts(c):
    """For each clip, the controls a callout ring should circle: (objects, extra radius in metres)."""
    A, B = c.decks["A"], c.decks["B"]
    return {
        "overview": [],
        "eq_low": [([c.ch[1]["low"]["pivot"]], 0.017), ([c.ch[2]["low"]["pivot"]], 0.017)],
        "eq_high": [([c.ch[1]["high"]["pivot"]], 0.017), ([c.ch[2]["high"]["pivot"]], 0.017)],
        "eq_mid": [([c.ch[1]["mid"]["pivot"]], 0.017)],
        "trim": [([c.ch[1]["trim"]["pivot"]], 0.017)],
        "filter": [([c.ch[1]["filter"]["pivot"]], 0.019)],
        "channel_fader": [([c.ch[1]["fader"]["obj"]], 0.016), ([c.ch[2]["fader"]["obj"]], 0.016)],
        "crossfader": [([c.xf["obj"]], 0.018)],
        "hot_cue": [([p["obj"] for p in B["pads"][:4]], 0.011)],
        "loop": [([A["pads"][4]["obj"]], 0.015)],
        "jog": [([A["platter"]], 0.075)],
        "tempo": [([B["tempo"]["obj"]], 0.016)],
        "fx_echo": [([A["fx"][1]["obj"]], 0.014)],
        "play_cue": [([B["cue"]["obj"]], 0.015), ([B["play"]["obj"]], 0.015)],
        "headphone_cue": [([c.ch[2]["hp"]["obj"]], 0.014)],
    }


def project_focus(cam, parts):
    """World-space controls -> groups of [x_px, y_px, radius_px] in the rendered still.
    A group of one gets a ring; a bigger group (a row of pads) gets one pill around all of it."""
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector
    s = bpy.context.scene
    w, h = s.render.resolution_x, s.render.resolution_y

    def to_px(v):
        p = world_to_camera_view(s, cam, v)
        return p.x * w, (1 - p.y) * h

    out = []
    for objs, extra in parts:
        group = []
        for o in objs:
            centre = o.matrix_world.translation.copy()
            cx, cy = to_px(centre)
            ex, ey = to_px(centre + Vector((extra, 0, 0)))
            group.append([round(cx, 1), round(cy, 1), round(math.hypot(ex - cx, ey - cy), 1)])
        out.append(group)
    return out


def main():
    clear_scene()
    setup_render()
    c = build_controller()
    build_world_and_lights()
    cam, tgt = build_camera()
    if STILLS:
        import json
        points, parts = {}, focus_parts(c)
        for name, fn in CLIPS.items():
            if ONLY and name not in ONLY:
                continue
            reset()
            fn(c, cam, tgt)
            cam.data.lens *= LENS_MUL
            s = bpy.context.scene
            for tag, frame in zip("ab", STILL_FRAMES[name]):
                s.frame_set(frame)
                bpy.context.view_layer.update()
                s.render.filepath = f"{OUT}/{name}_{tag}.png"
                bpy.ops.render.render(write_still=True)
                points[f"{name}_{tag}"] = {"focus": project_focus(cam, parts[name])}
            print(f"STILLS DONE: {name}", flush=True)
        with open(f"{OUT}/points.json", "w") as fh:
            json.dump(points, fh, indent=1)
        return
    for name, fn in CLIPS.items():
        if ONLY and name not in ONLY:
            continue
        reset()
        fn(c, cam, tgt)
        s = bpy.context.scene
        if SINGLE_FRAME:
            s.frame_set(int(SINGLE_FRAME))
            s.render.filepath = f"{OUT}/{name}.png"
            bpy.ops.render.render(write_still=True)
        else:
            s.render.filepath = f"{OUT}/{name}/f_"
            bpy.ops.render.render(animation=True)
        print(f"CLIP DONE: {name}", flush=True)


main()
