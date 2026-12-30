"""CypCut bridge v2: draw, add lead/micro joint/kerf data, nest, and open the result in CypCut.

It never starts the machine, frames, jogs, fires the laser or clicks in CypCut.
"""
from __future__ import annotations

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

# stdout carries the MCP protocol, so all logging goes to stderr.
logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="%(levelname)s %(message)s")

BASE_DIR = Path(__file__).resolve().parent
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10))}
MAX_CONTOURS = 5000
MAX_LISTED = 60

mcp = FastMCP("cypcut-bridge", instructions=(
    "Prepares laser-cutting drawings for CypCut. All sizes are millimetres; convert cm first. "
    "Files are never overwritten: a number is added to the name and the result gives the real path. "
    "Every change opens as a new file in CypCut, so edits the user made by hand are seen only after "
    "they save them. When the user names saved settings (for example 'إعدادات 1' or 'settings 1'), pass that "
    "name as `preset`; list_presets shows them. If the user "
    "writes only the name of saved settings, call create_drawing with just `preset`: it uses the drawing that is "
    "open in CypCut and the saved quantity. Do not ask for a file or quantity first. Machine actions (Start, Frame, Laser, Jog) and cutting parameters are not available."))


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Shape(Strict):
    """One closed contour. Give only the fields its type needs."""
    type: Literal["rect", "circle", "slot", "polygon"]
    x: float | None = Field(None, description="Centre X. Omit x and y for a part outline: a rect then "
                            "starts at 0,0 and a circle or slot is centred on 0,0")
    y: float | None = Field(None, description="Centre Y")
    width: float | None = Field(None, gt=0, description="rect: size along X. slot: slot width")
    height: float | None = Field(None, gt=0, description="rect: size along Y")
    corner_radius: float = Field(0, ge=0, description="rect only")
    diameter: float | None = Field(None, gt=0, description="circle only")
    length: float | None = Field(None, gt=0, description="slot: overall length")
    angle: float = Field(0, description="slot: rotation in degrees")
    points: list[list[float]] | None = Field(None, description="polygon: [x, y] or [x, y, bulge] in order, "
                                             "not repeating the first. bulge = tan(arc angle / 4) for an arc "
                                             "to the next point, positive = counter-clockwise")

    def build(self) -> cd.Contour:
        def need(*names):
            missing = [n for n in names if getattr(self, n) is None]
            if missing:
                raise ValueError(f"A {self.type} needs: {', '.join(missing)}.")
        if (self.x is None) != (self.y is None):
            raise ValueError("Give both x and y, or neither.")
        x, y = self.x or 0.0, self.y or 0.0
        if self.type == "circle":
            need("diameter")
            return cd.Contour(circle=(x, y, self.diameter / 2))
        if self.type == "rect":
            need("width", "height")
            if self.corner_radius > min(self.width, self.height) / 2 + 1e-9:
                raise ValueError("corner_radius is larger than half of the shorter side.")
            return cd.rect(self.width, self.height, self.corner_radius, self.x, self.y)
        if self.type == "slot":
            need("length", "width")
            if self.length <= self.width:
                raise ValueError("A slot must be longer than it is wide.")
            return cd.slot(x, y, self.length, self.width, self.angle)
        need("points")
        if len(self.points) < 2 or any(len(p) not in (2, 3) for p in self.points):
            raise ValueError("A polygon needs a list of [x, y] or [x, y, bulge] points.")
        c = cd.polygon(self.points)
        if any(cd.math.dist(a, b) < 1e-6 for a, b, _ in c.segs()):
            raise ValueError("Two neighbouring polygon points are the same.")
        return cd.as_circle(c)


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
    source_dxf: str | None = Field(None, description="Use the parts of this DXF instead of outline/cutouts; "
                                   "their lead, kerf and micro-joint data is kept")
    quantity: int | None = Field(None, ge=1, le=2000, description="Default: the quantity of the preset, or 1")


class Lead(Strict):
    type: Literal["none", "line", "arc", "line_arc"] = "line"
    length: float = Field(4, gt=0, le=100)
    angle: float = Field(90, ge=0, le=180, description="Degrees")
    radius: float = Field(1, ge=0, le=100)


