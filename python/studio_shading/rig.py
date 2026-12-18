"""
Lookdev Rig · Shading — the materials of an asset (a car: many objects) as a versioned file, the same way Light Rig
keeps the lighting of a sequence.

    An asset    the objects picked from the selection, tagged in the scene (lookrig_asset + lookrig_id)
    A version   <root>/<asset>/<asset>_v###.json  (objects → material, every material's values)
                <root>/<asset>/<asset>_v###.mat   (the materials themselves — what Sync loads when a shot lacks one)
    Its scope   chosen per asset:
                  project   <project>/.lookrig/                         — the same asset in every sequence
                  sequence  <sequence shot>/3D/5_shaders/3_publish/lookrig — one sequence (an ambulance in seq 107)
    A shot      <shot>/3D/5_shaders/1_projects/lookrig/<asset>_shot.json — its mode (key shot / shot), the version
                it's pinned to, its overrides (a material value, the material an object has) with their values.

A material is compared as flat paths → values, built by the DCC:
    {"class": "VRayMtl", "params": {"diffuse": {"color": [..]}, "texmap_diffuse": {"ref": "Bitmaptexture"},
                                    "texmap_diffuse/fileName": "T:/…/car_body_BCOL.exr", ...}}
"{"ref": class}" marks a sub-material / map: when the classes differ the material is rebuilt from the .mat.

Pure Python, no DCC imports.
"""

import datetime
import getpass
import json
import os
import re
import shutil
from typing import Dict, List, Optional, Tuple

SCHEMA = "studio_lookrig/1"
SHOT_SCHEMA = "studio_lookrig_shot/1"
PROJECT, SEQUENCE = "project", "sequence"
KEY, SHOT = "key", "shot"
PROJECT_DIR = ".lookrig"
SUBDIR = "lookrig"
SHADING_TASK_WORDS = ("shader", "shading", "lookdev", "material")
TOL = 1e-4


def safe_name(name: str) -> str:
    n = re.sub(r"[^A-Za-z0-9_\-]+", "_", str(name or "").strip()).strip("_")
    return n or "asset"


def _user():
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001
        return ""


def _now():
    return datetime.datetime.now().replace(microsecond=0).isoformat()


def shading_task(tasks: List[str]) -> str:
    """The pipeline's shading task (5_shaders…)."""
    for t in tasks or []:
        if any(w in t.lower() for w in SHADING_TASK_WORDS):
            return t
    return "5_shaders"


# ── where an asset lives ─────────────────────────────────────────────────────
def project_root(project_dir: str) -> str:
    return os.path.join(project_dir, PROJECT_DIR)


def sequence_root(publish_dir: str) -> str:
    """publish_dir: <sequence shot>/3D/5_shaders/3_publish"""
    return os.path.join(publish_dir, SUBDIR)


def list_assets(root: Optional[str]) -> List[str]:
    if not root or not os.path.isdir(root):
        return []
    return sorted(d for d in os.listdir(root)
                  if os.path.isdir(os.path.join(root, d)) and list_versions(root, d))


def list_versions(root: str, name: str) -> List[Tuple[int, str]]:
    d = os.path.join(root, safe_name(name))
    out = []
    if os.path.isdir(d):
        rx = re.compile(r"^%s_v(\d{3,})\.json$" % re.escape(safe_name(name)), re.I)
        for fn in os.listdir(d):
            m = rx.match(fn)
            if m:
                out.append((int(m.group(1)), os.path.join(d, fn)))
    return sorted(out)


def latest(root: str, name: str) -> Optional[Tuple[int, str]]:
    v = list_versions(root, name)
    return v[-1] if v else None


def version_path(root: str, name: str, version: int) -> str:
    n = safe_name(name)
    return os.path.join(root, n, "%s_v%03d.json" % (n, version))


def matlib_path(json_path: str) -> str:
    return os.path.splitext(json_path)[0] + ".mat"


def find_asset(name: str, roots: Dict[str, Optional[str]]) -> Tuple[Optional[str], Optional[str]]:
    """Which scope an asset is published in: (scope, root) — project first. roots: {"project": …, "sequence": …}."""
    for scope in (PROJECT, SEQUENCE):
        r = roots.get(scope)
        if r and list_versions(r, name):
            return scope, r
    return None, None


def all_assets(roots: Dict[str, Optional[str]]) -> List[Tuple[str, str]]:
    """[(asset, scope)] of the project and of this sequence (a name in both: the project's)."""
    seen, out = set(), []
    for scope in (PROJECT, SEQUENCE):
        for a in list_assets(roots.get(scope)):
            if a.lower() not in seen:
                seen.add(a.lower()); out.append((a, scope))
    return out


def move_asset(name: str, from_root: str, to_root: str) -> List[str]:
    """Moves every version (.json + .mat) of an asset to another scope. Returns the new paths."""
    src = os.path.join(from_root, safe_name(name))
    dst = os.path.join(to_root, safe_name(name))
    if os.path.isdir(dst) and list_versions(to_root, name):
        raise ValueError("%s is already published there" % name)
    os.makedirs(to_root, exist_ok=True)
    shutil.move(src, dst)
    return [os.path.join(dst, f) for f in sorted(os.listdir(dst))]


