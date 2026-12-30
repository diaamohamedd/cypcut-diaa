"""Run after a CypCut update or any code change:  uv run --with pytest pytest

cypcut_sample.dxf was saved by CypCut 6.3.731. To check another version, save a similar
drawing from it over that file and run the tests again.
"""
import json, math, random
from pathlib import Path
import sys
import ezdxf, pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import cypcut_link, cypdxf as cd, cyplxd, cypops as ops, server as s

SAMPLE = Path(__file__).with_name("cypcut_sample.dxf")


@pytest.fixture(autouse=True)
def cfg(tmp_path, monkeypatch):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"output_dir": "out"}))
    monkeypatch.setenv("CYPCUT_MCP_CONFIG", str(p))
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "sample.dxf").write_bytes(SAMPLE.read_bytes())
    return tmp_path / "out"


def plate(**k):
    return s.Part(name="plate", outline=s.Shape(type="rect", width=200, height=100),
                  cutouts=[s.Shape(type="circle", x=x, y=50, diameter=10) for x in (150, 50)], **k)


LEADS = s.Process(lead_in=s.Lead(), lead_out=s.Lead(type="none", length=3, angle=30), kerf=0.1)


def tags(path, i):
    return [(t.code, t.value) for t in list(ezdxf.readfile(path).modelspace())[i].get_xdata("FS_CYPCUT")]


def test_same_data_as_cypcut():
    out = s.create_drawing("a", [plate()], LEADS, file_format="dxf", open_in_cypcut=False)["files"][0]["file_path"]
    for i in range(3):
        mine, theirs = tags(out, i), tags(SAMPLE, i)
        if i == 2:
            theirs = theirs[:next(k for k, t in enumerate(theirs) if t[1] == "MicroConnect")]
        assert [c for c, _ in mine] == [c for c, _ in theirs]
        for (_, a), (_, b) in zip(mine, theirs):
            assert a == b if isinstance(b, str) else a == pytest.approx(b)


def test_micro_joint_layout_matches_cypcut():
    out = s.create_drawing("a", [plate()], s.Process(micro_joints=3, micro_joint_length=3), file_format="dxf", open_in_cypcut=False)
    def block(p):
        t = tags(p, 2); return t[next(k for k, x in enumerate(t) if x[1] == "MicroConnect"):]
    assert [c for c, _ in block(out["files"][0]["file_path"])] == [c for c, _ in block(SAMPLE)]


def test_round_trip_keeps_everything(cfg):
    a, _ = cd.load(SAMPLE); cd.save(a, cfg / "copy.dxf"); b, _ = cd.load(cfg / "copy.dxf")
    assert [c.tech for c in a] == [c.tech for c in b] and len(a) == 27
    assert [c.bbox() for c in a] == [pytest.approx(c.bbox()) for c in b]


def test_edit_changes_only_what_was_asked():
    r = s.edit_drawing("sample.dxf", [], s.Process(kerf=0.2), "outer", open_in_cypcut=False)
    c = s.read_drawing(r["file_path"])["contours"]
    assert {(x["role"], x["kerf_mm"]) for x in c} == {("outer", 0.2), ("inner", 0.1)}
    assert all(len(x["micro_joints_mm"]) == 2 and x["cooling_points"] == 1 for x in c if x["role"] == "outer")
    r = s.edit_drawing(r["file_path"], [s.Op(do="delete", on=[0]), s.Op(do="add", shape=s.Shape(type="slot", x=100, y=50, length=30, width=8))], open_in_cypcut=False)
    assert s.read_drawing(r["file_path"])["total"] == 27


