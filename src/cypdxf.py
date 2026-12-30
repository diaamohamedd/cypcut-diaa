"""Geometry, nesting and the CypCut process data ("FS_CYPCUT" XDATA) stored inside DXF files.

Field meanings were taken from one drawing saved by CypCut 6.3.731 as both DXF and LXD.
Unknown fields read from a file are always written back unchanged.
"""
from __future__ import annotations

import cmath
import math
from dataclasses import dataclass, field
from pathlib import Path

import ezdxf
import ezdxf.path
from ezdxf.lldxf.types import DXFTag

APP = "FS_CYPCUT"
ORDER = ["Channel", "LeadIn", "LeadOut", "IsFill", "PathStart", "ToolCompensation", "MicroConnect", "CornerRing"]
LEAD_TYPES = ["none", "line", "arc", "line_arc"]
JOIN_TOL = 0.01
SAGITTA = 0.01


# ------------------------------------------------------------------ contours

@dataclass
class Contour:
    """A closed polyline of (x, y, bulge) vertices, or a circle when `circle` is set."""
    pts: list = field(default_factory=list)
    circle: tuple | None = None           # (cx, cy, r)
    closed: bool = True
    outer: bool = True
    tech: dict = field(default_factory=dict)   # key -> list of (code, value)
    start: float = math.pi / 4            # circles: angle where cutting starts (CypCut's own default)
    cw: bool = False                      # circles: cut clockwise

    def segs(self):
        n = len(self.pts)
        for i in range(n if self.closed else n - 1):
            a, b = self.pts[i], self.pts[(i + 1) % n]
            yield (a[0], a[1]), (b[0], b[1]), a[2]

    def seg_lengths(self):
        return [arc_len(a, b, k) for a, b, k in self.segs()]

    def length(self):
        return math.tau * self.circle[2] if self.circle else sum(self.seg_lengths())

    def flat(self):
        if self.circle:
            cx, cy, r = self.circle
            n = steps(r, math.tau)
            return [(cx + r * math.cos(math.tau * i / n), cy + r * math.sin(math.tau * i / n))
                    for i in range(n)]
        out = []
        for a, b, k in self.segs():
            out.append(a)
            if abs(k) > 1e-9:
                cx, cy, r, start, sweep = bulge_arc(a, b, k)
                n = steps(r, abs(sweep))
                out += [(cx + r * math.cos(start + sweep * i / n),
                         cy + r * math.sin(start + sweep * i / n)) for i in range(1, n)]
        if not self.closed:
            out.append(self.pts[-1][:2])
        return out

    def bbox(self):
        if self.circle:
            cx, cy, r = self.circle
            return cx - r, cy - r, cx + r, cy + r
        f = self.flat()
        return (min(p[0] for p in f), min(p[1] for p in f),
                max(p[0] for p in f), max(p[1] for p in f))

    def mapped(self, turn=1 + 0j, shift=0j, mirror=False):
        """Rotate/scale by the complex number `turn` (after an optional mirror in X), then shift."""
        def m(x, y):
            z = turn * complex(-x if mirror else x, y) + shift
            return z.real, z.imag
        c = Contour(closed=self.closed, outer=self.outer, cw=self.cw != mirror, start=self.start,
                    tech={k: list(v) for k, v in self.tech.items()})
        if self.circle:
            c.circle = (*m(*self.circle[:2]), self.circle[2] * abs(turn))
            c.start = ((math.pi - self.start if mirror else self.start) + cmath.phase(turn)) % math.tau
        c.pts = [(*m(x, y), -k if mirror else k) for x, y, k in self.pts]
        return c

    def moved(self, dx, dy, rot90=False):
        return self.mapped(1j if rot90 else 1 + 0j, complex(dx, dy))


def steps(r, sweep):
    if r <= SAGITTA:
        return 8
    return max(4, min(720, math.ceil(sweep / (2 * math.acos(1 - SAGITTA / r)))))


def bulge_arc(a, b, k):
    """Return centre, radius, start angle and signed sweep of a bulge segment."""
    chord = math.dist(a, b)
    sweep = 4 * math.atan(k)
    r = chord / (2 * math.sin(abs(sweep) / 2))
    d = chord * (1 - k * k) / (4 * k)
    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
    ux, uy = (b[0] - a[0]) / chord, (b[1] - a[1]) / chord
    cx, cy = mx - uy * d, my + ux * d
    return cx, cy, r, math.atan2(a[1] - cy, a[0] - cx), sweep


def arc_len(a, b, k):
    chord = math.dist(a, b)
    if abs(k) < 1e-9 or chord < 1e-12:
        return chord
    _, _, r, _, sweep = bulge_arc(a, b, k)
    return r * abs(sweep)


