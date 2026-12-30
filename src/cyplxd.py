"""Read and write CypCut's own LXD drawings (plain XML).

An LXD keeps what a DXF cannot: the docking point (Ref) and the exact cutting order. It also carries layer
(cutting) parameters. They are copied from another LXD when one is given, otherwise CypCut 6.3's defaults are used.
"""
from __future__ import annotations

import math
import re
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

import cypdxf as cd

REFS = ["top_left", "middle_left", "bottom_left", "top_center", "center", "bottom_center",
        "top_right", "middle_right", "bottom_right"]          # CypCut's RefType 1..9

DEFAULT_LAYERS = ('<Technical><Channels><Channel ParamFlag="256"/>'
                  '<Channel ChannelPort="1" ParamFlag="768" DefPwmFreqFunc="true" DefPwmRatioFunc="true">'
                  '<CamParams DelayBeforeLaserOff="0" LiftHeight="10" SlowEndSpeed="2" SlowEndLength="0" '
                  'SlowLeadSpeed="2" SlowLeadLength="0" Version="16102421" WorkSpeed="16.6666667">'
                  '<LeadLineParam PwmFreq="5000" PwmRatio=".5" CurveSpd="10" LeadDecSpd="10" LeadHoleSpd="10"/>'
                  '<Cut LaserCurrent="100" PeakPower="1000" PwmFreq="1000"/>'
                  '<Pierce1 LaserCurrent="100" PeakPower="1000" PwmFreq="5000"/>'
                  '<Pierce2 Height="5" LaserCurrent="100" PeakPower="1000" PwmFreq="100"/>'
                  '<Pierce3 Height="15" LaserCurrent="100" PeakPower="1000" LaserMode="0" PwmFreq="5000" '
                  'PwmRatio=".5"/></CamParams><PwmFreqFunc/><PwmRatioFunc/><MaterialParams/></Channel>'
                  + "".join(f'<Channel ChannelPort="{i}"/>' for i in range(2, 16)) + "</Channels></Technical>")

LEAD = ["LeadType", "Pos", "Angle", "Length", "ArcRadius", "LeadByHole", "LeadHoleR", "LeadInBreak"]


def num(v):
    return f"{v:.9g}"


def attrs(**items):
    return "".join(f' {k}="{v}"' for k, v in items.items() if v is not None)


def layer_block(path: Path | None):
    """The cutting parameters of another LXD, copied as they are."""
    if path is None:
        return DEFAULT_LAYERS
    m = re.search(r"<Technical>.*?</Technical>", path.read_text(encoding="utf-8-sig"), re.S)
    if not m:
        raise ValueError(f"{path.name} has no layer parameters.")
    return m[0]