def test_nesting_has_no_overlap_and_right_counts():
    rnd = random.Random(1)
    for _ in range(30):
        items = [(i, rnd.uniform(20, 400), rnd.uniform(20, 300)) for i in range(60)]
        sheets = cd.nest(items, 1500, 1000, 6, 10)
        assert sorted(p[0] for sh in sheets for p in sh) == list(range(60))
        for sh in sheets:
            b = [(x, y, x + (items[i][2] if t else items[i][1]), y + (items[i][1] if t else items[i][2])) for i, x, y, t in sh]
            assert all(q[0] >= 9.99 and q[1] >= 9.99 and q[2] <= 1490.01 and q[3] <= 990.01 for q in b)
            for i, p in enumerate(b):
                for q in b[:i]:
                    assert p[0] >= q[2] + 5.99 or q[0] >= p[2] + 5.99 or p[1] >= q[3] + 5.99 or q[1] >= p[3] + 5.99


def test_nested_files_and_rotation():
    r = s.create_drawing("n", [plate(quantity=70)], LEADS, s.Sheet(width=1500, height=1000), open_in_cypcut=False)
    assert sum(f["parts"]["plate"] for f in r["files"]) == 70 and len(r["files"]) == 2
    d = s.read_drawing(r["files"][0]["file_path"])
    assert "Only the first 60 contours are listed." in d["warnings"] and d["inner"] == 2 * d["outer"]


def test_rotated_part_geometry():
    c = cd.rect(100, 40, 5).moved(40, 0, True)
    assert c.bbox() == pytest.approx((0, 0, 40, 100)) and abs(cd.area(c.flat())) == pytest.approx(4000 - 25 * (4 - math.pi), rel=1e-3)


def test_flange_slot_and_circle_micro_joints():
    p = s.Part(outline=s.Shape(type="circle", diameter=200), cutouts=[s.Shape(type="circle", diameter=80)],
               bolt_circles=[s.BoltCircle(count=8, pitch_diameter=150, hole_diameter=3)])
    r = s.create_drawing("f", [p], s.Process(lead_in=s.Lead(), kerf=.1, micro_joints=4), open_in_cypcut=False)
    d = s.read_drawing(r["files"][0]["file_path"])
    assert d["total"] == 10 and d["contours"][-1]["micro_joints_mm"] == [0.5] * 4 and d["overall_size_mm"] == [200, 200]
    assert any("shortened" in n and "8 times" in n for n in r["notes"])


def test_loose_lines_join(cfg):
    doc = ezdxf.new("R2010"); m = doc.modelspace(); doc.units = 4
    m.add_line((0, 0), (100, 0)); m.add_line((100, 50), (0, 50)); m.add_line((0, 50), (0, 0)); m.add_arc((100, 25), 25, 270, 90)
    m.add_spline([(20, 20), (30, 30), (40, 20), (30, 12), (20, 20)]); doc.saveas(cfg / "l.dxf")
    c, w = cd.load(cfg / "l.dxf")
    assert [x.closed for x in c] == [True, True] and [x.outer for x in c] == [True, False]
    assert c[0].bbox() == pytest.approx((0, 0, 125, 50), abs=.02)


@pytest.mark.parametrize("bad", [dict(x=5, y=50, diameter=10), dict(x=500, y=50, diameter=10), dict(x=100, y=50, diameter=500)])
def test_bad_holes_refused(bad):
    with pytest.raises(ValueError):
        s.create_drawing("b", [s.Part(outline=s.Shape(type="rect", width=200, height=100), cutouts=[s.Shape(type="circle", **bad)])], open_in_cypcut=False)


def test_self_crossing_refused():
    with pytest.raises(ValueError):
        s.create_drawing("b", [s.Part(outline=s.Shape(type="polygon", points=[[0, 0], [10, 10], [10, 0], [0, 10]]))], open_in_cypcut=False)


def test_files_stay_in_folder():
    for n in ("../x", "C:\\x", "a/b", "CON"):
        with pytest.raises(ValueError): s.create_drawing(n, [plate()], open_in_cypcut=False)
    with pytest.raises(ValueError): s.read_drawing("../../etc/x.dxf")


def test_never_overwrites():
    a, b = (s.create_drawing("same", [plate()], open_in_cypcut=False)["files"][0]["file_path"] for _ in range(2))
    assert a != b


