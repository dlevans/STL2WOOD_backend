"""Waffle frame: stations (x-z plates across the model) and ribs (y-z plates
running front to back), crossed with half-depth slots, split to fit the sheet
with splice plates, and lightened with holes.

Stations are slotted from the top, ribs from the bottom, so the ribs drop onto
the stations.
"""
import math
import numpy as np
from shapely import affinity
from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

from .meshio import polys
from . import fins as finlib
from .units import size_unit


def plane_positions(length, spacing, end_margin):
    """Evenly spaced positions across [0, length], centred, at most `spacing` apart."""
    usable = length - 2 * end_margin
    if usable <= 0:
        return [length / 2]
    n = int(math.floor(usable / spacing)) + 1
    span = (n - 1) * spacing
    start = (length - span) / 2
    return [round(start + i * spacing, 3) for i in range(n)]


def rib_positions(half_width, spacing, center_rib, end_margin):
    xs = []
    if center_rib:
        k = 1
        while k * spacing <= half_width - end_margin:
            xs += [k * spacing, -k * spacing]
            k += 1
        return [0.0] + sorted(xs, key=lambda x: (abs(x), -x))
    k = 0
    while (k + 0.5) * spacing <= half_width - end_margin:
        xs += [(k + 0.5) * spacing, -(k + 0.5) * spacing]
        k += 1
    return sorted(xs, key=lambda x: (abs(x), -x))


def _overlap_len(a, b):
    """Total shared z-length of two vertical line sets (different x, same z axis)."""
    def spans(g):
        geoms = getattr(g, "geoms", [g])
        return [(min(c[1] for c in s.coords), max(c[1] for c in s.coords)) for s in geoms if hasattr(s, "coords") and len(s.coords) > 1]
    tot = 0.0
    for z0, z1 in spans(a):
        for w0, w1 in spans(b):
            tot += max(0.0, min(z1, w1) - max(z0, w0))
    return tot


def _params(g, line2d, param):
    """Intervals (as line parameters) where the 2-D line crosses geometry g."""
    inter = g.intersection(LineString(line2d))
    out = []
    for sg in getattr(inter, 'geoms', [inter]):
        if isinstance(sg, LineString) and sg.length > 0.05:
            ts = param(np.array(sg.coords))
            out.append((float(ts.min()), float(ts.max())))
    return sorted(out)


def _bridges(g, u, z0, z1):
    """Does solid g join z0 to z1 along the line at u (so a bridge there stays inside the model)?"""
    if g.is_empty:
        return False
    return any(a <= z0 + 0.05 and b >= z1 - 0.05 for a, b in intervals(g, LineString([(u, -1e4), (u, 1e4)])))


def _span(ivs, z0, z1):
    """The plate interval holding the overlap z0..z1. Merging nearby overlaps can join two that no
    single interval spans; then take the one through the middle, or the overlap itself."""
    return (next((iv for iv in ivs if iv[0] <= z0 + 1e-6 and iv[1] >= z1 - 1e-6), None)
            or next((iv for iv in ivs if iv[0] <= (z0 + z1) / 2 <= iv[1]), None) or (z0, z1))


class Part:
    def __init__(self, name, kind, plane, value, poly, parent=None, offset=0.0):
        self.name, self.kind, self.plane, self.value = name, kind, plane, value
        self.poly, self.parent, self.offset = poly, parent or name, offset
        self.keep, self.cuts, self.slots, self.holes = Polygon(), [], [], 0
        self.local = False       # added by adaptive refinement, not part of the regular grid
        self.fr = None           # (o, u, v, n) for parts not on a station/rib plane (fins)

    def frame(self):
        if self.fr is not None:
            o, u, v, n = (np.asarray(a, float) for a in self.fr)
            return o + n * self.offset, u, v, n
        if self.plane == 'y':
            o, u, v, n = [0, self.value, 0.], [1, 0, 0.], [0, 0, 1.], [0, 1, 0.]
        else:
            o, u, v, n = [self.value, 0, 0.], [0, 1, 0.], [0, 0, 1.], [1, 0, 0.]
        o, n = np.array(o), np.array(n)
        return o + n * self.offset, np.array(u), np.array(v), n


def intervals(g, line):
    out = []
    inter = g.intersection(line)
    for s in getattr(inter, 'geoms', [inter]):
        if isinstance(s, LineString) and s.length > 0:
            zs = [c[1] for c in s.coords]
            out.append((min(zs), max(zs)))
    return sorted(out)


def merged_overlaps(si, ri, gap=4.0, U=1.0):
    ov = sorted((max(a, c), min(b, d)) for a, b in si for c, d in ri if min(b, d) - max(a, c) > 0.2 * U)
    out = []
    for z0, z1 in ov:
        if out and z0 - out[-1][1] < gap:
            out[-1] = (out[-1][0], max(out[-1][1], z1), out[-1][2] + [(out[-1][1], z0)])
        else:
            out.append((z0, z1, []))
    return out


