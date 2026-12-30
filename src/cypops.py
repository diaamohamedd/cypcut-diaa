"""The ribbon commands that change geometry: fillet, release, bridge, arrays, coedge, clean-up, sorting, text."""
from __future__ import annotations

import math

import cypdxf as cd
from cypdxf import Contour


def reverse(c: Contour):
    total, first = c.length(), cd.get(c.tech, "PathStart", [0.0])[0]
    if c.circle:
        old = cd.marks(c)
        c.cw = not c.cw
        cd.set_marks(c, [((1 - p - s / total) % 1.0, s, f) for p, s, f in old])
        return c
    at = [(cd.length_at(c, p), s, f) for p, s, f in cd.marks(c)]
    start = cd.length_at(c, first)
    n = len(c.pts)
    if c.closed:
        c.pts = [(*c.pts[-i % n][:2], -c.pts[(-i - 1) % n][2]) for i in range(n)]
        cd.set_marks(c, [(cd.param_at(c, total - a - s), s, f) for a, s, f in at])
        if "PathStart" in c.tech:
            cd.set_start(c, cd.param_at(c, total - start))
    else:
        c.pts = cd.reverse(c.pts)
    return c


def _corners(c: Contour):
    """Yield (i, vertex, unit in, unit out, length in, length out, turn) for corners between straight edges."""
    n = len(c.pts)
    for i in range(n) if c.closed else range(1, n - 1):
        p, v, q = c.pts[i - 1], c.pts[i], c.pts[(i + 1) % n]
        a, b = math.dist(p[:2], v[:2]), math.dist(v[:2], q[:2])
        if abs(p[2]) > 1e-9 or abs(v[2]) > 1e-9 or a < 1e-9 or b < 1e-9:
            continue
        u = ((v[0] - p[0]) / a, (v[1] - p[1]) / a)
        w = ((q[0] - v[0]) / b, (q[1] - v[1]) / b)
        turn = math.atan2(u[0] * w[1] - u[1] * w[0], u[0] * w[0] + u[1] * w[1])
        if abs(turn) > math.radians(1):
            yield i, v, u, w, a, b, turn


def _rebuild(c: Contour, cuts: dict):
    """Replace vertex i by the points in cuts[i] and keep start and marks in place."""
    pts = []
    for i, p in enumerate(c.pts):
        pts += cuts.get(i, [p])
    clean = [p for i, p in enumerate(pts) if math.dist(p[:2], pts[(i + 1) % len(pts)][:2]) > 1e-6
             or (not c.closed and i == len(pts) - 1)]
    return cd.retarget(c, Contour(pts=clean, closed=c.closed))


def fillet(c: Contour, radius):
    """Round every straight corner. Returns (contour, number of corners done, number too tight)."""
    if c.circle:
        return c, 0, 0
    cuts, tight, need = {}, 0, {}
    items = list(_corners(c))
    n = len(c.pts)
    for i, *_, turn in items:
        need[i] = radius * math.tan(abs(turn) / 2)
    for i, v, u, w, a, b, turn in items:
        t = need[i]
        if t + need.get((i - 1) % n, 0) > a + 1e-6 or t + need.get((i + 1) % n, 0) > b + 1e-6:
            tight += 1
            continue
        cuts[i] = [(v[0] - u[0] * t, v[1] - u[1] * t, math.tan(turn / 4)), (v[0] + w[0] * t, v[1] + w[1] * t, 0.0)]
    return (_rebuild(c, cuts) if cuts else c), len(cuts), tight


def release(c: Contour, radius):
    """Bend relief: remove a small disc of material around every straight corner."""
    if c.circle or not c.closed:
        return c, 0, 0
    left = (cd.area(c.flat()) > 0) == c.outer          # is the material on the left of the path?
    cuts, tight = {}, 0
    for i, v, u, w, a, b, turn in _corners(c):
        if 2 * radius >= min(a, b):
            tight += 1
            continue
        back = math.atan2(-u[1], -u[0])
        inner = (back - math.atan2(w[1], w[0])) % math.tau
        sweep = -inner if left else math.tau - inner
        cuts[i] = [(v[0] - u[0] * radius, v[1] - u[1] * radius, math.tan(sweep / 4)),
                   (v[0] + w[0] * radius, v[1] + w[1] * radius, 0.0)]
    return (_rebuild(c, cuts) if cuts else c), len(cuts), tight


def as_polyline(c: Contour):
    if not c.circle:
        return c
    cx, cy, r = c.circle
    k = math.tan(math.pi / 8) * (-1 if c.cw else 1)
    a = [c.start + (-1 if c.cw else 1) * i * math.pi / 2 for i in range(4)]
    return cd.retarget(c, Contour(pts=[(cx + r * math.cos(t), cy + r * math.sin(t), k) for t in a]))


