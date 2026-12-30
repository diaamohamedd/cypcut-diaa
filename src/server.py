"""CypCut bridge v2: draw, add lead/micro joint/kerf data, nest, and open the result in CypCut.

It never starts the machine, frames, jogs, fires the laser or clicks in CypCut.
"""
from __future__ import annotations

import cmath
import json
import logging
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import ezdxf
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

import cypcut_link
import cypdxf as cd
import cyplxd
import cypops as ops

# stdout carries the MCP protocol, so all logging goes to stderr.
logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="%(levelname)s %(message)s")

BASE_DIR = Path(__file__).resolve().parent
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10))}
MAX_CONTOURS = 5000
MAX_LISTED = 60
KINDS = (".dxf", ".lxd")
LAYER_FILE = "layers.lxd"
OPENED: set[str] = set()       # drawings the user had open in CypCut, which may be in any folder

FORM = """Lead in: --
Lead out: --
Lead Pos: --
Micro Joint: --
Gap / Over / Seal: --
Compensate: --
Cooling Point: --
Ring Cut: --
Fillet: --
Scale: --
Ref: --
Sort: --
Array: --
Quantity: --
Sheet: --
Layer: --"""

mcp = FastMCP("cypcut-bridge", instructions=(
    "Prepares laser-cutting drawings for CypCut. All sizes are millimetres; convert cm first. "
    "The usual way to work is a list the user fills in ('Lead in: 3 mm', 'Compensate: 0.2', 'Array: 4 x 2'): pass the "
    "filled lines to cypcut_settings. When the user only says 'cypcut' or asks for the list, call cypcut_form and show "
    "it. Every number comes from the user: never fill in a value of your own, and leave out lines that are empty, "
    "missing or '--'. Without a file name, every tool works on the drawing open in CypCut, from any folder. "
    "Other ribbon commands: Outer/Inner, Multi-turn, Reverse, Clear, Transform, Release, Bridge, circular Array, "
    "Optimize and drawing tools through edit_drawing; new parts, Nest and Coedge through create_drawing; Measure "
    "through measure. Flying Cutting and Group are not available. "
    "Files are never overwritten: a number is added to the name. Every change opens as a new file, so edits made by "
    "hand are seen only after the user saves them. Machine actions (Start, Frame, Laser, Jog) and cutting "
    "parameters (speed, power, gas) are not available. Pass on the notes in the result, above all the one about "
    "layer parameters."))


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Shape(Strict):
    """One drawing object. Give only the fields its type needs. line, polyline and arc are open cuts."""
    type: Literal["rect", "circle", "slot", "polygon", "ellipse", "regular_polygon", "star", "text", "line",
                  "polyline", "arc"]
    x: float | None = Field(None, description="Centre X. Omit x and y for a part outline: a rect then "
                            "starts at 0,0 and other shapes are centred on 0,0")
    y: float | None = Field(None, description="Centre Y")
    width: float | None = Field(None, gt=0, description="rect, ellipse: size along X. slot: slot width")
    height: float | None = Field(None, gt=0, description="rect, ellipse: size along Y. text: letter height")
    corner_radius: float = Field(0, ge=0, description="rect only")
    diameter: float | None = Field(None, gt=0, description="circle, arc; across the corners for "
                                   "regular_polygon and star")
    inner_diameter: float | None = Field(None, gt=0, description="star: diameter through the inner corners")
    sides: int | None = Field(None, ge=3, le=200, description="regular_polygon, star: number of sides or tips")
    length: float | None = Field(None, gt=0, description="slot: overall length")
    angle: float = Field(0, description="Rotation in degrees. arc: start angle")
    sweep: float | None = Field(None, ge=-360, le=360, description="arc: degrees, positive = counter-clockwise")
    text: str | None = Field(None, max_length=200, description="Left-to-right scripts only; Arabic letters "
                             "are not joined")
    font: str = Field("arial.ttf", description="text: font file installed on this computer")
    points: list[list[float]] | None = Field(None, description="polygon, polyline, line: [x, y] or [x, y, bulge] in "
                                             "order; a polygon does not repeat the first. bulge = tan(arc angle / 4) "
                                             "for an arc to the next point, positive = counter-clockwise")
    layer: int | None = Field(None, ge=1, le=15, description="CypCut layer number")

    def build(self) -> list[cd.Contour]:
        out = self.shapes()
        if self.layer:
            for c in out:
                c.tech["Channel"] = [(1070, self.layer)]
        return out

    def shapes(self) -> list[cd.Contour]:
        def need(*names):
            missing = [n for n in names if getattr(self, n) is None]
            if missing:
                raise ValueError(f"A {self.type} needs: {', '.join(missing)}.")
        if (self.x is None) != (self.y is None):
            raise ValueError("Give both x and y, or neither.")
        x, y, t = self.x or 0.0, self.y or 0.0, self.type
        if t == "circle":
            need("diameter")
            return [cd.Contour(circle=(x, y, self.diameter / 2))]
        if t == "rect":
            need("width", "height")
            if self.corner_radius > min(self.width, self.height) / 2 + 1e-9:
                raise ValueError("corner_radius is larger than half of the shorter side.")
            c = cd.rect(self.width, self.height, self.corner_radius, self.x, self.y)
            if self.angle:
                turn = cmath.rect(1, cd.math.radians(self.angle))
                mid = complex(x, y) if self.x is not None else complex(self.width / 2, self.height / 2)
                c = c.mapped(turn, mid - mid * turn)
            return [c]
        if t == "slot":
            need("length", "width")
            if self.length <= self.width:
                raise ValueError("A slot must be longer than it is wide.")
            return [cd.slot(x, y, self.length, self.width, self.angle)]
        if t == "ellipse":
            need("width", "height")
            return [ops.ellipse(x, y, self.width, self.height, self.angle)]
        if t in ("regular_polygon", "star"):
            need("diameter", "sides", *(["inner_diameter"] if t == "star" else []))
            return [ops.regular(x, y, self.diameter, self.sides, self.angle, self.inner_diameter if t == "star" else None)]
        if t == "text":
            need("text", "height")
            return ops.text(self.text, self.height, x, y, self.font, self.angle)
        if t == "arc":
            need("diameter", "sweep")
            if not self.sweep:
                raise ValueError("sweep cannot be 0.")
            a, w, r = cd.math.radians(self.angle), cd.math.radians(self.sweep), self.diameter / 2
            if abs(self.sweep) == 360:
                return [cd.Contour(circle=(x, y, r))]
            ends = [(x + r * cd.math.cos(b), y + r * cd.math.sin(b)) for b in (a, a + w)]
            return [cd.Contour(pts=[(*ends[0], cd.math.tan(w / 4)), (*ends[1], 0.0)], closed=False)]
        need("points")
        if len(self.points) < 2 or any(len(p) not in (2, 3) for p in self.points):
            raise ValueError(f"A {t} needs a list of [x, y] or [x, y, bulge] points.")
        c = cd.polygon(self.points)
        c.closed = t == "polygon"
        if any(cd.math.dist(a, b) < 1e-6 for a, b, _ in c.segs()):
            raise ValueError("Two neighbouring points are the same.")
        return [cd.as_circle(c)]