class FrameBuilder:
    def __init__(self, slicer, s, log=print, progress=lambda f, msg: None):
        self.sl, self.s, self.log, self.progress = slicer, s, log, progress
        self.T = float(s["thickness"])
        self.U = U = size_unit(s)        # 1 at full size, smaller for miniatures
        self.SLOT = self.T + float(s.get("slot_clearance", 0.02))
        self.SKIN = float(s.get("skin_inset", 0.125))
        self.WEB = float(s.get("web", 2.5))
        self.SPLICE_HALF = float(s.get("splice_len", 12)) / 2
        self.MIN_W = float(s.get("min_width", 2.5))
        gap, margin = float(s.get("gap", 0.5)), float(s.get("margin", 0.5))
        self.FIT_W = float(s["sheet_w"]) - 2 * margin - gap - 1.5 * U
        self.FIT_H = float(s["sheet_h"]) - 2 * margin - gap - 1.5 * U
        self.warnings = []
        self.minw = {}           # per-plate smallest piece kept (local plates keep smaller ones)
        self.local_names = set()
        self.fins = []
        self.fine_w = max(2.5 * self.T, 0.5 * U)
        self._local_count = {}

    # ------------------------------------------------------------- plates
    def build(self):
        self.build_plates()
        return self.finish()

    def build_plates(self):
        """Stations and ribs sliced, pod ribs added, removed sections cut away (no joints yet)."""
        s, m = self.s, self.sl.mesh
        L, W = m.extents[1], m.extents[0]
        self.stations_y = plane_positions(L, float(s["station_spacing"]), min(2.0 * self.U, L / 4))
        # nose first: S1 is the station nearest the front
        self.stations = [(f"S{i+1}", y) for i, y in enumerate(sorted(self.stations_y, reverse=True))]
        xs = rib_positions(W / 2, float(s["rib_spacing"]), s.get("center_rib", True), min(1.5 * self.U, W / 4))
        self.ribs = []
        k = 0
        for x in xs:
            if abs(x) < 1e-6:
                self.ribs.append(("K", 0.0))
            else:
                if x > 0:
                    k += 1
                idx = k if x > 0 else k
                self.ribs.append((f"{'R' if x > 0 else 'L'}{idx}", round(x, 3)))
        self.log(f"{len(self.stations)} stations, {len(self.ribs)} ribs")

        plates = {}
        total = len(self.stations) + len(self.ribs)
        for i, (n, y) in enumerate(self.stations):
            plates[n] = ('y', y, self._plate(1, y))
            self.progress(0.05 + 0.35 * (i + 1) / total, f"Slicing {n}")
        for j, (n, x) in enumerate(self.ribs):
            plates[n] = ('x', x, self._plate(0, x))
            self.progress(0.05 + 0.35 * (len(self.stations) + j + 1) / total, f"Slicing {n}")
        self.plates = plates
        self._pod_ribs()
        self._global_st = list(self.stations)
        self._global_rb = list(self.ribs)
        self._cells()
        self._remove_cells()
        self._find_fins()
        self._refine()

    def finish(self):
        s = self.s
        self.progress(0.42, "Cutting joints")
        parts = self._joints()
        self.progress(0.5, "Splitting parts to fit the sheet")
        self.scraps = []
        final = self._split_all(parts)
        if self.scraps:
            self.warnings.append(
                f"{len(self.scraps)} small offcut(s) left over from splitting parts to fit the sheet were left out: "
                + ", ".join(self.scraps[:12]) + (" ..." if len(self.scraps) > 12 else ""))
        self.progress(0.62, "Lightening holes")
        if s.get("holes", True):
            for p in final:
                p.poly = self._holes(p)
        for p in final:
            p.poly = p.poly.buffer(0).simplify(0.01, preserve_topology=True)
        self.parts = final
        return final

    def _holds(self, q, sn, sy, rx):
        """Does the rib at x=rx really overlap station piece q (by at least 1.5" of height)?"""
        rn = next(n for n, x in self.ribs if x == rx)
        rg = self.plates[rn][2]
        a = q.intersection(LineString([(rx, -1e4), (rx, 1e4)]))
        b = rg.intersection(LineString([(sy, -1e4), (sy, 1e4)]))
        if a.is_empty or b.is_empty:
            return False
        return _overlap_len(a, b) >= 1.5 * self.U

    def _pod_ribs(self):
        """Engines, pods and other separate lumps can sit between the regular ribs, so no rib
        passes through them and their station rings would have nothing to slot into. Add a rib
        down the middle of every such lump (mirrored pairs get matching ribs)."""
        T = self.T
        rib_x = [x for n, x in self.ribs if not self.plates[n][2].is_empty]
        want = []
        for n, y in self.stations:
            for q in polys(self.plates[n][2]):
                x0, _, x1, _ = q.bounds
                if x1 - x0 < 2 * T + self.U:
                    continue
                cx, w = q.centroid.x, x1 - x0
                if any(abs(rx - cx) < 0.3 * w and self._holds(q, n, y, rx) for rx in rib_x):
                    continue
                want.append(round(cx * 4) / 4)
        if not want:
            return
        # one rib per cluster of lumps that line up front to back
        want.sort()
        groups = [[want[0]]]
        for x in want[1:]:
            (groups[-1].append(x) if x - groups[-1][-1] < 2.0 * self.U else groups.append([x]))
        new = [round(sum(g) / len(g), 2) for g in groups]
        # make mirrored pairs exactly symmetric
        base = list(new)
        for i, x in enumerate(base):
            for j, o in enumerate(base):
                if j != i and abs(x + o) < self.U:
                    new[i] = round((abs(x) + abs(o)) / 2 * (1 if x > 0 else -1), 2)
        new = sorted(set(new), key=lambda x: (abs(x), -x))
        kr = kl = 0
        added = []
        for x in new:
            if any(abs(x - rx) < 2 * T + 0.5 * self.U for rx in rib_x):
                continue
            if x >= 0:
                kr += 1; name = f"PR{kr}"
            else:
                kl += 1; name = f"PL{kl}"
            g = self._plate(0, x)
            if g.is_empty:
                continue
            self.ribs.append((name, x))
            self.plates[name] = ('x', x, g)
            rib_x.append(x)
            added.append(f'{name} at {x:+.1f}"')
        if added:
            self.log("added ribs through pods/engines: " + ", ".join(added))
            self.warnings.append("Added ribs through engines/pods that the regular ribs missed: " + ", ".join(added))

    # ------------------------------------------------------------ cells
    # Seen from above, the stations and ribs divide the model into a grid of bays ("cells").
    # The user can remove cells (an open cockpit, a cut-away): every plate stretch that only
    # borders removed cells goes, and plates bordering a kept cell stay as its wall.
    BIG = 1e4

    def _cells(self):
        B = self.BIG
        ys = sorted(y for _, y in self.stations)
        xs = sorted(x for _, x in self.ribs)
        st_at = {y: n for n, y in self.stations}
        rb_at = {x: n for n, x in self.ribs}
        self.grid_y = [-B] + ys + [B]
        self.grid_x = [-B] + xs + [B]
        (mx0, my0, _), (mx1, my1, _) = self.sl.mesh.bounds
        removed = [tuple(map(float, p)) for p in (self.s.get("removed") or [])]
        self.cells = {}
        for i in range(len(self.grid_y) - 1):
            y0, y1 = self.grid_y[i], self.grid_y[i + 1]
            for j in range(len(self.grid_x) - 1):
                x0, x1 = self.grid_x[j], self.grid_x[j + 1]
                zs = []
                for y in (y0, y1):
                    if y in st_at:
                        g = self.plates[st_at[y]][2].intersection(box(x0, -B, x1, B))
                        if not g.is_empty:
                            zs += [g.bounds[1], g.bounds[3]]
                for x in (x0, x1):
                    if x in rb_at:
                        g = self.plates[rb_at[x]][2].intersection(box(y0, -B, y1, B))
                        if not g.is_empty:
                            zs += [g.bounds[1], g.bounds[3]]
                if not zs:
                    continue
                nose = st_at.get(y1, "nose")      # larger y is nearer the front
                tail = st_at.get(y0, "tail")
                left = rb_at.get(x0, "side")
                right = rb_at.get(x1, "side")
                self.cells[(i, j)] = dict(
                    id=f"{i}-{j}", label=f"{nose}–{tail} · {left}–{right}",
                    x0=round(max(x0, mx0), 3), x1=round(min(x1, mx1), 3),
                    y0=round(max(y0, my0), 3), y1=round(min(y1, my1), 3),
                    z0=round(min(zs), 3), z1=round(max(zs), 3),
                    removed=any(x0 < px < x1 and y0 < py < y1 for px, py in removed))

    def _remove_cells(self):
        self._gone = {k for k, c in self.cells.items() if c["removed"]}
        if not self._gone:
            return
        for n, (plane, val, g) in list(self.plates.items()):
            if not g.is_empty:
                self.plates[n] = (plane, val, self._clip_removed(plane, val, g, self.MIN_W))
        self.log(f"removed {len(self._gone)} section(s)")

    def _clip_removed(self, plane, val, g, minw, min_area=None):
        """Cut a plate back to the stretches that border a kept cell. A plate on a grid line walls
        the cells either side of it; one between grid lines (adaptive) lies inside a single row/column."""
        gone = getattr(self, "_gone", None)
        if not gone or g.is_empty:
            return g
        B, T = self.BIG, self.T
        min_area = 4.0 * self.U ** 2 if min_area is None else min_area
        kept = lambda i, j: (i, j) not in gone
        ny, nx = len(self.grid_y) - 1, len(self.grid_x) - 1
        grid = self.grid_y if plane == 'y' else self.grid_x
        on = next((k for k, v in enumerate(grid) if abs(v - val) < 1e-6), None)
        if on is not None:
            rows = (on - 1, on)
        else:
            k = max(i for i, v in enumerate(grid) if v < val)
            rows = (k, k)
        if plane == 'y':     # station: spans along x
            spans = [(self.grid_x[j], self.grid_x[j + 1]) for j in range(nx) if kept(rows[0], j) or kept(rows[1], j)]
        else:                # rib: spans along y
            spans = [(self.grid_y[i], self.grid_y[i + 1]) for i in range(ny) if kept(i, rows[0]) or kept(i, rows[1])]
        # run each kept stretch on to the far face of the plate that closes it off
        keep = unary_union([box(a - T / 2, -B, b + T / 2, B) for a, b in spans]) if spans else Polygon()
        out = [p for p in polys(g.intersection(keep).buffer(0)) if p.area > min_area and not p.buffer(-minw / 2).is_empty]
        return unary_union(out) if out else Polygon()

    # ------------------------------------------------------- adaptive
    def _refine(self):
        """Like a slicer's tree supports: where the skin is still unsupported, add short local
        stations and ribs, halving the spacing each round down to min_spacing. Each local plate is
        trimmed to the feature it supports plus one bay of the regular grid, so it slots into it."""
        s = self.s
        if not s.get("adaptive"):
            return
        from .coverage import analyse, part_plates, probe_mesh
        T = self.T
        self.min_sp = max(float(s.get("min_spacing", 1.0)), round(2 * T + 0.005, 2))
        self.base_sp = max(float(s["station_spacing"]), float(s["rib_spacing"]))
        if self.min_sp >= self.base_sp / 2:      # a "closest" spacing at or above the base can't refine anything
            self.min_sp = max(round(2 * T + 0.005, 2), self.base_sp / 4)
            self.warnings.append(f"Closest spacing was not below the station/rib spacing; used {self.min_sp:g}\" instead.")
        probe = probe_mesh(self.sl)
        target, rounds, before, finest = self.base_sp, 0, None, None
        while rounds < 8:
            rounds += 1
            target = max(self.min_sp, target / 2)
            parts = self._dry_joints()
            _, cov = analyse(probe, part_plates(parts), s, self.stations, self.ribs, self.cells.values())
            if before is None:
                before = cov["unsupported_pct"]
            if not cov["regions"]:
                break
            self.progress(0.4, f'Adding stations and ribs where needed ({target:g}" spacing)')
            # only plywood that survives the joints counts as already there
            alive = {}
            for q in parts:
                alive[q.name] = q.poly
            added = sum(self._fill(r, target, alive) for r in cov["regions"])
            if added:
                finest = target
            if not added and target <= self.min_sp:
                break
        # local plates that ended up holding nothing (no crossing plate) are just clutter: drop them
        if self.local_names:
            alive = {q.name for q in self._dry_joints()}
            for n in [n for n in self.local_names if n not in alive]:
                self.local_names.discard(n)
                self.plates.pop(n, None)
                self.minw.pop(n, None)
                self.stations = [t for t in self.stations if t[0] != n]
                self.ribs = [t for t in self.ribs if t[0] != n]
        n_st = sum(1 for n in self.local_names if self.plates[n][0] == 'y')
        n_rb = len(self.local_names) - n_st
        if self.local_names:
            msg = (f"Adaptive: added {n_st} local station(s) and {n_rb} local rib(s) where the skin needed them"
                   f", spaced down to {finest:g}\" (limit {self.min_sp:g}\")")
            self.log(msg)
            self.warnings.append(msg)
        self.adaptive = dict(local_stations=n_st, local_ribs=n_rb, min_spacing=self.min_sp, rounds=rounds, finest=finest,
                             unsupported_before=before)

    def _dry_joints(self):
        """The parts _joints would make (it drops pieces that touch nothing), leaving state untouched."""
        saved = (dict(self.plates), list(self.warnings), getattr(self, "crossings", None))
        try:
            return self._joints()
        finally:
            self.plates, self.warnings, self.crossings = saved

    def _fill(self, r, target, alive):
        """Add local plates through one unsupported region so no gap there exceeds `target`."""
        lo, hi = r["lo"], r["hi"]
        pad = self.base_sp
        n_added = 0
        for plane in ('y', 'x'):
            axis = 1 if plane == 'y' else 0          # the coordinate the plates are spaced along
            other = 0 if plane == 'y' else 1         # the plate's own horizontal coordinate
            a0, a1 = lo[axis], hi[axis]
            foot = box(lo[other] - 0.5, lo[2] - 0.5, hi[other] + 0.5, hi[2] + 0.5)
            clip = box(lo[other] - pad, lo[2] - pad, hi[other] + pad, hi[2] + pad)
            lst = self.stations if plane == 'y' else self.ribs
            near = [v for n, v in lst if n in alive and alive[n].intersects(foot)]
            w = a1 - a0
            k = max(1, math.ceil(w / target))
            want = [a0 + (i + 0.5) * w / k for i in range(k)]
            for p in want:
                # a plate already runs through here but the spot is still bare: its piece there was too
                # thin to keep, so give that plate the small piece instead of adding a new plate
                by = [(abs(p - v), n, v) for n, v in lst if abs(p - v) < 0.45 * target and n in alive
                      and alive[n].intersects(foot)]
                close = [min(by)] if by else [(abs(p - v), n, v) for n, v in lst
                         if abs(p - v) < self.min_sp and self.plates[n][2].intersects(clip)]
                # (otherwise never put a plate closer than min_spacing to one it would overlap: join that one)
                v = min(close)[2] if close else round(p, 3)
                g = self._local_geom(axis, v, foot, clip)
                if g.is_empty:
                    continue
                if close:
                    n = min(close)[1]
                    pl, val, old = self.plates[n]
                    new = unary_union([old, g])
                    if new.area - old.area < 0.5 * self.U ** 2:
                        continue
                    self.plates[n] = (pl, val, new)
                else:
                    n = self._local_name(plane, v)
                    self.plates[n] = (plane, v, g)
                    lst.append((n, v))
                    self.local_names.add(n)
                self.minw[n] = self.fine_w
                near.append(v)
                n_added += 1
        return n_added

    def _local_geom(self, axis, v, foot, clip):
        g = self._plate(axis, v, min_w=self.fine_w, min_area=self.U ** 2)
        pcs = [q for q in polys(g) if q.intersects(foot)]
        if not pcs:
            return Polygon()
        g = unary_union(pcs).intersection(clip)
        out = [q for q in polys(g.buffer(0)) if q.area > self.U ** 2 and not q.buffer(-self.fine_w / 2).is_empty]
        g = unary_union(out) if out else Polygon()
        return self._clip_removed('y' if axis == 1 else 'x', v, g, self.fine_w, self.U ** 2)

    def _local_name(self, plane, v):
        """S12.1 = first local station just aft of S12; R3.2 = second local rib just inside R3."""
        if plane == 'y':
            fwd = sorted([(y, n) for n, y in self._global_st if y > v]) or sorted((y, n) for n, y in self._global_st)[-1:]
            base = fwd[0][1]
        else:
            side = [(abs(x), n) for n, x in self._global_rb if (x > 0) == (v > 0) and abs(x) > abs(v)]
            base = min(side)[1] if side else max((abs(x), n) for n, x in self._global_rb)[1]
        self._local_count[base] = self._local_count.get(base, 0) + 1
        return f"{base}.{self._local_count[base]}"

    # ---------------------------------------------------------- fins
    def _inside(self, P):
        sl = getattr(self.sl, "sl", self.sl)
        P = np.atleast_2d(P)
        if sl.clean:
            return sl.mesh.contains(P)
        return np.abs(sl.wind(P)) > 0.5

    def _find_fins(self):
        """Thin slabs (pylons, fins) become flat parts in their own plane; see fins.py."""
        if not self.s.get("fins", True):
            return
        cache = getattr(self.sl, "_fins", None)
        if cache is None:
            cache = {}
            try:
                self.sl._fins = cache
            except Exception:
                pass
        key = (round(self.T, 4), round(self.SKIN, 4))
        if key not in cache:
            found = finlib.find(self.sl.mesh, self.T, self.SKIN, self._inside,
                                 min_area=10.0 * self.U ** 2, min_chord=3.0 * self.U, U=self.U)
            # slabs that are part of the main body (ears, blades) - find() only sees separate bodies
            taken = [tuple(f.body.bounds) for f in found]
            found += finlib.find_attached(self.sl.mesh, self.T, self.SKIN, self._inside, taken, log=self.log,
                                            min_area=12.0 * self.U ** 2, U=self.U)
            for i, f in enumerate(found):
                f.name = f"FIN{i + 1}"
            cache[key] = found
        found = cache[key]
        if not found:
            return
        names = []
        for f in found:
            f.tabs = finlib.tabs(f, self._inside, self.SKIN, U=self.U)
            if not f.tabs:
                continue                      # joins nothing: not a pylon, leave it to the plates
            f.poly = unary_union([f.outline.buffer(-self.SKIN, join_style=2)] + f.tabs).buffer(0)
            if f.poly.is_empty:
                continue
            self.fins.append(f)
            names.append(f.name)
        if not self.fins:
            return
        # take the slivers the regular plates had inside the slabs out (the fins replace them)
        for n, (plane, val, g) in list(self.plates.items()):
            axis = 1 if plane == 'y' else 0
            ng = g
            for f in self.fins:
                tr = finlib.trace(f, axis, val)
                if not tr.is_empty:
                    ng = ng.difference(tr)
            if ng is not g:
                mw = self.minw.get(n, self.MIN_W)
                keep = [q for q in polys(ng.buffer(0)) if q.area > self.U ** 2 and not q.buffer(-mw / 2).is_empty]
                self.plates[n] = (plane, val, unary_union(keep) if keep else Polygon())
        # every tab needs a plate across it to slot into: add a short local one where none passes
        for f in self.fins:
            self._fin_anchor(f)
        self.log(f"{len(self.fins)} thin part(s) as flat plates: " + ", ".join(names))

    def _fin_anchor(self, f):
        v = f.v
        if max(abs(v[0]), abs(v[1])) < 0.5:
            return                                  # chord runs up/down: no upright family crosses it cleanly
        plane, axis = ('y', 1) if abs(v[1]) >= abs(v[0]) else ('x', 0)
        lst = self.stations if plane == 'y' else self.ribs
        oth = 0 if axis == 1 else 1
        for tab in f.tabs:
            P = f.to3d(np.array(tab.exterior.coords))
            lo, hi = P.min(0), P.max(0)
            a0, a1 = lo[axis] + 0.6, hi[axis] - 0.6
            if a1 <= a0:
                continue
            foot = box(lo[oth] - 0.25, lo[2] - 0.25, hi[oth] + 0.25, hi[2] + 0.25)
            if any(a0 <= val <= a1 and self.plates[n][2].intersects(foot) for n, val in lst):
                continue
            c = round((a0 + a1) / 2, 3)
            pad = max(float(self.s["station_spacing"]), float(self.s["rib_spacing"]))
            clip = box(lo[oth] - pad, lo[2] - pad, hi[oth] + pad, hi[2] + pad)
            g = self._plate(axis, c, min_w=self.fine_w, min_area=self.U ** 2)
            pcs = [q for q in polys(g) if q.intersects(foot)]
            g = unary_union(pcs).intersection(clip) if pcs else Polygon()
            g = unary_union([q for q in polys(g.buffer(0)) if q.area > self.U ** 2 and not q.buffer(-self.fine_w / 2).is_empty])
            if g.is_empty:
                continue
            same = [(n, val) for n, val in lst if abs(val - c) < 1e-3]
            if same:
                n = same[0][0]
                self.plates[n] = (plane, c, unary_union([self.plates[n][2], g]))
            else:
                n = self._local_name(plane, c)
                self.plates[n] = (plane, c, g)
                lst.append((n, c))
                self.local_names.add(n)
            self.minw[n] = self.fine_w

    def _fin_joints(self, plates, slots, keepout):
        """Half-lap joints where a fin's tab crosses a station or rib. Their joint line runs along
        the fin, so each piece is slotted from the end it is free at; where no such joint is
        possible (the plate runs past the fin both ways) the fin is trimmed clear of the plate."""
        T, SLOT = self.T, self.SLOT
        out = []
        for f in self.fins:
            fslots, fkeep, trims, joined = [], [], [], 0
            nF = f.n / np.linalg.norm(f.n)
            for n, (plane, val, g) in plates.items():
                if g.is_empty:
                    continue
                nP = np.array([0., 1., 0.]) if plane == 'y' else np.array([1., 0., 0.])
                dl = np.cross(nP, nF)
                s = np.linalg.norm(dl)
                if s < 0.25:
                    continue
                dl /= s
                d1, d2, c12 = val, float(nF @ f.o), float(nP @ nF)
                X0 = ((d1 - d2 * c12) * nP + (d2 - d1 * c12) * nF) / (1 - c12 ** 2)
                if plane == 'y':
                    to_p = lambda X: X[:, [0, 2]]
                    from_p = lambda uv: np.column_stack([uv[:, 0], np.full(len(uv), val), uv[:, 1]])
                else:
                    to_p = lambda X: X[:, [1, 2]]
                    from_p = lambda uv: np.column_stack([np.full(len(uv), val), uv[:, 0], uv[:, 1]])
                ends = np.array([X0 - 1e3 * dl, X0 + 1e3 * dl])
                pi = _params(g, to_p(ends), lambda uv: (from_p(uv) - X0) @ dl)
                fi = _params(f.poly, f.to2d(ends), lambda ab: (f.to3d(ab) - X0) @ dl)
                if not pi or not fi:
                    continue
                w = SLOT / s
                for pa, pb in pi:
                    for fa, fb in fi:
                        o0, o1 = max(pa, fa), min(pb, fb)
                        if o1 - o0 < 0.75 * self.U:
                            continue
                        mid = (o0 + o1) / 2
                        cost_a = (pb - o1) + (o0 - fa)        # plate slotted toward its high end
                        cost_b = (o0 - pa) + (fb - o1)        # plate slotted toward its low end
                        seg = lambda a, b, to, wid: LineString(to(np.array([X0 + a * dl, X0 + b * dl]))).buffer(wid / 2, cap_style=2)
                        if min(cost_a, cost_b) > 2.5 * self.U:
                            trims.append(seg(pa - 0.3 * self.U, pb + 0.3 * self.U, f.to2d, T / s + 0.2 * self.U))
                            continue
                        if cost_a <= cost_b:
                            ps, fs_ = (mid, pb + self.U), (fa - self.U, mid)
                        else:
                            ps, fs_ = (pa - self.U, mid), (mid, fb + self.U)
                        slots[n].append(seg(*ps, to_p, w))
                        fslots.append(seg(*fs_, f.to2d, w))
                        keepout[n].append(seg(o0, o1, to_p, T / s))
                        fkeep.append(seg(o0, o1, f.to2d, T / s))
                        self.crossings.append((n, f.name, o0, o1))
                        joined += 1
            g = f.poly
            if trims:
                g = g.difference(unary_union(trims))
            if fslots:
                g = g.difference(unary_union(fslots))
            pcs = [q for q in polys(g.buffer(0)) if q.area > 2.0 * self.U ** 2]
            if not pcs:
                continue
            # keep the main piece and anything still joined
            kg = unary_union(fkeep) if fkeep else Polygon()
            main = max(pcs, key=lambda q: q.area)
            pcs = [q for q in pcs if q is main or (not kg.is_empty and q.buffer(0.3 * self.U).intersects(kg))]
            p = Part(f.name, 'fin', 'f', 0.0, unary_union(pcs))
            p.fr = (f.o, f.u, f.v, nF)
            p.keep, p.slots = kg, fslots
            out.append(p)
            if not joined:
                self.warnings.append(f"{f.name} has no plate to slot into; glue or screw it to the frame.")
        return out

    def _solid(self, axis, v):
        """The model's full cross-section in that plane (before the skin allowance)."""
        return self.sl.section(axis, v)

    def _plate(self, axis, v, min_w=None, min_area=None):
        min_w = self.MIN_W if min_w is None else min_w
        min_area = 4.0 * self.U ** 2 if min_area is None else min_area
        g = self.sl.section(axis, v)
        g = g.buffer(-self.SKIN, join_style=2)
        for f in self.fins:                   # a fin part replaces the sliver this plane had there
            tr = finlib.trace(f, axis, v)
            if not tr.is_empty:
                g = g.difference(tr)
        out = []
        for p in polys(g.buffer(0)):
            if p.area > min_area and not p.buffer(-min_w / 2).is_empty:
                out.append(p)
        return unary_union(out) if out else Polygon()

    # ------------------------------------------------------------ joints
    def _joints(self):
        T, SLOT = self.T, self.SLOT
        plates = self.plates
        slots = {n: [] for n in plates}
        keepout = {n: [] for n in plates}
        self.crossings = []
        for sn, sy in self.stations:
            for rn, rx in self.ribs:
                sg, rg = plates[sn][2], plates[rn][2]
                if sg.is_empty or rg.is_empty:
                    continue
                vline_s = LineString([(rx, -1e4), (rx, 1e4)])
                vline_r = LineString([(sy, -1e4), (sy, 1e4)])
                si, ri = intervals(sg, vline_s), intervals(rg, vline_r)
                # Small gaps between the two plates' pieces are bridged so one joint holds both, but only
                # where the model really is solid there (a gap the skin allowance pinched shut). An air
                # gap (e.g. between a hull and a saucer above it) is left open: bridging it put plywood
                # tabs in mid-air, poking out of the skin.
                fs, fr = [], []
                for z0, z1, gaps in merged_overlaps(si, ri, gap=4.0 * self.U, U=self.U):
                    for g0, g1 in gaps:
                        bs = box(rx - 2 * self.U, g0 - 0.1, rx + 2 * self.U, g1 + 0.1).intersection(self._solid(1, sy))
                        br = box(sy - 2 * self.U, g0 - 0.1, sy + 2 * self.U, g1 + 0.1).intersection(self._solid(0, rx))
                        if _bridges(bs, rx, g0, g1) and _bridges(br, sy, g0, g1):
                            fs.append(bs)
                            fr.append(br)
                if fs:
                    plates[sn] = ('y', sy, unary_union([sg] + fs))
                    plates[rn] = ('x', rx, unary_union([rg] + fr))
                    sg, rg = plates[sn][2], plates[rn][2]
                    si, ri = intervals(sg, vline_s), intervals(rg, vline_r)
                for z0, z1, _ in merged_overlaps(si, ri, gap=0.25 * self.U, U=self.U):
                    if z1 - z0 < self.U:
                        continue
                    a, b = _span(si, z0, z1)
                    c, d = _span(ri, z0, z1)
                    mid = (z0 + z1) / 2
                    s_top = b if b > z1 + 0.6 * self.U else z1
                    r_bot = c if c < z0 - 0.6 * self.U else z0
                    self.crossings.append((sn, rn, z0, z1))
                    slots[sn].append(box(rx - SLOT / 2, mid, rx + SLOT / 2, s_top + 1))
                    slots[rn].append(box(sy - SLOT / 2, r_bot - 1, sy + SLOT / 2, mid))
                    keepout[sn].append(box(rx - T / 2, z0, rx + T / 2, z1))
                    keepout[rn].append(box(sy - T / 2, z0, sy + T / 2, z1))
        fin_parts = self._fin_joints(plates, slots, keepout) if self.fins else []
        self.log(f"{len(self.crossings)} slot joints")

        parts = list(fin_parts)
        dropped = []
        for n, (plane, val, g) in plates.items():
            if g.is_empty:
                continue
            if slots[n]:
                g = g.difference(unary_union(slots[n]))
            keep_g = unary_union(keepout[n]) if keepout[n] else Polygon()
            pcs = []
            small = (1.0 if n in self.minw else 4.0) * self.U ** 2
            for q in polys(g.buffer(0)):
                if q.area <= small:
                    continue
                if not q.buffer(0.3 * self.U).intersects(keep_g):
                    dropped.append(f"{n} ({q.bounds[2]-q.bounds[0]:.0f}\" x {q.bounds[3]-q.bounds[1]:.0f}\")")
                    continue
                pcs.append(q)
            if not pcs:
                continue
            p = Part(n, 'station' if plane == 'y' else 'rib', plane, val, unary_union(pcs))
            p.keep, p.slots, p.local = keep_g, slots[n], n in self.local_names
            parts.append(p)
        if dropped:
            self.warnings.append(
                f"{len(dropped)} piece(s) touched no other plate and were left out "
                f"(add stations/ribs closer together to catch them): " + ", ".join(dropped[:12])
                + (" ..." if len(dropped) > 12 else ""))
        return parts

    # --------------------------------------------------------- splitting
    def fits(self, g):
        c = list(g.minimum_rotated_rectangle.exterior.coords)
        a, b = sorted([math.dist(c[0], c[1]), math.dist(c[1], c[2])])
        if a <= self.FIT_H and b <= self.FIT_W:
            return True
        for deg in range(0, 180, 5):
            x0, y0, x1, y1 = affinity.rotate(g, deg, origin=(0, 0)).bounds
            if x1 - x0 <= self.FIT_W and y1 - y0 <= self.FIT_H:
                return True
        return False

    def all_fit(self, g):
        return all(self.fits(p) for p in polys(g))

    @staticmethod
    def halves(g, axis, pos):
        x0, y0, x1, y1 = g.bounds
        if axis == 0:
            return (g.intersection(box(x0 - 1, y0 - 1, pos, y1 + 1)),
                    g.intersection(box(pos, y0 - 1, x1 + 1, y1 + 1)))
        return (g.intersection(box(x0 - 1, y0 - 1, x1 + 1, pos)),
                g.intersection(box(x0 - 1, pos, x1 + 1, y1 + 1)))

    @staticmethod
    def cut_line(g, axis, pos):
        x0, y0, x1, y1 = g.bounds
        return (LineString([(pos, y0 - 1), (pos, y1 + 1)]) if axis == 0
                else LineString([(x0 - 1, pos), (x1 + 1, pos)]))

    def best_cut(self, g, keep):
        x0, y0, x1, y1 = g.bounds
        long_axis = 0 if (x1 - x0) >= (y1 - y0) else 1
        keep_ps = polys(keep)
        best = None
        for axis in (0, 1):
            lo, hi = (x0, x1) if axis == 0 else (y0, y1)
            step = max(0.5 * self.U, (hi - lo) / 160)
            for pos in np.arange(lo + 4 * self.U, hi - 4 * self.U, step):
                a, b = self.halves(g, axis, pos)
                if a.area < 20 * self.U ** 2 or b.area < 20 * self.U ** 2:
                    continue
                fa, fb = self.all_fit(a), self.all_fit(b)
                if not (fa or fb):
                    continue
                line = self.cut_line(g, axis, pos)
                cut_len = g.intersection(line).length
                if cut_len < 0.1 * self.U:
                    continue
                pen = 0.0
                zone = line.buffer(self.SPLICE_HALF + 0.75 * self.U, cap_style=2)
                for k in keep_ps:
                    if zone.intersects(k):
                        kb = k.bounds
                        parallel = (kb[2] - kb[0] < kb[3] - kb[1]) == (axis == 0)
                        if parallel:
                            pen += 1e4
                        elif line.intersects(k):
                            pen += 40
                if axis != long_axis:
                    pen += 60
                for q in polys(a) + polys(b):
                    if q.area < 40 * self.U ** 2 or q.buffer(-self.MIN_W / 2 - 0.25 * self.U).is_empty:
                        pen += 400
                big = max(a.area if fa else 0, b.area if fb else 0)
                score = 1.5 * cut_len + pen - 0.05 * big + (0 if (fa and fb) else 20)
                if best is None or score < best[0]:
                    best = (score, axis, pos)
        return best

    def split_poly(self, g, keep):
        todo, done, cuts = [g], [], []
        for _ in range(80):
            if not todo:
                break
            g = todo.pop()
            if self.all_fit(g):
                done.append(g); continue
            ps = polys(g)
            if len(ps) > 1:
                todo += ps; continue
            bc = self.best_cut(g, keep)
            if bc is None:
                self.warnings.append("A piece could not be split to fit the sheet; it is left whole.")
                done.append(g); continue
            _, axis, pos = bc
            a, b = self.halves(g, axis, pos)
            cuts.append(g.intersection(self.cut_line(g, axis, pos)))
            todo += [a, b]
        return [q for d in done for q in polys(d) if q.area > 4 * self.U ** 2], cuts

    def splices(self, p, cuts):
        out = []
        T = self.T
        U = self.U
        base = p.poly.buffer(-0.25 * U, join_style=2)
        if not p.keep.is_empty:
            base = base.difference(p.keep.buffer(T / 2 + 0.375 * U, join_style=2))
        if p.slots:
            base = base.difference(unary_union(p.slots).buffer(0.375 * U))
        for cut in cuts:
            for seg in getattr(cut, 'geoms', [cut]):
                if not isinstance(seg, LineString) or seg.length < 0.75 * U:
                    continue
                sp = base.intersection(seg.buffer(self.SPLICE_HALF, cap_style=2))
                for q in polys(sp.buffer(0)):
                    if q.area < 4 * U * U or q.intersection(seg).length < 0.75 * U:
                        continue
                    out.append(q.simplify(0.02 * U))
        return out

    def _split_all(self, parts):
        final, splices = [], []
        n = len(parts)
        for i, p in enumerate(parts):
            self.progress(0.5 + 0.12 * (i + 1) / max(n, 1), f"Fitting {p.name} to the sheet")
            pieces, cuts = self.split_poly(p.poly, p.keep)
            # Only scraps created by splitting are thrown away (tiny ends, slivers). Whole pieces that
            # were never cut - like the small rings through a nacelle - always stay.
            scrap_area = max(4.0 * self.U ** 2, 4 * self.MIN_W ** 2)
            thin = [q for q in pieces if cuts and (q.area < scrap_area or q.buffer(-self.MIN_W / 2).is_empty)]
            pieces = [q for q in pieces if q not in thin]
            if thin:
                self.scraps += [f"{p.name} ({q.bounds[2]-q.bounds[0]:.0f}\" x {q.bounds[3]-q.bounds[1]:.0f}\")" for q in thin]
            key = (lambda q: (-q.centroid.x, -q.centroid.y)) if p.plane == 'x' else \
                  (lambda q: (-round(q.centroid.y / 6), q.centroid.x))
            pieces.sort(key=key)
            for j, q in enumerate(pieces):
                nm = p.name if len(pieces) == 1 else f"{p.name}{chr(65 + j) if j < 26 else j}"
                np_ = Part(nm, p.kind, p.plane, p.value, q, parent=p.name)
                np_.keep, np_.cuts, np_.slots, np_.local, np_.fr = p.keep, cuts, p.slots, p.local, p.fr
                final.append(np_)
            good = [q for q in self.splices(p, cuts)
                    if sum(1 for pc in pieces if pc.intersection(q).area > 2 * self.U ** 2) >= 2]
            for j, q in enumerate(good):
                sp = Part(f"SP-{p.name}-{j+1}", 'splice', p.plane, p.value, q, parent=p.name, offset=self.T)
                sp.fr = p.fr
                splices.append(sp)
        return final + splices

    # ------------------------------------------------------------ holes
    def _holes(self, p):
        g = p.poly
        if p.kind == 'splice' or g.area < 100 * self.U ** 2:
            return g
        web = self.WEB
        zone = g.buffer(-web, join_style=2)
        if zone.is_empty:
            return g
        if not p.keep.is_empty:
            zone = zone.difference(p.keep.buffer(web * 0.7 + self.T / 2, join_style=2))
        if p.slots:
            zone = zone.difference(unary_union(p.slots).buffer(web * 0.7))
        for c in p.cuts:
            zone = zone.difference(c.buffer(self.SPLICE_HALF + web / 2, cap_style=2))
        r = min(1.5 * self.U, web * 0.6)
        zone = zone.buffer(-r, join_style=1).buffer(r, join_style=1)
        holes = [h for h in polys(zone) if h.area > max(12 * self.U ** 2, 3 * web * web)]
        if not holes:
            return g
        p.holes = len(holes)
        return g.difference(unary_union(holes))
