"""Loading, orienting and scaling a model, and slicing it into clean 2-D sections.

Frame coordinates (inches): +x = right, +y = forward (nose), +z = up.
The model is centred on x, and sits with its rear at y = 0 and its bottom at z = 0.
"""
import math
import numpy as np
import trimesh
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union, polygonize

UNIT_TO_IN = {"mm": 1 / 25.4, "cm": 1 / 2.54, "m": 39.3701, "in": 1.0, "ft": 12.0}
AXES = {"+x": (0, 1), "-x": (0, -1), "+y": (1, 1), "-y": (1, -1), "+z": (2, 1), "-z": (2, -1)}


def load_any(path):
    """Load STL / OBJ / PLY / 3MF / GLB / OFF as one triangle mesh."""
    m = trimesh.load(path, force="mesh", process=True)
    if isinstance(m, trimesh.Scene):
        m = m.dump(concatenate=True)
    if not isinstance(m, trimesh.Trimesh) or len(m.faces) == 0:
        raise ValueError("No triangles found in that file")
    m.remove_unreferenced_vertices()
    return m


def objects(mesh):
    """Object number of every face. Objects are the separate (unconnected) bodies in the file,
    numbered from the largest surface down; the same file always gets the same numbers."""
    lab = trimesh.graph.connected_component_labels(mesh.face_adjacency, node_count=len(mesh.faces))
    _, first, lab = np.unique(lab, return_index=True, return_inverse=True)
    area = np.bincount(lab, weights=mesh.area_faces)
    rank = np.empty(len(area), dtype=int)
    rank[np.lexsort((first, -area))] = np.arange(len(area))
    return rank[lab]


def drop_objects(mesh, removed):
    """The mesh without the objects the user removed (numbers from `objects`)."""
    if not removed:
        return mesh
    keep = ~np.isin(objects(mesh), [int(i) for i in removed])
    if not keep.any():
        raise ValueError("Every object in the model is removed. Keep at least one.")
    return mesh if keep.all() else mesh.submesh([np.nonzero(keep)[0]], append=True, repair=False)


def preview_mesh(mesh, max_faces=300000, max_objects=2000):
    """A lighter copy for the viewer with its faces sorted by object, and the list of objects:
    id, start/count (its faces in the copy) and bounds. The list is empty when there are too many
    to pick from (loose triangles rather than real objects)."""
    lab = objects(mesh)
    n = int(lab.max()) + 1
    if n > max_objects:
        if len(mesh.faces) > max_faces:
            try:
                return mesh.simplify_quadric_decimation(face_count=max_faces), [], n
            except Exception:
                pass
        return mesh, [], n
    share = min(1.0, max_faces / len(mesh.faces))
    order = np.argsort(lab, kind="stable")
    tris, out, at = [], [], 0
    for i, f in enumerate(np.split(order, np.cumsum(np.bincount(lab))[:-1])):
        t = mesh.triangles[f]
        lo, hi = t.min((0, 1)), t.max((0, 1))
        if share < 1 and len(f) > 500:
            try:
                small = mesh.submesh([f], append=True, repair=False).simplify_quadric_decimation(
                    face_count=max(200, int(len(f) * share)))
                if len(small.faces):
                    t = small.triangles
            except Exception:
                pass
        tris.append(t)
        out.append(dict(id=i, start=at, count=len(t), bounds=[lo.tolist(), hi.tolist()]))
        at += len(t)
    t = np.concatenate(tris)
    return trimesh.Trimesh(t.reshape(-1, 3), np.arange(3 * len(t)).reshape(-1, 3), process=False), out, n


def axis_vec(name):
    i, s = AXES[name]
    v = np.zeros(3); v[i] = s
    return v


def orient_matrix(up, forward):
    """Rotation taking the source axes so `forward` -> +y and `up` -> +z."""
    u, f = axis_vec(up), axis_vec(forward)
    if abs(u @ f) > 0.5:
        raise ValueError("Up and forward must be different axes")
    r = np.cross(f, u)
    return np.vstack([r, f, u])       # rows: new x, y, z in source coordinates


def prepare(mesh, s):
    """Orient, scale and place a copy of the mesh per settings. Returns (mesh, scale_in_per_unit)."""
    m = mesh.copy()
    R = np.eye(4); R[:3, :3] = orient_matrix(s["up"], s["forward"])
    m.apply_transform(R)
    ext = m.extents                     # x width, y length, z height
    if s["scale_mode"] == "dimension":
        idx = {"width": 0, "length": 1, "height": 2}[s["dimension"]]
        k = float(s["target_in"]) / ext[idx]
    else:
        k = float(s["factor"]) * UNIT_TO_IN[s.get("units", "mm")]
    m.apply_scale(k)
    b = m.bounds
    m.apply_translation([-(b[0][0] + b[1][0]) / 2, -b[0][1], -b[0][2]])
    return m, k