def piece(c: Contour, s0, s1):
    """Vertices along a closed polyline from arc length s0 forward to s1."""
    lens, total = c.seg_lengths(), c.length()
    want, out, pos = (s1 - s0) % total or total, [], s0 % total
    i, off = 0, pos
    while off >= lens[i] - 1e-9:
        off -= lens[i]
        i = (i + 1) % len(lens)
    segs = list(c.segs())
    while want > 1e-9:
        a, b, k = segs[i]
        n = lens[i]
        take = min(n - off, want)
        p = cd.point_at(c, i + off / n)
        out.append((*p, math.tan(math.atan(k) * take / n) if abs(k) > 1e-9 else 0.0))
        want, off = want - take, off + take
        if off >= n - 1e-9:
            i, off = (i + 1) % len(lens), 0.0
    out.append((*cd.point_at(c, cd.param_at(c, s1)), 0.0))
    return out


def bridge(a: Contour, b: Contour, width, limit):
    """Join two closed contours with a strip of the given width at their closest points."""
    if not (a.closed and b.closed):
        raise ValueError("A bridge needs two closed contours.")
    a, b = as_polyline(a), as_polyline(b)
    for c in (a, b):
        if cd.area(c.flat()) < 0:
            reverse(c)
    fa, fb = a.flat(), b.flat()
    best = (math.inf, None, None)
    for p in fa:
        q = cd.point_at(b, cd.nearest_pos(b, p))
        best = min(best, (math.dist(p, q), p, q))
    for q in fb:
        p = cd.point_at(a, cd.nearest_pos(a, q))
        best = min(best, (math.dist(p, q), p, q))
    # Facing straight edges: use the middle of the stretch where the gap is smallest.
    near = [p for p in fa if math.dist(p, cd.point_at(b, cd.nearest_pos(b, p))) < best[0] + 1e-6]
    near += [cd.point_at(a, cd.nearest_pos(a, q)) for q in fb
             if math.dist(q, cd.point_at(a, cd.nearest_pos(a, q))) < best[0] + 1e-6]
    mid = (sum(p[0] for p in near) / len(near), sum(p[1] for p in near) / len(near))
    p = cd.point_at(a, cd.nearest_pos(a, mid))
    q = cd.point_at(b, cd.nearest_pos(b, p))
    if math.dist(p, q) > best[0] + 0.05:
        p, q = best[1], best[2]
    if math.dist(p, q) > limit:
        raise ValueError(f"The contours are {math.dist(p, q):.2f} mm apart; the limit is {limit:g} mm.")
    if min(a.length(), b.length()) < 4 * width:
        raise ValueError("The bridge is too wide for these contours.")
    sa, sb = (cd.length_at(c, cd.nearest_pos(c, z)) for c, z in ((a, p), (b, q)))
    pts = piece(a, sa + width / 2, sa - width / 2) + piece(b, sb + width / 2, sb - width / 2)
    new = Contour(pts=pts, outer=a.outer, tech={k: list(v) for k, v in a.tech.items() if k != "MicroConnect"})
    if cd.self_crosses(new):
        raise ValueError("The bridge would cross the drawing here.")
    cd.set_start(new, cd.auto_start(new))
    return new


def coedge(w, h, cols, rows, kerf, inner):
    """Rectangles that share their cut lines: holes, dividing lines, then the frame."""
    px, py = w + 2 * kerf, h + 2 * kerf
    W, H = cols * px - 2 * kerf, rows * py - 2 * kerf
    out = [c.moved(i * px, j * py) for j in range(rows) for i in range(cols) for c in inner]
    for n, i in enumerate(range(1, cols)):
        x = i * px - kerf
        ends = [(x, -kerf, 0.0), (x, H + kerf, 0.0)]
        out.append(Contour(pts=ends[::-1] if n % 2 else ends, closed=False))
    for n, j in enumerate(range(1, rows)):
        y = j * py - kerf
        ends = [(-kerf, y, 0.0), (W + kerf, y, 0.0)]
        out.append(Contour(pts=ends[::-1] if n % 2 else ends, closed=False))
    frame = cd.rect(W, H)
    return out, frame


# ------------------------------------------------------------------ clean-up

