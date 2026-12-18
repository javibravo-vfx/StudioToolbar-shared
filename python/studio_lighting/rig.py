"""
Light Rig — the lighting of a sequence as a versioned file, shared by every shot.

The rig is published from the sequence's master shot (by default the shot whose folder
has _0000 in its name, e.g. ERSO_5027_0000_WAN) into its lighting publish folder:

    <master shot>/3D/8_lighting/3_publish/lightrig/<rig>/<rig>_v001.json

Every other shot syncs from it. Each light carries a stable id (kept by the DCC on the
light itself), so a light can be renamed in a shot and still be the same light. A shot
can override any value of a light ("overrides"): sync never touches those keys.

Pure Python, no DCC imports. A light, as read from a DCC and as stored in the rig:

    {"id": "a1b2c3d4e5f6", "name": "LGT_key", "class": "VRayLight",
     "transform": [12 floats: row1 row2 row3 row4],     # world, system units
     "target": [x, y, z] | None,                        # target position, targeted lights
     "parent": "name" | None,
     "params": {"multiplier": 30.0, "color": {"color": [255, 240, 220]},
                "type": 0, "texmap": {"map": "VRayBitmap", "props": {...}},
                "excludeList": {"nodes": ["GEO_wall"]}, ...}}

Values in params: bool / int / float / str, or {"color": [r, g, b]} (0-255, like Max),
{"point3": [x, y, z]}, {"name": "spherical"} (enum names), {"map": class, "props": {...}},
{"nodes": [names]}.
"""

import datetime
import fnmatch
import getpass
import json
import os
import re
from typing import Dict, List, Optional, Tuple

SCHEMA = "studio_lightrig/1"
RIG_SUBDIR = "lightrig"
DEFAULT_MASTER_PATTERN = "*_0000*"
LIGHTING_TASK_HINT = "light"            # first task whose name has this: 8_lighting

# keys of a light that are not params (compared / overridden like params)
TRANSFORM, TARGET, PARENT, NAME, LAYER = "transform", "target", "parent", "name", "layer"
NODE_KEYS = (TRANSFORM, TARGET, PARENT, NAME, LAYER)

TOL_REL = 1e-4                          # float compare
TOL_POS = 1e-3                          # transforms / positions (system units)

_VER_RE = re.compile(r"^(?P<name>.+)_v(?P<ver>\d{3,})\.json$", re.I)


# ── names / paths ────────────────────────────────────────────────────────────
def safe_name(name: str) -> str:
    """'INT casa noche' → 'INT_casa_noche' (letters, digits, _ and -)."""
    s = re.sub(r"[^A-Za-z0-9_\-]+", "_", str(name or "").strip()).strip("_")
    return s or "lightrig"


MASTER_MARK = "MASTER.json"      # in <shot>/3D/8_lighting/3_publish/lightrig/ — this shot is the sequence's master


def find_master_shot(shots: List[str], pattern: str = DEFAULT_MASTER_PATTERN,
                     root_of=None) -> Optional[str]:
    """The sequence's master shot among its shot folders.
    root_of(shot) → that shot's rig folder (rig_root of its lighting publish): a shot whose rig folder has
    MASTER.json is the master (the latest one set, if several). Otherwise the first shot matching pattern
    (case-insensitive wildcard, default *_0000*)."""
    if root_of is not None:
        marked = []
        for s in shots:
            try:
                m = read_master_mark(root_of(s))
            except Exception:  # noqa: BLE001
                m = None
            if m is not None:
                marked.append((str(m.get("date", "")), s))
        if marked:
            return sorted(marked)[-1][1]
    return find_pattern_shot(shots, pattern)


def find_pattern_shot(shots: List[str], pattern: str = DEFAULT_MASTER_PATTERN) -> Optional[str]:
    """The first shot matching the master pattern (case-insensitive wildcard)."""
    pats = [p.strip().lower() for p in str(pattern or DEFAULT_MASTER_PATTERN).split(",") if p.strip()]
    for s in sorted(shots):
        if any(fnmatch.fnmatchcase(s.lower(), p) for p in pats):
            return s
    return None


