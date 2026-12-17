"""Where does the skin have nothing to sit on?

Every triangle of the hull gets the distance from its centre to the nearest plywood. Spots
farther than about half the station/rib spacing (plus a little) are "unsupported": no station
or rib comes near them, typically fins, struts, engines or pods that fell between the planes or
whose pieces were too small to keep. Neighbouring unsupported triangles are grouped into areas,
each with a plain-language location and a likely cause.
"""
import numpy as np
import shapely
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

from .meshio import polys
from .units import size_unit

REMOVED = 255          # coverage.bin code for triangles inside sections the user removed
CAP = 254              # distances are stored in quarter inches, capped at 63.5"


def threshold(s):
    return round(0.5 * max(float(s["station_spacing"]), float(s["rib_spacing"])) + 2.0 * size_unit(s), 2)


def _cloud(plates, edge_step=0.25, fill_step=1.0):
    """Points on and inside every plate, in frame inches. plates: (o, u, v, polygon) tuples."""
    out = []
    for o, u, v, g in plates:
        for p in polys(g):
            uv = []
            for ring in [p.exterior, *p.interiors]:
                n = max(4, int(ring.length / edge_step))
                uv.append(np.array([ring.interpolate(t, normalized=True).coords[0] for t in np.linspace(0, 1, n, endpoint=False)]))
            x0, y0, x1, y1 = p.bounds
            gx, gy = np.meshgrid(np.arange(x0, x1, fill_step), np.arange(y0, y1, fill_step))
            gx, gy = gx.ravel(), gy.ravel()
            inside = shapely.contains_xy(p, gx, gy)
            if inside.any():
                uv.append(np.column_stack([gx[inside], gy[inside]]))
            uv = np.vstack(uv)
            out.append(np.asarray(o) + uv[:, :1] * np.asarray(u) + uv[:, 1:2] * np.asarray(v))
    return np.vstack(out) if out else np.zeros((0, 3))


def distances(mesh, plates, U=1.0):
    """Distance (in) from every face centre of `mesh` to the nearest plate."""
    cloud = _cloud(plates, 0.25 * U, 1.0 * U)
    c = mesh.triangles_center
    if not len(cloud):
        return np.full(len(c), np.inf)
    d, _ = cKDTree(cloud).query(c, distance_upper_bound=CAP / 4 + 1, workers=-1)
    return d


def removed_mask(mesh, cells):
    c = mesh.triangles_center
    m = np.zeros(len(c), bool)
    for cl in cells:
        if cl["removed"]:
            m |= (c[:, 0] > cl["x0"]) & (c[:, 0] < cl["x1"]) & (c[:, 1] > cl["y0"]) & (c[:, 1] < cl["y1"])
    return m


def _between(v, named, lo_name, hi_name):
    """'between S3 and S4' style label for coordinate v among sorted (name, pos)."""
    named = sorted(named, key=lambda t: t[1])
    below = [n for n, p in named if p <= v]
    above = [n for n, p in named if p > v]
    a = below[-1] if below else lo_name
    b = above[0] if above else hi_name
    return a, b


def analyse(mesh, plates, s, stations, ribs, cells=(), min_area=None):
    """Per-face distances plus a summary of unsupported areas."""
    if min_area is None:
        min_area = 4.0 * size_unit(s) ** 2
    d = distances(mesh, plates, size_unit(s))
    gone = removed_mask(mesh, cells)
    thr = threshold(s)
    bad = (d > thr) & ~gone
    area = mesh.area_faces
    total = float(area[~gone].sum()) or 1.0

    regions = []
    idx = np.nonzero(bad)[0]
    if len(idx):
        adj = mesh.face_adjacency
        keep = bad[adj[:, 0]] & bad[adj[:, 1]]
        a, b = adj[keep, 0], adj[keep, 1]
        n = len(d)
        g = coo_matrix((np.ones(len(a)), (a, b)), shape=(n, n))
        _, lab = connected_components(g, directed=False)
        c = mesh.triangles_center
        st_y = [y for _, y in stations]
        rb_x = [x for _, x in ribs]
        for L in np.unique(lab[idx]):
            f = idx[lab[idx] == L]
            ar = float(area[f].sum())
            if ar < min_area:
                continue
            lo, hi = c[f].min(0), c[f].max(0)
            ctr = (c[f] * area[f, None]).sum(0) / ar
            # stations are named nose first (S1 = largest y)
            aft, fwd = _between(ctr[1], stations, "the tail", "the nose")
            side = "on the centreline" if abs(ctr[0]) < 0.15 * (mesh.extents[0] / 2) else \
                ("right side" if ctr[0] > 0 else "left side")
            st_through = [y for y in st_y if lo[1] - 0.5 <= y <= hi[1] + 0.5]
            rb_through = [x for x in rb_x if lo[0] - 0.5 <= x <= hi[0] + 0.5]
            ylen, xlen = hi[1] - lo[1], hi[0] - lo[0]
            if not st_through:
                why = f"no station passes through it ({ylen:.0f}\" front to back)"
                fix = "station"
            elif not rb_through:
                why = f"no rib passes through it ({xlen:.0f}\" across)"
                fix = "rib"
            else:
                why = ("stations and ribs pass through it but no plywood was kept there: the pieces were "
                       "too thin to keep or touched no other plate")
                fix = "thin"
            regions.append(dict(
                label=f"{fwd}–{aft}, {side}" if (fwd, aft) != ("the nose", "the tail") else side,
                between=[fwd, aft], area=round(ar / 144, 2), area_in=round(ar, 1),
                size=[round(float(xlen), 1), round(float(ylen), 1), round(float(hi[2] - lo[2]), 1)],
                center=[round(float(v), 2) for v in ctr], lo=[round(float(v), 2) for v in lo],
                hi=[round(float(v), 2) for v in hi], max_gap=round(float(min(d[f].max(), CAP / 4)), 1),
                why=why, fix=fix))
        regions.sort(key=lambda r: -r["area_in"])

    bad_area = sum(r["area_in"] for r in regions)
    codes = np.where(gone, REMOVED, np.clip(np.round(np.nan_to_num(d, posinf=CAP) * 4), 0, CAP)).astype(np.uint8)
    summary = dict(threshold=thr, regions=regions, unsupported_sqft=round(bad_area / 144, 2),
                   unsupported_pct=round(100 * bad_area / total, 2), faces=int(len(d)))
    return codes, summary


def part_plates(parts):
    """(o, u, v, polygon) for frame Parts."""
    out = []
    for p in parts:
        o, u, v, _ = p.frame()
        out.append((o, u, v, p.poly))
    return out


def probe_mesh(slicer, faces=60000):
    """A lighter copy of the model for repeated coverage checks, made once per slicer."""
    m = getattr(slicer, "_probe", None)
    if m is None:
        m = slicer.mesh
        if len(m.faces) > faces:
            try:
                m = m.simplify_quadric_decimation(face_count=faces)
            except Exception:
                pass
        try:
            slicer._probe = m
        except Exception:
            pass
    return m
