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
TRANSFORM, TARGET, PARENT = "transform", "target", "parent"
NODE_KEYS = (TRANSFORM, TARGET, PARENT)

TOL_REL = 1e-4                          # float compare
TOL_POS = 1e-3                          # transforms / positions (system units)

_VER_RE = re.compile(r"^(?P<name>.+)_v(?P<ver>\d{3,})\.json$", re.I)


# ── names / paths ────────────────────────────────────────────────────────────
def safe_name(name: str) -> str:
    """'INT casa noche' → 'INT_casa_noche' (letters, digits, _ and -)."""
    s = re.sub(r"[^A-Za-z0-9_\-]+", "_", str(name or "").strip()).strip("_")
    return s or "lightrig"


def find_master_shot(shots: List[str], pattern: str = DEFAULT_MASTER_PATTERN) -> Optional[str]:
    """The sequence's master shot among its shot folders (case-insensitive wildcard)."""
    pats = [p.strip().lower() for p in str(pattern or DEFAULT_MASTER_PATTERN).split(",") if p.strip()]
    for s in sorted(shots):
        if any(fnmatch.fnmatchcase(s.lower(), p) for p in pats):
            return s
    return None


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
            units: Optional[Dict] = None, note: str = "") -> Dict:
    return {
        "schema": SCHEMA,
        "name": safe_name(name),
        "version": 0,                                   # set by save_rig
        "note": note,
        "source": dict({"user": _user(), "date": _now()}, **(source or {})),
        "units": units or {},
        "lights": [strip_light(l) for l in lights],
    }


def strip_light(light: Dict) -> Dict:
    keep = ("id", "name", "class", TRANSFORM, TARGET, PARENT, "params")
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
    out = {TRANSFORM: light.get(TRANSFORM), TARGET: light.get(TARGET), PARENT: light.get(PARENT)}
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


def make_shot_setup(rig: Dict, scene_lights: List[Dict], shot: str = "") -> Dict:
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
    return data