def read_master_mark(root: Optional[str]) -> Optional[Dict]:
    if not root:
        return None
    p = os.path.join(root, MASTER_MARK)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def set_master(new_root: str, shot: str, old_root: Optional[str] = None, old_shot: str = "") -> List[str]:
    """Makes a shot the sequence's master: writes MASTER.json in its rig folder, copies the rigs the old
    master has (every version this one lacks — nothing is overwritten, the old files stay where they were)
    and removes the old master's mark. Returns the rig versions copied."""
    import shutil
    os.makedirs(new_root, exist_ok=True)
    copied = []
    if old_root and os.path.isdir(old_root) and os.path.normcase(old_root) != os.path.normcase(new_root):
        for name in list_rigs(old_root):
            for ver, src in list_versions(old_root, name):
                dst = version_path(new_root, name, ver)
                if not os.path.exists(dst):
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.copy2(src, dst)
                    copied.append(os.path.basename(dst))
    mark = {"shot": shot, "date": _now(), "user": _user(), "previous": old_shot}
    with open(os.path.join(new_root, MASTER_MARK), "w", encoding="utf-8") as f:
        json.dump(mark, f, indent=1)
    if old_root and os.path.normcase(old_root) != os.path.normcase(new_root):
        try:
            os.remove(os.path.join(old_root, MASTER_MARK))
        except OSError:
            pass
    return copied


def lighting_task(tasks: List[str]) -> str:
    return next((t for t in tasks if LIGHTING_TASK_HINT in t.lower()), "8_lighting")


def rig_root(publish_dir: str) -> str:
    return os.path.join(publish_dir, RIG_SUBDIR)


def list_rigs(root: str) -> List[str]:
    """Rig names (folders in root that hold at least one version)."""
    try:
        names = sorted(d for d in os.listdir(root) if os.path.isdir(os.path.join(root, d)))
    except OSError:
        return []
    return [n for n in names if list_versions(root, n)]


def list_versions(root: str, name: str) -> List[Tuple[int, str]]:
    """[(version, path)] oldest first."""
    folder = os.path.join(root, name)
    out = []
    try:
        files = os.listdir(folder)
    except OSError:
        return []
    for f in files:
        m = _VER_RE.match(f)
        if m and m.group("name").lower() == name.lower():
            out.append((int(m.group("ver")), os.path.join(folder, f)))
    return sorted(out)


def latest(root: str, name: str) -> Optional[Tuple[int, str]]:
    v = list_versions(root, name)
    return v[-1] if v else None


def version_path(root: str, name: str, version: int) -> str:
    return os.path.join(root, name, "%s_v%03d.json" % (name, version))


# ── read / write ─────────────────────────────────────────────────────────────
def new_rig(name: str, lights: List[Dict], source: Optional[Dict] = None,
            units: Optional[Dict] = None, note: str = "", render: Optional[Dict] = None) -> Dict:
    """render: the look's render settings and passes (render.rig_render_from_scene)."""
    rig = {
        "schema": SCHEMA,
        "name": safe_name(name),
        "version": 0,                                   # set by save_rig
        "note": note,
        "source": dict({"user": _user(), "date": _now()}, **(source or {})),
        "units": units or {},
        "lights": [strip_light(l) for l in lights],
    }
    if render:
        rig["render"] = render
    return rig


def strip_light(light: Dict) -> Dict:
    keep = ("id", "name", "class", TRANSFORM, TARGET, PARENT, LAYER, "params")
    return {k: light.get(k) for k in keep if k in light}


def save_rig(root: str, rig: Dict) -> Tuple[int, str]:
    """Writes the next version of the rig. Returns (version, path). Never overwrites."""
    name = safe_name(rig.get("name"))
    os.makedirs(os.path.join(root, name), exist_ok=True)
    last = latest(root, name)
    ver = (last[0] if last else 0) + 1
    path = version_path(root, name, ver)
    while os.path.exists(path):                         # someone published at the same time
        ver += 1
        path = version_path(root, name, ver)
    data = dict(rig, name=name, version=ver)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    return ver, path


def load_rig(path: str) -> Dict:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not str(data.get("schema", "")).startswith("studio_lightrig/"):
        raise ValueError("Not a light rig file: %s" % path)
    data.setdefault("lights", [])
    return data


def _user():
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001
        return ""


def _now():
    return datetime.datetime.now().replace(microsecond=0).isoformat()