def area(poly):
    return sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(poly, poly[1:] + poly[:1])) / 2


def inside(pt, poly):
    x, y = pt
    hit = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def pt_seg(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    q = dx * dx + dy * dy
    t = 0 if q == 0 else max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / q))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def crosses(a, b, c, d):
    def o(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return o(a, b, c) * o(a, b, d) < 0 and o(c, d, a) * o(c, d, b) < 0


def gap_between(f, g, stop):
    """Smallest distance between two closed outlines; 0 if they cross. Exact only below `stop`."""
    best = math.inf
    sf, sg = list(zip(f, f[1:] + f[:1])), list(zip(g, g[1:] + g[:1]))
    for a, b in sf:
        ax0, ax1 = min(a[0], b[0]) - stop, max(a[0], b[0]) + stop
        ay0, ay1 = min(a[1], b[1]) - stop, max(a[1], b[1]) + stop
        for c, d in sg:
            if max(c[0], d[0]) < ax0 or min(c[0], d[0]) > ax1 or max(c[1], d[1]) < ay0 \
                    or min(c[1], d[1]) > ay1:
                continue
            if crosses(a, b, c, d):
                return 0.0
            best = min(best, pt_seg(a, c, d), pt_seg(b, c, d), pt_seg(c, a, b), pt_seg(d, a, b))
    return best


def self_crosses(c: Contour):
    if c.circle:
        return False
    f = c.flat()
    s = list(zip(f, f[1:] + f[:1])) if c.closed else list(zip(f, f[1:]))
    if len(s) > 3000:
        return False
    return any(crosses(*s[i], *s[j]) for i in range(len(s)) for j in range(i + 2, len(s)))


# ------------------------------------------------------------------ shape builders

def polygon(points):
    return Contour(pts=[(float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0) for p in points])


def rect(w, h, r=0.0, cx=None, cy=None):
    x0, y0 = (0, 0) if cx is None else (cx - w / 2, cy - h / 2)
    x1, y1 = x0 + w, y0 + h
    if r <= 0:
        return polygon([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
    k = math.tan(math.pi / 8)
    raw = [(x0 + r, y0, 0), (x1 - r, y0, k), (x1, y0 + r, 0), (x1, y1 - r, k),
           (x1 - r, y1, 0), (x0 + r, y1, k), (x0, y1 - r, 0), (x0, y0 + r, k)]
    # Drop zero-length edges when the radius is half a side.
    out = [p for i, p in enumerate(raw) if p[2] or math.dist(p[:2], raw[(i + 1) % 8][:2]) > 1e-6]
    return polygon(out)


def slot(cx, cy, length, width, angle=0.0):
    """Obround; `length` is the overall length."""
    r, h = width / 2, (length - width) / 2
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    raw = [(-h, -r, 0), (h, -r, 1), (h, r, 0), (-h, r, 1)]
    return polygon([(cx + x * c - y * s, cy + x * s + y * c, k) for x, y, k in raw])


# ------------------------------------------------------------------ process data

def get(tech, key, default):
    return [v for c, v in tech.get(key, []) if c != 1002] or default


def group(values):
    return [(1002, "{"), *values, (1002, "}")]


def param_at(c: Contour, s):
    """Arc-length position -> CypCut position.

    Polylines: vertex index + fraction of that segment. Circles: fraction of a turn from the lead-in.
    """
    if c.circle:
        return s / c.length() % 1.0
    lens = c.seg_lengths()
    s %= sum(lens)
    for i, n in enumerate(lens):
        if s <= n:
            return i + (s / n if n else 0)
        s -= n
    return 0.0


def length_at(c: Contour, pos):
    if c.circle:
        return pos % 1.0 * c.length()
    lens = c.seg_lengths()
    i = min(int(pos), len(lens) - 1)
    return sum(lens[:i]) + (pos - int(pos)) * lens[i]


def auto_start(c: Contour):
    """Middle of the first longest straight edge."""
    if c.circle:
        return 0.0
    best, pos = -1.0, 0.5
    for i, (a, b, k) in enumerate(c.segs()):
        n = arc_len(a, b, k) * (1 if abs(k) < 1e-9 else 0.01)
        if n > best + 1e-6:
            best, pos = n, i + 0.5
    return pos


def room(c: Contour):
    """Rough radius available inside a contour, used to keep hole lead-ins short."""
    if c.circle:
        return c.circle[2]
    x0, y0, x1, y1 = c.bbox()
    # 2A/P is the inradius for circles and regular polygons and half of the width for slots.
    return min(x1 - x0, y1 - y0, 4 * abs(area(c.flat())) / c.length()) / 2


def inward_limit(c: Contour, pos, length):
    """Longest straight 90-degree lead (up to `length`) that ends well clear of the far side."""
    f = c.flat()
    if c.circle:
        cx, cy, r = c.circle
        p, n = (cx + r, cy), (-1.0, 0.0)
    else:
        i = min(int(pos), len(c.pts) - 1)
        a, b, k = list(c.segs())[i]
        t = pos - int(pos)
        if abs(k) < 1e-9:
            p, d = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])), (b[0] - a[0], b[1] - a[1])
        else:
            cx, cy, r, start, sweep = bulge_arc(a, b, k)
            w = start + t * sweep
            p, d = (cx + r * math.cos(w), cy + r * math.sin(w)), (-math.sin(w) * sweep, math.cos(w) * sweep)
        size = math.hypot(*d) * (1 if area(f) > 0 else -1)
        n = (-d[1] / size, d[0] / size)
    edges = list(zip(f, f[1:] + f[:1]))
    while length > 0.3:
        q = (p[0] + n[0] * length, p[1] + n[1] * length)
        if inside(q, f) and min(pt_seg(q, u, v) for u, v in edges) >= min(2.0, 0.8 * length):
            return round(length, 2)
        length -= 0.1
    return 0.3