class BoltCircle(Strict):
    """Equal holes on a circle, for flanges."""
    count: int = Field(ge=1, le=500)
    pitch_diameter: float = Field(gt=0, description="Diameter of the circle through the hole centres")
    hole_diameter: float = Field(gt=0)
    x: float = 0
    y: float = 0
    start_angle: float = 0

    def build(self) -> list[cd.Contour]:
        out = []
        for i in range(self.count):
            a = cd.math.radians(self.start_angle + 360 * i / self.count)
            r = self.pitch_diameter / 2
            out.append(cd.Contour(circle=(self.x + r * cd.math.cos(a), self.y + r * cd.math.sin(a),
                                          self.hole_diameter / 2)))
        return out


class Part(Strict):
    """A part drawn from shapes, or every part found in an existing DXF."""
    name: str = "part"
    outline: Shape | None = None
    cutouts: list[Shape] = []
    bolt_circles: list[BoltCircle] = []
    source_file: str | None = Field(None, description="Use the parts of this DXF or LXD instead of outline/cutouts; "
                                    "their lead, kerf and micro-joint data is kept")
    quantity: int | None = Field(None, ge=1, le=2000, description="Default 1")


class Lead(Strict):
    type: Literal["none", "line", "arc", "line_arc"] = "line"
    length: float = Field(4, gt=0, le=1000, description="Any length in mm")
    angle: float = Field(90, ge=0, le=180, description="Degrees")
    radius: float = Field(1, ge=0, le=1000)


class RingCut(Strict):
    """Loops outside sharp corners."""
    size: float = Field(8, ge=0, le=200, description="Extend length in mm; 0 removes the loops")
    max_angle: float = Field(100, gt=0, le=180, description="Corners up to this angle get a loop")
    min_length: float = Field(3, ge=0, description="Shortest edge that gets a loop")


class Process(Strict):
    """Only the fields you give are applied. Leads go outside outer contours and inside holes."""
    lead_in: Lead | None = None
    lead_out: Lead | None = None
    kerf: float | None = Field(None, ge=0, le=100, description="Compensate: size as typed in CypCut; 0 removes it")
    kerf_mode: Literal["auto", "inner", "outer"] | None = Field(None, description="auto: outer contours grow and "
                                                                "holes shrink")
    kerf_corner: Literal["right_angle", "round"] | None = None
    micro_joints: int | None = Field(None, ge=0, le=100, description="Joints per contour; 0 removes them")
    micro_joint_length: float = Field(0.5, gt=0, le=100)
    micro_joints_on: Literal["outer", "inner", "all"] = "outer"
    cooling_every: float | None = Field(None, ge=0, le=100_000, description="Add a cooling point every this many "
                                        "mm of cut on each contour longer than that; 0 removes them")
    start: Literal["edge_middle", "corner"] | list[float] | None = Field(
        None, description="Lead Pos: where cutting begins; [x, y] picks the nearest point of each contour (in create_drawing measured "
              "from the lower-left corner of the part)")
    cut_side: Literal["outer", "inner"] | None = Field(None, description="Outer/Inner: treat contours as outlines "
                                                       "(lead outside) or as holes (lead inside)")
    ring_cut: RingCut | None = None
    seal: Literal["none", "lead_seal", "gap", "over", "multi_turn"] | None = Field(
        None, description="How the cut ends. Replaces the lead-out")
    seal_size: float = Field(1, gt=0, le=100, description="gap, over: mm. multi_turn: number of turns")
    layer: int | None = Field(None, ge=1, le=15, description="CypCut layer number (not its speed or power)")

    def settings(self) -> dict[str, Any]:
        if isinstance(self.start, list) and len(self.start) != 2:
            raise ValueError("start needs [x, y].")
        if self.lead_out and self.lead_out.type != "none" and self.seal not in (None, "none"):
            raise ValueError("CypCut keeps one of lead_out or seal on a contour, not both.")

        def lead(v):
            return v and {"type": v.type, "length": v.length, "angle": v.angle, "radius": v.radius}
        seal = self.seal if not (self.seal == "none" and self.lead_out) else None
        return {"lead_in": lead(self.lead_in), "lead_out": lead(self.lead_out), "kerf": self.kerf,
                "kerf_mode": self.kerf_mode, "kerf_corner": self.kerf_corner,
                "micro_count": self.micro_joints, "micro_size": self.micro_joint_length,
                "micro_on": self.micro_joints_on, "start": self.start, "cooling": self.cooling_every,
                "ring_cut": self.ring_cut and self.ring_cut.model_dump(), "seal": seal,
                "seal_size": self.seal_size, "cut_side": self.cut_side, "layer": self.layer}


class Sheet(Strict):
    width: float = Field(gt=0, le=100_000)
    height: float = Field(gt=0, le=100_000)
    margin: float = Field(10, ge=0, description="Empty border around the sheet")
    allow_rotation: bool = Field(True, description="Allow turning parts by 90 degrees")
    corner: Literal["bottom_left", "bottom_right"] = Field("bottom_left", description="Corner to nest from")


Ref = Literal["top_left", "middle_left", "bottom_left", "top_center", "center", "bottom_center", "top_right",
              "middle_right", "bottom_right"]
Sort = Literal["as_is", "left_to_right", "right_to_left", "bottom_to_top", "top_to_bottom", "shortest", "small_first"]
Format = Literal["lxd", "dxf"]


