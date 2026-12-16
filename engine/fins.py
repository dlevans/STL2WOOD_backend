"""Thin slabs (pylons, fins, struts, wings) as their own flat plywood parts.

Stations and ribs only stand upright, front-to-back or side-to-side. A thin slab at an angle,
like the pylons holding a starship's engines, is cut by them into slivers that are too narrow
to keep, or missed entirely, depending on where the planes happen to fall. Builders cut such
parts as one flat piece of plywood in the slab's own plane instead; this does that.

Each fin part lies on the slab's mid-plane, its outline is the slab's shape (less the skin
allowance), and at each end that runs into the model (hull, nacelle) it gets a tab that goes
in, only as far as the model is solid there. The frame builder then removes the slivers the
regular plates had inside the slab and joins the tabs to the plates they cross.
"""
import numpy as np
import trimesh
from shapely.geometry import MultiPoint, Polygon, box
from shapely.ops import unary_union

from .meshio import polys


class Fin:
    def __init__(self, name, o, u, v, n, thick, outline, body):
        self.name, self.o, self.u, self.v, self.n = name, o, u, v, n
        self.thick, self.outline, self.body = thick, outline, body
        self.poly = Polygon()      # outline + tabs, set by FrameBuilder
        self.tabs = []             # tab polygons (fin coords), one per end that enters the model

    def to3d(self, ab):
        ab = np.atleast_2d(ab)
        return self.o + ab[:, :1] * self.u + ab[:, 1:2] * self.v

    def to2d(self, P):
        d = np.atleast_2d(P) - self.o
        return np.column_stack([d @ self.u, d @ self.v])


def find(mesh, T, skin, inside, log=print, min_area=10.0, min_chord=3.0):
    """Slab-like bodies of the mesh: much thinner than they are long and wide, and thin enough
    that one sheet in the middle stands in for them (but not thinner than the plywood), with open
    air on both faces. That last test is what tells a pylon or fin from surface detail: trim,
    panels and strips lying on a hull have the hull pressed against one face."""
    max_t = max(1.5, 4 * T)
    try:
        bodies = mesh.split(only_watertight=False)
    except Exception:
        return []
    out = []
    for b in bodies:
        if len(b.faces) < 12 or b.area < min_area:
            continue
        V = b.vertices
        c = V.mean(0)
        w, vec = np.linalg.eigh(np.cov((V - c).T))
        n, v, u = vec[:, 0], vec[:, 1], vec[:, 2]          # thinnest, middle, longest
        d, bb, aa = (V - c) @ n, (V - c) @ v, (V - c) @ u
        t, chord, length = np.ptp(d), np.ptp(bb), np.ptp(aa)
        if not (T + 2 * skin * 0.5 <= t <= max_t and chord >= max(2.5 * t, min_chord) and length >= 3 * t and length >= 4.0):
            continue
        # a slab, not a curved shell: most of it close to the mid-plane
        if np.percentile(np.abs(d - (d.max() + d.min()) / 2), 90) > 0.6 * t:
            continue
        o = c + n * (d.max() + d.min()) / 2
        if np.linalg.det(np.column_stack([u, v, n])) < 0:
            n = -n
        tri = b.triangles - o
        ab = np.stack([tri @ u, tri @ v], axis=-1)
        shapes = [Polygon(t3) for t3 in ab]
        shapes = [s for s in shapes if s.is_valid and s.area > 1e-6]
        if not shapes:
            continue
        outline = unary_union(shapes).buffer(0.02).buffer(-0.02)
        outline = max(polys(outline), key=lambda p: p.area, default=Polygon())
        if outline.is_empty or outline.area < 4.0:
            continue
        f = Fin(None, o, u, v, n, float(t), Polygon(outline.exterior), b)
        if _air_both_sides(f, inside) < 0.6:
            continue
        out.append(f)
    out.sort(key=lambda f: (-f.outline.area))
    for i, f in enumerate(out):
        f.name = f"FIN{i + 1}"
    return out


def _air_both_sides(f, inside, n_pts=48):
    """Share of the slab's face (well inside its outline) that has open air just off both faces."""
    core = f.outline.buffer(-0.5)
    if core.is_empty:
        core = f.outline
    x0, y0, x1, y1 = core.bounds
    rng = np.random.default_rng(1)
    pts = []
    while len(pts) < n_pts:
        cand = np.column_stack([rng.uniform(x0, x1, 4 * n_pts), rng.uniform(y0, y1, 4 * n_pts)])
        import shapely
        pts += [p for p, k in zip(cand, shapely.contains_xy(core, cand[:, 0], cand[:, 1])) if k]
        if not len(cand):
            break
    pts = np.array(pts[:n_pts])
    if not len(pts):
        return 0.0
    P = f.to3d(pts)
    off = f.n * (f.thick / 2 + 0.4)
    a, b = inside(P + off), inside(P - off)
    return float(np.mean(~a & ~b))


def tabs(fin, inside, skin, length=3.0, step=0.25):
    """Tabs where the fin's ends run into the model: a strip past each end of the outline, kept
    only where the model is solid (`inside` tests 3-D points), less the skin allowance."""
    o = fin.outline
    x0, y0, x1, y1 = o.bounds
    out = []
    for end in (-1, 1):
        ue = x0 if end < 0 else x1
        near = o.intersection(box(ue - 0.75, y0 - 1, ue + 0.75, y1 + 1) if end < 0 else box(ue - 0.75, y0 - 1, ue + 0.75, y1 + 1))
        if near.is_empty:
            continue
        _, v0, _, v1 = near.bounds
        if v1 - v0 < 0.75:
            continue
        a0, a1 = (ue - length, ue + 0.5) if end < 0 else (ue - 0.5, ue + length)
        ga, gb = np.meshgrid(np.arange(a0, a1, step) + step / 2, np.arange(v0, v1, step) + step / 2)
        pts = np.column_stack([ga.ravel(), gb.ravel()])
        ins = inside(fin.to3d(pts))
        if not ins.any():
            continue
        cells = [box(a - step / 2, b - step / 2, a + step / 2, b + step / 2) for (a, b), k in zip(pts, ins) if k]
        g = unary_union(cells).buffer(0.01).buffer(-0.01 - skin)
        # keep only the part joined to the fin's end, and beyond the outline
        g = unary_union([p for p in polys(g) if p.distance(o) < 0.5 + skin])
        g = g.difference(o.buffer(-skin)) if not g.is_empty else g
        g = unary_union([p for p in polys(g.buffer(0)) if p.area > 0.75])
        if not g.is_empty:
            out.append(g)
    return out


def trace(fin, axis, value, pad=0.15):
    """Where the fin's slab passes through the plane coord[axis] == value, in that plane's
    (u, v) coordinates: the regular plate's sliver there is removed (the fin replaces it)."""
    normal = np.zeros(3); normal[axis] = 1
    origin = np.zeros(3); origin[axis] = value
    lo, hi = fin.body.bounds
    if not (lo[axis] - 0.01 <= value <= hi[axis] + 0.01):
        return Polygon()
    lines = trimesh.intersections.mesh_plane(fin.body, normal, origin)
    if len(lines) == 0:
        return Polygon()
    uv = [0, 2] if axis == 1 else [1, 2]
    pts = lines.reshape(-1, 3)[:, uv]
    return MultiPoint([tuple(p) for p in pts]).convex_hull.buffer(pad, join_style=2)
