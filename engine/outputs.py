"""Build files: plotter PDFs, DXFs, parts CSV, assembled STL, viewer JSON, zip."""
import csv, json, math, os, zipfile
import numpy as np
import trimesh
from shapely.ops import polylabel

from .meshio import polys


def label_spot(g):
    big = max(polys(g), key=lambda q: q.area)
    pt = polylabel(big, tolerance=0.1)
    room = big.exterior.distance(pt)
    for r in big.interiors:
        room = min(room, r.distance(pt))
    return pt, room


def label_size(name, room):
    return max(0.3, min(3.0, room * 0.9, 3.2 * room / max(len(name), 1)))


# ------------------------------------------------------------------ PDF
def sheet_pdfs(sheets, s, out_dir, title):
    from reportlab.pdfgen import canvas
    from reportlab.lib.colors import Color, black
    SW, SH = float(s["sheet_w"]), float(s["sheet_h"])
    STRIP, OVER = float(s.get("strip_h", 25.0)), 2.0          # sheet height per plotter page
    PAGE_W = SW + 1.625
    PAGE_H = STRIP + 3.0
    LEFT, BOTTOM = (PAGE_W - SW) / 2, 1.75
    I = 72.0
    n_strips = max(1, math.ceil((SH - OVER) / (STRIP - OVER))) if SH > STRIP else 1
    files = []

    def draw_poly(c, g, ox, oy):
        for p in polys(g):
            for ring in [p.exterior] + list(p.interiors):
                pts = list(ring.coords)
                path = c.beginPath()
                path.moveTo((ox + pts[0][0]) * I, (oy + pts[0][1]) * I)
                for x, y in pts[1:]:
                    path.lineTo((ox + x) * I, (oy + y) * I)
                path.close()
                c.drawPath(path, stroke=1, fill=0)

    for sh in sheets:
        for k in range(n_strips):
            # strip 1 is the top of the sheet
            if n_strips == 1:
                y_lo, span = 0.0, SH
            else:
                y_lo = max(0.0, SH - STRIP - k * (STRIP - OVER))
                span = STRIP
            ph = (span + 3.0) if n_strips == 1 else PAGE_H
            fn = f"sheet-{sh.idx}-part-{k+1}-of-{n_strips}.pdf"
            c = canvas.Canvas(os.path.join(out_dir, fn), pagesize=(PAGE_W * I, ph * I))
            oy = BOTTOM - y_lo
            names = ", ".join(sorted(p["name"] for p in sh.items))
            c.setFillColor(black)
            c.setFont("Helvetica-Bold", 30)
            c.drawString(LEFT * I, (ph - 0.6) * I, f"Sheet {sh.idx} - full-size cut layout - piece {k+1} of {n_strips}")
            c.setFont("Helvetica", 14)
            c.drawString(LEFT * I, (ph - 0.85) * I,
                         f"{len(sh.items)} parts: {names[:400]} - {s.get('material_label', 'plywood')}, "
                         f"{SW:g} x {SH:g} in sheet (dashed)")
            c.drawString(LEFT * I, (ph - 1.05) * I, title)
            c.saveState()
            clip = c.beginPath(); clip.rect(0, BOTTOM * I, PAGE_W * I, span * I)
            c.clipPath(clip, stroke=0, fill=0)
            c.setStrokeColor(Color(0.5, 0.5, 0.5)); c.setLineWidth(1)
            if n_strips > 1:
                for band_lo in ([y_lo] if y_lo > 0 else []) + ([y_lo + span - OVER] if y_lo + span < SH else []):
                    c.setFillColor(Color(0.92, 0.92, 0.92))
                    c.rect(LEFT * I, (oy + band_lo) * I, SW * I, OVER * I, stroke=0, fill=1)
                    mid = band_lo + OVER / 2
                    c.setDash(6, 4)
                    c.line(LEFT * I, (oy + mid) * I, (LEFT + SW) * I, (oy + mid) * I)
                    c.setDash()
                    for x in np.arange(2, SW, 4):
                        c.line((LEFT + x - 0.4) * I, (oy + mid) * I, (LEFT + x + 0.4) * I, (oy + mid) * I)
                        c.line((LEFT + x) * I, (oy + mid - 0.4) * I, (LEFT + x) * I, (oy + mid + 0.4) * I)
            c.setDash(6, 4)
            c.rect(LEFT * I, oy * I, SW * I, SH * I, stroke=1, fill=0)
            c.setDash()
            c.setStrokeColor(black); c.setLineWidth(1.2)
            for p in sh.items:
                draw_poly(c, p["laid"], LEFT, oy)
            c.setFillColor(Color(0.3, 0.3, 0.3))
            for p in sh.items:
                pt, room = label_spot(p["laid"])
                sz = label_size(p["name"], room)
                c.setFont("Helvetica", sz * I / 0.72)
                c.drawCentredString((LEFT + pt.x) * I, (oy + pt.y - sz * 0.35) * I, p["name"])
            c.restoreState()
            c.setFillColor(black); c.setStrokeColor(black); c.setLineWidth(1)
            c.rect(LEFT * I, 0.35 * I, 1 * I, 1 * I, stroke=1, fill=0)
            c.setFont("Helvetica", 9); c.drawCentredString((LEFT + 0.5) * I, 0.8 * I, "1 inch")
            c.setFont("Helvetica", 12)
            if n_strips > 1:
                c.drawString((LEFT + 1.5) * I, 1.0 * I,
                             f"Piece {k+1} of {n_strips} of this sheet. Neighbouring pieces overlap by {OVER:.0f} in (shaded): "
                             "trim one on the dashed line, lay it on the next so the cut edge sits on that piece's dashed line, match the + marks.")
            c.drawString((LEFT + 1.5) * I, 0.75 * I, "Print at 100% / actual size. The square must measure exactly 1 inch.")
            c.drawString((LEFT + 1.5) * I, 0.5 * I,
                         f"Page {PAGE_W:g}\" x {ph:g}\". Solid lines are cut lines. Slots are {float(s['thickness']) + float(s.get('slot_clearance', 0.02)):.3f}\" wide.")
            c.showPage(); c.save()
            files.append(fn)
    return files


