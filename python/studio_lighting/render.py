"""
Light Rig — render: resolution, renderer settings and passes, in three levels.

    Project (the show's standard)   <project>/.lightrig/project.json
        plate [w, h, pixel aspect] (how the footage arrives, e.g. UHD) and the Final render scale (e.g. 50% →
        1920×1080: nobody renders the plate size), the standard passes (every shot has them, same names — comp's templates
        work everywhere), the Preview profile (what Preview changes from Final).
    Sequence (the look, in the rig)  rig["render"]
        renderer settings (V-Ray…), the look's own passes (Light Selects, tied to the rig's lights by id).
    Shot                             overrides of any of those (shot setup file › render_overrides).

A scene's render, as read from a DCC (and as each key is compared / synced):

    {"resolution": [1920, 1080, 1.0],
     "renderer_class": "V_Ray_7",
     "renderer": {"dmc_earlyTermination_threshold": 0.01, ...},
     "passes": [{"name": "VRayDiffuseFilter", "class": "VRayDiffuseFilter", "enabled": True, "props": {...}},
                {"name": "LS_key", "class": "VRayLightSelect", "enabled": True,
                 "props": {"lights": {"light_ids": ["a1b2c3d4e5f6"]}, ...}}]}

Keys: "res" → [w, h, aspect] · "r:<prop>" → a renderer setting · "pass:<name>" → {"class", "enabled", "props"}.
Resolution: sizes are given against the plate, keeping its aspect — {"by": "pct" | "width" | "height", "value": n}
(50% · 2500 wide · 1080 high). Final = the plate at project["final"]; Preview = the plate at preview["size"] (not a
% of the Final). A shot of another size (undistort, overscan) gets Preview at the same ratio Preview / Final.
Resolution: Final = plate × final. A shot can keep its own (undistort, overscan by hand) as a render
override; a camera with an active Overscan Modifier owns it (res_owner) — then Light Rig never writes it.
Preview / Final: Final is project + rig; Preview is Final with the Preview profile on top (resolution %, settings,
passes turned off) — kept as differences, so it follows the Final when that changes.

Pure Python, no DCC imports.
"""

import datetime
import getpass
import json
import os
from typing import Dict, List, Optional

from . import rig as R

PROJECT_SCHEMA = "studio_lightrig_project/1"
PROJECT_DIR = ".lightrig"
PROJECT_FILE = "project.json"
FINAL, PREVIEW = "final", "preview"
RES = "res"
RP, PP = "r:", "pass:"

# renderer settings that never travel: they belong to each shot / PC (paths, frames, camera, output size, DR, logs)
SKIP_RENDERER_WORDS = ("file", "path", "output", "frame", "anim", "camera", "_cam", "dr_", "system_", "log",
                       "autosave", "savefile", "rawfile", "net_", "distributed", "progressive_maxtime_", "vfb_",
                       "imageFilter_on_", "time_")


def renderer_prop_travels(name: str) -> bool:
    n = name.lower()
    return not any(w.lower() in n for w in SKIP_RENDERER_WORDS)


# ── project standard ─────────────────────────────────────────────────────────
def project_file(project_dir: str) -> str:
    return os.path.join(project_dir, PROJECT_DIR, PROJECT_FILE)


def load_project(project_dir: Optional[str]) -> Dict:
    p = project_file(project_dir) if project_dir else None
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("schema") == PROJECT_SCHEMA:
            d.setdefault("passes", []); d.setdefault("preview", {})
            if not d.get("plate") and d.get("resolution"):        # 0.5 draft: resolution was the render size
                d["plate"], d["final_pct"] = list(d["resolution"]), 100
            d.pop("resolution", None)
            d.setdefault("plate", None)
            if not d.get("final"):                                # 0.5: final_pct
                d["final"] = {"by": "pct", "value": d.get("final_pct") or 100}
            fpct = d.pop("final_pct", None) or 100
            pv = d["preview"]
            if pv.get("res_pct") and not pv.get("size"):          # 0.5: a % of the Final → a % of the plate
                pv["size"] = {"by": "pct", "value": round(pv["res_pct"] * fpct / 100.0, 2)}
            pv.pop("res_pct", None)
            d.setdefault("size_presets", [])
            return d
    except (OSError, ValueError, TypeError):
        pass
    return {"schema": PROJECT_SCHEMA, "plate": None, "final": {"by": "pct", "value": 100}, "passes": [],
            "preview": {}, "size_presets": []}


BY = ("pct", "width", "height")


