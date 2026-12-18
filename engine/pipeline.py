"""Model + settings -> frame parts -> nested sheets -> build files."""
import json, os, time

from .meshio import load_any, drop_objects, prepare, Slicer
from .frame import FrameBuilder
from .nest import Nester
from . import outputs, coverage
from .units import size_unit

PLYWOOD = {   # nominal -> typical actual thickness (in)
    "1/8": 0.118, "1/4": 0.219, "3/8": 0.344, "1/2": 0.469, "5/8": 0.594, "3/4": 0.719,
}
# Sheet stock for miniatures: key -> (typical thickness in inches, label). Thicknesses vary by brand;
# measure yours and use a custom thickness if it differs.
CARD = {
    "poster": (0.020, "heavy poster board"),
    "poster-std": (0.010, "poster board"),
    "chip": (0.055, "chipboard / mat board"),
    "foam-316": (0.1875, '3/16" foam board'),
    "foam-12": (0.5, '1/2" foam board'),
    "corrugated": (0.15, "corrugated cardboard"),
}
MATERIALS = {k: v for k, v in PLYWOOD.items()} | {k: t for k, (t, _) in CARD.items()}

DEFAULTS = dict(
    up="+z", forward="+y", units="mm",
    scale_mode="dimension", dimension="length", target_in=120.0, factor=1.0,
    plywood="1/2", thickness=None, slot_clearance=0.02,
    station_spacing=16.0, rib_spacing=12.0, center_rib=True,
    skin_inset=0.125, holes=True, web=2.5, min_width=2.5, fill_voids=False,
    sheet_w=96.0, sheet_h=48.0, margin=0.5, gap=0.5, splice_len=12.0, strip_h=25.0,
    fins=True,                          # thin slabs (pylons, fins) as flat parts in their own plane
    adaptive=False, min_spacing=1.0,   # add local stations/ribs where needed, down to min_spacing
    removed=[],          # [x, y] points (frame inches, seen from above): the grid cells holding them are cut away
    removed_objects=[],  # numbers (meshio.objects) of separate bodies in the file to leave out, before sizing
)


def normalize(settings):
    s = dict(DEFAULTS)
    s.update({k: v for k, v in (settings or {}).items() if v is not None})
    if s.get("thickness") in (None, "", 0):
        s["thickness"] = MATERIALS.get(s["plywood"], 0.469)
    s["thickness"] = float(s["thickness"])
    if s["plywood"] in PLYWOOD:
        s["material_label"] = f"{s['plywood']}\" plywood ({s['thickness']:.3f}\" actual)"
    elif s["plywood"] in CARD:
        s["material_label"] = f"{CARD[s['plywood']][1]} ({s['thickness']:.3f}\")"
    else:
        s["material_label"] = f"{s['thickness']:.3f}\" sheet"
    for k in ("station_spacing", "rib_spacing"):
        s[k] = max(min_spacing(s), float(s[k]))
    return s



def min_spacing(s):
    """Closest stations/ribs may go: 2" for plywood frames (as before), down to 0.5" for card
    miniatures, never closer than a few sheet thicknesses."""
    return 2.0 if s["plywood"] in PLYWOOD else round(max(0.5, 4 * float(s["thickness"])), 3)


def run(model_path, settings, out_dir, progress=lambda f, msg: None, log=print, title="Frame"):
    t0 = time.time()
    s = normalize(settings)
    os.makedirs(out_dir, exist_ok=True)
    progress(0.01, "Loading model")
    mesh, k = prepare(drop_objects(load_any(model_path), s["removed_objects"]), s)
    ext = mesh.extents
    log(f"scaled: {ext[0]:.1f} W x {ext[1]:.1f} L x {ext[2]:.1f} H in (x{k:.4f})")
    slicer = CachedSlicer(Slicer(mesh, fill_voids=s["fill_voids"], U=size_unit(s)))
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
                          poly=p.poly, o=o, u=u, v=v, n=n, holes=p.holes, local=p.local))
    nester = Nester(float(s["sheet_w"]), float(s["sheet_h"]), float(s["margin"]), float(s["gap"]), U=size_unit(s))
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
    hull = outputs.hull_stl(mesh, os.path.join(out_dir, "hull.stl"))
    progress(0.96, "Checking for unsupported areas")
    codes, cov = coverage.analyse(hull, [(it["o"], it["u"], it["v"], it["poly"]) for it in items], s,
                                  fb.stations, fb.ribs, fb.cells.values())
    codes.tofile(os.path.join(out_dir, "coverage.bin"))
    if s.get("adaptive"):
        for r in cov["regions"]:
            if r["fix"] == "thin":
                r["why"] = (f"too small for {s['material_label']} even with local plates "
                            f"(pieces under about {fb.fine_w:.2f}\" wide can't be kept); "
                            "thinner material would reach it")
    outputs.parts_csv(items, os.path.join(out_dir, "parts.csv"))
    area = sum(it["poly"].area for it in items) / 144
    summary = dict(
        dims=[round(float(e), 2) for e in ext], scale=k, parts=len(items), sheets=len(sheets),
        stations=len(fb.stations), ribs=len(fb.ribs), joints=len(fb.crossings),
        splices=sum(1 for it in items if it["kind"] == "splice"),
        plywood_sqft=round(area, 1), utilization=round(100 * area * 144 / (len(sheets) * s["sheet_w"] * s["sheet_h"])),
        warnings=fb.warnings, settings=s, seconds=round(time.time() - t0, 1),
        watertight=slicer.clean, coverage=cov, adaptive=getattr(fb, "adaptive", None), removed=sum(1 for c in fb.cells.values() if c["removed"]),
    )
    outputs.viewer_json(items, sheets, s, summary, os.path.join(out_dir, "parts.json"), cells=list(fb.cells.values()))
    files = pdfs + dxfs + ["parts.csv", "skeleton.stl", "hull.stl"]
    with open(os.path.join(out_dir, "settings.json"), "w") as f:
        json.dump(s, f, indent=2)
    files.append("settings.json")
    outputs.zip_dir(out_dir, os.path.join(out_dir, "frame-files.zip"), files)
    summary["files"] = files + ["frame-files.zip"]
    progress(1.0, "Done")
    return summary