class Op(Strict):
    """One ribbon command. `on` limits it: all, outer, inner, or indexes from read_drawing."""
    do: Literal["clear", "scale", "move", "rotate", "mirror", "delete", "reverse", "fillet", "release", "bridge",
                "array", "circular_array", "remove_duplicates", "remove_small", "join_near", "add"]
    on: Literal["all", "outer", "inner"] | list[int] = "all"
    what: list[Literal["lead", "micro_joints", "cooling", "compensation", "ring_cut", "seal", "all"]] = Field(
        ["all"], description="clear: what to remove")
    factor: float | None = Field(None, gt=0, le=1000, description="scale: 2 = twice the size")
    to_width: float | None = Field(None, gt=0, description="scale: resize the selection to this width")
    dx: float = Field(0, description="move: mm. array: distance between columns, edge to edge")
    dy: float = Field(0, description="move: mm. array: distance between rows, edge to edge")
    angle: float | None = Field(None, description="rotate: degrees. circular_array: total angle, default 360")
    axis: Literal["left_right", "up_down"] = Field("left_right", description="mirror: direction of the flip")
    center: list[float] | None = Field(None, description="[x, y] for scale, rotate, mirror, circular_array; default "
                                       "is the middle of the selection")
    radius: float | None = Field(None, gt=0, description="fillet, release: mm")
    width: float | None = Field(None, gt=0, description="bridge: width in mm")
    limit: float = Field(20, gt=0, description="bridge: largest distance between the two contours")
    columns: int = Field(1, ge=1, le=500)
    rows: int = Field(1, ge=1, le=500)
    count: int | None = Field(None, ge=2, le=500, description="circular_array: copies including the original")
    size: float | None = Field(None, gt=0, description="remove_small: contours shorter than this. join_near: "
                               "largest gap to close, default 0.1")
    shape: Shape | None = Field(None, description="add: object in the drawing's own coordinates")


# ---------------------------------------------------------------- files

def from_extension() -> dict[str, Any] | None:
    """Settings chosen in Claude's extension window arrive as environment variables."""
    def value(name):
        v = os.environ.get(name, "").strip()
        return "" if v.startswith("${") else v      # an option left empty is passed unreplaced
    folder = value("CYPCUT_DRAWINGS")
    if not folder:
        return None
    root = Path(os.path.expandvars(folder)).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    exe = value("CYPCUT_EXE")
    if not exe:
        places = [Path(os.environ.get(v, "")) / "Friendess/CypCut/CypCut.exe"
                  for v in ("ProgramFiles(x86)", "ProgramFiles") if os.environ.get(v)]
        exe = str(next((p for p in places if p.is_file()), ""))
    return {"output_dir": root / "output", "allowed_dirs": [root], "exe": exe}


def load_config() -> dict[str, Any]:
    cfg = from_extension()
    if cfg:
        return cfg
    path = Path(os.environ.get("CYPCUT_MCP_CONFIG") or BASE_DIR / "config.json").resolve()
    if not path.is_file():
        raise ValueError(f"Config file not found: {path}. Copy config.example.json to config.json.")
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}. Use / or \\\\ in Windows paths.") from exc

    def resolve(value: str) -> Path:
        p = Path(os.path.expandvars(value)).expanduser()
        return (p if p.is_absolute() else path.parent / p).resolve()
    return {"output_dir": resolve(raw.get("output_dir", "./output")),
            "allowed_dirs": [resolve(d) for d in raw.get("allowed_input_dirs", [])],
            "exe": str(raw.get("cypcut_exe_path", ""))}


def find_file(name: str, cfg: dict[str, Any], kinds=(".dxf",)) -> Path:
    if name.startswith(("\\\\", "//")):
        raise ValueError("Network (UNC) and device paths are not accepted.")
    roots = [cfg["output_dir"], *cfg["allowed_dirs"]]
    p = Path(name)
    options = [p] if p.is_absolute() else [r / p for r in roots]
    options = [o.resolve() for o in options]     # follows links and '..' before the folder check
    if not any(o.is_relative_to(r) for o in options for r in roots):
        raise ValueError(f"Path is outside the allowed folders: {', '.join(map(str, roots))}")
    for o in options:
        if o.is_file() and any(o.is_relative_to(r) for r in roots):
            if o.suffix.lower() not in kinds:
                raise ValueError(f"Only {', '.join(kinds)} files are accepted here.")
            if o.stat().st_size > 20 * 1024 * 1024:
                raise ValueError("The file is larger than the 20 MB limit.")
            return o
    raise ValueError(f"File not found: {name}")


def new_file(name: str, cfg: dict[str, Any], ext: str) -> Path:
    stem = re.sub(r"\.(dxf|lxd)$", "", name, flags=re.I)
    if (not re.fullmatch(r"[\w\- .()+&,\[\]]{1,120}", stem) or stem != stem.strip(" .")
            or stem.split(".")[0].upper() in RESERVED):
        raise ValueError("Use a plain file name (letters, digits, space, _ - . ()), no folders.")
    cfg["output_dir"].mkdir(parents=True, exist_ok=True)
    for i in range(1, 1000):
        base = stem if i == 1 else f"{stem}_{i}"
        # One name per drawing, whichever format, so a DXF and an LXD are never confused.
        if not any((cfg["output_dir"] / f"{base}{e}").exists() for e in KINDS):
            return cfg["output_dir"] / f"{base}.{ext}"
    raise ValueError("Too many files with this name.")


def safe_stem(name: str) -> str:
    return re.sub(r"[^\w\- .()+&,\[\]]", "_", name).strip(" .")[:100] or "drawing"


def pick(name: str | None, cfg: dict[str, Any], original=False) -> Path:
    """The named drawing, or the one open in CypCut."""
    if not name:
        return open_drawing(cfg, original)
    if name in OPENED and Path(name).is_file():
        return Path(name)
    current = cypcut_link.current_file()
    if current and name.lower() in (current.lower(), re.split(r"[\\/]", current)[-1].lower()):
        return open_drawing(cfg)
    return find_file(name, cfg, KINDS)


def read_contours(path: Path):
    """Return (contours, warnings, ref)."""
    ref = None
    try:
        if path.suffix.lower() == ".lxd":
            contours, warn, ref = cyplxd.load(path)
        else:
            contours, warn = cd.load(path)
    except (OSError, UnicodeError, ezdxf.DXFError) as exc:
        raise ValueError(f"Cannot read {path.name}: {exc}") from exc
    if len(contours) > MAX_CONTOURS:
        raise ValueError(f"More than {MAX_CONTOURS} contours.")
    return contours, warn, ref


