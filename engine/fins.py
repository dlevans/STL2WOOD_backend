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


def find(mesh, T, skin, inside, log=print, min_area=10.0, min_chord=3.0, U=1.0):
    """Slab-like bodies of the mesh: much thinner than they are long and wide, and thin enough
    that one sheet in the middle stands in for them (but not thinner than the plywood), with open
    air on both faces. That last test is what tells a pylon or fin from surface detail: trim,
    panels and strips lying on a hull have the hull pressed against one face."""
    max_t = max(1.5 * U, 4 * T)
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
        if not (T + 2 * skin * 0.5 <= t <= max_t and chord >= max(2.5 * t, min_chord) and length >= 3 * t and length >= 4.0 * U):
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
        if outline.is_empty or outline.area < 4.0 * U * U:
            continue
        f = Fin(None, o, u, v, n, float(t), Polygon(outline.exterior), b)
        if _air_both_sides(f, inside, U=U) < 0.6:
            continue
        out.append(f)
    out.sort(key=lambda f: (-f.outline.area))
    for i, f in enumerate(out):
        f.name = f"FIN{i + 1}"
    return out


def thickness(mesh, max_t, faces=60000):
    """Wall thickness at every face of a (decimated) copy of the mesh: the distance straight in to the
    nearest face that looks the other way, or inf if there is none within max_t. Returns (copy, t)."""
    from scipy.spatial import cKDTree
    m = mesh
    if len(m.faces) > faces:
        try:
            m = mesh.simplify_quadric_decimation(face_count=faces)
        except Exception:
            pass
    c, n = m.triangles_center, m.face_normals
    th = np.full(len(c), np.inf)
    for i, nb in enumerate(cKDTree(c).query_ball_point(c, max_t, workers=-1)):
        if len(nb) < 2:
            continue
        nb = np.asarray(nb)
        d = c[nb] - c[i]
        depth = d @ -n[i]
        ok = (n[nb] @ n[i] < -0.5) & (depth > 0.05) & (depth > 0.7 * np.linalg.norm(d, axis=1))
        if ok.any():
            th[i] = depth[ok].min()
    return m, th


def plane_section(mesh, o, u, v, n, inside):
    """Solid region of the model on an arbitrary plane, in (u, v) coordinates about o."""
    from shapely.geometry import LineString
    from shapely.ops import polygonize
    lines = trimesh.intersections.mesh_plane(mesh, n, o)
    if len(lines) == 0:
        return Polygon()
    d = lines - o
    segs = np.round(np.stack([d @ u, d @ v], axis=-1) / 0.002) * 0.002
    ls = [LineString(sg) for sg in segs if np.linalg.norm(sg[1] - sg[0]) > 1e-9]
    faces = [f for f in polygonize(unary_union(ls)) if f.area > 1e-3]
    if not faces:
        return Polygon()
    rp = np.array([f.representative_point().coords[0] for f in faces])
    ins = inside(o + rp[:, :1] * u + rp[:, 1:2] * v)
    g = unary_union([f for f, k in zip(faces, ins) if k])
    return g.buffer(0.02).buffer(-0.02)


def _patch_axes(m, f):
    """Best-fit axes of the faces f, as columns: thinnest, middle, longest. Fitted to the face
    centres, but one or two big faces (a flat panel on a low-poly model) have too few centres to
    define a plane, so those use their corners."""
    P = m.triangles_center[f] if len(f) > 2 else m.triangles[f].reshape(-1, 3)
    return np.linalg.eigh(np.cov((P - P.mean(0)).T))[1]


