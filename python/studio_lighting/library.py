"""
Light Rig — the sequence's library: the HDRIs and light textures that matter for a sequence, kept with its rigs.

    <sequence shot>/3D/8_lighting/3_publish/lightrig/_library/hdri     domes
    <sequence shot>/3D/8_lighting/3_publish/lightrig/_library/lights   area-light textures (softboxes, strips…)

Publishing a rig collects the files its lights use into it and points the rig there, so no shot depends on where they
were (the NAS, the studio library). Shots read them from there; one is copied into a shot only when that shot wants
its own variant (Lookdev Rig › Library › Copy into this shot).

Pure Python, no DCC imports.
"""

import copy as _copy
import os
from typing import Dict, List, Optional, Set, Tuple

from . import rig as R

LIB = "_library"
HDRI, LIGHTS = "hdri", "lights"
IMAGE_EXTS = (".exr", ".hdr", ".hdri", ".tif", ".tiff", ".tx", ".png", ".jpg", ".jpeg", ".tga", ".psd", ".dds")


def library_dir(rig_root: Optional[str], kind: str) -> Optional[str]:
    return os.path.join(rig_root, LIB, HDRI if kind == HDRI else LIGHTS) if rig_root else None


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def _is_file_value(v) -> bool:
    return isinstance(v, str) and os.path.splitext(v)[1].lower() in IMAGE_EXTS


def is_dome(light: Dict) -> bool:
    """Dome lights get HDRIs: a V-Ray light of type Dome (1), or any light whose class says dome / sky."""
    c = str(light.get("class", "")).lower()
    if "dome" in c or "sky" in c:
        return True
    t = (light.get("params") or {}).get("type")
    if c.startswith("vraylight") and t in (1, "1", {"name": "dome"}):
        return True
    shape = (light.get("params") or {}).get("shapeType") or (light.get("params") or {}).get("light_type")
    return isinstance(shape, dict) and "dome" in str(shape.get("name", "")).lower()


def texture_refs(rig: Dict) -> List[Tuple[int, List[str], str]]:
    """[(light index, key path inside the light's params, file)] of every image file the rig's lights use."""
    out = []
    def walk(d, path, i):
        for k, v in d.items():
            if isinstance(v, dict) and "map" in v:
                walk(v.get("props") or {}, path + [k, "props"], i)
            elif _is_file_value(v):
                out.append((i, path + [k], v))
    for i, l in enumerate(rig.get("lights", [])):
        walk(l.get("params") or {}, ["params"], i)
    return out


def _set(light: Dict, path: List[str], value: str) -> None:
    d = light
    for k in path[:-1]:
        d = d[k]
    d[path[-1]] = value


def collect(rig: Dict, rig_root: str, copy_file=None) -> Tuple[Dict, List[str]]:
    """The rig with every file its lights use copied into the sequence's library (domes → hdri, the rest → lights)
    and its paths pointing there. copy_file(src, dest_dir) → new path (Lookdev's copy: previews, sidecar, .tx go too).
    Files already in the library stay; missing files are reported. Returns (new rig, log)."""
    import shutil
    new = _copy.deepcopy(rig)
    log = []
    done = {}
    lib_root = _norm(os.path.join(rig_root, LIB))
    for i, path, src in texture_refs(new):
        if (_norm(src) + os.sep).startswith(lib_root + os.sep):
            continue
        dest_dir = library_dir(rig_root, HDRI if is_dome(new["lights"][i]) else LIGHTS)
        key = (_norm(src), dest_dir)
        if key not in done:
            if not os.path.isfile(src):
                log.append("  ! %s: %s not found — not collected" % (new["lights"][i].get("name"), src))
                done[key] = None
            else:
                try:
                    if copy_file is not None:
                        done[key] = copy_file(src, dest_dir)
                    else:
                        os.makedirs(dest_dir, exist_ok=True)
                        dst = os.path.join(dest_dir, os.path.basename(src))
                        if not os.path.isfile(dst):
                            shutil.copy2(src, dst)
                        done[key] = dst
                    log.append("  %s → sequence library (%s)" % (os.path.basename(src), os.path.basename(dest_dir)))
                except Exception as e:  # noqa: BLE001
                    log.append("  ! %s: %s" % (os.path.basename(src), e))
                    done[key] = None
        if done[key]:
            _set(new["lights"][i], path, done[key])
    return new, log


def used_files(rig_root: Optional[str]) -> Set[str]:
    """Files used by the latest version of every rig kept in rig_root (normalized paths)."""
    out = set()
    if not rig_root:
        return out
    for name in R.list_rigs(rig_root):
        last = R.latest(rig_root, name)
        if not last:
            continue
        try:
            rig = R.load_rig(last[1])
        except Exception:  # noqa: BLE001
            continue
        out.update(_norm(f) for _, _, f in texture_refs(rig))
    return out