def set_lead(c: Contour, key, lead, notes):
    length = lead["length"]
    if not c.outer and lead["type"] != "none":
        if key == "LeadIn" and lead["type"] == "line" and abs(lead["angle"] - 90) < 1e-6:
            pos = get(c.tech, "PathStart", [None])[0]
            cap = inward_limit(c, auto_start(c) if pos is None else pos, length)
        else:
            cap = round(0.8 * room(c), 2)
        if length > cap:
            notes.append(f"{'Lead-in' if key == 'LeadIn' else 'Lead-out'} shortened from "
                         f"{length:g} to {cap:g} mm in a small cut-out.")
            length = cap
    kind, ang = LEAD_TYPES.index(lead["type"]), math.radians(lead["angle"])
    if key == "LeadIn":
        pos = get(c.tech, "PathStart", [None])[0]
        if pos is None:
            pos = auto_start(c)
        c.tech["PathStart"] = [(1040, pos)]
        c.tech[key] = group([(1070, kind), (1040, pos), (1040, ang), (1040, length),
                             (1040, min(lead["radius"], length)), (1070, 0), (1040, 0.5), (1070, 0)])
    else:
        c.tech[key] = group([(1070, kind), (1040, 0.0), (1040, ang), (1040, length), (1070, 0)])


KERF_MODES = ["none", "auto", "inner", "outer"]
SEALS = ["none", "lead_seal", "gap", "over", "multi_turn"]


def set_kerf(c: Contour, width, mode="auto", rounded=False):
    # auto: outside contours expand, inside contours shrink.
    style = KERF_MODES.index(mode) if width else 0
    c.tech["ToolCompensation"] = group([(1070, style), (1040, width), (1070, int(rounded))])


def set_seal(c: Contour, kind, size):
    """How a closed contour ends. CypCut keeps this in the lead-out: its position is the over-cut length."""
    if not c.closed:
        return
    if kind == "none":
        c.tech["LeadOut"] = group([(1070, 0), (1040, 0.0), (1040, 0.0), (1040, 0.0), (1070, 0)])
        return
    # For several turns the position holds the number of turns and the last value is 1.
    pos = {"gap": -size, "over": size, "multi_turn": float(max(2, round(size)))}.get(kind, 0.0)
    c.tech["LeadOut"] = group([(1070, 1), (1040, pos), (1040, 0.0), (1040, 0.0), (1070, int(kind == "multi_turn"))])


def seal_of(c: Contour):
    v = get(c.tech, "LeadOut", [])
    if len(v) < 5 or v[0] != 1 or v[3]:
        return None
    if v[4]:
        return f"multi_turn {v[1]:g}"
    return f"gap {-v[1]:g}" if v[1] < 0 else f"over {v[1]:g}" if v[1] else "lead_seal"


def set_ring(c: Contour, ring):
    if not ring or c.circle or not c.closed:
        c.tech.pop("CornerRing", None)
        return
    c.tech["CornerRing"] = group([(1040, math.radians(ring["max_angle"])), (1040, ring["min_length"]),
                                  (1040, ring["size"]), (1070, 1), (1070, 0)])