class Process(Strict):
    """Only the fields you give are applied. Leads go outside outer contours and inside holes."""
    lead_in: Lead | None = None
    lead_out: Lead | None = None
    kerf: float | None = Field(None, ge=0, le=5, description="Compensation size as typed in CypCut "
                               "(outer grows, holes shrink); 0 removes it")
    micro_joints: int | None = Field(None, ge=0, le=100, description="Joints per contour; 0 removes them")
    micro_joint_length: float = Field(0.5, gt=0, le=20)
    micro_joints_on: Literal["outer", "inner", "all"] = "outer"
    cooling_every: float | None = Field(None, ge=0, le=100_000, description="Add a cooling point every this many "
                                        "mm of cut on each contour longer than that; 0 removes them")
    start: Literal["edge_middle", "corner"] | None = Field(None, description="Where cutting begins")

    def settings(self) -> dict[str, Any]:
        def lead(v):
            return v and {"type": v.type, "length": v.length, "angle": v.angle, "radius": v.radius}
        return {"lead_in": lead(self.lead_in), "lead_out": lead(self.lead_out), "kerf": self.kerf,
                "micro_count": self.micro_joints, "micro_size": self.micro_joint_length,
                "micro_on": self.micro_joints_on, "start": self.start, "cooling": self.cooling_every}


class Sheet(Strict):
    width: float = Field(gt=0, le=100_000)
    height: float = Field(gt=0, le=100_000)
    margin: float = Field(10, ge=0, description="Empty border around the sheet")
    allow_rotation: bool = Field(True, description="Allow turning parts by 90 degrees")
    corner: Literal["bottom_left", "bottom_right"] = Field("bottom_left", description="Corner to nest from")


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


def new_file(name: str, cfg: dict[str, Any]) -> Path:
    stem = name[:-4] if name.lower().endswith(".dxf") else name
    if (not re.fullmatch(r"[\w\- .()]{1,100}", stem) or stem != stem.strip(" .")
            or stem.split(".")[0].upper() in RESERVED):
        raise ValueError("Use a plain file name (letters, digits, space, _ - . ()), no folders.")
    cfg["output_dir"].mkdir(parents=True, exist_ok=True)
    for i in range(1, 1000):
        p = cfg["output_dir"] / (f"{stem}.dxf" if i == 1 else f"{stem}_{i}.dxf")
        if not p.exists():
            return p
    raise ValueError("Too many files with this name.")


def read_contours(path: Path):
    try:
        contours, warn = cd.load(path)
    except (OSError, UnicodeError, ezdxf.DXFError) as exc:
        raise ValueError(f"Cannot read {path.name}: {exc}") from exc
    if len(contours) > MAX_CONTOURS:
        raise ValueError(f"More than {MAX_CONTOURS} contours.")
    return contours, warn


# ---------------------------------------------------------------- saved settings

def key(name: str) -> str:
    """Compare names ignoring spaces, letter case, Arabic digits and hamza/taa spelling."""
    text = name.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩أإآىة", "0123456789ااايه"))
    text = re.sub(r"[\s_\-ـ\u064b-\u0652]+", "", text).lower()
    return re.sub(r"^(الاعدادات|اعدادات|اعداد|settings|setting|preset)", "", text)


def user_presets(cfg: dict[str, Any]) -> Path:
    return cfg["output_dir"] / "presets.json"


def all_presets(cfg: dict[str, Any]) -> dict[str, Any]:
    """Built-in settings first; the user's own file wins when a name is in both."""
    out: dict[str, Any] = {}
    for path in (BASE_DIR / "presets.json", user_presets(cfg)):
        if path.is_file():
            try:
                extra = json.loads(path.read_text(encoding="utf-8-sig"))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path} is not valid JSON: {exc}") from exc
            for name, value in extra.items():
                for old in [n for n in out if key(n) == key(name)]:
                    del out[old]
                out[name] = value
    return out


def use_preset(name: str | None, cfg, process, sheet=None, sort=None, gap=None):
    """Return (process, sheet, sort, gap); values given in the call replace those in the preset."""
    if name:
        presets = all_presets(cfg)
        found = next((v for n, v in presets.items() if key(n) == key(name)), None)
        if found is None:
            raise ValueError(f"No saved settings called {name!r}. Saved: {', '.join(presets) or 'none'}.")
        given = process.model_dump(exclude_unset=True) if process else {}
        process = Process(**{**found.get("process", {}), **given})
        if found.get("sheet"):
            sheet = Sheet(**{**found["sheet"], **(sheet.model_dump(exclude_unset=True) if sheet else {})})
        sort = sort or found.get("sort")
        gap = found.get("gap") if gap is None else gap
    return process, sheet, sort or "left_to_right", gap


