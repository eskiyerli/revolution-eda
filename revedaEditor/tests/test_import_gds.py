# SPDX-License-Identifier: MPL-2.0
#
# Revolution EDA
# Copyright (c) 2024-2026 Revolution Semiconductor

import json
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import gdstk
import pytest
from PySide6.QtWidgets import QApplication

import revedaEditor.backend.libBackEnd as libb
from revedaEditor.fileio.importGDS import gdsImporter


@pytest.fixture(scope="module", autouse=True)
def init_qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def _make_parent(tmp_path: Path):
    model = Mock()
    model.libraryDict = {}
    designView = SimpleNamespace(
        libraryModel=model,
        reworkDesignLibrariesView=Mock(),
    )
    browser = SimpleNamespace(designView=designView)
    return SimpleNamespace(libraryBrowser=browser, logger=Mock())


def _make_import_lib(tmp_path: Path) -> libb.libraryItem:
    lib_path = tmp_path / "importLib"
    lib_path.mkdir(parents=True)
    return libb.libraryItem(lib_path)


def test_import_snaps_polygons_to_pdk_grid(tmp_path: Path):
    """Off-grid GDS coordinates must snap to the PDK snap grid."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    cell = lib.new_cell("snap_test")
    # defaultPDK dbu=1000, snapGrid=0.05 um -> scene grid = 50.
    # 1.003 um should snap to 1.000 um (scene value 1000).
    cell.add(gdstk.rectangle((1.003, 2.0), (3.0, 4.0), layer=1, datatype=0))
    gds_path = tmp_path / "snap.gds"
    lib.write_gds(str(gds_path))

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "snap_test" / "layout.json"
    data = json.loads(layout_file.read_text())
    polygon = next(item for item in data if item.get("type") == "Polygon")
    tl, _, br, _ = polygon["ps"]

    assert tl[0] == 1000
    assert tl[1] == 2000
    assert br[0] == 3000
    assert br[1] == 4000


def test_import_scales_by_gds_unit_not_assumes_one_um(tmp_path: Path):
    """A GDS with 1 nm user unit must scale differently than one with 1 um."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    lib = gdstk.Library(unit=1e-9, precision=1e-9)
    cell = lib.new_cell("unit_test")
    # With a 1 nm user unit, a 1000 nm square is represented as (0,0)-(1000,1000).
    cell.add(gdstk.rectangle((0, 0), (1000, 1000), layer=1, datatype=0))
    gds_path = tmp_path / "unit.gds"
    lib.write_gds(str(gds_path))

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "unit_test" / "layout.json"
    data = json.loads(layout_file.read_text())
    polygon = next(item for item in data if item.get("type") == "Polygon")

    # Should be 1 um square in scene units (dbu=1000 -> 1000 units).
    tl, _, br, _ = polygon["ps"]
    assert br == [1000, 1000]


def test_import_reuses_referenced_cells(tmp_path: Path):
    """Referenced cells should be imported once, not once per reference."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    child = lib.new_cell("child")
    child.add(gdstk.rectangle((0, 0), (1, 1), layer=1, datatype=0))
    parent_cell = lib.new_cell("parent")
    parent_cell.add(gdstk.Reference(child, origin=(0, 0)))
    parent_cell.add(gdstk.Reference(child, origin=(2, 0)))
    gds_path = tmp_path / "ref.gds"
    lib.write_gds(str(gds_path))

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "parent" / "layout.json"
    data = json.loads(layout_file.read_text())
    insts = [item for item in data if item.get("type") == "Inst"]
    assert len(insts) == 2
    assert insts[0]["nam"] == "I1"
    assert insts[1]["nam"] == "I2"


def test_import_converts_simple_gds_path_to_layout_path(tmp_path: Path):
    """A simple two-point GDS path with square caps becomes an editable layoutPath."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    cell = lib.new_cell("path_test")
    path = gdstk.FlexPath(
        [(1.0, 2.0), (3.0, 2.0)],
        width=0.2,
        ends="extended",
        simple_path=True,
        layer=1,
        datatype=0,
    )
    cell.add(path)
    gds_path = tmp_path / "path.gds"
    lib.write_gds(str(gds_path))

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "path_test" / "layout.json"
    data = json.loads(layout_file.read_text())
    items = [item for item in data if item.get("type") in {"Path", "Polygon"}]
    assert len(items) == 1
    assert items[0]["type"] == "Path"
    assert items[0]["dfl1"] == [1000, 2000]
    assert items[0]["dfl2"] == [3000, 2000]
    assert items[0]["w"] == pytest.approx(200)
    assert items[0]["se"] == 100
    assert items[0]["ee"] == 100