def point_at(c: Contour, pos):
    if c.circle:
        cx, cy, r = c.circle
        a = c.start + math.tau * (-pos if c.cw else pos)
        return cx + r * math.cos(a), cy + r * math.sin(a)
    segs = list(c.segs())
    i = min(int(pos), len(segs) - 1)
    a, b, k = segs[i]
    t = pos - i
    if abs(k) < 1e-9:
        return a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])
    cx, cy, r, start, sweep = bulge_arc(a, b, k)
    return cx + r * math.cos(start + t * sweep), cy + r * math.sin(start + t * sweep)


def nearest_pos(c: Contour, p):
    """CypCut position of the point on `c` that is closest to `p`."""
    if c.circle:
        a = math.atan2(p[1] - c.circle[1], p[0] - c.circle[0]) - c.start
        return (-a if c.cw else a) / math.tau % 1.0
    best = (math.inf, 0.0)
    for i, (a, b, k) in enumerate(c.segs()):
        if abs(k) < 1e-9:
            dx, dy = b[0] - a[0], b[1] - a[1]
            q = dx * dx + dy * dy
            t = 0 if q == 0 else ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / q
        else:
            cx, cy, _, start, sweep = bulge_arc(a, b, k)
            d = (math.atan2(p[1] - cy, p[0] - cx) - start) * (1 if sweep > 0 else -1) % math.tau
            t = d / abs(sweep) if d <= abs(sweep) else (1 if d - abs(sweep) < math.tau - d else 0)
        t = min(max(t, 0.0), 1.0)
        best = min(best, (math.dist(p, point_at(c, i + min(t, 1 - 1e-12))), i + t))
    n = len(c.pts)
    return 0.0 if best[1] >= n and c.closed else best[1]


def set_start(c: Contour, pos):
    if c.circle:
        moved = pos % 1.0
        old = marks(c)
        c.start = (c.start + math.tau * (-moved if c.cw else moved)) % math.tau
        set_marks(c, [((p - moved) % 1.0, a, b) for p, a, b in old])
        pos = 0.0
    c.tech["PathStart"] = [(1040, pos)]
    v = [t for t in c.tech.get("LeadIn", []) if t[0] != 1002]
    if len(v) > 1:
        v[1] = (1040, pos)
        c.tech["LeadIn"] = group(v)


def retarget(old: Contour, new: Contour):
    """Give `new` the settings of `old`, keeping the start point and marks at the same places."""
    new.tech = {k: list(v) for k, v in old.tech.items()}
    new.outer = old.outer
    set_marks(new, [(nearest_pos(new, point_at(old, p)), a, b) for p, a, b in marks(old)])
    if "PathStart" in old.tech:
        set_start(new, nearest_pos(new, point_at(old, get(old.tech, "PathStart", [0.0])[0])))
    return new


COOL = 2.0     # flag CypCut gives a cooling point; a micro joint has 0


def marks(c: Contour):
    """Micro joints and cooling points share one list of (position, size, flag)."""
    v = get(c.tech, "MicroConnect", [])[1:]
    return [tuple(v[i:i + 3]) for i in range(0, len(v) - 2, 3)]


def set_marks(c: Contour, items):
    if not items:
        c.tech.pop("MicroConnect", None)
        return
    body = [(1070, len(items))]
    for pos, size, flag in sorted(items):
        body += [(1040, pos), (1041, float(size)), (1042, flag)]
    c.tech["MicroConnect"] = group(body)


def as_circle(c: Contour):
    """Turn a polyline of arcs that forms a full circle into a real circle.

    CypCut does this itself on opening, but then drops the compensation and every mark.
    """
    if c.circle or not c.closed or not 2 <= len(c.pts) <= 64 or any(abs(p[2]) < 1e-9 for p in c.pts):
        return c
    arcs = [bulge_arc(a, b, k) for a, b, k in c.segs() if math.dist(a, b) > 1e-9]
    if len(arcs) != len(c.pts) or abs(abs(sum(a[4] for a in arcs)) - math.tau) > 1e-3:
        return c
    cx, cy, r = arcs[0][:3]
    if any(math.dist((cx, cy), a[:2]) > 0.005 or abs(a[2] - r) > 0.005 for a in arcs):
        return c
    old, total = marks(c), c.length()
    lead = length_at(c, get(c.tech, "PathStart", [0.0])[0])
    spots = [((length_at(c, p) - lead) % total / total, size, flag) for p, size, flag in old]
    first = point_at(c, get(c.tech, "PathStart", [0.0])[0])
    c.cw = arcs[0][4] < 0
    if "PathStart" in c.tech:
        c.start = math.atan2(first[1] - cy, first[0] - cx) % math.tau
    c.circle, c.pts = (cx, cy, r), []
    if "PathStart" in c.tech:
        c.tech["PathStart"] = [(1040, 0.0)]
    v = [t for t in c.tech.get("LeadIn", []) if t[0] != 1002]
    if len(v) > 1:
        v[1] = (1040, 0.0)
        c.tech["LeadIn"] = group(v)
    set_marks(c, spots)
    return c


