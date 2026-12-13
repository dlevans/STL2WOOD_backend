"""Model + settings -> frame parts -> nested sheets -> build files."""
import json, os, time

from .meshio import load_any, prepare, Slicer
from .frame import FrameBuilder
from .nest import Nester
from . import outputs

PLYWOOD = {   # nominal -> typical actual thickness (in)
    "1/8": 0.118, "1/4": 0.219, "3/8": 0.344, "1/2": 0.469, "5/8": 0.594, "3/4": 0.719,
}

DEFAULTS = dict(
    up="+z", forward="+y", units="mm",
    scale_mode="dimension", dimension="length", target_in=120.0, factor=1.0,
    plywood="1/2", thickness=None, slot_clearance=0.02,
    station_spacing=16.0, rib_spacing=12.0, center_rib=True,
    skin_inset=0.125, holes=True, web=2.5, min_width=2.5, fill_voids=False,
    sheet_w=96.0, sheet_h=48.0, margin=0.5, gap=0.5, splice_len=12.0, strip_h=25.0,
)


def normalize(settings):
    s = dict(DEFAULTS)
    s.update({k: v for k, v in (settings or {}).items() if v is not None})
    if s.get("thickness") in (None, "", 0):
        s["thickness"] = PLYWOOD.get(s["plywood"], 0.469)
    s["thickness"] = float(s["thickness"])
    s["material_label"] = f"{s['plywood']}\" plywood ({s['thickness']:.3f}\" actual)" if s["plywood"] in PLYWOOD \
        else f"{s['thickness']:.3f}\" sheet"
    for k in ("station_spacing", "rib_spacing"):
        s[k] = max(2.0, float(s[k]))
    return s


def run(model_path, settings, out_dir, progress=lambda f, msg: None, log=print, title="Frame"):
    t0 = time.time()
    s = normalize(settings)
    os.makedirs(out_dir, exist_ok=True)
    progress(0.01, "Loading model")
    mesh, k = prepare(load_any(model_path), s)
    ext = mesh.extents
    log(f"scaled: {ext[0]:.1f} W x {ext[1]:.1f} L x {ext[2]:.1f} H in (x{k:.4f})")
    slicer = Slicer(mesh, fill_voids=s["fill_voids"])
    if not slicer.clean:
        log("mesh is not watertight: using winding-number inside test")

    fb = FrameBuilder(slicer, s, log=log, progress=progress)
    parts = fb.build()
    if not parts:
        raise ValueError("No frame parts came out. Try a bigger target size or closer spacing.")

    items = []
    for p in parts:
        o, u, v, n = p.frame()
        items.append(dict(name=p.name, kind=p.kind, plane=p.plane, value=p.value, parent=p.parent,
                          poly=p.poly, o=o, u=u, v=v, n=n, holes=p.holes))
    nester = Nester(float(s["sheet_w"]), float(s["sheet_h"]), float(s["margin"]), float(s["gap"]))
    sheets = nester.best(items, progress)
    by_name = {}
    for sh in sheets:
        for it in sh.items:
            by_name[it["name"]] = it
    items = [by_name[it["name"]] for it in items]

    progress(0.88, "Writing PDFs and DXFs")
    pdfs = outputs.sheet_pdfs(sheets, s, out_dir, title)
    dxfs = outputs.sheet_dxfs(sheets, s, out_dir)
    progress(0.94, "Writing 3-D files")
    outputs.skeleton_stl(items, s["thickness"], os.path.join(out_dir, "skeleton.stl"))
    outputs.hull_stl(mesh, os.path.join(out_dir, "hull.stl"))
    outputs.parts_csv(items, os.path.join(out_dir, "parts.csv"))
    area = sum(it["poly"].area for it in items) / 144
    summary = dict(
        dims=[round(float(e), 2) for e in ext], scale=k, parts=len(items), sheets=len(sheets),
        stations=len(fb.stations), ribs=len(fb.ribs), joints=len(fb.crossings),
        splices=sum(1 for it in items if it["kind"] == "splice"),
        plywood_sqft=round(area, 1), utilization=round(100 * area * 144 / (len(sheets) * s["sheet_w"] * s["sheet_h"])),
        warnings=fb.warnings, settings=s, seconds=round(time.time() - t0, 1),
        watertight=slicer.clean,
    )
    outputs.viewer_json(items, sheets, s, summary, os.path.join(out_dir, "parts.json"))
    files = pdfs + dxfs + ["parts.csv", "skeleton.stl", "hull.stl"]
    with open(os.path.join(out_dir, "settings.json"), "w") as f:
        json.dump(s, f, indent=2)
    files.append("settings.json")
    outputs.zip_dir(out_dir, os.path.join(out_dir, "frame-files.zip"), files)
    summary["files"] = files + ["frame-files.zip"]
    progress(1.0, "Done")
    return summary