def size_from(plate, spec):
    """The plate at a size spec, keeping its aspect: {"by": "pct", "value": 50} · {"by": "width", "value": 2500} ·
    {"by": "height", "value": 1080}. [w, h, pixel aspect] (even sizes)."""
    if not plate or not spec:
        return None
    pw, ph, a = (list(plate) + [1.0])[:3]
    by, v = spec.get("by", "pct"), float(spec.get("value") or 100)
    if by == "width":
        return [_even(v), _even(v * ph / float(pw)), a]
    if by == "height":
        return [_even(v * pw / float(ph)), _even(v), a]
    return scaled(plate, v)


def describe_size(spec) -> str:
    if not spec:
        return "—"
    by, v = spec.get("by", "pct"), spec.get("value")
    v = int(v) if float(v) == int(v) else v
    return f"{v}%" if by == "pct" else f"{v} wide" if by == "width" else f"{v} high"


def spec_for(plate, res, by="width"):
    """The spec that gives res from plate (by width / height / %)."""
    if by == "height":
        return {"by": "height", "value": int(res[1])}
    if by == "pct":
        return {"by": "pct", "value": round(100.0 * res[0] / plate[0], 2)}
    return {"by": "width", "value": int(res[0])}


PRESETS = [{"by": "width", "value": 1920}, {"by": "width", "value": 2048}, {"by": "width", "value": 2500},
           {"by": "pct", "value": 100}, {"by": "pct", "value": 50}, {"by": "pct", "value": 25}]


def presets(project: Optional[Dict]) -> List[Dict]:
    """Built-in sizes + the project's own (Save as preset)."""
    out = list(PRESETS)
    for p in (project or {}).get("size_presets") or []:
        if p not in out:
            out.append(p)
    return out


def scaled(res, pct):
    """[w, h, aspect] at pct % (even sizes)."""
    if not res:
        return None
    w, h, a = (list(res) + [1.0])[:3]
    return [_even(w * pct / 100.0), _even(h * pct / 100.0), a]


def final_res(project: Optional[Dict]):
    """The project's Final render size: the plate at project["final"]."""
    project = project or {}
    return size_from(project.get("plate"), project.get("final") or {"by": "pct", "value": 100}) if project.get("plate") else None


def preview_res(project: Optional[Dict]):
    """The project's Preview size: the plate at preview["size"] (None: Preview keeps the size)."""
    project = project or {}
    pv = project.get("preview") or {}
    return size_from(project.get("plate"), pv.get("size")) if project.get("plate") and pv.get("size") else None


def preview_for(project: Optional[Dict], current):
    """Preview size for a shot whose Final size is current: the project's Preview when current is the project's
    Final, else current at the same ratio (an undistort, an Overscan Modifier)."""
    pr, fr = preview_res(project), final_res(project)
    if not pr or not current:
        return None
    if fr and list(current)[:2] == list(fr)[:2]:
        return list(pr)
    k = pr[0] / float(fr[0]) if fr else 1.0
    w, h, a = (list(current) + [1.0])[:3]
    return [_even(w * k), _even(h * k), a]


def pct_of(res, plate) -> int:
    """res as a % of plate (width)."""
    return int(round(100.0 * res[0] / plate[0])) if res and plate and plate[0] else 100


def save_project(project_dir: str, data: Dict) -> str:
    p = project_file(project_dir)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    data = dict(data, schema=PROJECT_SCHEMA, saved=_now(), user=_user())
    if os.path.isfile(p):
        try:
            os.replace(p, p + ".bak")
        except OSError:
            pass
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, p)
    return p


def _user():
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001
        return ""


def _now():
    return datetime.datetime.now().replace(microsecond=0).isoformat()


def is_light_pass(p: Dict) -> bool:
    return "lightselect" in str(p.get("class", "")).lower() or "lights" in (p.get("props") or {})


def project_from_scene(scene_render: Dict, old: Optional[Dict] = None, plate=None, final=None) -> Dict:
    """The project standard from a scene: plate + Final scale (default: the scene's resolution as the plate at
    100%) and its passes, except the ones tied to lights (Light Selects belong to each sequence's rig).
    Keeps the old Preview profile."""
    d = dict(old or {"schema": PROJECT_SCHEMA, "preview": {}})
    d.pop("resolution", None)
    d["plate"] = list(plate or scene_render.get("resolution") or []) or None
    d.pop("final_pct", None)
    d["final"] = dict(final or {"by": "pct", "value": 100})
    d["passes"] = [p for p in scene_render.get("passes", []) if not is_light_pass(p)]
    return d