def set_cooling(c: Contour, every, notes):
    """Cooling points every `every` mm along the cut, measured from where the contour starts."""
    keep = [m for m in marks(c) if m[2] != COOL]
    total = c.length()
    if not every or total <= every + 5:
        set_marks(c, keep)
        return
    lead = length_at(c, get(c.tech, "PathStart", [0.0])[0])
    joints = [((length_at(c, p) - lead) % total, s) for p, s, _ in keep]
    out, i = [], 1
    while i * every < total - 5:
        s = i * every
        for j, size in joints:          # never inside a micro joint
            if abs(s - j) < size + 3:
                s = j + size + 3
        if s < total - 5:
            out.append((param_at(c, lead + s), 0.0, COOL))
        i += 1
    set_marks(c, keep + out)


def set_micro(c: Contour, count, size, notes):
    cooling = [m for m in marks(c) if m[2] == COOL]
    if not count:
        set_marks(c, cooling)
        return
    total = c.length()
    if count * size > total / 4:
        raise ValueError(f"{count} micro joints of {size:g} mm do not fit on a {total:.1f} mm contour.")
    lens, corners, acc = [] if c.circle else c.seg_lengths(), [], 0.0
    for n in lens:
        corners.append(acc)
        acc += n
    lead = length_at(c, get(c.tech, "PathStart", [0.0])[0])

    def dist(a, b):
        d = abs(a - b) % total
        return min(d, total - d)

    clear, spots = size + 1.0, []
    for i in range(count):
        ideal, best = lead + (i + 0.5) * total / count, None
        limit = total / count / 2 - size
        for step in range(int(max(limit, 0) * 2) + 1):
            for s in (ideal + step / 2, ideal - step / 2):
                if dist(s, lead) > clear + 2 and all(dist(s, k) > clear for k in corners):
                    best = s
                    break
            if best is not None:
                break
        if best is None:
            notes.append("A micro joint is close to a corner or to the lead-in; check it in CypCut.")
            best = ideal
        spots.append(param_at(c, best))
    set_marks(c, [(pos, size, 0.0) for pos in spots] + cooling)


def apply_process(c: Contour, p: dict, notes: list):
    """Apply only the settings present in `p`; everything else stays as it is."""
    c.tech.setdefault("Channel", [(1070, 1)])
    if p.get("layer") is not None:
        c.tech["Channel"] = [(1070, p["layer"])]
    if p.get("cut_side"):
        c.outer = p["cut_side"] == "outer"
    c.tech["IsFill"] = [(1070, 1 if c.outer else 0)]
    if not c.closed:
        return
    if p.get("start") is not None:
        at = p["start"]
        if isinstance(at, (list, tuple)):
            set_start(c, nearest_pos(c, at))
        elif not c.circle:
            set_start(c, 0.0 if at == "corner" else auto_start(c))
    if p.get("lead_in"):
        set_lead(c, "LeadIn", p["lead_in"], notes)
    if p.get("lead_out"):
        set_lead(c, "LeadOut", p["lead_out"], notes)
    if p.get("kerf") is not None:
        set_kerf(c, p["kerf"], p.get("kerf_mode") or "auto", p.get("kerf_corner") == "round")
    if p.get("seal"):
        set_seal(c, p["seal"], p.get("seal_size", 1.0))
    if p.get("ring_cut") is not None:
        set_ring(c, p["ring_cut"] if p["ring_cut"]["size"] else None)
    if p.get("micro_count") is not None:
        where = p.get("micro_on", "outer")
        if where == "all" or (where == "outer") == c.outer:
            set_micro(c, p["micro_count"], p.get("micro_size", 0.5), notes)
    if p.get("cooling") is not None:
        set_cooling(c, p["cooling"], notes)