# ── a version ────────────────────────────────────────────────────────────────
def new_rig(name: str, objects: List[Dict], materials: Dict[str, Dict], scope: str = PROJECT,
            source: Optional[Dict] = None, note: str = "") -> Dict:
    """objects: [{"id", "name", "material"}] · materials: {name: {"class", "params"}}"""
    used = {o.get("material") for o in objects if o.get("material")}
    return {"schema": SCHEMA, "name": safe_name(name), "version": 0, "scope": scope, "note": note,
            "source": dict({"user": _user(), "date": _now()}, **(source or {})),
            "objects": [{"id": o["id"], "name": o.get("name", ""), "material": o.get("material") or ""} for o in objects],
            "materials": {k: v for k, v in materials.items() if k in used}}


def save_rig(root: str, rig: Dict) -> Tuple[int, str]:
    """Writes the next version (never overwrites). Returns (version, json path); the .mat goes next to it."""
    name = safe_name(rig.get("name"))
    os.makedirs(os.path.join(root, name), exist_ok=True)
    last = latest(root, name)
    ver = (last[0] if last else 0) + 1
    path = version_path(root, name, ver)
    data = dict(rig, version=ver, name=name)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)
    return ver, path


def load_rig(path: str) -> Dict:
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    if d.get("schema") != SCHEMA:
        raise ValueError("not a Lookdev Rig version: %s" % path)
    d.setdefault("objects", []); d.setdefault("materials", {})
    return d