def find_attached(mesh, T, skin, inside, taken=(), log=print, min_area=12.0, U=1.0):
    """Thin slabs that grow out of the main body rather than being separate bodies: ears, fins
    and blades modelled in one piece with the hull. `find` only sees separate bodies, and the
    stations and ribs cut such a slab into slivers too thin to keep, so it got no plywood at all.

    Faces whose wall is thin (both skins of the slab within max_t of each other) are grouped
    into patches; each patch with open air on both faces becomes a Fin on its best-fit plane.
    The part's outline is the model's true section on that plane within the patch, so a curved
    slab (a cupped ear) gets the flat strip that fits inside it and never pokes out of the skin."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    max_t = max(1.5 * U, 4 * T)
    try:
        m, th = thickness(mesh, max_t)
    except Exception as e:
        log(f"thin-slab search skipped: {e!r}")
        return []
    thin = th < max_t
    if thin.sum() < 12:
        return []
    if m.area_faces[thin].sum() > 0.3 * m.area:
        # most of the surface is thin: a hollow shell (a print file with a cavity), not a solid with
        # slabs growing out of it. Those are for "fill hollow insides", not for fins.
        log("thin-slab search skipped: most of the model is a thin shell")
        return []
    adj = m.face_adjacency
    k = thin[adj[:, 0]] & thin[adj[:, 1]]
    g = coo_matrix((np.ones(int(k.sum())), (adj[k, 0], adj[k, 1])), shape=(len(th), len(th)))
    _, lab = connected_components(g, directed=False)
    c, A = m.triangles_center, m.area_faces
    patches = []
    for L in np.unique(lab[thin]):
        f = np.nonzero((lab == L) & thin)[0]
        if A[f].sum() < 4.0 * U * U:
            continue
        P = c[f]
        vec = _patch_axes(m, f)
        patches.append(dict(f=f, lo=P.min(0), hi=P.max(0), n=vec[:, 0]))
    # one slab can come out as several patches (a thicker ridge between them): join neighbours
    # that face the same way and overlap
    merged = True
    while merged:
        merged = False
        for i in range(len(patches)):
            for j in range(i + 1, len(patches)):
                a, b = patches[i], patches[j]
                if abs(a["n"] @ b["n"]) > 0.8 and np.all(a["lo"] - 0.5 * U <= b["hi"]) and np.all(b["lo"] - 0.5 * U <= a["hi"]):
                    f = np.concatenate([a["f"], b["f"]])
                    P = c[f]
                    vec = _patch_axes(m, f)
                    patches[i] = dict(f=f, lo=P.min(0), hi=P.max(0), n=vec[:, 0])
                    patches.pop(j)
                    merged = True
                    break
            if merged:
                break
    out = []
    for pt in patches:
        f = pt["f"]
        if A[f].sum() / 2 < min_area:                  # both skins of the slab are in the patch
            continue
        P = c[f]
        ctr = P.mean(0)
        vec = _patch_axes(m, f)
        n, v, u = vec[:, 0], vec[:, 1], vec[:, 2]
        if np.ptp((P - ctr) @ u) < 4.0 * U or any(np.all((ctr >= lo - 0.5 * U) & (ctr <= hi + 0.5 * U)) for lo, hi in taken):
            continue
        if np.linalg.det(np.column_stack([u, v, n])) < 0:
            n = -n
        tw = float(np.median(th[f]))
        foot = MultiPoint([tuple(q) for q in np.column_stack([(P - ctr) @ u, (P - ctr) @ v])]).convex_hull.buffer(0.3 * U)
        # a curved slab: slide the plane through it and keep the offset that holds the most plywood
        dn = (P - ctr) @ n
        best = None
        for off in np.linspace(np.percentile(dn, 10), np.percentile(dn, 90), 7):
            o = ctr + n * off
            sec = plane_section(mesh, o, u, v, n, inside).intersection(foot)
            pc = max(polys(sec.buffer(0)), key=lambda q: q.area, default=None)
            if pc is not None and (best is None or pc.area > best[1].area):
                best = (o, pc)
        if best is None or best[1].area < 4.0 * U * U:
            continue
        o, outline = best
        body = m.submesh([f], append=True)
        fin = Fin(None, o, u, v, n, tw, Polygon(outline.exterior), body)
        # open air just off each skin of the slab (the flat-plane test in _air_both_sides is for
        # straight slabs; a curved one bends back into itself there)
        fs = f[np.argsort(-A[f])][:200]
        if np.mean(~inside(c[fs] + m.face_normals[fs] * 0.3 * U)) < 0.8:
            continue
        out.append(fin)
    out.sort(key=lambda f: -f.outline.area)
    return out


def _air_both_sides(f, inside, n_pts=48, U=1.0):
    """Share of the slab's face (well inside its outline) that has open air just off both faces."""
    core = f.outline.buffer(-0.5 * U)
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
    off = f.n * (f.thick / 2 + 0.4 * U)
    a, b = inside(P + off), inside(P - off)
    return float(np.mean(~a & ~b))


def tabs(fin, inside, skin, length=3.0, step=0.25, U=1.0):
    """Tabs where the fin's ends run into the model: a strip past each end of the outline, kept
    only where the model is solid (`inside` tests 3-D points), less the skin allowance."""
    o = fin.outline
    x0, y0, x1, y1 = o.bounds
    out = []
    length, step = length * U, step * U
    for end in (-1, 1):
        ue = x0 if end < 0 else x1
        near = o.intersection(box(ue - 0.75 * U, y0 - 1, ue + 0.75 * U, y1 + 1))
        if near.is_empty:
            continue
        _, v0, _, v1 = near.bounds
        if v1 - v0 < 0.75 * U:
            continue
        a0, a1 = (ue - length, ue + 0.5 * U) if end < 0 else (ue - 0.5 * U, ue + length)
        ga, gb = np.meshgrid(np.arange(a0, a1, step) + step / 2, np.arange(v0, v1, step) + step / 2)
        pts = np.column_stack([ga.ravel(), gb.ravel()])
        ins = inside(fin.to3d(pts))
        if not ins.any():
            continue
        cells = [box(a - step / 2, b - step / 2, a + step / 2, b + step / 2) for (a, b), k in zip(pts, ins) if k]
        g = unary_union(cells).buffer(0.01).buffer(-0.01 - skin)
        # keep only the part joined to the fin's end, and beyond the outline
        g = unary_union([p for p in polys(g) if p.distance(o) < 0.5 * U + skin])
        g = g.difference(o.buffer(-skin)) if not g.is_empty else g
        g = unary_union([p for p in polys(g.buffer(0)) if p.area > 0.75 * U * U])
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