def saved_quantity(name: str | None, cfg) -> int:
    return next((v.get("quantity") or 1 for n, v in all_presets(cfg).items() if name and key(n) == key(name)), 1)


def open_drawing(cfg: dict[str, Any]) -> Path:
    """The original drawing that the user has open in CypCut."""
    name = cypcut_link.current_file()
    if not name:
        raise ValueError("Could not tell which drawing is open in CypCut. Ask the user to open it there, "
                         "or to name the DXF file.")
    if Path(name).suffix.lower() != ".dxf":
        raise ValueError(f"{name} is not a DXF file. Ask the user to save it as DXF from CypCut and open that.")
    try:
        path = find_file(name, cfg)
    except ValueError as exc:
        raise ValueError(f"The open drawing is {name}. {exc}. Ask the user to put it in the drawings folder.") from None
    if path.is_relative_to(cfg["output_dir"]):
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


@mcp.tool(annotations=WRITE)
def create_drawing(filename: str | None = None, parts: list[Part] | None = None, process: Process | None = None,
                   sheet: Sheet | None = None, gap: float | None = None,
                   sort: Literal["left_to_right", "bottom_to_top"] | None = None,
                   preset: str | None = None, use_sheet: bool = True, open_in_cypcut: bool = True) -> dict[str, Any]:
    """Draw parts, add lead/kerf/micro-joint data, optionally nest them, and open them in CypCut.

    Without `sheet` all copies are laid out in rows in one file. With `sheet` parts are nested by their
    bounding rectangles (not true-shape) and each sheet becomes its own file; only the first is opened.
    Holes are written before their outline, so they are cut first. `gap` is the space between parts;
    by default 5 mm or enough for the leads, whichever is larger. `sort` is the cutting order of the parts;
    within a row, bottom_to_top starts from the sheet corner that parts are nested from.
    `preset` loads saved settings by name; anything else given here replaces that part of the preset.
    Without `parts` the drawing now open in CypCut is used, as it was last saved.
    Set `use_sheet` to false to ignore the sheet of a preset.
    """
    cfg, notes = load_config(), []
    process, sheet, sort, gap = use_preset(preset, cfg, process, sheet, sort, gap)
    if not use_sheet:
        sheet = None
    saved = saved_quantity(preset, cfg)
    if not parts:
        path = open_drawing(cfg)
        parts = [Part(name=path.stem, source_dxf=str(path))]
        filename = filename or f"{path.stem}_x{saved}"
    parts = [p if p.quantity else p.model_copy(update={"quantity": saved}) for p in parts]
    filename = filename or f"{parts[0].name}_x{parts[0].quantity}"
    settings = process.settings() if process else {}
    groups = []       # (name, contours moved to origin, w, h, quantity)
    for part in parts:
        if part.source_dxf:
            if part.outline or part.cutouts or part.bolt_circles:
                raise ValueError(f"{part.name}: use either source_dxf or shapes, not both.")
            contours, warn = read_contours(find_file(part.source_dxf, cfg))
            notes += warn
            if any(not c.closed for c in contours):
                raise ValueError(f"{part.source_dxf} has open contours; fix them first.")
            found = cd.classify(contours)
        else:
            if not part.outline:
                raise ValueError(f"{part.name}: give an outline or a source_dxf.")
            outer = part.outline.build()
            inner = [s.build() for s in part.cutouts]
            for b in part.bolt_circles:
                inner += b.build()
            for c in inner:
                c.outer = False
            found = [(outer, inner)]
        for outer, inner in found:
            try:
                cd.check_part(outer, inner)
            except ValueError as exc:
                raise ValueError(f"{part.name}: {exc}") from None
            x, y, x1, y1 = outer.bbox()
            groups.append((part.name, [c.moved(-x, -y) for c in [*inner, outer]], x1 - x, y1 - y, part.quantity))
    if not groups:
        raise ValueError("No parts were given.")
    if sum(len(g[1]) * g[4] for g in groups) > MAX_CONTOURS:
        raise ValueError(f"More than {MAX_CONTOURS} contours in total.")
    reach = 0.0
    for _, contours, *_ in groups:
        for c in contours:
            cd.apply_process(c, settings, notes)
        for key in ("LeadIn", "LeadOut"):
            v = cd.get(contours[-1].tech, key, [])
            if v and v[0]:
                reach = max(reach, v[3])
    default_gap = max(5.0, reach + 1)
    gap = default_gap if gap is None else gap
    if not 0 <= gap <= 1000:
        raise ValueError("gap must be between 0 and 1000 mm.")
    if gap < reach:
        notes.append(f"The {gap:g} mm gap is smaller than the {reach:g} mm lead: leads may cut into neighbours.")

    if sheet:
        if sheet.margin < reach:
            notes.append(f"The {sheet.margin:g} mm margin is smaller than the {reach:g} mm lead.")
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

    side = -1 if sheet and sheet.corner == "bottom_right" else 1

    def order(t):
        return (round(t[2], 3), side * t[1]) if sort == "bottom_to_top" else (round(t[1], 3), t[2])

    files = []
    for n, placed in enumerate(layout, 1):
        drawing = []
        for i, x, y, turned in sorted(placed, key=order):
            _, contours, w, h, _ = groups[i]
            drawing += [c.moved(x + (h if turned else 0), y, turned) for c in contours]
        stem = filename[:-4] if filename.lower().endswith(".dxf") else filename
        path = new_file(stem if len(layout) == 1 else f"{stem}_sheet{n}", cfg)
        cd.save(drawing, path)
        info = {"file_path": str(path), "parts": dict(Counter(groups[p[0]][0] for p in placed)),
                "contours": len(drawing)}
        if sheet:
            used = sum(abs(cd.area(c.flat())) * (1 if c.outer else -1) for c in drawing)
            info["sheet_use_percent"] = round(100 * used / (sheet.width * sheet.height), 1)
        else:
            b = cd.total_box(drawing)
            info["overall_size_mm"] = [round(b[2] - b[0], 3), round(b[3] - b[1], 3)]
        files.append(info)
    result: dict[str, Any] = {"files": files, "gap_mm": gap, "notes": tally(notes)}
    if open_in_cypcut:
        result["cypcut"] = try_open(Path(files[0]["file_path"]), cfg)
    return result