def describe(c: Contour, index: int):
    li, lo = get(c.tech, "LeadIn", []), get(c.tech, "LeadOut", [])
    kerf, mj = get(c.tech, "ToolCompensation", []), marks(c)

    def lead(v):
        if not v or not 0 < v[0] < len(LEAD_TYPES) or not v[3]:
            return None
        d = {"type": LEAD_TYPES[v[0]], "angle_deg": round(math.degrees(v[2]), 2), "length_mm": round(v[3], 3)}
        if len(v) > 5:
            d["radius_mm"] = round(v[4], 3)
        return d
    b = [round(v, 3) for v in c.bbox()]
    out = {"index": index, "role": ("outer" if c.outer else "inner") if c.closed else "OPEN", "bbox": b,
           "size_mm": [round(b[2] - b[0], 3), round(b[3] - b[1], 3)]}
    if c.circle:
        out["diameter_mm"] = round(2 * c.circle[2], 3)
    if lead(li):
        out["lead_in"] = lead(li)
    if lead(lo):
        out["lead_out"] = lead(lo)
    if seal_of(c):
        out["seal"] = seal_of(c)
    if kerf and kerf[0]:
        out["kerf_mm"] = kerf[1]
        if kerf[0] > 1:
            out["kerf_mode"] = KERF_MODES[min(kerf[0], 3)]
    ring = get(c.tech, "CornerRing", [])
    if ring:
        out["ring_cut_mm"] = ring[2]
    if get(c.tech, "Channel", [1])[0] != 1:
        out["layer"] = get(c.tech, "Channel", [1])[0]
    if mj:
        out["micro_joints_mm"] = [m[1] for m in mj if m[2] != COOL]
        out["cooling_points"] = sum(m[2] == COOL for m in mj)
    extra = sorted(set(c.tech) - set(ORDER))
    if extra:
        out["other_cypcut_data"] = extra
    return out


# ------------------------------------------------------------------ DXF input

def read_tech(e):
    if not e.has_xdata(APP):
        return {}
    tech, key, depth = {}, None, 0
    for tag in e.get_xdata(APP):
        code, value = tag.code, tag.value
        if code == 1000 and depth == 0:
            key = value
            tech[key] = []
        elif code != 1001 and key is not None:
            depth += {"{": 1, "}": -1}.get(value, 0) if code == 1002 else 0
            tech[key].append((code, value))
    return tech


def load(path: Path):
    """Return (contours, warnings). Loose lines and arcs are joined end to end."""
    doc = ezdxf.readfile(path)
    warn, skipped = [], {}
    unit = doc.header.get("$INSUNITS", 0)
    scale = {1: 25.4, 5: 10.0, 6: 1000.0}.get(unit, 1.0)
    if scale != 1.0:
        warn.append(f"Drawing units converted to mm (x{scale:g}).")
    found, loose = [], []

    def walk(entities, depth=0):
        for e in entities:
            kind = e.dxftype()
            if kind == "INSERT":
                if depth > 8 or e.mcount > 1:
                    skipped["INSERT"] = skipped.get("INSERT", 0) + 1
                else:
                    walk(e.virtual_entities(), depth + 1)
                continue
            tech = read_tech(e)
            if kind in ("CIRCLE", "ARC", "LWPOLYLINE") and tuple(e.dxf.extrusion) != (0, 0, 1):
                e = e.copy()
                kind_path = ezdxf.path.make_path(e)
                pts = [(p.x, p.y, 0.0) for p in kind_path.flattening(SAGITTA)]
                loose.append((pts, tech))
            elif kind == "CIRCLE":
                found.append(Contour(circle=(e.dxf.center.x, e.dxf.center.y, e.dxf.radius), tech=tech))
            elif kind == "ARC":
                sweep = math.radians((e.dxf.end_angle - e.dxf.start_angle) % 360 or 360)
                a, b = e.start_point, e.end_point
                if sweep > math.tau - 1e-9:
                    found.append(Contour(circle=(e.dxf.center.x, e.dxf.center.y, e.dxf.radius), tech=tech))
                else:
                    loose.append(([(a.x, a.y, math.tan(sweep / 4)), (b.x, b.y, 0.0)], tech))
            elif kind == "LINE":
                a, b = e.dxf.start, e.dxf.end
                loose.append(([(a.x, a.y, 0.0), (b.x, b.y, 0.0)], tech))
            elif kind == "LWPOLYLINE" or (kind == "POLYLINE" and e.is_2d_polyline):
                if kind == "LWPOLYLINE":
                    pts = [(float(x), float(y), float(k)) for x, y, k in e.get_points("xyb")]
                    closed = e.closed
                else:
                    pts = [(v.dxf.location.x, v.dxf.location.y, v.dxf.get("bulge", 0.0)) for v in e.vertices]
                    closed = e.is_closed
                if len(pts) < 2:
                    continue
                if closed:
                    if math.dist(pts[0][:2], pts[-1][:2]) < 1e-9 and len(pts) > 2:
                        pts.pop()
                    found.append(Contour(pts=pts, tech=tech))
                else:
                    loose.append((pts, tech))
            elif kind in ("SPLINE", "ELLIPSE"):
                loose.append(([(p.x, p.y, 0.0) for p in e.flattening(SAGITTA)], tech))
                msg = f"Splines/ellipses were converted to short lines ({SAGITTA} mm accuracy)."
                if msg not in warn:
                    warn.append(msg)
            else:
                skipped[kind] = skipped.get(kind, 0) + 1

    walk(doc.modelspace())
    found += join(loose)
    for c in found:
        as_circle(c)
    if scale != 1.0:
        for c in found:
            c.pts = [(x * scale, y * scale, k) for x, y, k in c.pts]
            if c.circle:
                c.circle = tuple(v * scale for v in c.circle)
    if skipped:
        warn.append(f"Ignored objects (they will NOT be in a new file): {skipped}")
    n_open = sum(not c.closed for c in found)
    if n_open:
        warn.append(f"{n_open} open contour(s).")
    classify(found)
    return found, warn