def rig_render_from_scene(scene_render: Dict, project: Optional[Dict] = None) -> Dict:
    """What a key shot publishes with the rig: its renderer settings and the passes that aren't the project's
    standard (Light Selects and the look's own)."""
    std = {p["name"].lower() for p in (project or {}).get("passes", [])}
    return {"renderer_class": scene_render.get("renderer_class", ""),
            "renderer": {k: v for k, v in (scene_render.get("renderer") or {}).items() if renderer_prop_travels(k)},
            "passes": [p for p in scene_render.get("passes", []) if p["name"].lower() not in std]}


def look_with(rig_render: Optional[Dict], scene_flat: Dict, keys: List[str]) -> Dict:
    """The rig's look with some keys taken from a shot (a pass it added, a setting it changed): what a shot
    publishes to the rig on its own."""
    import copy as _copy
    out = _copy.deepcopy(rig_render or {"renderer_class": "", "renderer": {}, "passes": []})
    out.setdefault("renderer", {}); out.setdefault("passes", [])
    for k in keys:
        if k not in scene_flat:
            continue
        v = scene_flat[k]
        if k.startswith(RP):
            out["renderer"][k[len(RP):]] = v
        elif k.startswith(PP):
            name = k[len(PP):]
            p = {"name": name, "class": v.get("class"), "enabled": v.get("enabled", True), "props": v.get("props") or {}}
            out["passes"] = [x for x in out["passes"] if x["name"] != name] + [p]
    return out


def project_with_passes(project: Dict, scene_flat: Dict, names: List[str]) -> Dict:
    """The project standard with these passes of a shot added (or replaced) — Light Selects excluded."""
    d = dict(project or {})
    std = list(d.get("passes") or [])
    for n in names:
        v = scene_flat.get(PP + n)
        if not v:
            continue
        p = {"name": n, "class": v.get("class"), "enabled": v.get("enabled", True), "props": v.get("props") or {}}
        if is_light_pass(p):
            continue
        std = [x for x in std if x["name"] != n] + [p]
    d["passes"] = std
    return d


def render_changes(old: Optional[Dict], new: Optional[Dict]) -> List[str]:
    """Render keys that differ from one rig look to the next (what an Update brings)."""
    a = flat(dict(old or {}, resolution=None)); b = flat(dict(new or {}, resolution=None))
    keys = []
    for k in sorted(set(a) | set(b)):
        if k not in a or k not in b or differs(k, b[k], a[k]):
            keys.append(k)
    return keys


# ── what a shot should have ──────────────────────────────────────────────────
def flat(scene_render: Dict) -> Dict:
    """A scene's render as keys."""
    out = {}
    if scene_render.get("resolution"):
        out[RES] = list(scene_render["resolution"])
    for k, v in (scene_render.get("renderer") or {}).items():
        out[RP + k] = v
    for p in scene_render.get("passes", []):
        out[PP + p["name"]] = {"class": p.get("class"), "enabled": p.get("enabled", True), "props": p.get("props") or {}}
    return out


def _even(x):
    x = int(round(x))
    return max(2, x - (x % 2))


def expected(project: Optional[Dict], rig_render: Optional[Dict], quality: str = FINAL, res_owner=None,
             passes_off: bool = True) -> Dict:
    """The keys a shot should have: project standard + the rig's look (the rig wins on a pass of the same name),
    with the Preview profile on top in Preview. res_owner (an Overscan Modifier camera): no resolution key.
    passes_off: Preview turns every pass off (False: this shot keeps them on in Preview, so comp can try them)."""
    project = project or {}
    out = {}
    if final_res(project) and not res_owner:
        out[RES] = final_res(project)
    for k, v in ((rig_render or {}).get("renderer") or {}).items():
        out[RP + k] = v
    for p in project.get("passes", []) + ((rig_render or {}).get("passes") or []):
        out[PP + p["name"]] = {"class": p.get("class"), "enabled": p.get("enabled", True), "props": p.get("props") or {}}
    if quality == PREVIEW:
        pv = project.get("preview") or {}
        if out.get(RES) and preview_res(project):
            out[RES] = preview_res(project)
        for k, v in (pv.get("renderer") or {}).items():
            out[RP + k] = v
        if passes_off:                                 # this shot's Preview goes without passes
            for k in [k for k in out if k.startswith(PP)]:
                out[k] = dict(out[k], enabled=False)
    return out


def make_preview(final: Dict, scene: Dict) -> Dict:
    """The Preview profile from a scene set up for previews: what differs from Final — renderer settings, passes
    turned off or missing. The size is chosen apart (preview["size"], against the plate)."""
    pv = {"renderer": {}, "passes_off": []}
    for k, v in scene.items():
        if k.startswith(RP) and k in final and not R.same(final[k], v):
            pv["renderer"][k[len(RP):]] = v
    for k, v in final.items():
        if k.startswith(PP) and v.get("enabled", True):
            s = scene.get(k)
            if s is None or not s.get("enabled", True):
                pv["passes_off"].append(k[len(PP):])
    return pv