@mcp.tool(annotations=READ)
def read_drawing(file_path: str) -> dict[str, Any]:
    """List the contours of a DXF with index, role, size, lead, kerf and micro-joint data.

    Use the indexes in edit_drawing. Works on files made here and on DXF files saved from CypCut.
    """
    cfg = load_config()
    path = find_file(file_path, cfg)
    contours, warn = read_contours(path)
    if not contours:
        return {"file_path": str(path), "contours": [], "warnings": warn or ["The drawing is empty."]}
    for outer, inner in cd.classify(contours):
        try:
            cd.check_part(outer, inner)
        except ValueError as exc:
            warn.append(str(exc))
    if len(contours) > MAX_LISTED:
        warn.append(f"Only the first {MAX_LISTED} contours are listed.")
    b = cd.total_box(contours)
    return {"file_path": str(path), "total": len(contours),
            "outer": sum(c.closed and c.outer for c in contours),
            "inner": sum(c.closed and not c.outer for c in contours),
            "overall_size_mm": [round(b[2] - b[0], 3), round(b[3] - b[1], 3)],
            "contours": [cd.describe(c, i) for i, c in enumerate(contours[:MAX_LISTED])], "warnings": warn}


@mcp.tool(annotations=WRITE)
def edit_drawing(file_path: str, process: Process | None = None,
                 apply_to: Literal["all", "outer", "inner"] = "all", indexes: list[int] | None = None,
                 delete_indexes: list[int] = [], add_cutouts: list[Shape] = [],
                 new_filename: str | None = None, preset: str | None = None, open_in_cypcut: bool = True) -> dict[str, Any]:
    """Change an existing DXF and save it as a new file; the original stays as it is.

    `process` changes only the settings given, on `indexes` if given, otherwise on `apply_to`.
    `preset` loads the process of saved settings by name (its sheet is not used here).
    `add_cutouts` uses the drawing's own coordinates; the new holes also get `process`.
    """
    cfg, notes = load_config(), []
    process = use_preset(preset, cfg, process)[0]
    path = find_file(file_path, cfg)
    contours, warn = read_contours(path)
    bad = [i for i in [*(indexes or []), *delete_indexes] if not 0 <= i < len(contours)]
    if bad:
        raise ValueError(f"No contour with index {bad}; the drawing has 0 to {len(contours) - 1}.")
    chosen = [c for i, c in enumerate(contours)
              if (i in indexes if indexes is not None else apply_to == "all" or (apply_to == "outer") == c.outer)]
    removed = {id(contours[i]) for i in delete_indexes}
    contours = [c for c in contours if id(c) not in removed]
    added = [s.build() for s in add_cutouts]
    contours = added + contours
    if not contours:
        raise ValueError("Nothing would be left in the drawing.")
    groups = cd.classify(contours)
    if any(c.outer for c in added):
        raise ValueError("A new cut-out lies outside every part.")
    if added:
        for outer, inner in groups:
            if any(c is a for c in inner for a in added):
                cd.check_part(outer, inner)
    ids = {id(c) for c in [*chosen, *added]}
    for c in contours:
        if c.closed:
            settings = process.settings() if process and id(c) in ids else {}
            cd.apply_process(c, settings, notes)
    # Each part's holes stay in front of its outline.
    ordered = [c for outer, inner in groups for c in [*inner, outer]] + [c for c in contours if not c.closed]
    out = new_file(new_filename or path.stem, cfg)
    cd.save(ordered, out)
    result: dict[str, Any] = {"file_path": str(out), "contours": len(ordered), "changed": len(ids - removed),
                              "notes": tally(warn + notes)}
    if open_in_cypcut:
        result["cypcut"] = try_open(out, cfg)
    return result


