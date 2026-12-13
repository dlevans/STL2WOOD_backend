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


class Part:
    def __init__(self, name, kind, plane, value, poly, parent=None, offset=0.0):
        self.name, self.kind, self.plane, self.value = name, kind, plane, value
        self.poly, self.parent, self.offset = poly, parent or name, offset
        self.keep, self.cuts, self.slots, self.holes = Polygon(), [], [], 0

    def frame(self):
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


def merged_overlaps(si, ri, gap=4.0):
    ov = sorted((max(a, c), min(b, d)) for a, b in si for c, d in ri if min(b, d) - max(a, c) > 0.2)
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
        self.SLOT = self.T + float(s.get("slot_clearance", 0.02))
        self.SKIN = float(s.get("skin_inset", 0.125))
        self.WEB = float(s.get("web", 2.5))
        self.SPLICE_HALF = float(s.get("splice_len", 12)) / 2
        self.MIN_W = float(s.get("min_width", 2.5))
        gap, margin = float(s.get("gap", 0.5)), float(s.get("margin", 0.5))
        self.FIT_W = float(s["sheet_w"]) - 2 * margin - gap - 1.5
        self.FIT_H = float(s["sheet_h"]) - 2 * margin - gap - 1.5
        self.warnings = []

    # ------------------------------------------------------------- plates
    def build(self):
        s, m = self.s, self.sl.mesh
        L, W = m.extents[1], m.extents[0]
        self.stations_y = plane_positions(L, float(s["station_spacing"]), min(2.0, L / 4))
        # nose first: S1 is the station nearest the front
        self.stations = [(f"S{i+1}", y) for i, y in enumerate(sorted(self.stations_y, reverse=True))]
        xs = rib_positions(W / 2, float(s["rib_spacing"]), s.get("center_rib", True), min(1.5, W / 4))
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
        return _overlap_len(a, b) >= 1.5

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
                if x1 - x0 < 2 * T + 1:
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
            (groups[-1].append(x) if x - groups[-1][-1] < 2.0 else groups.append([x]))
        new = [round(sum(g) / len(g), 2) for g in groups]
        # make mirrored pairs exactly symmetric
        base = list(new)
        for i, x in enumerate(base):
            for j, o in enumerate(base):
                if j != i and abs(x + o) < 1.0:
                    new[i] = round((abs(x) + abs(o)) / 2 * (1 if x > 0 else -1), 2)
        new = sorted(set(new), key=lambda x: (abs(x), -x))
        kr = kl = 0
        added = []
        for x in new:
            if any(abs(x - rx) < 2 * T + 0.5 for rx in rib_x):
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

    def _plate(self, axis, v):
        g = self.sl.section(axis, v)
        g = g.buffer(-self.SKIN, join_style=2)
        out = []
        for p in polys(g.buffer(0)):
            if p.area > 4 and not p.buffer(-self.MIN_W / 2).is_empty:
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
                fs, fr = [], []
                for z0, z1, gaps in merged_overlaps(si, ri):
                    for g0, g1 in gaps:
                        fs.append(box(rx - 2, g0 - 0.1, rx + 2, g1 + 0.1))
                        fr.append(box(sy - 2, g0 - 0.1, sy + 2, g1 + 0.1))
                if fs:
                    plates[sn] = ('y', sy, unary_union([sg] + fs))
                    plates[rn] = ('x', rx, unary_union([rg] + fr))
                    sg, rg = plates[sn][2], plates[rn][2]
                    si, ri = intervals(sg, vline_s), intervals(rg, vline_r)
                for z0, z1, _ in merged_overlaps(si, ri):
                    if z1 - z0 < 1.0:
                        continue
                    a, b = next(iv for iv in si if iv[0] <= z0 + 1e-6 and iv[1] >= z1 - 1e-6)
                    c, d = next(iv for iv in ri if iv[0] <= z0 + 1e-6 and iv[1] >= z1 - 1e-6)
                    mid = (z0 + z1) / 2
                    s_top = b if b > z1 + 0.6 else z1
                    r_bot = c if c < z0 - 0.6 else z0
                    self.crossings.append((sn, rn, z0, z1))
                    slots[sn].append(box(rx - SLOT / 2, mid, rx + SLOT / 2, s_top + 1))
                    slots[rn].append(box(sy - SLOT / 2, r_bot - 1, sy + SLOT / 2, mid))
                    keepout[sn].append(box(rx - T / 2, z0, rx + T / 2, z1))
                    keepout[rn].append(box(sy - T / 2, z0, sy + T / 2, z1))
        self.log(f"{len(self.crossings)} slot joints")

        parts = []
        dropped = []
        for n, (plane, val, g) in plates.items():
            if g.is_empty:
                continue
            if slots[n]:
                g = g.difference(unary_union(slots[n]))
            keep_g = unary_union(keepout[n]) if keepout[n] else Polygon()
            pcs = []
            for q in polys(g.buffer(0)):
                if q.area <= 4:
                    continue
                if not q.buffer(0.3).intersects(keep_g):
                    dropped.append(f"{n} ({q.bounds[2]-q.bounds[0]:.0f}\" x {q.bounds[3]-q.bounds[1]:.0f}\")")
                    continue
                pcs.append(q)
            if not pcs:
                continue
            p = Part(n, 'station' if plane == 'y' else 'rib', plane, val, unary_union(pcs))
            p.keep, p.slots = keep_g, slots[n]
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
            step = max(0.5, (hi - lo) / 160)
            for pos in np.arange(lo + 4, hi - 4, step):
                a, b = self.halves(g, axis, pos)
                if a.area < 20 or b.area < 20:
                    continue
                fa, fb = self.all_fit(a), self.all_fit(b)
                if not (fa or fb):
                    continue
                line = self.cut_line(g, axis, pos)
                cut_len = g.intersection(line).length
                if cut_len < 0.1:
                    continue
                pen = 0.0
                zone = line.buffer(self.SPLICE_HALF + 0.75, cap_style=2)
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
                    if q.area < 40 or q.buffer(-self.MIN_W / 2 - 0.25).is_empty:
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
        return [q for d in done for q in polys(d) if q.area > 4], cuts

    def splices(self, p, cuts):
        out = []
        T = self.T
        base = p.poly.buffer(-0.25, join_style=2)
        if not p.keep.is_empty:
            base = base.difference(p.keep.buffer(T / 2 + 0.375, join_style=2))
        if p.slots:
            base = base.difference(unary_union(p.slots).buffer(0.375))
        for cut in cuts:
            for seg in getattr(cut, 'geoms', [cut]):
                if not isinstance(seg, LineString) or seg.length < 0.75:
                    continue
                sp = base.intersection(seg.buffer(self.SPLICE_HALF, cap_style=2))
                for q in polys(sp.buffer(0)):
                    if q.area < 4 or q.intersection(seg).length < 0.75:
                        continue
                    out.append(q.simplify(0.02))
        return out

    def _split_all(self, parts):
        final, splices = [], []
        n = len(parts)
        for i, p in enumerate(parts):
            self.progress(0.5 + 0.12 * (i + 1) / max(n, 1), f"Fitting {p.name} to the sheet")
            pieces, cuts = self.split_poly(p.poly, p.keep)
            # Only scraps created by splitting are thrown away (tiny ends, slivers). Whole pieces that
            # were never cut - like the small rings through a nacelle - always stay.
            scrap_area = max(4.0, 4 * self.MIN_W ** 2)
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
                np_.keep, np_.cuts, np_.slots = p.keep, cuts, p.slots
                final.append(np_)
            good = [q for q in self.splices(p, cuts)
                    if sum(1 for pc in pieces if pc.intersection(q).area > 2) >= 2]
            for j, q in enumerate(good):
                sp = Part(f"SP-{p.name}-{j+1}", 'splice', p.plane, p.value, q, parent=p.name, offset=self.T)
                splices.append(sp)
        return final + splices

    # ------------------------------------------------------------ holes
    def _holes(self, p):
        g = p.poly
        if p.kind == 'splice' or g.area < 100:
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
        r = min(1.5, web * 0.6)
        zone = zone.buffer(-r, join_style=1).buffer(r, join_style=1)
        holes = [h for h in polys(zone) if h.area > max(12, 3 * web * web)]
        if not holes:
            return g
        p.holes = len(holes)
        return g.difference(unary_union(holes))