# ── compare ──────────────────────────────────────────────────────────────────
def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def same(a, b, tol=TOL_REL) -> bool:
    """Value compare with a float tolerance, recursive on lists / dicts."""
    if _num(a) and _num(b):
        return abs(a - b) <= tol * max(1.0, abs(a), abs(b))
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same(x, y, tol) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            return False
        return all(same(a[k], b[k], tol) for k in a)
    if isinstance(a, str) and isinstance(b, str):
        return a.replace("\\", "/").lower() == b.replace("\\", "/").lower() if ("\\" in a + b or "/" in a + b) else a == b
    return a == b


def _abs_tol(a, b, tol):
    """Positions: absolute tolerance (in system units)."""
    if a is None or b is None:
        return a is b
    return len(a) == len(b) and all(abs(x - y) <= tol for x, y in zip(a, b))


def light_values(light: Dict) -> Dict:
    """Every comparable key of a light: transform / target / parent + its params."""
    out = {TRANSFORM: light.get(TRANSFORM), TARGET: light.get(TARGET), PARENT: light.get(PARENT),
           NAME: light.get(NAME)}
    if light.get(LAYER):                     # rigs from before 0.3 have no layer: not compared, not synced
        out[LAYER] = light.get(LAYER)
    for k, v in (light.get("params") or {}).items():
        out[k] = v
    return out


def changed_keys(rig_light: Dict, scene_light: Dict) -> List[str]:
    """Keys whose value in the shot differs from the rig (keys the rig doesn't have are ignored)."""
    a, b = light_values(rig_light), light_values(scene_light)
    out = []
    for k, va in a.items():
        if k in (TRANSFORM, TARGET):
            ok = _abs_tol(va, b.get(k), TOL_POS)
        elif k == PARENT:
            ok = (va or None) == (b.get(k) or None)
        elif k in (NAME, LAYER):
            ok = not va or str(va) == str(b.get(k) or "")
        elif k not in b:
            continue                                    # property missing in this V-Ray build
        else:
            ok = same(va, b[k])
        if not ok:
            out.append(k)
    if rig_light.get("class") and scene_light.get("class") and rig_light["class"] != scene_light["class"]:
        out.insert(0, "class")
    return out


# statuses of a row in the diff
OK, CHANGED, OVERRIDE, MISSING, REMOVED, UNTRACKED = "ok", "changed", "override", "missing", "removed", "untracked"


def diff(rig: Optional[Dict], scene_lights: List[Dict]) -> List[Dict]:
    """
    One row per light of the rig and of the shot:
      ok        same as the rig (overridden keys aside, none of them differ)
      override  differs only in keys the shot overrides
      changed   differs from the rig in keys that are not overrides (sync will put them back)
      missing   in the rig, not in the shot (sync creates it)
      removed   in the shot, tagged with this rig, but no longer in it
      untracked a light of the shot that belongs to no rig (publish adds it)
    scene_lights items: the light dict + "rig" (rig name the light is tagged with or "")
    + "overrides" (list of keys).
    """
    rig_name = (rig or {}).get("name", "")
    by_id = {l["id"]: l for l in scene_lights if l.get("id")}
    rows, seen = [], set()
    for rl in (rig or {}).get("lights", []):
        sl = by_id.get(rl["id"])
        if sl is None:
            rows.append({"id": rl["id"], "name": rl.get("name", ""), "status": MISSING,
                         "changed": [], "overridden": [], "rig": rl, "scene": None})
            continue
        seen.add(rl["id"])
        ovr = set(sl.get("overrides") or [])
        ch = changed_keys(rl, sl)
        real = [k for k in ch if k not in ovr]
        st = CHANGED if real else (OVERRIDE if ch else OK)
        rows.append({"id": rl["id"], "name": sl.get("name", ""), "status": st,
                     "changed": real, "overridden": [k for k in ch if k in ovr],
                     "rig": rl, "scene": sl})
    for sl in scene_lights:
        if sl.get("id") in seen:
            continue
        tagged = rig_name and (sl.get("rig") or "").lower() == rig_name.lower()
        rows.append({"id": sl.get("id", ""), "name": sl.get("name", ""),
                     "status": REMOVED if tagged else UNTRACKED,
                     "changed": [], "overridden": [], "rig": None, "scene": sl})
    return rows


def plan(rig_light: Dict, overrides: Optional[List[str]] = None) -> Dict:
    """Values sync writes on a light: every key of the rig light except the shot's overrides."""
    ovr = set(overrides or [])
    return {k: v for k, v in light_values(rig_light).items() if k not in ovr}