def join(loose):
    chains = [(p, t) for p, t in loose if len(p) > 1 and
              (len(p) > 2 or math.dist(p[0][:2], p[1][:2]) > 1e-9)]
    out = []
    grid = {}

    def cell(p):
        return round(p[0] / JOIN_TOL), round(p[1] / JOIN_TOL)

    def near(p):
        cx, cy = cell(p)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in grid.get((cx + dx, cy + dy), ()):
                    yield i

    for i, (p, _) in enumerate(chains):
        grid.setdefault(cell(p[0]), []).append(i)
        grid.setdefault(cell(p[-1]), []).append(i)
    used = set()
    for i, (p, tech) in enumerate(chains):
        if i in used:
            continue
        used.add(i)
        cur = list(p)
        for _ in range(2):
            while math.dist(cur[0][:2], cur[-1][:2]) > JOIN_TOL:
                for j in near(cur[-1]):
                    if j in used:
                        continue
                    q = chains[j][0]
                    if math.dist(q[0][:2], cur[-1][:2]) <= JOIN_TOL:
                        break
                    if math.dist(q[-1][:2], cur[-1][:2]) <= JOIN_TOL:
                        q = reverse(q)
                        break
                else:
                    break
                used.add(j)
                cur = cur[:-1] + list(q)
            cur = reverse(cur)      # extend from the other end; second pass restores direction
        closed = len(cur) > 2 and math.dist(cur[0][:2], cur[-1][:2]) <= JOIN_TOL
        out.append(Contour(pts=cur[:-1] if closed else cur, closed=closed, tech=tech))
    return out


def reverse(pts):
    ks = [-pts[i][2] for i in range(len(pts) - 2, -1, -1)] + [0.0]
    return [(p[0], p[1], k) for p, k in zip(reversed(pts), ks)]


def classify(contours):
    """Set outer/inner from nesting depth and return groups of (outer, [inner...])."""
    closed = [c for c in contours if c.closed]
    flats = {id(c): c.flat() for c in closed}
    boxes = {id(c): c.bbox() for c in closed}

    def holds(a, b):
        p, q = boxes[id(a)], boxes[id(b)]
        return a is not b and p[0] <= q[0] and p[1] <= q[1] and p[2] >= q[2] and p[3] >= q[3] \
            and p != q and inside(flats[id(b)][0], flats[id(a)])
    parents = {id(c): [d for d in closed if holds(d, c)] for c in closed}
    groups = {}
    for c in closed:
        c.outer = len(parents[id(c)]) % 2 == 0
        if c.outer:
            groups[id(c)] = (c, [])
    for c in closed:
        if not c.outer:
            owner = max((d for d in parents[id(c)] if d.outer), key=lambda d: len(parents[id(d)]))
            groups[id(owner)][1].append(c)
    return list(groups.values())


def check_part(outer: Contour, inner: list):
    """Raise ValueError when a part cannot be cut as drawn."""
    for c in [outer, *inner]:
        if self_crosses(c):
            raise ValueError("A contour crosses itself.")
        if c.length() < 1 or abs(area(c.flat())) < 0.05:
            raise ValueError("A contour is too small to cut.")
    fo = outer.flat()
    data = [(c.flat(), c.bbox()) for c in inner]
    for i, (f, b) in enumerate(data):
        if not inside(f[0], fo) or gap_between(f, fo, 0.05) < 0.05:
            raise ValueError(f"Cut-out {i} touches or lies outside the part edge.")
        for j in range(i):
            g, d = data[j]
            if b[0] > d[2] + 0.05 or d[0] > b[2] + 0.05 or b[1] > d[3] + 0.05 or d[1] > b[3] + 0.05:
                continue
            if gap_between(f, g, 0.05) < 0.05 or inside(f[0], g) or inside(g[0], f):
                raise ValueError(f"Cut-outs {j} and {i} overlap or touch.")


# ------------------------------------------------------------------ DXF output