def test_only_command_is_open_file():
    assert json.loads(cypcut_link.message(Path("C:/a b/قطعة.dxf"))) == {"OpenFile": {"FileName": str(Path("C:/a b/قطعة.dxf"))}}
    assert "قطعة" in cypcut_link.message(Path("قطعة.dxf")).decode("utf-8")


def test_open_is_recognised_in_the_real_log():
    p = "C:\\out\\a.dxf"
    log = "(12/29 11:01:27)Open Files:C:\\\\out\\\\a.dxf\r\n(12/29 11:01:28)Completed\r\n(12/29 11:02:00)Open Files:C:\\out\\a.dxf"
    assert cypcut_link.opens(log, p) == 2 and cypcut_link.opens(log, "C:\\out\\b.dxf") == 0


def test_long_lead_fits_in_slot_and_small_hole_is_shortened():
    lead = {"type": "line", "length": 6, "angle": 90, "radius": 1}
    for c, want in ((cd.slot(0, 0, 17.2, 12.13, 90), 6), (cd.Contour(circle=(0, 0, 1.5)), None)):
        c.outer, notes = False, []
        cd.apply_process(c, {"lead_in": lead}, notes)
        got = cd.describe(c, 0)["lead_in"]["length_mm"]
        assert got == want if want else got < 2 and notes


def test_bottom_to_top_from_bottom_right():
    r = s.create_drawing("o", [plate(quantity=20)], None, s.Sheet(width=700, height=3000, corner="bottom_right"),
                         sort="bottom_to_top", open_in_cypcut=False)
    b = [c["bbox"] for c in s.read_drawing(r["files"][0]["file_path"])["contours"] if c["role"] == "outer"]
    assert b[0][2] == pytest.approx(690) and b[0][1] == pytest.approx(10)
    assert [(x[1], -x[0]) for x in b] == sorted((x[1], -x[0]) for x in b)


def test_cooling_points_and_micro_joints_live_together():
    p = s.Process(lead_in=s.Lead(), micro_joints=2, micro_joint_length=3, cooling_every=100)
    f = s.create_drawing("c", [plate()], p, open_in_cypcut=False)["files"][0]["file_path"]
    c = s.read_drawing(f)["contours"]
    assert c[2]["cooling_points"] == 5 and c[2]["micro_joints_mm"] == [3, 3] and "cooling_points" not in c[0]
    o = cyplxd.load(Path(f))[0][2]
    m = [(cd.length_at(o, a) - 100) % 600 for a, _, k in cd.marks(o) if k == 2]
    assert sorted(m) == pytest.approx([100, 200, 300, 400, 500])
    f = s.edit_drawing(f, process=s.Process(micro_joints=0), open_in_cypcut=False)["file_path"]
    c = s.read_drawing(f)["contours"][2]
    assert c["cooling_points"] == 5 and not c["micro_joints_mm"]
    f = s.edit_drawing(f, process=s.Process(cooling_every=0), open_in_cypcut=False)["file_path"]
    assert "cooling_points" not in s.read_drawing(f)["contours"][2]


def test_cypcut_sample_has_one_cooling_point():
    assert s.read_drawing("sample.dxf")["contours"][2]["cooling_points"] == 1


def test_preset_one_equals_typed_settings():
    typed = s.create_drawing("t", [plate(quantity=8)], s.Process(lead_in=s.Lead(length=6), lead_out=s.Lead(type="none"), kerf=.25,
        micro_joints=2, micro_joint_length=3, cooling_every=100), s.Sheet(width=1500, height=3000, corner="bottom_right"),
        sort="bottom_to_top", open_in_cypcut=False)["files"][0]["file_path"]
    for name in ("Plan A", "plan_a", "PLANA"):
        got = s.create_drawing("p", [plate(quantity=8)], preset=name, open_in_cypcut=False)["files"][0]["file_path"]
        assert s.read_drawing(got)["contours"] == s.read_drawing(typed)["contours"]
    with pytest.raises(ValueError): s.create_drawing("p", [plate()], preset="plan z", open_in_cypcut=False)