def summary(rows: List[Dict]) -> Dict[str, int]:
    out = {s: 0 for s in (OK, CHANGED, OVERRIDE, MISSING, REMOVED, UNTRACKED)}
    for r in rows:
        out[r["status"]] += 1
    return out


# ── shot setup: what a shot changes, saved with the shot ─────────────────────
# <shot>/3D/8_lighting/1_projects/lightrig/<rig>_shot.json
#   {"schema": "studio_lightrig_shot/1", "rig": name, "based_on": version, "shot": ..., "saved": ...,
#    "overrides": {light id: {"name": ..., "values": {key: value}}},   # this shot's own values
#    "shot_lights": [light, ...]}                                       # lights only this shot has
# If the .max is lost or rebuilt, sync + this file put the shot back as it was.
SHOT_SCHEMA = "studio_lightrig_shot/1"
SHOT_SUBDIR = "lightrig"


def shot_file(projects_dir: str, rig_name: str) -> str:
    return os.path.join(projects_dir, SHOT_SUBDIR, "%s_shot.json" % safe_name(rig_name))


KEY, SHOT = "key", "shot"           # a shot's mode: key shot (its lighting is the rig) / shot (its changes are overrides)


def make_shot_setup(rig: Dict, scene_lights: List[Dict], shot: str = "", mode: str = SHOT,
                    render_overrides: Optional[Dict] = None, quality: str = "final") -> Dict:
    """From the shot's lights: the values of every override + the lights that belong to no rig."""
    in_rig = {l["id"] for l in rig.get("lights", [])}
    ovr, own = {}, []
    for sl in scene_lights:
        if sl.get("id") in in_rig:
            keys = sl.get("overrides") or []
            if keys:
                vals = light_values(sl)
                ovr[sl["id"]] = {"name": sl.get("name", ""),
                                 "values": {k: vals[k] for k in keys if k in vals}}
        elif sl.get("id") and not sl.get("rig") and not sl.get("duplicate"):
            own.append(strip_light(sl))
    return {"schema": SHOT_SCHEMA, "rig": rig.get("name", ""), "based_on": rig.get("version", 0),
            "mode": mode if mode in (KEY, SHOT) else SHOT, "quality": quality,
            "render_overrides": dict(render_overrides or {}),
            "shot": shot, "saved": _now(), "user": _user(), "overrides": ovr, "shot_lights": own}


def save_shot_setup(path: str, data: Dict) -> str:
    """Writes the shot setup; the previous one stays as .bak."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.isfile(path):
        try:
            os.replace(path, path + ".bak")
        except OSError:
            pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    return path


def load_shot_setup(path: str) -> Optional[Dict]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if data.get("schema") != SHOT_SCHEMA:
        return None
    data.setdefault("overrides", {})
    data.setdefault("shot_lights", [])
    data.setdefault("render_overrides", {})
    return data


# ── clean-up: one name and one layer per light, the same in every shot ─────────
# LGT_<role>_<what>  e.g. LGT_key_window, LGT_fill, LGT_rim_01, LGT_env_hdri, LGT_practical_lamp
# Rig lights go on the layer LGT_<rig>, lights only a shot has on LGT_<rig>_shot.
ROLES = ("key", "fill", "rim", "kick", "bounce", "spec", "env", "sun", "sky", "practical", "light")
_ROLE_WORDS = [("key", ("key",)), ("fill", ("fill",)), ("rim", ("rim", "back")), ("kick", ("kick",)),
               ("bounce", ("bounce", "gi")), ("spec", ("spec", "specular", "reflection", "refl")),
               ("env", ("dome", "hdri", "hdr", "env", "environment", "ibl")), ("sun", ("sun",)), ("sky", ("sky",)),
               ("practical", ("practical", "prac", "lamp", "bulb", "candle", "neon", "screen", "tv"))]
_NOISE = {"lgt", "light", "lights", "lite", "vraylight", "vray", "vrlight", "vr", "target", "targeted", "copy",
          "omni", "spot", "free", "direct", "photometric", "plane", "area", "rect", "sphere", "disc", "mesh",
          "ies", "new", "corona", "arnold", "skylight"}
LAYER_PREFIX = "LGT_"
_ROLE_ONLY = {"back", "gi", "specular", "refl", "reflection", "environment", "env", "ibl", "prac"}


def _words(name: str) -> List[str]:
    s = re.sub(r"([a-z])([A-Z])", r"\1_\2", str(name or ""))
    return [w for w in re.split(r"[^A-Za-z0-9]+", s.lower()) if w]


def guess_role(light: Dict) -> str:
    """The light's role, from its name first, then from its kind (dome → env, sun → sun, IES → practical)."""
    words = _words(light.get("name"))
    for role, keys in _ROLE_WORDS:
        if any(w in keys for w in words):
            return role
    cls = str(light.get("class") or "").lower()
    p = light.get("params") or {}
    if "sun" in cls:
        return "sun"
    if "sky" in cls:
        return "sky"
    if "ies" in cls or "photometric" in cls or "target_light" in cls or "free_light" in cls:
        return "practical"
    if "ambient" in cls:
        return "fill"
    if cls == "vraylight" and p.get("type") == 1:
        return "env"
    return "light"