@mcp.tool(annotations=READ)
def list_files() -> dict[str, Any]:
    """List DXF and LXD files in the allowed folders, newest first."""
    cfg = load_config()
    files = {p for r in [cfg["output_dir"], *cfg["allowed_dirs"]] if r.is_dir()
             for p in r.glob("*") if p.is_file() and p.suffix.lower() in (".dxf", ".lxd")}
    newest = sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:MAX_LISTED]
    return {"files": [{"path": str(p), "size_bytes": p.stat().st_size,
                       "modified": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")}
                      for p in newest]}


@mcp.tool(annotations=READ)
def list_presets() -> dict[str, Any]:
    """List the saved settings that can be used by name in create_drawing and edit_drawing."""
    return {"presets": all_presets(load_config())}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
def save_preset(name: str, process: Process, sheet: Sheet | None = None,
                sort: Literal["left_to_right", "bottom_to_top"] | None = None, gap: float | None = None,
                quantity: int | None = None, description: str = "", replace: bool = False) -> dict[str, Any]:
    """Save settings under a name so any chat can use them. Give the complete settings.

    An existing name is changed only when `replace` is true; ask the user before doing that.
    """
    cfg = load_config()
    if not name.strip() or not key(name) or len(name) > 60:
        raise ValueError("Give the settings a short name, for example 'إعدادات 2'.")
    if any(key(n) == key(name) for n in all_presets(cfg)) and not replace:
        raise ValueError(f"{name!r} already exists. Ask the user before replacing it.")
    path = user_presets(cfg)
    mine = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
    mine = {n: v for n, v in mine.items() if key(n) != key(name)}
    entry: dict[str, Any] = {"description": description, "process": process.model_dump(exclude_unset=True)}
    if sheet:
        entry["sheet"] = sheet.model_dump()
    if sort:
        entry["sort"] = sort
    if gap is not None:
        entry["gap"] = gap
    if quantity is not None:
        if not 1 <= quantity <= 2000:
            raise ValueError("quantity must be between 1 and 2000.")
        entry["quantity"] = quantity
    mine[name.strip()] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(mine, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)
    return {"saved": name.strip(), "file": str(path)}


def try_open(path: Path, cfg: dict[str, Any]) -> dict[str, Any]:
    try:
        return cypcut_link.open_file(path, cfg["exe"])
    except (OSError, ValueError) as exc:
        return {"opened": False, "error": str(exc)}


@mcp.tool(annotations=WRITE)
def open_in_cypcut(file_path: str) -> dict[str, Any]:
    """Open a DXF or LXD in CypCut, using the running window when there is one."""
    cfg = load_config()
    return cypcut_link.open_file(find_file(file_path, cfg, (".dxf", ".lxd")), cfg["exe"])


if __name__ == "__main__":
    mcp.run(transport="stdio")