def test_call_overrides_preset():
    r = s.create_drawing("p", [plate(quantity=1)], s.Process(kerf=0.1), s.Sheet(width=1000, height=2000), preset="plan a", open_in_cypcut=False)
    c = s.read_drawing(r["files"][0]["file_path"])["contours"][-1]
    assert c["kerf_mm"] == 0.1 and c["lead_in"]["length_mm"] == 6 and c["bbox"][2] == 990
    r = s.create_drawing("p", [plate()], preset="plan a", use_sheet=False, open_in_cypcut=False)
    assert "overall_size_mm" in r["files"][0]


def test_save_preset():
    s.save_preset("plan b", s.Process(kerf=0.3))
    with pytest.raises(ValueError): s.save_preset("Plan B", s.Process(kerf=0.4))
    s.save_preset("plan b", s.Process(kerf=0.4), replace=True)
    p = s.list_presets()["presets"]
    assert len(p) == 2 and p["plan b"]["process"] == {"kerf": 0.4}


def test_extension_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("CYPCUT_DRAWINGS", str(tmp_path / "رسومات")); monkeypatch.setenv("CYPCUT_EXE", "${user_config.cypcut_exe}")
    c = s.load_config()
    assert c["output_dir"] == tmp_path / "رسومات" / "output" and c["exe"] == ""
    assert Path(s.create_drawing("x", [plate()], preset="plan a", open_in_cypcut=False)["files"][0]["file_path"]).parent == c["output_dir"]