def suggest(model_path, settings, progress=lambda f, msg: None, log=print):
    """Try a range of station/rib spacings (stopping before joints and nesting, which don't change
    coverage much) and report how much of the surface each leaves unsupported."""
    t0 = time.time()
    s = normalize(settings)
    progress(0.01, "Loading model")
    mesh, _ = prepare(drop_objects(load_any(model_path), s["removed_objects"]), s)
    slicer = CachedSlicer(Slicer(mesh, fill_voids=s["fill_voids"], U=size_unit(s)))
    probe = coverage.probe_mesh(slicer)
    S0, R0 = float(s["station_spacing"]), float(s["rib_spacing"])
    lo = min_spacing(s)
    step = lambda v, f: max(lo, round(v * f * 2) / 2) if v >= 4 else max(lo, round(v * f * 8) / 8)
    # with adaptive on, local plates fill the small stuff, so only the base grid needs trying
    st = sorted({step(S0, f) for f in ((1, 0.75, 0.5) if s.get("adaptive") else (1, 0.875, 0.75, 0.625, 0.5))}, reverse=True)
    rb = sorted({step(R0, f) for f in ((1, 0.75) if s.get("adaptive") else (1, 0.75, 0.5))}, reverse=True)
    # also try keeping smaller pieces: thin fins and arms are often sliced but then thrown away
    mw0 = float(s["min_width"])
    mws = [mw0]
    mw1 = round(max(2.5 * float(s["thickness"]), 0.6 * mw0) * 4) / 4
    if mw1 < mw0 - 0.1:
        mws.append(mw1)
    combos = [(a, b, w) for w in mws for a in st for b in rb]
    out = []
    for i, (a, b, w) in enumerate(combos):
        progress(0.05 + 0.9 * i / len(combos), f'Trying stations every {a:g}", ribs every {b:g}"'
                 + (f', pieces down to {w:g}"' if w != mw0 else ''))
        t = dict(s, station_spacing=a, rib_spacing=b, min_width=w)
        try:
            fb = FrameBuilder(slicer, t, log=lambda *x: None)
            fb.build_plates()
            parts = fb._joints()
            _, cov = coverage.analyse(probe, coverage.part_plates(parts), t, fb.stations, fb.ribs, fb.cells.values())
        except Exception as e:      # one awkward combination shouldn't sink the whole search
            log(f"skipped {a:g}/{b:g}/{w:g}: {e!r}")
            continue
        out.append(dict(station_spacing=a, rib_spacing=b, min_width=w, stations=len(fb.stations), ribs=len(fb.ribs),
                        plates=len(fb.stations) + len(fb.ribs),
                        plywood_sqft=round(sum(p.poly.area for p in parts) / 144, 1),
                        unsupported_pct=cov["unsupported_pct"], unsupported_sqft=cov["unsupported_sqft"],
                        areas=len(cov["regions"]), threshold=cov["threshold"],
                        local=len(fb.local_names),
                        current=(a == S0 and b == R0 and w == mw0)))
    if not out:
        raise ValueError("None of the settings tried could be built. Try different spacings by hand.")
    # recommend the least plywood that gets (nearly) everything supported; else the best coverage
    best_pct = min(o["unsupported_pct"] for o in out)
    ok = [o for o in out if o["unsupported_pct"] <= max(0.5, best_pct + 0.25)]
    rec = min(ok, key=lambda o: (o["plywood_sqft"], o["plates"]))
    rec["recommended"] = True
    out.sort(key=lambda o: (not o.get("recommended"), o["unsupported_pct"], o["plywood_sqft"]))
    progress(1.0, "Done")
    return dict(kind="suggest", candidates=out, recommended=rec, seconds=round(time.time() - t0, 1))


class CachedSlicer:
    """Slicer that remembers sections: different spacings share many plane positions."""
    def __init__(self, sl):
        self.sl, self.mesh, self.clean, self._c = sl, sl.mesh, sl.clean, {}

    def section(self, axis, value):
        k = (axis, round(float(value), 3))
        if k not in self._c:
            self._c[k] = self.sl.section(axis, value)
        return self._c[k]