def write(contours, stem: str, cfg, ext: str, ref: str | None, source: Path | None, notes: list) -> Path:
    path = new_file(stem, cfg, ext)
    if ext == "dxf":
        cd.save(contours, path)
        notes.append("A DXF does not keep the Ref point, and CypCut may change the cutting order when opening it.")
        return path
    own = next((d / LAYER_FILE for d in cfg["allowed_dirs"] if (d / LAYER_FILE).is_file()), None)
    if source and source.suffix.lower() == ".lxd":
        notes.append(f"Layer parameters (speed, power, gas) were copied from {source.name}.")
        block = cyplxd.layer_block(source)
    elif own:
        notes.append(f"Layer parameters were copied from {own}.")
        block = cyplxd.layer_block(own)
    else:
        notes.append("The new drawing has CypCut's DEFAULT layer parameters (speed, power, gas). Set them in Layer "
                     f"before cutting, or save a drawing with the right ones as {LAYER_FILE} in the drawings folder.")
        block = cyplxd.DEFAULT_LAYERS
    cyplxd.save(contours, path, ref or "bottom_left", block)
    return path


def tally(notes: list[str]) -> list[str]:
    return [f"{t} ({n} times)" if n > 1 else t for t, n in Counter(notes).items()]


def open_drawing(cfg: dict[str, Any], original=False) -> Path:
    """The drawing the user has open in CypCut, from any folder."""
    name = cypcut_link.current_file()
    if not name:
        raise ValueError("Could not tell which drawing is open in CypCut. Ask the user to open it there, "
                         "or to name the file.")
    path = Path(name)
    if path.suffix.lower() not in KINDS:
        raise ValueError(f"{path.name} is not a DXF or LXD file. Ask the user to save it as one from CypCut.")
    if name.startswith(("\\\\", "//")) or not path.is_file():
        raise ValueError(f"The open drawing {name} cannot be read from here. Ask the user to save it on this computer.")
    if path.stat().st_size > 20 * 1024 * 1024:
        raise ValueError("The file is larger than the 20 MB limit.")
    path = path.resolve()
    OPENED.add(str(path))
    if original and path.is_relative_to(cfg["output_dir"]):
        raise ValueError(f"{path.name} was already prepared by this tool, so its parts would be multiplied again. "
                         "Ask the user which original drawing to use.")
    return path


def tally(notes: list[str]) -> list[str]:
    return [f"{t} ({n} times)" if n > 1 else t for t, n in Counter(notes).items()]


# ---------------------------------------------------------------- tools

WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


@mcp.tool(annotations=READ)
def cypcut_status() -> dict[str, Any]:
    """Tell whether CypCut is running and ready to receive files, with its latest log lines."""
    running = cypcut_link.is_running()
    title, log = cypcut_link.windows()
    return {"ready": running, "window": title, "log": log.splitlines()[-10:],
            "output_dir": str(load_config()["output_dir"])}


def part_groups(part: Part, cfg, notes):
    """Return [(outer, [inner...])] and the source path of a part."""
    if part.source_file:
        if part.outline or part.cutouts or part.bolt_circles:
            raise ValueError(f"{part.name}: use either source_file or shapes, not both.")
        path = pick(part.source_file, cfg)
        contours, warn, _ = read_contours(path)
        notes += warn
        found = cd.classify(contours)
        if not found:
            raise ValueError(f"{path.name} has no closed outline.")
        for c in contours:
            if c.closed:
                continue
            home = [g for g in found if cd.inside(c.pts[0][:2], g[0].flat())]
            if not home:
                raise ValueError(f"{path.name} has open lines outside the parts. Close them with edit_drawing "
                                 "(join_near) or delete them first.")
            notes.append("An open line inside a part was kept as a cut.")
            home[-1][1].insert(0, c)
        return found, path
    if not part.outline:
        raise ValueError(f"{part.name}: give an outline or a source_file.")
    outer = part.outline.build()
    if len(outer) != 1 or not outer[0].closed:
        raise ValueError(f"{part.name}: the outline must be one closed shape.")
    inner = []
    for shape in part.cutouts:
        new = shape.build()
        for c in new:
            c.outer = shape.type == "text" and c.outer
        inner += new
    for b in part.bolt_circles:
        new = b.build()
        for c in new:
            c.outer = False
        inner += new
    return [(outer[0], inner)], None


def check(outer, inner):
    cd.check_part(outer, [c for c in inner if c.closed and not c.outer])


