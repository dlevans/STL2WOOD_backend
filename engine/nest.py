"""Raster nesting: parts are rasterised (padded by half the gap) and dropped at
the left-most free spot on the first sheet they fit, using FFT overlap tests.
Small parts can land inside the lightening holes of big ones."""
import math
import numpy as np
from PIL import Image, ImageDraw
from scipy.signal import fftconvolve
from shapely import affinity

from .meshio import polys


def raster(g, res):
    x0, y0, x1, y1 = g.bounds
    w, h = int(math.ceil((x1 - x0) / res)) + 1, int(math.ceil((y1 - y0) / res)) + 1
    im = Image.new("L", (w, h), 0)
    dr = ImageDraw.Draw(im)
    for p in polys(g):
        dr.polygon([((x - x0) / res, (y - y0) / res) for x, y in p.exterior.coords], fill=1)
        for r in p.interiors:
            dr.polygon([((x - x0) / res, (y - y0) / res) for x, y in r.coords], fill=0)
    return np.array(im, dtype=np.float32)


class Sheet:
    def __init__(self, idx, W, H, res):
        self.idx = idx
        self.W, self.H = int(round(W / res)), int(round(H / res))
        self.occ = np.zeros((self.H, self.W), dtype=np.float32)
        self.free_area = W * H
        self.items = []


class Nester:
    def __init__(self, sheet_w, sheet_h, margin, gap, res=None, U=1.0):
        # a 1/4" grid on a 4x8 sheet; finer on small sheets (poster board, cutting mats), whose parts are small too
        if res is None:
            res = min(0.25, max(0.05, max(sheet_w, sheet_h) / 192))
        self.SW, self.SH, self.M, self.GAP, self.RES = sheet_w, sheet_h, margin, gap, res
        self.lim_w = sheet_w - 2 * margin - gap - 1.5 * U
        self.lim_h = sheet_h - 2 * margin - gap - 1.5 * U

    def angles(self, g):
        c = list(g.minimum_rotated_rectangle.exterior.coords)
        a = math.degrees(math.atan2(c[1][1] - c[0][1], c[1][0] - c[0][0]))
        base = {0.0, 90.0, 180.0, 270.0} | {round((-a + 90 * k) % 360, 2) for k in range(4)}

        def ok(ang):
            x0, y0, x1, y1 = affinity.rotate(g, ang, origin=(0, 0)).bounds
            return x1 - x0 <= self.lim_w and y1 - y0 <= self.lim_h
        good = {x for x in base if ok(x)}
        if not good:
            good = {float(x) for x in np.arange(0, 360, 1.0) if ok(x)}
        return sorted(good)

    def try_place(self, sheet, g, angs):
        best = None
        for ang in angs:
            r = affinity.rotate(g, ang, origin=(0, 0))
            dil = r.buffer(self.GAP / 2 + self.RES * 0.6, join_style=1, quad_segs=4)
            x0, y0, x1, y1 = dil.bounds
            m = raster(dil, self.RES)
            h, w = m.shape
            if h > sheet.H or w > sheet.W:
                continue
            ov = fftconvolve(sheet.occ, m[::-1, ::-1], mode="valid")
            free = np.argwhere(ov < 0.5)
            if not len(free):
                continue
            k = np.lexsort((free[:, 0], free[:, 1]))[0]
            iy, ix = free[k]
            score = (ix + w) + 0.02 * (iy + h)
            if best is None or score < best[0]:
                best = (score, ang, ix, iy, m, x0, y0)
        return best

    def nest(self, items, key, tick=lambda i, n: None):
        """items: list of dicts with 'poly'. Adds sheet, angle, dx, dy, laid."""
        W, H = self.SW - 2 * self.M, self.SH - 2 * self.M
        sheets = []
        order = sorted(items, key=key)
        for k, it in enumerate(order):
            tick(k, len(order))
            g = it["poly"]
            angs = self.angles(g)
            if not angs:
                raise ValueError(f"{it['name']} is bigger than the sheet")
            placed = None
            for sh in sheets:
                if sh.free_area < g.area:
                    continue
                b = self.try_place(sh, g, angs)
                if b:
                    placed = (sh, b); break
            if not placed:
                sh = Sheet(len(sheets) + 1, W, H, self.RES)
                sheets.append(sh)
                b = self.try_place(sh, g, angs)
                if not b:
                    raise ValueError(f"{it['name']} does not fit on an empty sheet")
                placed = (sh, b)
            sh, (_, ang, ix, iy, m, x0, y0) = placed
            h, w = m.shape
            sh.occ[iy:iy + h, ix:ix + w] += m
            sh.free_area -= g.area
            dx, dy = self.M + ix * self.RES - x0, self.M + iy * self.RES - y0
            laid = affinity.translate(affinity.rotate(g, ang, origin=(0, 0)), dx, dy)
            it.update(sheet=sh.idx, angle=ang, dx=dx, dy=dy, laid=laid)
            sh.items.append(it)
        return sheets

    def best(self, items, progress=lambda f, m: None):
        orders = {
            "solid area": lambda p: -p["poly"].area,
            "rect area": lambda p: -p["poly"].minimum_rotated_rectangle.area,
            "length": lambda p: -max(p["poly"].bounds[2] - p["poly"].bounds[0], p["poly"].bounds[3] - p["poly"].bounds[1]),
        }
        if len(items) > 220:
            orders = {"solid area": orders["solid area"]}
        best_name, best_n = None, None
        total = len(orders) + 1
        for i, (nm, key) in enumerate(orders.items()):
            def tick(k, n, i=i, nm=nm):
                if k % 5 == 0:
                    progress(0.66 + 0.2 * (i + k / n) / total,
                             f"Nesting parts on sheets, try {i + 1} of {len(orders)} ({k}/{n} parts)")
            n = len(self.nest([dict(it) for it in items], key, tick))
            if best_n is None or n < best_n:
                best_name, best_n = nm, n

        def last(k, n):
            if k % 5 == 0:
                progress(0.66 + 0.2 * (total - 1 + k / n) / total, f"Laying out the best result ({k}/{n} parts)")
        return self.nest(items, orders[best_name], last)