# ── compare ──────────────────────────────────────────────────────────────────
def same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b or a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= TOL * max(1.0, abs(a), abs(b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, str) and isinstance(b, str):
        return a.replace("\\", "/").lower() == b.replace("\\", "/").lower() if ("/" in a or "\\" in a) else a == b
    return a == b


def is_ref(v) -> bool:
    return isinstance(v, dict) and "ref" in v


def mat_changes(want: Dict, have: Dict) -> Tuple[List[str], bool]:
    """(paths whose value differs, structure differs). Structure: the class or a sub-material / map class differs,
    or the rig has a sub-material / map the shot lacks — only a rebuild from the .mat fixes it."""
    if not have:
        return [], True
    rebuild = want.get("class") != have.get("class")
    wp, hp = want.get("params") or {}, have.get("params") or {}
    out = []
    for k, v in wp.items():
        if is_ref(v):
            if not is_ref(hp.get(k)) or hp[k]["ref"] != v["ref"]:
                rebuild = True
            continue
        if k not in hp:
            parent = k.rsplit("/", 1)[0] if "/" in k else None
            if parent and parent in wp and not is_ref(hp.get(parent)):
                rebuild = True
            continue                                    # a property this build of the renderer doesn't have
        if not same(v, hp[k]):
            out.append(k)
    for k, v in hp.items():
        if is_ref(v) and k not in wp:
            rebuild = True                              # the shot has a map / sub-material the rig doesn't
    return out, rebuild


OK, CHANGED, OVERRIDE, MISSING, NEW, REBUILD = "ok", "changed", "override", "missing", "new", "rebuild"


def diff(rig: Optional[Dict], objects: List[Dict], materials: Dict[str, Dict], overrides: Optional[Dict] = None) -> Dict:
    """
    rig vs the shot. objects: the asset's objects in the shot [{"id", "name", "material"}];
    materials: the shot's materials by name; overrides: {"assign": [object ids], "mats": {material: [paths]}}.
    Returns {"objects": [rows], "materials": [rows]}:
      objects    ok · changed (another material) · override (this shot's) · missing (not in the shot) · new (not in
                 the rig)
      materials  ok · changed (values) · override (only overridden values differ) · rebuild (its maps / class changed)
                 · missing (no material of that name in the shot) · new (a material the rig doesn't have)
    """
    ovr = overrides or {}
    a_ovr, m_ovr = set(ovr.get("assign") or []), {k: set(v) for k, v in (ovr.get("mats") or {}).items()}
    rig = rig or {"objects": [], "materials": {}}
    by_id = {o["id"]: o for o in objects if o.get("id")}
    rows_o = []
    for ro in rig.get("objects", []):
        so = by_id.get(ro["id"])
        if so is None:
            rows_o.append({"id": ro["id"], "name": ro["name"], "status": MISSING, "want": ro["material"], "have": None})
            continue
        if (so.get("material") or "") == (ro["material"] or ""):
            st = OK
        else:
            st = OVERRIDE if ro["id"] in a_ovr else CHANGED
        rows_o.append({"id": ro["id"], "name": so.get("name") or ro["name"], "status": st,
                       "want": ro["material"], "have": so.get("material") or ""})
    rig_ids = {o["id"] for o in rig.get("objects", [])}
    for so in objects:
        if so.get("id") not in rig_ids:
            rows_o.append({"id": so.get("id", ""), "name": so.get("name", ""), "status": NEW, "want": None,
                           "have": so.get("material") or ""})
    rows_m = []
    used = {o.get("material") for o in objects if o.get("material")}
    for name, want in (rig.get("materials") or {}).items():
        have = materials.get(name)
        if have is None:
            rows_m.append({"name": name, "status": MISSING, "changed": [], "overridden": [], "class": want.get("class")})
            continue
        ch, rebuild = mat_changes(want, have)
        mine = m_ovr.get(name, set())
        diffs = [k for k in ch if k not in mine]
        kept = [k for k in ch if k in mine]
        st = REBUILD if rebuild else CHANGED if diffs else OVERRIDE if kept else OK
        rows_m.append({"name": name, "status": st, "changed": diffs, "overridden": kept, "class": have.get("class")})
    for name in sorted(used - set(rig.get("materials") or {})):
        if name in materials:
            rows_m.append({"name": name, "status": NEW, "changed": [], "overridden": [],
                           "class": materials[name].get("class")})
    return {"objects": rows_o, "materials": rows_m}


def summary(rows: List[Dict]) -> Dict[str, int]:
    out = {s: 0 for s in (OK, CHANGED, OVERRIDE, MISSING, NEW, REBUILD)}
    for r in rows:
        out[r["status"]] += 1
    return out


def plan_values(rig_mat: Dict, overridden: Optional[List[str]] = None) -> Dict:
    """The values Sync writes into a material (not the overridden, not the refs)."""
    ov = set(overridden or [])
    return {k: v for k, v in (rig_mat.get("params") or {}).items() if not is_ref(v) and k not in ov}


# ── changes between versions (Update à la carte) ─────────────────────────────
def rig_changes(old: Optional[Dict], new: Dict) -> List[Dict]:
    """[{"kind": "material" | "object", "id": …, "name": …, "status": "added" | "removed" | "changed", "keys": []}]"""
    old = old or {"objects": [], "materials": {}}
    out = []
    om, nm = old.get("materials") or {}, new.get("materials") or {}
    for name, m in nm.items():
        if name not in om:
            out.append({"kind": "material", "id": name, "name": name, "status": "added", "keys": []})
            continue
        ch, rebuild = mat_changes(m, om[name])
        if ch or rebuild:
            out.append({"kind": "material", "id": name, "name": name, "status": "changed",
                        "keys": ch + (["(maps)"] if rebuild else [])})
    oo = {o["id"]: o for o in old.get("objects", [])}
    for o in new.get("objects", []):
        p = oo.get(o["id"])
        if p is None:
            out.append({"kind": "object", "id": o["id"], "name": o["name"], "status": "added", "keys": [o["material"]]})
        elif (p.get("material") or "") != (o.get("material") or ""):
            out.append({"kind": "object", "id": o["id"], "name": o["name"], "status": "changed", "keys": [o["material"]]})
    nids = {o["id"] for o in new.get("objects", [])}
    for o in old.get("objects", []):
        if o["id"] not in nids:
            out.append({"kind": "object", "id": o["id"], "name": o["name"], "status": "removed", "keys": []})
    return out


# ── the shot's setup ─────────────────────────────────────────────────────────
def shot_file(projects_dir: str, asset: str) -> str:
    """projects_dir: <shot>/3D/5_shaders/1_projects"""
    return os.path.join(projects_dir, SUBDIR, "%s_shot.json" % safe_name(asset))


def make_shot_setup(rig: Dict, overrides: Dict, values: Dict, assign: Dict, shot: str = "", mode: str = SHOT) -> Dict:
    """overrides: {"assign": [ids], "mats": {mat: [paths]}}; values: {mat: {path: value}} of those overrides;
    assign: {object id: material} of the overridden assignments."""
    return {"schema": SHOT_SCHEMA, "asset": rig.get("name", ""), "based_on": rig.get("version", 0),
            "scope": rig.get("scope", PROJECT), "mode": mode if mode in (KEY, SHOT) else SHOT, "shot": shot,
            "saved": _now(), "user": _user(),
            "overrides": {"assign": sorted(set(overrides.get("assign") or [])),
                          "mats": {k: sorted(set(v)) for k, v in (overrides.get("mats") or {}).items() if v}},
            "values": values, "assign": assign}


def save_shot_setup(path: str, data: Dict) -> str:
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


def load_shot_setup(path: Optional[str]) -> Optional[Dict]:
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    if d.get("schema") != SHOT_SCHEMA:
        return None
    d.setdefault("overrides", {"assign": [], "mats": {}}); d.setdefault("values", {}); d.setdefault("assign", {})
    return d


def delete_asset(root: str, name: str, shot_files: List[str]) -> List[str]:
    """Every version of the asset and the given shot files. Returns what was deleted."""
    out = []
    d = os.path.join(root, safe_name(name))
    if os.path.isdir(d):
        shutil.rmtree(d, ignore_errors=True); out.append(d)
    for p in shot_files:
        for q in (p, p + ".bak"):
            if os.path.isfile(q):
                try:
                    os.remove(q); out.append(q)
                except OSError:
                    pass
    return out