def test_import_keeps_complex_paths_as_polygons(tmp_path: Path):
    """Multi-segment or round-cap paths stay as polygons."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    cell = lib.new_cell("poly_path_test")
    path = gdstk.FlexPath(
        [(0, 0), (1, 0), (2, 1)],
        width=0.2,
        ends="extended",
        simple_path=True,
        layer=1,
        datatype=0,
    )
    cell.add(path)
    gds_path = tmp_path / "poly_path.gds"
    lib.write_gds(str(gds_path))

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "poly_path_test" / "layout.json"
    data = json.loads(layout_file.read_text())
    polygons = [item for item in data if item.get("type") == "Polygon"]
    paths = [item for item in data if item.get("type") == "Path"]
    assert len(polygons) == 1
    assert len(paths) == 0


def test_import_round_cap_path_fallback_to_polygon(tmp_path: Path):
    """Round end caps cannot be represented by layoutPath and stay as polygons."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    cell = lib.new_cell("round_path_test")
    path = gdstk.FlexPath(
        [(0, 0), (1, 0)],
        width=0.2,
        ends="round",
        simple_path=True,
        layer=1,
        datatype=0,
    )
    cell.add(path)
    gds_path = tmp_path / "round_path.gds"
    lib.write_gds(str(gds_path))

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "round_path_test" / "layout.json"
    data = json.loads(layout_file.read_text())
    polygons = [item for item in data if item.get("type") == "Polygon"]
    paths = [item for item in data if item.get("type") == "Path"]
    assert len(polygons) == 1
    assert len(paths) == 0