def test_settings_name_alone_uses_the_open_drawing(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("CYPCUT_DRAWINGS", str(tmp_path / "d"))
    out = s.load_config()["output_dir"]
    one = s.create_drawing("one", [plate(quantity=1)], file_format="dxf", open_in_cypcut=False)["files"][0]["file_path"]
    mine = tmp_path / "d" / "my part.dxf"
    mine.write_bytes(Path(one).read_bytes())
    monkeypatch.setattr(cypcut_link, "current_file", lambda: str(mine))
    r = s.create_drawing(preset="plan a", open_in_cypcut=False)["files"][0]
    assert r["parts"] == {"my part": 8} and Path(r["file_path"]) == out / "my part_x8.lxd"
    for bad in (r["file_path"], "", "/elsewhere/a.dxf", str(mine.with_suffix(".dwg"))):
        monkeypatch.setattr(cypcut_link, "current_file", lambda: bad)
        with pytest.raises(ValueError): s.create_drawing(preset="plan a", open_in_cypcut=False)


def test_open_drawing_from_log_and_title():
    log = "(1/1 1:1:1)Open Files:C:\\a\\old.dxf\n(1/1 1:1:2)Open Files:C:\\\\a\\\\lanos wast.dxf\n(1/1 1:1:3)Completed"
    app = "CypCut Laser Cutting System6.3.731.8(Demo)"
    want = "C:\\a\\lanos wast.dxf"
    assert cypcut_link.last_opened(app, log) == want == cypcut_link.last_opened("lanos wast.dxf - " + app, log)
    assert cypcut_link.last_opened("other.dxf - " + app, log) == "" == cypcut_link.last_opened(app, "")


def test_circles_with_marks_stay_real_circles():
    # CypCut 6.3 drops compensation and marks from circles written as arcs; seen on screen 2026-12-30.
    p = s.Part(outline=s.Shape(type="circle", diameter=200), cutouts=[s.Shape(type="circle", diameter=80)])
    f = s.create_drawing("f", [p], s.Process(lead_in=s.Lead(), kerf=.25, micro_joints=2, micro_joint_length=3, cooling_every=100),
                         file_format="dxf", open_in_cypcut=False)["files"][0]["file_path"]
    assert [e.dxftype() for e in ezdxf.readfile(f).modelspace()] == ["CIRCLE", "CIRCLE"]
    hole, disc = cd.load(Path(f))[0]
    assert [m[0] for m in cd.marks(disc) if m[2] == 0] == pytest.approx([0.25, 0.75])
    assert [m[0] for m in cd.marks(hole)] == pytest.approx([100 / (80 * math.pi), 200 / (80 * math.pi)])


def test_circle_drawn_as_arcs_becomes_a_circle(cfg):
    doc = ezdxf.new("R2010"); m = doc.modelspace(); doc.units = 4
    m.add_arc((50, 50), 10, 0, 180); m.add_arc((50, 50), 10, 180, 360)
    m.add_lwpolyline([(0, 0), (100, 0), (100, 100), (0, 100)], close=True); doc.saveas(cfg / "h.dxf")
    c, _ = cd.load(cfg / "h.dxf")
    assert sorted(x.circle is not None for x in c) == [False, True]
    slot = cd.slot(0, 0, 30, 10); assert cd.as_circle(slot).circle is None
    half = cd.polygon([(10, 0, 1), (-10, 0, 1)]); cd.set_marks(half, [(1.5, 3, 0.0)])
    assert cd.marks(cd.as_circle(half))[0] == pytest.approx((0.75, 3.0, 0.0)) and half.circle == pytest.approx((0, 0, 10))


LXD = Path(__file__).with_name("cypcut_sample.lxd")


def load(path):
    path = Path(path)
    return cyplxd.load(path)[0] if path.suffix == ".lxd" else cd.load(path)[0]


def edit(ops_, *a, f="sample.dxf", **k):
    r = s.edit_drawing(f, [s.Op(**o) for o in ops_], *a, open_in_cypcut=False, **k)
    return r, load(r["file_path"])


def one(shape=None, cut=(), process=None, **k):
    p = s.Part(name="p", outline=s.Shape(**(shape or dict(type="rect", width=100, height=50))), cutouts=[s.Shape(**c) for c in cut])
    r = s.create_drawing("one", [p], process, open_in_cypcut=False, **k)
    return r, load(r["files"][0]["file_path"])


def test_lxd_and_dxf_from_cypcut_read_the_same():
    a, _, ref = cyplxd.load(LXD); b, _ = cd.load(SAMPLE)
    key = lambda c: [round(v, 1) for v in c.bbox()]
    assert ref == "bottom_right" and [cd.describe(c, 0) for c in sorted(a, key=key)] == [cd.describe(c, 0) for c in sorted(b, key=key)]


def test_lxd_round_trip(cfg):
    a, _, _ = cyplxd.load(LXD); cyplxd.save(a, cfg / "r.lxd", "center"); b, _, ref = cyplxd.load(cfg / "r.lxd")
    assert ref == "center" and [cd.describe(c, 0) for c in a] == [cd.describe(c, 0) for c in b]


def test_mark_type_is_a_whole_number_in_dxf():
    r, _ = one(process=s.Process(cooling_every=100), file_format="dxf")
    text = Path(r["files"][0]["file_path"]).read_text().split("\n")
    assert [text[i + 1].strip() for i, v in enumerate(text) if v.strip() == "1042"] == ["2", "2"]


def test_layer_parameters_are_copied_or_reported(cfg, tmp_path, monkeypatch):
    r, _ = one(); assert any("DEFAULT layer" in n for n in r["notes"])
    (cfg / "x.lxd").write_text(LXD.read_text(encoding="utf-8").replace('WorkSpeed="16.6666667"', 'WorkSpeed="99"'), encoding="utf-8")
    r = s.edit_drawing("x.lxd", open_in_cypcut=False); assert 'WorkSpeed="99"' in Path(r["file_path"]).read_text(encoding="utf-8")
    monkeypatch.setenv("CYPCUT_DRAWINGS", str(tmp_path / "d")); s.load_config(); (tmp_path / "d" / "layers.lxd").write_bytes((cfg / "x.lxd").read_bytes())
    r, _ = one(); assert 'WorkSpeed="99"' in Path(r["files"][0]["file_path"]).read_text(encoding="utf-8")


def test_any_lead_and_compensation_on_top_of_plan_a():
    r = s.create_drawing("p", [plate()], s.Process(lead_in=dict(length=12), kerf=1.7), preset="plan a", open_in_cypcut=False)
    c = load(r["files"][0]["file_path"]); d = cd.describe(c[2], 0)
    assert d["lead_in"] == {"type": "line", "angle_deg": 90, "length_mm": 12, "radius_mm": 1} and d["kerf_mm"] == 1.7
    assert len(c) == 24 and r["ref"] == "bottom_right" and d["cooling_points"] == 5


def test_open_drawing_from_any_folder(tmp_path, monkeypatch):
    far = tmp_path / "other disk"; far.mkdir(); f = far / "قطعة & 1.dxf"; f.write_bytes(SAMPLE.read_bytes())
    monkeypatch.setattr(cypcut_link, "current_file", lambda: str(f))
    assert s.read_drawing()["total"] == 27 and s.measure()["pierces"] == 45
    assert Path(s.edit_drawing(process=s.Process(kerf=1), open_in_cypcut=False)["file_path"]).name == "قطعة & 1_edit.lxd"
    with pytest.raises(ValueError): s.read_drawing(str(far / "secret.dxf"))


def test_order_and_ref():
    p = plate(quantity=6)
    def firsts(sort, ref):
        r = s.create_drawing("o", [p], None, s.Sheet(width=700, height=3000), sort=sort, ref=ref, open_in_cypcut=False)
        return [c.bbox()[:2] for c in load(r["files"][0]["file_path"]) if c.outer]
    a = firsts("bottom_to_top", "bottom_right"); assert a[0][1] == min(v[1] for v in a) and a[0][0] == max(v[0] for v in a if v[1] == a[0][1])
    a = firsts("top_to_bottom", "top_left"); assert a[0][1] == max(v[1] for v in a) and a[0][0] == min(v[0] for v in a if v[1] == a[0][1])
    a = firsts("right_to_left", "bottom_left"); assert a[0][0] == max(v[0] for v in a)


def test_seal_ring_side_layer_and_start():
    k = lambda **p: cd.describe(one(process=s.Process(**p))[1][0], 0)
    assert k(seal="gap", seal_size=2)["seal"] == "gap 2" and k(seal="over", seal_size=3)["seal"] == "over 3"
    assert k(seal="multi_turn", seal_size=4)["seal"] == "multi_turn 4" and "seal" not in k(seal="none")
    assert k(ring_cut={"size": 5})["ring_cut_mm"] == 5 and k(layer=4)["layer"] == 4 and k(kerf=1, kerf_mode="outer")["kerf_mode"] == "outer"
    c = one(process=s.Process(lead_in=s.Lead(), start=[100, 10]))[1][0]
    assert cd.point_at(c, cd.get(c.tech, "PathStart", [0])[0]) == pytest.approx((100, 10))
    c = one(dict(type="circle", diameter=50), process=s.Process(lead_in=s.Lead(), start=[25, 99]))[1][0]
    assert cd.point_at(c, 0) == pytest.approx(((c.bbox()[0] + c.bbox()[2]) / 2, c.bbox()[3]), abs=1e-3)
    with pytest.raises(ValueError): k(lead_out=s.Lead(), seal="gap")


def test_clear():
    _, c = edit([dict(do="clear", what=["cooling"])]); d = cd.describe(c[2], 0); assert d["cooling_points"] == 0 and len(d["micro_joints_mm"]) == 2
    _, c = edit([dict(do="clear")]); assert all(set(cd.describe(x, 0)) <= {"index", "role", "bbox", "size_mm", "diameter_mm"} for x in c)


@pytest.mark.parametrize("op", [dict(do="rotate", angle=90), dict(do="mirror"), dict(do="mirror", axis="up_down"), dict(do="scale", factor=2),
                                dict(do="move", dx=5, dy=-7), dict(do="reverse")])
def test_transforms_keep_marks_on_the_same_material(cfg, op):
    p = s.Process(lead_in=s.Lead(), micro_joints=1, micro_joint_length=2, micro_joints_on="all", cooling_every=60)
    r, a = one(cut=[dict(type="circle", x=30, y=25, diameter=30), dict(type="slot", x=75, y=25, length=30, width=10, angle=20)], process=p)
    _, b = edit([op], f=r["files"][0]["file_path"])
    k = 2 if op["do"] == "scale" else 1
    area = lambda c: sum(abs(cd.area(x.flat())) for x in c)
    assert area(b) == pytest.approx(area(a) * k * k, rel=2e-3) and [x.outer for x in a] == [x.outer for x in b]
    box = cd.total_box(a); mid = complex((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    def m(z):
        z = complex(*z)
        if op["do"] == "rotate": return mid + (z - mid) * 1j
        if op["do"] == "scale": return mid + (z - mid) * 2
        if op["do"] == "move": return z + complex(5, -7)
        if op["do"] == "mirror": return complex(2 * mid.real - z.real, z.imag) if op.get("axis") != "up_down" else complex(z.real, 2 * mid.imag - z.imag)
        return z
    for x, y in zip(a, b):
        cool = lambda c: sorted((round(v.real, 2), round(v.imag, 2)) for v in (complex(*cd.point_at(c, q[0])) for q in cd.marks(c) if q[2] == 2))
        want = sorted((round(v.real, 2), round(v.imag, 2)) for v in (m(cd.point_at(x, q[0])) for q in cd.marks(x) if q[2] == 2))
        assert len(cool(y)) == len(want) and all(math.dist(g, w) < 0.03 for g, w in zip(cool(y), want))
        st = [cd.point_at(c, cd.get(c.tech, "PathStart", [0])[0]) for c in (x, y)]
        assert abs(m(st[0]) - complex(*st[1])) < 0.01


def test_fillet_release_bridge():
    r, c = edit([dict(do="fillet", radius=5, on="outer")]); d = [abs(cd.area(x.flat())) for x in c if x.outer]
    assert d == pytest.approx([20000 - 25 * (4 - math.pi)] * 9, rel=1e-4) and any("36 corner" in n for n in r["notes"])
    _, c = one(); r, c = edit([dict(do="release", radius=3)], f="one.lxd"); assert abs(cd.area(c[0].flat())) == pytest.approx(5000 - 9 * math.pi, abs=.3)
    s.create_drawing("two", [plate(quantity=2)], gap=10, open_in_cypcut=False)
    r, c = edit([dict(do="bridge", on=[2, 5], width=8)], f="two.lxd"); assert len(c) == 5 and abs(cd.area(c[-1].flat())) == pytest.approx(40080, abs=.5)
    with pytest.raises(ValueError): edit([dict(do="bridge", on=[2, 5], width=8, limit=5)], f="two.lxd")


def test_arrays_and_cleanup(cfg):
    one()
    assert len(edit([dict(do="array", columns=3, rows=2, dx=5, dy=5)], f="one.lxd")[1]) == 6
    _, c = edit([dict(do="circular_array", count=6, center=[0, 300])], f="one.lxd"); assert len(c) == 6
    assert {round(math.dist(ops.centre([x]), (0, 300)), 2) for x in c} == {round(math.dist((50, 25), (0, 300)), 2)}
    doc = ezdxf.new("R2010"); m = doc.modelspace(); doc.units = 4
    for q in ([(0, 0), (50, 0), (50, 40), (0, 40), (0, 0.3)],) * 2: m.add_lwpolyline(q)
    m.add_circle((20, 20), 5); m.add_circle((20, 20), 5); m.add_circle((40, 20), .1); doc.saveas(cfg / "d.dxf")
    r, c = edit([dict(do="remove_duplicates"), dict(do="remove_small", size=2), dict(do="join_near", size=.5)], f="d.dxf")
    assert len(c) == 2 and all(x.closed for x in c)


def test_drawing_tools(cfg):
    import ezdxf.fonts.fonts as fonts
    names = [f for f in ("arial.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf") if fonts.font_manager.has_font(f)]
    cut = [dict(type="ellipse", x=20, y=20, width=20, height=10), dict(type="regular_polygon", x=50, y=20, diameter=16, sides=6),
           dict(type="star", x=80, y=20, diameter=20, inner_diameter=9, sides=5), dict(type="line", points=[[10, 40], [40, 40]], layer=2),
           dict(type="arc", x=60, y=40, diameter=10, angle=0, sweep=180)]
    r, c = one(dict(type="rect", width=200, height=60), cut); assert len(c) == 6 and sum(not x.closed for x in c) == 2 and c[-1].outer
    assert abs(cd.area(c[1].flat())) == pytest.approx(3 * math.sqrt(3) / 2 * 64, rel=1e-3) and cd.get(c[3].tech, "Channel", [0]) == [2]
    if names:
        r, c = one(dict(type="rect", width=200, height=60), [dict(type="text", text="B8", x=100, y=30, height=20, font=names[0])])
        assert len(c) == 7 and sum(x.outer for x in c) == 5


def test_coedge():
    p = s.Part(name="p", outline=s.Shape(type="rect", width=60, height=40), cutouts=[s.Shape(type="circle", x=30, y=20, diameter=8)], quantity=6)
    r = s.create_drawing("c", [p], s.Process(kerf=.1), coedge_columns=3, open_in_cypcut=False); c = load(r["files"][0]["file_path"])
    assert [x.closed for x in c] == [True] * 6 + [False] * 3 + [True] and r["files"][0]["overall_size_mm"] == [180.6, 80.4]
    with pytest.raises(ValueError): s.create_drawing("c", [p], coedge_columns=4, open_in_cypcut=False)


def test_measure():
    one(cut=[dict(type="circle", x=20, y=25, diameter=10), dict(type="circle", x=60, y=25, diameter=10)])
    m = s.measure("one.lxd", [0, 1]); assert m["distance_mm"] == pytest.approx(30, abs=.01) and m["between_centres_mm"]["x"] == 40
    assert m["cut_length_mm"] == pytest.approx(300 + 20 * math.pi, abs=.1)


def test_every_plan_is_a_tool_of_its_own(cfg, monkeypatch):
    import asyncio
    s.save_preset("Plan B", s.Process(kerf=0.4), quantity=3); s.save_preset("خطة ج", s.Process(kerf=0.4))
    made = s.register_plans()
    try:
        assert made == ["plan_a", "plan_b"]
        tools = {t.name: t for t in asyncio.run(s.mcp.list_tools())}
        assert '"plan a"' in tools["plan_a"].description and "process" in tools["plan_a"].inputSchema["properties"]
        monkeypatch.setattr(s, "try_open", lambda *a: {"opened": True})
        far = cfg.parent / "part one.dxf"; far.write_bytes(Path(s.create_drawing("one", [plate(quantity=1)], file_format="dxf", open_in_cypcut=False)["files"][0]["file_path"]).read_bytes())
        monkeypatch.setattr(cypcut_link, "current_file", lambda: str(far))
        def call(tool, **k): return json.loads(asyncio.run(s.mcp._tool_manager.call_tool(tool, k, convert_result=True))[0][0].text)
        r = call("plan_a"); assert r["files"][0]["parts"] == {"part one": 8} and r["ref"] == "bottom_right"
        r = call("plan_a", quantity=20, process={"lead_in": {"length": 10}}); assert r["files"][0]["parts"] == {"part one": 20}
        assert cd.describe(load(r["files"][0]["file_path"])[2], 0)["lead_in"]["length_mm"] == 10
        assert call("plan_b")["files"][0]["parts"] == {"part one": 3}
    finally:
        for t in made: s.mcp._tool_manager._tools.pop(t, None)