class Winding:
    """Generalized winding number inside test: robust for meshes with holes,
    overlapping shells and bad normals.  Uses a decimated copy for speed."""

    def __init__(self, mesh, max_faces=40000):
        m = mesh
        if len(m.faces) > max_faces:
            try:
                m = mesh.simplify_quadric_decimation(face_count=max_faces)
            except Exception:
                idx = np.random.default_rng(0).choice(len(mesh.faces), max_faces, replace=False)
                m = mesh.submesh([idx], append=True)
        self.T = np.asarray(m.triangles, dtype=np.float64)

    def __call__(self, P, chunk=8):
        P = np.atleast_2d(np.asarray(P, dtype=np.float64))
        out = np.empty(len(P))
        T = self.T
        for i in range(0, len(P), chunk):
            d = T[None] - P[i:i + chunk][:, None, None, :]
            a, b, c = d[:, :, 0], d[:, :, 1], d[:, :, 2]
            la, lb, lc = (np.linalg.norm(x, axis=-1) for x in (a, b, c))
            det = np.einsum('ijk,ijk->ij', a, np.cross(b, c))
            den = (la * lb * lc + np.einsum('ijk,ijk->ij', a, b) * lc
                   + np.einsum('ijk,ijk->ij', b, c) * la + np.einsum('ijk,ijk->ij', c, a) * lb)
            out[i:i + chunk] = np.arctan2(det, den).sum(1) / (2 * np.pi)
        return out


def polys(g):
    if g is None or g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    return [p for p in getattr(g, 'geoms', []) if isinstance(p, Polygon) and not p.is_empty]


class Slicer:
    def __init__(self, mesh, fill_voids=False, U=1.0):
        self.mesh = mesh
        self.fill_voids = fill_voids
        self.U = U          # size factor (units.size_unit): 1 at full size, smaller for miniatures
        self.clean = bool(mesh.is_watertight and mesh.is_winding_consistent)
        self.wind = None if self.clean else Winding(mesh)

    def section(self, axis, value):
        """Solid region of the plane coord[axis] == value, in plane (u, v) coordinates:
        axis 1 (station): (x, z); axis 0 (rib): (y, z)."""
        uv = [0, 2] if axis == 1 else [1, 2]
        normal = np.zeros(3); normal[axis] = 1
        origin = np.zeros(3); origin[axis] = value
        lines = trimesh.intersections.mesh_plane(self.mesh, normal, origin)
        if len(lines) == 0:
            return Polygon()
        tol = 0.002 * max(1.0, float(self.mesh.scale) / 100)
        segs = np.round(lines[:, :, uv] / tol) * tol
        ls = [LineString(s) for s in segs if np.linalg.norm(s[1] - s[0]) > 1e-9]
        faces = [f for f in polygonize(unary_union(ls)) if f.area > 1e-3]
        if not faces:
            return Polygon()
        if self.clean:
            # closed, consistent surface: even-odd fill.  The faces of the planar
            # arrangement are disjoint, so xor-ing their outer rings gives exactly
            # the even-odd region (annulus = outer disk xor inner disk, etc.)
            g = Polygon()
            for f in sorted(faces, key=lambda f: -f.area):
                g = g.symmetric_difference(Polygon(f.exterior))
        else:
            pts = []
            for f in faces:
                rp = f.representative_point()
                p3 = np.zeros(3); p3[axis] = value; p3[uv[0]] = rp.x; p3[uv[1]] = rp.y
                pts.append(p3)
            w = self.wind(np.array(pts))
            g = unary_union([f for f, wi in zip(faces, w) if abs(wi) > 0.5])
        U = self.U
        g = g.buffer(0.05 * U, join_style=2).buffer(-0.05 * U, join_style=2)
        out = []
        for p in polys(g):
            if self.fill_voids:
                p = Polygon(p.exterior)
            else:
                p = Polygon(p.exterior, [h for h in p.interiors if Polygon(h).area > 4.0 * U * U])
            if p.area > 0.5 * U * U:
                out.append(p)
        return unary_union(out).simplify(0.02 * U, preserve_topology=True) if out else Polygon()
