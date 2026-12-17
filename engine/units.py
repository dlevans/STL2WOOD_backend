"""How small the build is, for the engine's fixed rules of thumb.

Those (a rib must overlap a station by 1.5", bits under 4 sq in are dropped, ...) were tuned for
full-size frames. size_unit() is 1 for frames with stations/ribs 6" apart or more, so those builds
are unchanged; for miniatures (poster board, foam board) it shrinks with the spacing, and every such
length is multiplied by it (areas by its square).
"""


def size_unit(s):
    sp = max(float(s.get("station_spacing", 16)), float(s.get("rib_spacing", 12)))
    return max(0.05, min(1.0, sp / 6.0))