def test_import_preserves_reference_rotation_and_flip(tmp_path: Path):
    """Reference rotation and x_reflection should round-trip to ang/fl."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    child = lib.new_cell("child")
    child.add(gdstk.rectangle((0, 0), (1, 1), layer=1, datatype=0))
    parent_cell = lib.new_cell("parent")
    parent_cell.add(
        gdstk.Reference(
            child, origin=(1, 2), rotation=math.radians(90), x_reflection=True
        )
    )
    gds_path = tmp_path / "rot.gds"
    lib.write_gds(str(gds_path))

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "parent" / "layout.json"
    data = json.loads(layout_file.read_text())
    inst = next(item for item in data if item.get("type") == "Inst")

    assert inst["loc"] == [1000, 2000]
    assert inst["ang"] == pytest.approx(90)
    assert inst["fl"] == [1, -1]


def test_import_merge_mode_appends_to_existing_cell(tmp_path: Path):
    """With mergeMode on, a second import appends shapes to the same cell
    instead of recreating it."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    lib1 = gdstk.Library(unit=1e-6, precision=1e-9)
    cell1 = lib1.new_cell("merged")
    cell1.add(gdstk.rectangle((0, 0), (1, 1), layer=1, datatype=0))
    gds1 = tmp_path / "first.gds"
    lib1.write_gds(str(gds1))

    importer = gdsImporter(parent, gds1, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "merged" / "layout.json"
    data = json.loads(layout_file.read_text())
    assert len([i for i in data if i.get("type") == "Polygon"]) == 1

    lib2 = gdstk.Library(unit=1e-6, precision=1e-9)
    cell2 = lib2.new_cell("merged")
    cell2.add(gdstk.rectangle((5, 5), (6, 6), layer=1, datatype=0))
    gds2 = tmp_path / "second.gds"
    lib2.write_gds(str(gds2))

    importer2 = gdsImporter(parent, gds2, import_lib)
    importer2.mergeMode = True
    importer2.importGDS()

    data = json.loads(layout_file.read_text())
    polygons = [i for i in data if i.get("type") == "Polygon"]
    assert len(polygons) == 2
    # Both the original (0,0)-(1000,1000) and merged (5000,5000)-(6000,6000)
    # rectangles are present in scene units.
    xs = sorted(
        min(p[0] for p in poly["ps"]) for poly in polygons
    )
    assert xs == [0, 5000]


def test_import_merge_mode_creates_missing_cell(tmp_path: Path):
    """Merge mode still creates cells that do not exist yet."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    cell = lib.new_cell("fresh")
    cell.add(gdstk.rectangle((0, 0), (1, 1), layer=1, datatype=0))
    gds_path = tmp_path / "fresh.gds"
    lib.write_gds(str(gds_path))

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.mergeMode = True
    importer.importGDS()

    layout_file = import_lib.libraryPath / "fresh" / "layout.json"
    data = json.loads(layout_file.read_text())
    assert len([i for i in data if i.get("type") == "Polygon"]) == 1


def test_import_merge_mode_preserves_valid_json_for_empty_cell(tmp_path: Path):
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    initial = gdstk.Library(unit=1e-6, precision=1e-9)
    cell = initial.new_cell("merged")
    cell.add(gdstk.rectangle((0, 0), (1, 1), layer=1, datatype=0))
    initialPath = tmp_path / "initial.gds"
    initial.write_gds(str(initialPath))
    gdsImporter(parent, initialPath, import_lib).importGDS()

    empty = gdstk.Library(unit=1e-6, precision=1e-9)
    empty.new_cell("merged")
    emptyPath = tmp_path / "empty.gds"
    empty.write_gds(str(emptyPath))
    importer = gdsImporter(parent, emptyPath, import_lib)
    importer.mergeMode = True
    importer.importGDS()

    layoutFile = import_lib.libraryPath / "merged" / "layout.json"
    data = json.loads(layoutFile.read_text())
    assert len([item for item in data if item.get("type") == "Polygon"]) == 1


def _write_cell_lib(path: Path, build, fmt="gds"):
    lib = gdstk.Library(unit=1e-6, precision=1e-9)
    build(lib)
    if fmt == "oas":
        lib.write_oas(str(path))
    else:
        lib.write_gds(str(path))


def test_import_reads_oasis_files(tmp_path: Path):
    """OASIS input must import through the same path as GDS."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    def build(lib):
        cell = lib.new_cell("oas_cell")
        cell.add(gdstk.rectangle((0, 0), (1, 2), layer=1, datatype=0))

    oas_path = tmp_path / "oas_test.oas"
    _write_cell_lib(oas_path, build, fmt="oas")

    importer = gdsImporter(parent, oas_path, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "oas_cell" / "layout.json"
    data = json.loads(layout_file.read_text())
    polygon = next(item for item in data if item.get("type") == "Polygon")
    assert polygon["ps"][2] == [1000, 2000]


def test_import_maps_regular_array_references_to_instance_arrays(tmp_path: Path):
    """An AREF becomes one Inst record with rows/cols/pitches, not one flat
    placement and not several loose instances."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    def build(lib):
        child = lib.new_cell("child")
        child.add(gdstk.rectangle((0, 0), (1, 1), layer=1, datatype=0))
        top = lib.new_cell("array_top")
        top.add(gdstk.Reference(
            child, origin=(2.0, 3.0), columns=3, rows=2, spacing=(5.0, 7.0)))

    gds_path = tmp_path / "array.gds"
    _write_cell_lib(gds_path, build)

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "array_top" / "layout.json"
    data = json.loads(layout_file.read_text())
    insts = [item for item in data if item.get("type") == "Inst"]
    assert len(insts) == 1
    inst = insts[0]
    assert inst["rows"] == 2
    assert inst["cols"] == 3
    # spacing (x=5um, y=7um) -> colPitch 5000, rowPitch 7000 scene units
    assert inst["cpt"] == pytest.approx(5000)
    assert inst["rpt"] == pytest.approx(7000)


def test_import_reads_instance_names_from_property_61(tmp_path: Path):
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    def build(lib):
        child = lib.new_cell("child")
        child.add(gdstk.rectangle((0, 0), (1, 1), layer=1, datatype=0))
        top = lib.new_cell("named_top")
        ref = gdstk.Reference(child, origin=(0, 0))
        ref.set_gds_property(61, "XI42")
        top.add(ref)

    gds_path = tmp_path / "named.gds"
    _write_cell_lib(gds_path, build)

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "named_top" / "layout.json"
    data = json.loads(layout_file.read_text())
    insts = [item for item in data if item.get("type") == "Inst"]
    assert insts[0]["nam"] == "XI42"


def test_import_counts_and_reports_skipped_layers(tmp_path: Path):
    """Shapes on layers the PDK does not have must be counted and loudly
    reported, not silently dropped."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    def build(lib):
        cell = lib.new_cell("skip_cell")
        cell.add(gdstk.rectangle((0, 0), (1, 1), layer=99, datatype=3))
        cell.add(gdstk.rectangle((0, 0), (1, 1), layer=99, datatype=3))
        cell.add(gdstk.rectangle((0, 0), (1, 1), layer=1, datatype=0))

    gds_path = tmp_path / "skip.gds"
    _write_cell_lib(gds_path, build)

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    assert importer.skippedLayers == {(99, 3): 2}
    warning_texts = [
        str(call) for call in parent.logger.warning.call_args_list
    ]
    assert any("NOT imported" in text for text in warning_texts)

    layout_file = import_lib.libraryPath / "skip_cell" / "layout.json"
    data = json.loads(layout_file.read_text())
    polygons = [item for item in data if item.get("type") == "Polygon"]
    assert len(polygons) == 1  # only the known-layer shape


def test_import_derives_label_height_from_magnification(tmp_path: Path):
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    def build(lib):
        cell = lib.new_cell("label_cell")
        cell.add(gdstk.Label("hi", (0, 0), magnification=0.5, layer=1, texttype=0))

    gds_path = tmp_path / "label.gds"
    _write_cell_lib(gds_path, build)

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    layout_file = import_lib.libraryPath / "label_cell" / "layout.json"
    data = json.loads(layout_file.read_text())
    labels = [item for item in data if item.get("type") == "Label"]
    assert len(labels) == 1
    # 0.5 um text height = 500 scene units = 50 points at 10 units/point.
    assert float(labels[0]["fh"]) == pytest.approx(50.0)


def test_import_sanitizes_folder_unsafe_cell_names(tmp_path: Path):
    """A cell name with a path separator must not write outside the library."""
    parent = _make_parent(tmp_path)
    import_lib = _make_import_lib(tmp_path)

    def build(lib):
        cell = lib.new_cell("evil/nested:name")
        cell.add(gdstk.rectangle((0, 0), (1, 1), layer=1, datatype=0))

    gds_path = tmp_path / "unsafe.gds"
    _write_cell_lib(gds_path, build)

    importer = gdsImporter(parent, gds_path, import_lib)
    importer.importGDS()

    created = [p.name for p in import_lib.libraryPath.iterdir() if p.is_dir()]
    assert len(created) == 1
    assert "/" not in created[0] and ":" not in created[0]
    # Nothing written outside the library tree.
    assert not (tmp_path / "nested").exists()
