"""Run the frame generator from the command line.

  python cli.py model.stl out_dir --dimension length --target 120 --plywood 1/2 \
      --stations 16 --ribs 12 --up +z --forward +y
"""
import argparse, json, sys
from engine.pipeline import run


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model"); ap.add_argument("out")
    ap.add_argument("--dimension", default="length", choices=["length", "width", "height"])
    ap.add_argument("--target", type=float, default=120.0, help="inches")
    ap.add_argument("--factor", type=float, help="scale factor instead of a target size")
    ap.add_argument("--units", default="mm")
    ap.add_argument("--plywood", default="1/2")
    ap.add_argument("--stations", type=float, default=16.0, help="station spacing, in")
    ap.add_argument("--ribs", type=float, default=12.0, help="rib spacing, in")
    ap.add_argument("--no-center-rib", action="store_true")
    ap.add_argument("--up", default="+z"); ap.add_argument("--forward", default="+y")
    ap.add_argument("--fill-voids", action="store_true")
    a = ap.parse_args()
    s = dict(dimension=a.dimension, target_in=a.target, plywood=a.plywood,
             station_spacing=a.stations, rib_spacing=a.ribs, center_rib=not a.no_center_rib,
             up=a.up, forward=a.forward, units=a.units, fill_voids=a.fill_voids)
    if a.factor:
        s.update(scale_mode="factor", factor=a.factor)
    summary = run(a.model, s, a.out, progress=lambda f, m: print(f"[{f*100:3.0f}%] {m}", file=sys.stderr),
                  title=a.model)
    summary.pop("settings")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