def describe(light: Dict, role: str) -> str:
    """What's left of the name once the prefix, the role, numbers and light-type words are taken out."""
    role_keys = set(ROLES) | _ROLE_ONLY   # the role says them; descriptive words (dome, lamp, candle…) stay
    words = []
    for w in _words(light.get("name")):
        w = re.sub(r"\d+$", "", w)                     # light001 → light, key02 → key
        if len(w) > 1 and w not in _NOISE and w not in role_keys and w not in words:
            words.append(w)
    return "_".join(words[:3])


def plan_cleanup(lights: List[Dict], rig_name: str, roles: Optional[Dict[int, str]] = None,
                 in_rig: Optional[set] = None) -> List[Dict]:
    """
    A new name and layer for each light (index in lights → row). roles: index → role chosen by hand.
    in_rig: ids of the rig's lights (others go on the shot layer). Names that would repeat get _01, _02…
    in the lights' order. Returns rows {index, old_name, old_layer, role, desc, new_name, new_layer}.
    """
    roles = roles or {}
    rig = safe_name(rig_name) if rig_name else "rig"
    rows = []
    for i, l in enumerate(lights):
        role = roles.get(i) or guess_role(l)
        desc = describe(l, role)
        base = LAYER_PREFIX + role + ("_" + desc if desc else "")
        shot_only = in_rig is not None and l.get("id") not in in_rig
        rows.append({"index": i, "old_name": l.get("name", ""), "old_layer": l.get("layer", ""), "role": role,
                     "desc": desc, "base": base,
                     "new_layer": LAYER_PREFIX + rig + ("_shot" if shot_only else "")})
    count = {}
    for r in rows:
        count[r["base"].lower()] = count.get(r["base"].lower(), 0) + 1
    seen = {}
    for r in rows:
        k = r["base"].lower()
        if count[k] > 1:
            seen[k] = seen.get(k, 0) + 1
            r["new_name"] = "%s_%02d" % (r["base"], seen[k])
        else:
            r["new_name"] = r["base"]
    return rows


# ── delete a rig without leaving traces ──────────────────────────────────────
def rig_traces(rig_name: str, shots: List[str], root_of, projects_of) -> List[str]:
    """Every file and folder the rig left in the sequence: its versions in any shot's rig folder (the master,
    and old masters that kept a copy) and every shot's setup file (+ .bak). root_of(shot) → rig folder,
    projects_of(shot) → that shot's lighting projects folder."""
    name = safe_name(rig_name)
    out = []
    for sh in shots:
        try:
            root = root_of(sh)
            d = os.path.join(root, name) if root else None
            if d and os.path.isdir(d):
                out.append(d)
        except Exception:  # noqa: BLE001
            pass
        try:
            proj = projects_of(sh)
            f = shot_file(proj, name) if proj else None
        except Exception:  # noqa: BLE001
            f = None
        if f:
            for p in (f, f + ".bak", f + ".tmp"):
                if os.path.isfile(p):
                    out.append(p)
    return out