def remove_duplicates(contours, tol=0.05):
    keep = []
    for c in contours:
        b = c.bbox()
        for o in keep:
            d = o.bbox()
            if o.closed == c.closed and max(abs(x - y) for x, y in zip(b, d)) < tol \
                    and abs(o.length() - c.length()) < 4 * tol:
                f = c.flat()
                if all(math.dist(p, cd.point_at(o, cd.nearest_pos(o, p))) < tol
                       for p in f[::max(1, len(f) // 24)]):
                    break
        else:
            keep.append(c)
    return keep


def join_near(contours, tol):
    """Close or join open lines whose ends are closer than `tol`."""
    chains = [c for c in contours if not c.closed]
    done = [c for c in contours if c.closed]
    while chains:
        c = chains.pop(0)
        grown = True
        while grown:
            grown = False
            if len(c.pts) > 2 and math.dist(c.pts[0][:2], c.pts[-1][:2]) <= tol:
                pts = c.pts if math.dist(c.pts[0][:2], c.pts[-1][:2]) > 1e-6 else c.pts[:-1]
                c = Contour(pts=pts, tech=c.tech)
                break
            for i, o in enumerate(chains):
                for mine in (c.pts, cd.reverse(c.pts)):
                    for other in (o.pts, cd.reverse(o.pts)):
                        d = math.dist(mine[-1][:2], other[0][:2])
                        if d <= tol:
                            c = Contour(pts=(mine[:-1] if d < 1e-6 else mine) + other, closed=False, tech=c.tech)
                            chains.pop(i)
                            grown = True
                            break
                    if grown:
                        break
                if grown:
                    break
        done.append(cd.as_circle(c) if c.closed else c)
    return done


# ------------------------------------------------------------------ order

SORTS = ["as_is", "left_to_right", "right_to_left", "bottom_to_top", "top_to_bottom", "shortest", "small_first"]


def order(groups, how, ref):
    """Sort groups of contours (holes first, outline last). `ref` is the docking point."""
    def box(g):
        return cd.total_box(g)
    if how == "as_is" or len(groups) < 2:
        return groups
    if how == "small_first":
        return sorted(groups, key=lambda g: (box(g)[2] - box(g)[0]) * (box(g)[3] - box(g)[1]))
    if how == "shortest":
        left, out, at = list(groups), [], ref
        while left:
            g = min(left, key=lambda g: math.dist(at, centre(g)))
            left.remove(g)
            out.append(g)
            at = centre(g)
        return out
    x, y = how in ("left_to_right", "right_to_left"), how in ("right_to_left", "top_to_bottom")
    main, side = (0, 1) if x else (1, 0)
    sign = -1 if y else 1
    b = cd.total_box([c for g in groups for c in g])
    other = 1 if ref[side] <= (b[side] + b[side + 2]) / 2 else -1       # rows begin on the Ref side
    edge = main + 2 if y else main
    return sorted(groups, key=lambda g: (round(sign * box(g)[edge], 1), other * box(g)[side]))


def centre(g):
    b = cd.total_box(g)
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


# ------------------------------------------------------------------ shapes

def ellipse(cx, cy, w, h, angle=0.0):
    n = max(48, min(720, cd.steps(max(w, h) / 2, math.tau)))
    turn = complex(math.cos(math.radians(angle)), math.sin(math.radians(angle)))
    z = [complex(w / 2 * math.cos(math.tau * i / n), h / 2 * math.sin(math.tau * i / n)) * turn for i in range(n)]
    return cd.polygon([(cx + p.real, cy + p.imag) for p in z])


def regular(cx, cy, diameter, sides, angle=0.0, inner=None):
    n = sides * (2 if inner else 1)
    out = []
    for i in range(n):
        r = (inner if inner and i % 2 else diameter) / 2
        a = math.radians(angle + 90) + math.tau * i / n
        out.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    return cd.polygon(out)


def text(value, height, cx, cy, font, angle=0.0):
    """Letter outlines centred on (cx, cy)."""
    from ezdxf.addons import text2path
    from ezdxf.fonts import fonts
    try:
        paths = text2path.make_paths_from_str(value, fonts.find_font_face(font) or fonts.FontFace(filename=font),
                                              size=height)
    except Exception as exc:          # font problems surface as many different types
        raise ValueError(f"The text could not be drawn with the font {font}: {exc}") from exc
    out = []
    for path in paths:
        for sub in path.sub_paths():
            f = [(p.x, p.y) for p in sub.flattening(cd.SAGITTA)]
            f = [p for i, p in enumerate(f) if math.dist(p, f[i - 1]) > 1e-6]
            if len(f) > 2:
                out.append(cd.polygon(f))
    if not out:
        raise ValueError(f"The font {font} has no letters for {value!r}.")
    b = cd.total_box(out)
    turn = complex(math.cos(math.radians(angle)), math.sin(math.radians(angle)))
    mid = complex((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    out = [c.mapped(turn, complex(cx, cy) - mid * turn) for c in out]
    cd.classify(out)
    for c in out:
        c.outer = not c.outer         # a letter is cut out of the part; the inside of an "o" is an island
    return sorted(out, key=lambda c: not c.outer)