# ── compare ──────────────────────────────────────────────────────────────────
OK, CHANGED, OVERRIDE, MISSING, EXTRA = "ok", "changed", "override", "missing", "extra"
SECTION = {RES: "Resolution", RP: "Renderer", PP: "Passes"}


def section(key: str) -> str:
    return SECTION[RES] if key == RES else SECTION[RP] if key.startswith(RP) else SECTION[PP]


def _pass_diff(a: Dict, b: Dict) -> List[str]:
    out = []
    if a.get("class") != b.get("class"):
        out.append("class")
    if bool(a.get("enabled", True)) != bool(b.get("enabled", True)):
        out.append("enabled")
    for k, v in (a.get("props") or {}).items():
        bv = (b.get("props") or {}).get(k)
        if bv is None and k not in (b.get("props") or {}):
            continue
        if not R.same(v, bv):
            out.append(k)
    return out


def differs(key: str, want, have) -> List[str]:
    """What differs in one key ([] = the same)."""
    if key == RES:
        return [] if R.same(list(want)[:3], list(have)[:3] if have else None) else ["resolution"]
    if key.startswith(PP):
        return _pass_diff(want, have or {})
    return [] if R.same(want, have) else ["value"]


def diff(want: Dict, scene: Dict, overrides: Optional[List[str]] = None) -> List[Dict]:
    """One row per key the shot should have (+ passes it has and nobody asked for): ok / changed / override /
    missing / extra. Renderer settings missing in the scene (another V-Ray build) are skipped."""
    ovr = set(overrides or [])
    rows = []
    for k, v in want.items():
        if k not in scene:
            if k.startswith(RP):
                continue
            rows.append({"key": k, "section": section(k), "status": MISSING, "changed": [], "want": v, "have": None})
            continue
        ch = differs(k, v, scene[k])
        st = OK if not ch else (OVERRIDE if k in ovr else CHANGED)
        rows.append({"key": k, "section": section(k), "status": st, "changed": ch, "want": v, "have": scene[k]})
    for k, v in scene.items():
        if k.startswith(PP) and k not in want:
            rows.append({"key": k, "section": section(k), "status": EXTRA, "changed": [], "want": None, "have": v})
    return rows


def plan(want: Dict, overrides: Optional[List[str]] = None) -> Dict:
    ovr = set(overrides or [])
    return {k: v for k, v in want.items() if k not in ovr}


def label(key: str) -> str:
    return "Resolution" if key == RES else key[len(RP):] if key.startswith(RP) else key[len(PP):]


def summary(rows: List[Dict]) -> Dict[str, int]:
    out = {s: 0 for s in (OK, CHANGED, OVERRIDE, MISSING, EXTRA)}
    for r in rows:
        out[r["status"]] += 1
    return out


# ── render check ─────────────────────────────────────────────────────────────
def check(project: Dict, scene: Dict, quality: str, rows: List[Dict], pinned=None, latest=None, mode="shot") -> List[str]:
    """What to fix before sending the shot to render ([] = ready). The resolution is checked only when Light Rig
    owns it (no Overscan Modifier, not kept as this shot's own)."""
    issues = []
    if quality == PREVIEW:
        issues.append("The scene is in Preview — switch to Final.")
    res = [r for r in rows if r["key"] == RES and r["status"] == CHANGED]
    if res and scene.get(RES):
        w, h = res[0]["want"][:2]
        issues.append(f"Resolution {scene[RES][0]}×{scene[RES][1]} is not the project's {w}×{h} "
                      f"(Sync, or Keep it as this shot's own).")
    std = [p["name"] for p in project.get("passes", [])]
    have = {k[len(PP):] for k, v in scene.items() if k.startswith(PP) and v.get("enabled", True)}
    missing = [n for n in std if n not in have]
    if missing:
        issues.append("Standard passes missing or off: " + ", ".join(missing[:8]) + (" …" if len(missing) > 8 else ""))
    other = [r for r in rows if r["status"] in (MISSING, CHANGED) and r["section"] == "Passes" and label(r["key"]) not in missing]
    if other:
        issues.append("Passes of the rig not in step: " + ", ".join(label(r["key"]) for r in other[:6]) + " — Sync.")
    if mode == "shot" and pinned and latest and latest > pinned:
        issues.append(f"The rig has v{latest:03d}; this shot is on v{pinned:03d} (Update, or render on purpose).")
    if mode == "key" and any(r["status"] in (CHANGED, MISSING) for r in rows):
        issues.append("Key shot with unpublished render settings — Publish, or they render only here.")
    return issues