def delete_traces(paths: List[str]) -> List[str]:
    """Deletes what rig_traces found (folders whole). Empty lightrig folders left behind go too, unless they
    hold MASTER.json. Returns the errors."""
    import shutil
    errors, parents = [], set()
    for p in paths:
        try:
            if os.path.isdir(p):
                shutil.rmtree(p)
            elif os.path.isfile(p):
                os.remove(p)
            parents.add(os.path.dirname(p))
        except OSError as e:
            errors.append("%s: %s" % (p, e))
    for d in parents:
        try:
            if os.path.basename(d).lower() == RIG_SUBDIR and not os.listdir(d):
                os.rmdir(d)
        except OSError:
            pass
    return errors


# ── what a new version changes ───────────────────────────────────────────────
def rig_with_lights(rig: Dict, lights: List[Dict]) -> Dict:
    """A copy of the rig with these lights added (or replaced, same id) — a light a shot publishes on its own."""
    import copy as _copy
    out = _copy.deepcopy(rig)
    ids = {l["id"] for l in lights}
    out["lights"] = [l for l in out.get("lights", []) if l["id"] not in ids] + [strip_light(l) for l in lights]
    out["source"] = dict(out.get("source") or {}, user=_user(), date=_now())
    return out


# ── inbox: lights a shot sends to other shots (Copy to…) ─────────────────────
# <shot>/3D/8_lighting/1_projects/lightrig/inbox/<light id>.json — the target shot imports or dismisses them
INBOX_SCHEMA = "studio_lightrig_inbox/1"


def inbox_dir(projects_dir: str) -> str:
    return os.path.join(projects_dir, SHOT_SUBDIR, "inbox")


def send_light(projects_dir: str, light: Dict, from_shot: str, rig_name: str = "", values_only: bool = False) -> str:
    """Drops a copy of a light in a shot's inbox. values_only: a rig light — the target gets its values as overrides."""
    d = inbox_dir(projects_dir)
    os.makedirs(d, exist_ok=True)
    data = {"schema": INBOX_SCHEMA, "from": from_shot, "rig": rig_name, "date": _now(), "user": _user(),
            "values_only": bool(values_only), "light": strip_light(light)}
    path = os.path.join(d, "%s.json" % safe_name(light.get("id") or light.get("name") or "light"))
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    return path


def read_inbox(projects_dir: Optional[str]) -> List[Dict]:
    """Lights waiting in a shot's inbox: [{"path", "from", "rig", "date", "user", "values_only", "light"}]."""
    d = inbox_dir(projects_dir) if projects_dir else None
    out = []
    if not d or not os.path.isdir(d):
        return out
    for fn in sorted(os.listdir(d)):
        if not fn.lower().endswith(".json"):
            continue
        p = os.path.join(d, fn)
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        if data.get("schema") == INBOX_SCHEMA and data.get("light"):
            out.append(dict(data, path=p))
    return out


def drop_inbox(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def rig_changes(old: Optional[Dict], new: Dict) -> List[Dict]:
    """Light by light, what goes from version old to version new:
    [{"id", "name", "status": "added" | "removed" | "changed", "keys": [...]}] (unchanged lights left out)."""
    a = {l["id"]: l for l in (old or {}).get("lights", [])}
    b = {l["id"]: l for l in new.get("lights", [])}
    out = []
    for lid, nl in b.items():
        ol = a.get(lid)
        if ol is None:
            out.append({"id": lid, "name": nl.get("name", ""), "status": "added", "keys": []})
            continue
        keys = changed_keys(ol, nl)
        if keys:
            out.append({"id": lid, "name": nl.get("name", ""), "status": "changed", "keys": keys})
    for lid, ol in a.items():
        if lid not in b:
            out.append({"id": lid, "name": ol.get("name", ""), "status": "removed", "keys": []})
    return out


def sequence_shot_name(shot: str, shots: List[str]) -> str:
    """The name the sequence shot (…_0000) would have, from a shot of the sequence: the number that changes
    from shot to shot becomes zeros (ERSO_5027_2500_WAN → ERSO_5027_0000_WAN). With one shot only, its last
    number. '' when the name has no number."""
    parts = shot.split("_")
    nums = [i for i, p in enumerate(parts) if p.isdigit()]
    if not nums:
        return ""
    others = [o.split("_") for o in shots if o != shot and len(o.split("_")) == len(parts)]
    varying = [i for i in nums if any(o[i] != parts[i] for o in others)]
    i = varying[-1] if varying else nums[-1]
    parts[i] = "0" * len(parts[i])
    return "_".join(parts)