@mcp.tool(annotations=WRITE)
def create_drawing(filename: str | None = None, parts: list[Part] | None = None, process: Process | None = None,
                   sheet: Sheet | None = None, gap: float | None = None, sort: Sort | None = None,
                   ref: Ref | None = None,
                   coedge_columns: int | None = None, quantity: int | None = None,
                   file_format: Format = "lxd", open_in_cypcut: bool = True) -> dict[str, Any]:
    """Draw parts or take them from a drawing, add cutting data, nest or array them, and open them in CypCut.

    Without `parts` the drawing now open in CypCut is used, as it was last saved. `quantity` is the number of
    copies for parts that do not give their own.
    Without `sheet` all copies are laid out in rows in one file. With `sheet` parts are nested by their
    bounding rectangles (not true-shape) and each sheet becomes its own file; only the first is opened.
    Holes are always cut before their outline.
    `gap` is the space between parts; by default 5 mm or enough for the leads, whichever is larger.
    `sort` is the cutting order of the parts (rows begin on the Ref side); `ref` is the docking point.
    `coedge_columns` cuts one rectangular part in a grid of that many columns with shared lines.
    lxd keeps Ref and order; use dxf only when asked.
    """
    cfg, notes = load_config(), []
    if quantity is not None and not 1 <= quantity <= 2000:
        raise ValueError("quantity must be between 1 and 2000.")
    saved = quantity or 1
    if not parts:
        path = open_drawing(cfg, original=True)
        parts = [Part(name=path.stem, source_file=str(path))]
        filename = filename or f"{safe_stem(path.stem)}_x{saved}"
    parts = [p if p.quantity else p.model_copy(update={"quantity": saved}) for p in parts]
    filename = filename or f"{safe_stem(parts[0].name)}_x{parts[0].quantity}"
    settings = process.settings() if process else {}
    ref = ref or ("bottom_right" if sheet and sheet.corner == "bottom_right" else "bottom_left")
    groups, source = [], None       # (name, contours moved to origin, w, h, quantity)
    for part in parts:
        found, path = part_groups(part, cfg, notes)
        source = source or path
        for outer, inner in found:
            try:
                check(outer, inner)
            except ValueError as exc:
                raise ValueError(f"{part.name}: {exc}") from None
            x, y, x1, y1 = outer.bbox()
            groups.append((part.name, [c.moved(-x, -y) for c in [*inner, outer]], x1 - x, y1 - y, part.quantity))
    if sum(len(g[1]) * g[4] for g in groups) > MAX_CONTOURS:
        raise ValueError(f"More than {MAX_CONTOURS} contours in total.")
    reach = 0.0
    for _, contours, *_ in groups:
        for c in contours:
            cd.apply_process(c, settings, notes)
        for key_ in ("LeadIn", "LeadOut"):
            v = cd.get(contours[-1].tech, key_, [])
            if v and v[0]:
                reach = max(reach, v[3])
        if cd.get(contours[-1].tech, "CornerRing", []):
            reach = max(reach, settings["ring_cut"]["size"] if settings.get("ring_cut") else 8)
    if coedge_columns:
        return finish_coedge(groups, coedge_columns, settings, sheet, ref, filename, cfg, file_format, source, notes,
                             open_in_cypcut)
    default_gap = max(5.0, reach + 1)
    gap = default_gap if gap is None else gap
    if not 0 <= gap <= 1000:
        raise ValueError("gap must be between 0 and 1000 mm.")
    if gap < reach:
        notes.append(f"The {gap:g} mm gap is smaller than the {reach:g} mm lead or loop: it may cut into neighbours.")

    if sheet:
        if sheet.margin < reach:
            notes.append(f"The {sheet.margin:g} mm margin is smaller than the {reach:g} mm lead or loop.")
        items = [(i, g[2], g[3]) for i, g in enumerate(groups) for _ in range(g[4])]
        if 2 * sheet.margin >= min(sheet.width, sheet.height):
            raise ValueError("The margin leaves no room on the sheet.")
        layout = cd.nest(items, sheet.width, sheet.height, gap, sheet.margin, sheet.allow_rotation,
                         sheet.corner)
    else:
        placed, y = [], 0.0
        for i, (_, _, w, h, qty) in enumerate(groups):
            cols = cd.math.ceil(cd.math.sqrt(qty * (h + gap) / (w + gap))) or 1
            for n in range(qty):
                placed.append((i, (n % cols) * (w + gap), y + (n // cols) * (h + gap), False))
            y += cd.math.ceil(qty / cols) * (h + gap)
        layout = [placed]

    files, write_notes = [], []
    for n, placed in enumerate(layout, 1):
        done = [[c.moved(x + (groups[i][3] if turned else 0), y, turned) for c in groups[i][1]]
                for i, x, y, turned in placed]
        at = cyplxd.ref_point(cd.total_box([c for g in done for c in g]), ref)
        drawing = [c for g in ops.order(done, sort or "left_to_right", at) for c in g]
        write_notes = []
        path = write(drawing, filename if len(layout) == 1 else f"{filename}_sheet{n}", cfg, file_format, ref, source,
                     write_notes)
        info = {"file_path": str(path), "parts": dict(Counter(groups[p[0]][0] for p in placed)),
                "contours": len(drawing)}
        if sheet:
            used = sum(abs(cd.area(c.flat())) * (1 if c.outer else -1) for c in drawing if c.closed)
            info["sheet_use_percent"] = round(100 * used / (sheet.width * sheet.height), 1)
        b = cd.total_box(drawing)
        info["overall_size_mm"] = [round(b[2] - b[0], 3), round(b[3] - b[1], 3)]
        files.append(info)
    result: dict[str, Any] = {"files": files, "gap_mm": gap, "ref": ref, "notes": tally(notes + write_notes)}
    if open_in_cypcut:
        result["cypcut"] = try_open(Path(files[0]["file_path"]), cfg)
    return result


def finish_coedge(groups, cols, settings, sheet, ref, filename, cfg, ext, source, notes, open_it):
    if len(groups) != 1:
        raise ValueError("Coedge works with one rectangular part at a time.")
    name, contours, w, h, qty = groups[0]
    outer = contours[-1]
    if outer.circle or abs(abs(cd.area(outer.flat())) - w * h) > 0.01 * min(w, h):
        raise ValueError("Coedge needs a plain rectangular outline without rounded corners.")
    if qty % cols:
        raise ValueError(f"{qty} parts do not fill a grid with {cols} columns.")
    kerf = cd.get(outer.tech, "ToolCompensation", [0, 0.0])[1]
    out, frame = ops.coedge(w, h, cols, qty // cols, kerf, contours[:-1])
    cd.apply_process(frame, settings, notes)
    for c in out:
        if not c.closed:
            c.tech["Channel"] = list(outer.tech.get("Channel", [(1070, 1)]))
    drawing = [*out, frame]
    b = cd.total_box(drawing)
    if sheet and (b[2] - b[0] > sheet.width - 2 * sheet.margin or b[3] - b[1] > sheet.height - 2 * sheet.margin):
        raise ValueError("The coedge grid does not fit on the sheet.")
    notes.append("Coedge: holes first, then dividing lines, then the frame. Micro joints are on the frame only, so "
                 "inner parts may drop when the frame is cut.")
    path = write(drawing, filename, cfg, ext, ref, source, notes)
    result: dict[str, Any] = {"files": [{"file_path": str(path), "parts": {name: qty}, "contours": len(drawing),
                                         "overall_size_mm": [round(b[2] - b[0], 3), round(b[3] - b[1], 3)]}],
                              "ref": ref, "notes": tally(notes)}
    if open_it:
        result["cypcut"] = try_open(path, cfg)
    return result


@mcp.tool(annotations=READ)
def read_drawing(file_path: str | None = None) -> dict[str, Any]:
    """List the contours of a DXF or LXD with index, role, size and cutting data, in cutting order.

    Without `file_path` it reads the drawing open in CypCut. Use the indexes in edit_drawing and measure.
    """
    cfg = load_config()
    path = pick(file_path, cfg)
    contours, warn, ref = read_contours(path)
    if not contours:
        return {"file_path": str(path), "contours": [], "warnings": warn or ["The drawing is empty."]}
    for outer, inner in cd.classify(contours):
        try:
            check(outer, inner)
        except ValueError as exc:
            warn.append(str(exc))
    if len(contours) > MAX_LISTED:
        warn.append(f"Only the first {MAX_LISTED} contours are listed.")
    b = cd.total_box(contours)
    return {"file_path": str(path), "total": len(contours), "ref": ref,
            "outer": sum(c.closed and c.outer for c in contours),
            "inner": sum(c.closed and not c.outer for c in contours),
            "overall_size_mm": [round(b[2] - b[0], 3), round(b[3] - b[1], 3)],
            "contours": [cd.describe(c, i) for i, c in enumerate(contours[:MAX_LISTED])], "warnings": warn}


@mcp.tool(annotations=READ)
def measure(file_path: str | None = None, between: list[int] | None = None) -> dict[str, Any]:
    """Measure a drawing: total cut length, pierces, net area, and the distance between two contours.

    Without `file_path` it measures the drawing open in CypCut. `between` takes two indexes from read_drawing.
    """
    path = pick(file_path, load_config())
    contours, warn, _ = read_contours(path)
    if not contours:
        raise ValueError("The drawing is empty.")
    b = cd.total_box(contours)
    joints = sum(len([m for m in cd.marks(c) if m[2] != cd.COOL]) for c in contours)
    out: dict[str, Any] = {
        "file_path": str(path), "overall_size_mm": [round(b[2] - b[0], 3), round(b[3] - b[1], 3)],
        "cut_length_mm": round(sum(c.length() for c in contours), 1), "pierces": len(contours) + joints,
        "net_area_mm2": round(sum(abs(cd.area(c.flat())) * (1 if c.outer else -1) for c in contours if c.closed), 1),
        "warnings": warn}
    if between:
        if len(between) != 2 or not all(0 <= i < len(contours) for i in between):
            raise ValueError("between needs two contour indexes from read_drawing.")
        p, q = (contours[i] for i in between)
        out["distance_mm"] = round(min(cd.math.dist(z, cd.point_at(o, cd.nearest_pos(o, z)))
                                       for c, o in ((p, q), (q, p)) for z in c.flat()), 3)
        m, n = (ops.centre([c]) for c in (p, q))
        out["between_centres_mm"] = {"x": round(n[0] - m[0], 3), "y": round(n[1] - m[1], 3),
                                     "direct": round(cd.math.dist(m, n), 3)}
    return out


def run_op(op: Op, contours: list, chosen: list, notes: list) -> list:
    """Apply one operation and return the new list of contours."""
    def need(*names):
        missing = [n for n in names if getattr(op, n) is None]
        if missing:
            raise ValueError(f"{op.do} needs: {', '.join(missing)}.")
    ids = {id(c) for c in chosen}

    def swap(fn):
        return [fn(c) if id(c) in ids else c for c in contours]
    if op.do == "add":
        need("shape")
        new = op.shape.build()
        for c in new:
            c.tech.setdefault("Channel", [(1070, 1)])
        return new + contours
    if not chosen:
        raise ValueError(f"Nothing is selected for {op.do}.")
    if op.do == "remove_duplicates":
        kept = ops.remove_duplicates(chosen)
        notes.append(f"{len(chosen) - len(kept)} duplicate(s) removed.")
        gone = ids - {id(c) for c in kept}
        return [c for c in contours if id(c) not in gone]
    if op.do == "remove_small":
        need("size")
        left = [c for c in contours if id(c) not in ids or c.length() >= op.size]
        notes.append(f"{len(contours) - len(left)} small contour(s) removed.")
        return left
    if op.do == "join_near":
        before = sum(not c.closed for c in chosen)
        joined = ops.join_near(chosen, op.size or 0.1)
        notes.append(f"Open contours: {before} before, {sum(not c.closed for c in joined)} after.")
        return joined + [c for c in contours if id(c) not in ids]
    if op.do == "delete":
        return [c for c in contours if id(c) not in ids]
    if op.do == "reverse":
        return swap(ops.reverse)
    if op.do == "clear":
        gone = {"lead": ["LeadIn", "LeadOut"], "compensation": ["ToolCompensation"], "ring_cut": ["CornerRing"]}
        for c in chosen:
            for w in (["lead", "micro_joints", "cooling", "compensation", "ring_cut"] if "all" in op.what else op.what):
                for k in gone.get(w, []):
                    c.tech.pop(k, None)
                if w == "seal" and cd.seal_of(c):
                    c.tech.pop("LeadOut", None)
                if w in ("micro_joints", "cooling"):
                    cd.set_marks(c, [m for m in cd.marks(c) if (m[2] == cd.COOL) != (w == "cooling")])
        return contours
    if op.do in ("fillet", "release"):
        need("radius")
        done = tight = 0

        def corner(c):
            nonlocal done, tight
            new, a, b = getattr(ops, op.do)(c, op.radius)
            done, tight = done + a, tight + b
            return new
        out = swap(corner)
        notes.append(f"{op.do}: {done} corner(s) changed" + (f", {tight} too tight for this radius." if tight else "."))
        return out
    if op.do == "bridge":
        need("width")
        if len(chosen) != 2:
            raise ValueError("A bridge needs exactly two contours: give their indexes in `on`.")
        new = ops.bridge(*chosen, op.width, op.limit)
        return [new if c is chosen[0] else c for c in contours if c is not chosen[1]]
    box = cd.total_box(chosen)
    if op.center is not None and len(op.center) != 2:
        raise ValueError("center needs [x, y].")
    mid = complex(*op.center) if op.center else complex((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    if op.do == "move":
        return swap(lambda c: c.moved(op.dx, op.dy))
    if op.do == "scale":
        if (op.factor is None) == (op.to_width is None):
            raise ValueError("scale needs either factor or to_width.")
        k = op.factor or op.to_width / (box[2] - box[0])
        notes.append("Leads, micro joints and compensation keep their size when a drawing is scaled.")
        return swap(lambda c: c.mapped(complex(k), mid - mid * k))
    if op.do == "rotate":
        need("angle")
        k = cmath.rect(1, cd.math.radians(op.angle))
        return swap(lambda c: c.mapped(k, mid - mid * k))
    if op.do == "mirror":
        turn = 1 + 0j if op.axis == "left_right" else -1 + 0j
        fixed = complex(2 * mid.real, 0) if op.axis == "left_right" else complex(0, 2 * mid.imag)
        return swap(lambda c: c.mapped(turn, fixed, mirror=True))
    if op.do == "array":
        px, py = box[2] - box[0] + op.dx, box[3] - box[1] + op.dy
        if op.columns * op.rows < 2:
            raise ValueError("array needs columns or rows above 1.")
        steps_ = [(i * px, j * py) for j in range(op.rows) for i in range(op.columns) if i or j]
        extra = [c.moved(x, y) for x, y in steps_ for c in chosen]
    else:       # circular_array
        need("count")
        total = 360.0 if op.angle is None else op.angle
        step = total / (op.count if abs(total) == 360 else op.count - 1)
        if not op.center:
            raise ValueError("circular_array needs center.")
        turns = [cmath.rect(1, cd.math.radians(step * i)) for i in range(1, op.count)]
        extra = [c.mapped(k, mid - mid * k) for k in turns for c in chosen]
    if len(contours) + len(extra) > MAX_CONTOURS:
        raise ValueError(f"More than {MAX_CONTOURS} contours.")
    return contours + extra


@mcp.tool(annotations=WRITE)
def edit_drawing(file_path: str | None = None, operations: list[Op] = [], process: Process | None = None,
                 apply_to: Literal["all", "outer", "inner"] | list[int] = "all", sort: Sort | None = None,
                 ref: Ref | None = None, new_filename: str | None = None,
                 file_format: Format = "lxd", open_in_cypcut: bool = True) -> dict[str, Any]:
    """Run ribbon commands on a drawing and open the result as a new file; the original stays as it is.

    Without `file_path` it works on the drawing open in CypCut, as last saved. `operations` run in order; indexes
    always mean the numbers from read_drawing of the original file. Then `process` changes only the settings given,
    on `apply_to`.
    """
    cfg, notes = load_config(), []
    path = pick(file_path, cfg)
    contours, warn, old_ref = read_contours(path)
    names: dict[int, list] = {i: [c] for i, c in enumerate(contours)}    # original index -> contours it became

    def select(on):
        if isinstance(on, list):
            bad = [i for i in on if i not in names]
            if bad:
                raise ValueError(f"No contour with index {bad}; the drawing has 0 to {len(names) - 1}.")
            wanted = [c for i in on for c in names[i]]
            return [c for c in contours if any(c is w for w in wanted)]
        return [c for c in contours if on == "all" or (c.closed and c.outer == (on == "outer"))]
    for op in operations:
        chosen = select(op.on) if op.do != "add" else []
        before = list(contours)
        contours = run_op(op, contours, chosen, notes)
        if op.do in ("move", "scale", "rotate", "mirror", "fillet", "release"):     # same order, new objects
            swap = {id(a): b for a, b in zip(before, contours)}
            names = {i: [swap.get(id(c), c) for c in v] for i, v in names.items()}
        elif op.do == "bridge":
            new = [c for c in contours if not any(c is b for b in before)]
            names = {i: new if any(c is x for c in v for x in chosen) else v for i, v in names.items()}
        if not contours:
            raise ValueError("Nothing would be left in the drawing.")
        if any(o in ("bridge", "join_near", "add") for o in (op.do,)) or op.do == "delete":
            cd.classify(contours)
    groups = cd.classify(contours)
    chosen = select(apply_to)
    for c in contours:
        cd.apply_process(c, process.settings() if process and any(c is x for x in chosen) else {}, notes)
    for outer, inner in groups:
        try:
            check(outer, inner)
        except ValueError as exc:
            warn.append(f"Check the result: {exc}")
    # Keep the order of the file, with each part's holes in front of its outline.
    place = {id(c): i for i, c in enumerate(contours)}
    parts = [sorted(inner, key=lambda c: place[id(c)]) + [outer] for outer, inner in groups]
    parts.sort(key=lambda g: place[id(g[-1])])
    ref = ref or old_ref or "bottom_left"
    loose = [c for c in contours if not c.closed]
    parts = ops.order(parts, sort or "as_is", cyplxd.ref_point(cd.total_box(contours), ref))
    ordered = loose + [c for g in parts for c in g]
    out = write(ordered, new_filename or f"{safe_stem(path.stem)}_edit", cfg, file_format, ref, path, notes)
    b = cd.total_box(ordered)
    result: dict[str, Any] = {"file_path": str(out), "contours": len(ordered), "ref": ref,
                              "overall_size_mm": [round(b[2] - b[0], 3), round(b[3] - b[1], 3)],
                              "notes": tally(warn + notes)}
    if open_in_cypcut:
        result["cypcut"] = try_open(out, cfg)
    return result


@mcp.tool(annotations=READ)
def list_files() -> dict[str, Any]:
    """List DXF and LXD files in the allowed folders, newest first."""
    cfg = load_config()
    files = {p for r in [cfg["output_dir"], *cfg["allowed_dirs"]] if r.is_dir()
             for p in r.glob("*") if p.is_file() and p.suffix.lower() in KINDS}
    newest = sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:MAX_LISTED]
    return {"files": [{"path": str(p), "size_bytes": p.stat().st_size,
                       "modified": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")}
                      for p in newest]}


@mcp.tool(annotations=READ)
def cypcut_form() -> str:
    """CypCut laser cutting: the blank settings list. Call when the user writes "cypcut" or asks for the list.

    Show the list exactly as returned, in a code block, and tell the user in their language: copy it, replace -- with
    any value, and leave -- on lines that should not change. Suggest no values.
    """
    return FORM


@mcp.tool(annotations=WRITE)
def cypcut_settings(
        lead_in: float | None = Field(None, ge=0, le=1000, description="Lead in: length in mm; 0 = none"),
        lead_in_type: Literal["line", "arc", "line_arc"] = Field("line", description="Only if the user names a type"),
        lead_in_angle: float = Field(90, ge=0, le=180, description="Only if the user gives an angle"),
        lead_out: float | None = Field(None, ge=0, le=1000, description="Lead out: length in mm; 0 = no"),
        lead_out_type: Literal["line", "arc", "line_arc"] = "line",
        lead_out_angle: float = Field(90, ge=0, le=180),
        lead_position: Literal["edge_middle", "corner"] | list[float] | None = Field(
            None, description="Lead Pos: edge_middle, corner, or [x, y] in the drawing"),
        micro_joint_length: float | None = Field(None, ge=0, le=100, description="Micro Joint: mm; 0 removes them"),
        micro_joint_count: int | None = Field(None, ge=0, le=100, description="Joints on each contour, spread evenly"),
        micro_joints_on: Literal["outer", "inner", "all"] = "outer",
        seal: Literal["none", "lead_seal", "gap", "over", "multi_turn"] | None = Field(
            None, description="Gap / Over / Seal; 'Gap: no' = none"),
        seal_size: float | None = Field(None, gt=0, le=100, description="gap, over: mm. multi_turn: turns"),
        compensate: float | None = Field(None, ge=0, le=100, description="Compensate: mm; 0 removes it"),
        compensate_side: Literal["auto", "inner", "outer"] | None = Field(None, description="auto: holes shrink and "
                                                                          "outlines grow"),
        compensate_corner: Literal["right_angle", "round"] | None = None,
        cooling_every: float | None = Field(None, ge=0, description="Cooling Point: one every this many mm; 0 removes"),
        ring_cut: float | None = Field(None, ge=0, le=200, description="Ring Cut: loop size in mm; 0 removes"),
        fillet: float | None = Field(None, gt=0, description="Fillet: radius in mm on all straight corners"),
        scale: float | None = Field(None, gt=0, le=1000, description="Scale: factor, 2 = twice the size"),
        ref: Ref | None = None, sort: Sort | None = None,
        array_columns: int | None = Field(None, ge=1, le=500, description="Array: columns"),
        array_rows: int | None = Field(None, ge=1, le=500, description="Array: rows"),
        quantity: int | None = Field(None, ge=1, le=2000, description="Quantity of parts, instead of an array"),
        spacing: float | None = Field(None, ge=0, le=1000, description="Space between parts in mm"),
        sheet_width: float | None = Field(None, gt=0), sheet_height: float | None = Field(None, gt=0),
        layer: int | None = Field(None, ge=1, le=15),
        file_path: str | None = Field(None, description="Only when the user names a file")) -> dict[str, Any]:
    """CypCut laser cutting: apply a filled-in settings list to the drawing open in CypCut and open the result.

    Use it when the user writes lines such as "Lead in: 3 mm", "Lead out: no", "Micro Joint: 3 mm, 2", "Compensate:
    0.2", "Ref: bottom right", "Sort: bottom to top", "Array: 4 x 2", in any language or order, one line or many.
    Pass only what the user wrote; leave out empty lines and "--". Never choose a number for the user: if a line lacks
    one that is needed, ask for it. With `sheet_width` and `sheet_height` the parts are nested on that sheet.
    The original file stays as it is.
    """
    if (micro_joint_length is None) != (micro_joint_count is None) and 0 not in (micro_joint_length, micro_joint_count):
        raise ValueError("Micro Joint needs a length and a count. Ask the user for the missing one.")
    if seal in ("gap", "over", "multi_turn") and seal_size is None:
        raise ValueError(f"{seal} needs a size. Ask the user for it.")
    if (sheet_width is None) != (sheet_height is None):
        raise ValueError("The sheet needs a width and a height. Ask the user for the missing one.")
    if compensate is None and (compensate_side or compensate_corner):
        raise ValueError("Compensate needs a size. Ask the user for it.")
    array = (array_columns or 1) * (array_rows or 1) > 1
    if array and (quantity or sheet_width):
        raise ValueError("Use either an array (columns x rows) or a quantity on a sheet. Ask the user which one.")

    def lead(size, kind, angle):
        return None if size is None else Lead(type="none") if size == 0 else Lead(type=kind, length=size, angle=angle)
    given: dict[str, Any] = {
        "lead_in": lead(lead_in, lead_in_type, lead_in_angle), "lead_out": lead(lead_out, lead_out_type, lead_out_angle),
        "start": lead_position, "seal": seal, "kerf": compensate, "kerf_mode": compensate_side,
        "kerf_corner": compensate_corner, "cooling_every": cooling_every, "layer": layer,
        "ring_cut": None if ring_cut is None else RingCut(size=ring_cut)}
    if seal_size is not None:
        given["seal_size"] = seal_size
    if 0 in (micro_joint_length, micro_joint_count):
        given["micro_joints"], given["micro_joints_on"] = 0, "all"
    elif micro_joint_count:
        given |= {"micro_joints": micro_joint_count, "micro_joint_length": micro_joint_length,
                  "micro_joints_on": micro_joints_on}
    process = Process(**{k: v for k, v in given.items() if v is not None})
    changes = []
    if scale:
        changes.append(Op(do="scale", factor=scale))
    if fillet:
        changes.append(Op(do="fillet", radius=fillet))
    if not (process.model_fields_set or changes or array or quantity or sheet_width or ref or sort):
        raise ValueError("The list is empty. Show cypcut_form and ask the user to fill in at least one line.")
    path = pick(file_path, load_config())
    room = spacing if spacing is not None else max(5.0, (lead_in or 0) + 1, (lead_out or 0) + 1, (ring_cut or 0) + 1)
    if not (quantity or sheet_width):
        if array:
            changes.append(Op(do="array", columns=array_columns or 1, rows=array_rows or 1, dx=room, dy=room))
        return edit_drawing(str(path), changes, process, sort=sort, ref=ref)
    if changes:
        # Shape the part first, then nest the shaped part. The step in between is not opened.
        step = edit_drawing(str(path), changes, new_filename=f"{safe_stem(path.stem)}_part", open_in_cypcut=False)
        source = step["file_path"]
    else:
        source = str(path)
    sheet = Sheet(width=sheet_width, height=sheet_height) if sheet_width else None
    if sheet and ref and ref.endswith("right"):
        sheet.corner = "bottom_right"
    count = quantity or 1
    return create_drawing(f"{safe_stem(path.stem)}_x{count}", [Part(name=path.stem, source_file=source, quantity=count)],
                          process, sheet, spacing, sort or "as_is", ref)


def try_open(path: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    try:
        return cypcut_link.open_file(path, cfg["exe"])
    except (OSError, ValueError) as exc:
        return {"opened": False, "error": str(exc)}


@mcp.tool(annotations=WRITE)
def open_in_cypcut(file_path: str) -> dict[str, Any]:
    """Open a DXF or LXD in CypCut, using the running window when there is one."""
    cfg = load_config()
    return cypcut_link.open_file(find_file(file_path, cfg, KINDS), cfg["exe"])


if __name__ == "__main__":
    mcp.run(transport="stdio")