def ref_point(box, ref):
    i = REFS.index(ref)
    x = (box[0], (box[0] + box[2]) / 2, box[2])[i // 3]
    y = (box[3], (box[1] + box[3]) / 2, box[1])[i % 3]
    return x, y


def entity(c: cd.Contour, handle):
    t, out = c.tech, []
    li, lo = cd.get(t, "LeadIn", []), cd.get(t, "LeadOut", [])
    if li and li[0]:
        out.append("<LeadIn" + attrs(LeadType=li[0], Pos=num(li[1]) if li[1] else None, Angle=num(li[2]),
                                     Length=num(li[3]), ArcRadius=num(li[4]) if len(li) > 4 else None,
                                     LeadByHole="true" if len(li) > 5 and li[5] else None,
                                     LeadHoleR=num(li[6]) if len(li) > 6 else None) + "/>")
    if lo and lo[0]:
        out.append("<LeadOut" + attrs(LeadType=lo[0], Pos=num(lo[1]) if lo[1] else None, Angle=num(lo[2]),
                                      Length=num(lo[3]), RoundCut="true" if len(lo) > 4 and lo[4] else None) + "/>")
    k = cd.get(t, "ToolCompensation", [])
    out.append("<ToolCompensation" + (attrs(Style=k[0], Size=num(k[1]), Smooth="true" if k[2] else None)
                                      if k and k[0] else "") + "/>")
    ms = cd.marks(c)
    if ms:
        out.append("<MicroConnects>" + "".join(
            "<MicroConnect" + attrs(Pos=num(p), Size=num(s) if s else None, Flags=int(f) if f else None) + "/>"
            for p, s, f in ms) + "</MicroConnects>")
    ring = cd.get(t, "CornerRing", [])
    if ring:
        out.append("<CornerRing" + attrs(MaxAngle=num(ring[0]), MinLen=num(ring[1]), Size=num(ring[2]),
                                         Style=ring[3], Scanline="true" if ring[4] else None) + "/>")
    base = attrs(Handle=handle, ChannelPort=cd.get(t, "Channel", [1])[0], LayerName="1",
                 IsFill="true" if c.outer and c.closed else None)
    if c.circle:
        x, y, r = c.circle
        return (f"<Circle{base}" + attrs(Radius=num(r), StartAngle=num(c.start), IsClockWise="true" if c.cw else None)
                + f'>{"".join(out)}<Center X="{num(x)}" Y="{num(y)}"/></Circle>')
    start = cd.get(t, "PathStart", [0.0])[0]
    pts = "".join("<Point" + attrs(X=num(x), Y=num(y), Bulge=num(b) if b else None) + "/>" for x, y, b in c.pts)
    return (f"<LwPolyline{base}" + attrs(PathStartParam=num(start) if start else None, PointCount=len(c.pts),
                                         PolyFlag=1 if c.closed else None) + f'>{"".join(out)}{pts}</LwPolyline>')


def save(contours, path: Path, ref="bottom_left", layers: str = DEFAULT_LAYERS):
    box = cd.total_box(contours)
    x, y = ref_point(box, ref)
    body = "\r\n".join(entity(c, 1010 + i) for i, c in enumerate(contours))
    text = ('<?xml version="1.0" encoding="utf-8"?>\r\n<LXDDocument>\r\n'
            f'<DocHeader DefaultChannel="1" HandleSeed="{1010 + len(contours)}" ID="{{{str(uuid.uuid4()).upper()}}}">'
            f'<ExtMin X="{num(box[0])}" Y="{num(box[1])}"/><ExtMax X="{num(box[2])}" Y="{num(box[3])}"/><InsertBase/>'
            f'<HomeRef Enabled="true" RefType="{REFS.index(ref) + 1}" X="{num(x)}" Y="{num(y)}"/></DocHeader>\r\n'
            f'{layers}\r\n'
            '<Viewports Handle="3" Active="*Active"><VPort Handle="1001" Name="*Active"><ViewCenter/>'
            '<ZoomCoeff>1</ZoomCoeff><ViewHeight>100</ViewHeight><AspectRatio>1</AspectRatio>'
            '<DisplayRect><Right>1024</Right><Bottom>768</Bottom></DisplayRect></VPort></Viewports>\r\n'
            '<TextStyles Handle="6"><TextStyle Handle="1005" Name="Standard" FontName="txt" WidthFactor="1"/>'
            '</TextStyles>\r\n<Layers Handle="5"><Layer Handle="1004" Name="1" LayerFlag="768" Color="65280"/>'
            f'</Layers>\r\n<Blocks Handle="4"/>\r\n<Entities Handle="2">\r\n{body}\r\n</Entities>\r\n'
            '<NestParts Handle="7"/><NestPlates Handle="8"/><NestGroups Handle="9"/>'
            '<NestResults Handle="10" ActiveModel="11"/>\r\n</LXDDocument>')
    with open(path, "x", encoding="utf-8", newline="") as f:
        f.write(text)


def load(path: Path):
    """Return (contours, warnings, ref)."""
    text = path.read_text(encoding="utf-8-sig")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError("This LXD contains unexpected definitions and was not read.")
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except ET.ParseError as exc:
        raise ValueError(f"{path.name} is not a readable LXD (newer versions may use another format): {exc}") from exc

    def f(e, name, default=0.0):
        v = e.get(name) if e is not None else None
        return float(v) if v else default

    def flag(e, name):
        return (e.get(name) or "").lower() in ("true", "1")
    found, skipped = [], {}
    entities = root.find("Entities")
    for e in entities if entities is not None else []:
        kind = e.tag
        if kind == "Circle":
            m = e.find("Center")
            c = cd.Contour(circle=(f(m, "X"), f(m, "Y"), f(e, "Radius")), start=f(e, "StartAngle"),
                           cw=flag(e, "IsClockWise"))
        elif kind == "LwPolyline":
            c = cd.Contour(pts=[(f(p, "X"), f(p, "Y"), f(p, "Bulge")) for p in e.findall("Point")],
                           closed=int(f(e, "PolyFlag")) & 1 == 1)
        elif kind == "Arc":
            m, r, a = e.find("Center"), f(e, "Radius"), f(e, "StartAngle")
            w = abs(f(e, "AngleSweep")) * (-1 if flag(e, "IsClockWise") else 1)
            x, y = f(m, "X"), f(m, "Y")
            c = cd.Contour(pts=[(x + r * math.cos(a), y + r * math.sin(a), math.tan(w / 4)),
                                (x + r * math.cos(a + w), y + r * math.sin(a + w), 0.0)], closed=False)
        else:
            skipped[kind] = skipped.get(kind, 0) + 1
            continue
        t = c.tech
        t["Channel"] = [(1070, int(f(e, "ChannelPort", 1)))]
        c.outer = flag(e, "IsFill")
        t["IsFill"] = [(1070, int(c.outer))]
        for key in ("LeadIn", "LeadOut"):
            n = e.find(key)
            if n is not None:
                v = [(1070, int(f(n, "LeadType"))), (1040, f(n, "Pos")), (1040, f(n, "Angle")), (1040, f(n, "Length"))]
                v += ([(1040, f(n, "ArcRadius")), (1070, int(flag(n, "LeadByHole"))), (1040, f(n, "LeadHoleR")),
                       (1070, 0)] if key == "LeadIn" else [(1070, int(flag(n, "RoundCut")))])
                t[key] = cd.group(v)
        t["PathStart"] = [(1040, f(e, "PathStartParam"))]
        n = e.find("ToolCompensation")
        if n is not None and f(n, "Style"):
            t["ToolCompensation"] = cd.group([(1070, int(f(n, "Style"))), (1040, f(n, "Size")),
                                              (1070, int(flag(n, "Smooth")))])
        n = e.find("CornerRing")
        if n is not None:
            t["CornerRing"] = cd.group([(1040, f(n, "MaxAngle")), (1040, f(n, "MinLen")), (1040, f(n, "Size")),
                                        (1070, int(f(n, "Style"))), (1070, int(flag(n, "Scanline")))])
        cd.set_marks(c, [(f(m, "Pos"), f(m, "Size"), f(m, "Flags")) for m in e.iterfind("MicroConnects/MicroConnect")])
        found.append(cd.as_circle(c))        # open lines stay where they are: the file order is the cutting order
    cd.classify(found)
    warn = [f"Ignored objects (they will NOT be in a new file): {skipped}"] if skipped else []
    ref = root.find("DocHeader/HomeRef")
    number = int(f(ref, "RefType")) if ref is not None else 0
    return found, warn, REFS[number - 1] if 1 <= number <= 9 else None