# ------------------------------------------------------------------ DXF
def sheet_dxfs(sheets, s, out_dir):
    import ezdxf
    SW, SH = float(s["sheet_w"]), float(s["sheet_h"])
    files = []
    for sh in sheets:
        doc = ezdxf.new("R2010", setup=True)
        doc.units = ezdxf.units.IN
        doc.header["$INSUNITS"] = 1
        for nm, col in (("CUT", 7), ("LABEL", 3), ("SHEET", 8)):
            doc.layers.add(nm, color=col)
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (SW, 0), (SW, SH), (0, SH)], close=True, dxfattribs={"layer": "SHEET"})
        for p in sh.items:
            for q in polys(p["laid"]):
                for ring in [q.exterior] + list(q.interiors):
                    msp.add_lwpolyline(list(ring.coords)[:-1], close=True, dxfattribs={"layer": "CUT"})
            pt, room = label_spot(p["laid"])
            msp.add_text(p["name"], height=label_size(p["name"], room), dxfattribs={"layer": "LABEL"}).set_placement(
                (pt.x, pt.y), align=ezdxf.enums.TextEntityAlignment.MIDDLE_CENTER)
        fn = f"sheet-{sh.idx}.dxf"
        doc.saveas(os.path.join(out_dir, fn))
        files.append(fn)
    return files


# ------------------------------------------------------------------ 3-D
def part_mesh(p, T):
    m = trimesh.creation.extrude_polygon(p["poly"], T)
    M = np.eye(4)
    M[:3, 0], M[:3, 1], M[:3, 2] = p["u"], p["v"], p["n"]
    M[:3, 3] = p["o"] - p["n"] * T / 2
    m.apply_transform(M)
    if np.linalg.det(M[:3, :3]) < 0:
        m.invert()
    return m


def skeleton_stl(parts, T, path):
    meshes = [part_mesh(p, T) for p in parts]
    trimesh.util.concatenate(meshes).export(path)


def hull_stl(mesh, path, max_faces=250000):
    m = mesh
    if len(m.faces) > max_faces:
        try:
            m = mesh.simplify_quadric_decimation(face_count=max_faces)
        except Exception:
            pass
    m.export(path)
    return m


def rings(g, tol=0.02):
    out = []
    for p in polys(g.simplify(tol, preserve_topology=True)):
        r = lambda ring: [[round(x, 2), round(y, 2)] for x, y in list(ring.coords)[:-1]]
        out.append({"outer": r(p.exterior), "holes": [r(h) for h in p.interiors]})
    return out


def viewer_json(parts, sheets, s, summary, path, cells=()):
    data = dict(
        thickness=float(s["thickness"]), sheet=[float(s["sheet_w"]), float(s["sheet_h"])],
        sheets=len(sheets), summary=summary, cells=list(cells),
        parts=[dict(name=p["name"], kind=p["kind"], group="locals" if p.get("local") and p["kind"] != "splice" else p["kind"] + "s",
                    parent=p["parent"], local=bool(p.get("local")),
                    o=[round(float(v), 3) for v in p["o"]], u=[float(v) for v in p["u"]],
                    v=[float(v) for v in p["v"]], n=[float(v) for v in p["n"]],
                    shape=rings(p["poly"]), sheet=p["sheet"], laid=rings(p["laid"]),
                    area=round(p["poly"].area / 144, 2),
                    size=[round(p["poly"].bounds[2] - p["poly"].bounds[0], 1),
                          round(p["poly"].bounds[3] - p["poly"].bounds[1], 1)])
               for p in parts])
    with open(path, "w") as f:
        json.dump(data, f, separators=(",", ":"))


def parts_csv(parts, path):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["part", "type", "sheet", "length_in", "width_in", "area_sqft", "lightening_holes", "location"])
        for p in sorted(parts, key=lambda p: (p["sheet"], p["name"])):
            c = list(p["poly"].minimum_rotated_rectangle.exterior.coords)
            a, b = math.dist(c[0], c[1]), math.dist(c[1], c[2])
            loc = (f"station {p['value']:.1f} in from the back" if p["plane"] == "y"
                   else f"rib {p['value']:+.1f} in from centreline (+ = right)")
            if p["plane"] == "f":
                loc = "flat part in the plane of a thin pylon/fin (see the 3-D view)"
            if p["kind"] == "splice":
                loc = "splice plate on " + loc
            w.writerow([p["name"], p["kind"], p["sheet"], round(max(a, b), 1), round(min(a, b), 1),
                        round(p["poly"].area / 144, 2), p["holes"], loc])


def zip_dir(out_dir, zip_path, include):
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in include:
            z.write(os.path.join(out_dir, rel), rel)