def save(contours, path: Path):
    doc = ezdxf.new("R2004")
    doc.units = ezdxf.units.MM
    doc.header["$MEASUREMENT"] = 1
    doc.appids.add(APP)
    doc.layers.add("1", color=3)
    msp = doc.modelspace()
    for c in contours:
        if c.circle:
            e = msp.add_circle(c.circle[:2], c.circle[2], dxfattribs={"layer": "1"})
        else:
            e = msp.add_lwpolyline(c.pts, format="xyb", close=c.closed, dxfattribs={"layer": "1"})
        keys = [k for k in ORDER if k in c.tech] + [k for k in c.tech if k not in ORDER]
        tags = [t for k in keys for t in [(1000, k), *c.tech[k]]]
        if tags:
            e.set_xdata(APP, tags)
            # CypCut reads the mark type as a whole number and ignores "2.0".
            data = e.xdata.data[APP]
            for i, t in enumerate(data):
                if t.code == 1042:
                    data[i] = DXFTag(1042, int(t.value))
    x0, y0, x1, y1 = total_box(contours)
    doc.header["$EXTMIN"], doc.header["$EXTMAX"] = (x0, y0, 0), (x1, y1, 0)
    with open(path, "x", encoding=doc.output_encoding, errors="dxfreplace") as f:
        doc.write(f)


def total_box(contours):
    b = [c.bbox() for c in contours]
    return min(x[0] for x in b), min(x[1] for x in b), max(x[2] for x in b), max(x[3] for x in b)


# ------------------------------------------------------------------ nesting

def nest(items, width, height, gap, margin, rotate=True, corner="bottom_left"):
    """Nest bounding boxes; keep the layout with fewest sheets, then the longest clean off-cut.

    items: (id, w, h). Returns sheets of (id, x, y, rotated).
    """
    size = {i: (w, h) for i, w, h in items}
    tries = [pack(items, width, height, gap, margin, rotate, low) for low in (True, False)]

    def used(sheets):
        return len(sheets), max((y + size[i][0 if t else 1] for i, _, y, t in sheets[-1]), default=0)
    sheets = min(tries, key=used)
    if corner == "bottom_right":
        sheets = [[(i, width - x - size[i][1 if t else 0], y, t) for i, x, y, t in s] for s in sheets]
    return sheets


def pack(items, width, height, gap, margin, rotate, low):
    """MaxRects. `low` fills from the bottom edge up; otherwise the tightest free space is used."""
    W, H = width - 2 * margin + gap, height - 2 * margin + gap
    sheets, free = [], []
    for key, w, h in sorted(items, key=lambda t: (-max(t[1], t[2]), -min(t[1], t[2]))):
        w, h, best = w + gap, h + gap, None
        options = [(w, h, False)] + ([(h, w, True)] if rotate and abs(w - h) > 1e-9 else [])
        if not any(a <= W + 1e-6 and b <= H + 1e-6 for a, b, _ in options):
            raise ValueError(f"A {w - gap:g} x {h - gap:g} mm part does not fit on the sheet.")
        for n in range(len(sheets) + 1):
            if n == len(sheets):
                sheets.append([])
                free.append([(0.0, 0.0, W, H)])
            for x, y, fw, fh in free[n]:
                for a, b, turned in options:
                    if a <= fw + 1e-6 and b <= fh + 1e-6:
                        score = (y + b, x, 0, 0) if low else (min(fw - a, fh - b), max(fw - a, fh - b), x, y)
                        if best is None or score < best[0]:
                            best = (score, x, y, a, b, turned)
            if best:
                break
        _, x, y, a, b, turned = best
        sheets[n].append((key, x + margin, y + margin, turned))
        split = []
        for r in free[n]:
            fx, fy, fw, fh = r
            if x >= fx + fw - 1e-6 or x + a <= fx + 1e-6 or y >= fy + fh - 1e-6 or y + b <= fy + 1e-6:
                split.append(r)
                continue
            if x > fx + 1e-6:
                split.append((fx, fy, x - fx, fh))
            if x + a < fx + fw - 1e-6:
                split.append((x + a, fy, fx + fw - x - a, fh))
            if y > fy + 1e-6:
                split.append((fx, fy, fw, y - fy))
            if y + b < fy + fh - 1e-6:
                split.append((fx, y + b, fw, fy + fh - y - b))
        split = list(dict.fromkeys(split))
        free[n] = [r for r in split if not any(
            q != r and q[0] <= r[0] + 1e-9 and q[1] <= r[1] + 1e-9 and q[0] + q[2] >= r[0] + r[2] - 1e-9
            and q[1] + q[3] >= r[1] + r[3] - 1e-9 for q in split)]
    return sheets
