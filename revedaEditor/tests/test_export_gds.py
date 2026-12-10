# SPDX-License-Identifier: MPL-2.0
#
# Revolution EDA
# Copyright (c) 2024-2026 Revolution Semiconductor

"""Export-side stream correctness: physical scaling, pin names, instance
names and label sizes."""

from pathlib import Path

import gdstk
import pytest
from PySide6.QtCore import QPoint, QPointF
from PySide6.QtWidgets import QApplication

from defaultPDK.layoutLayers import odLayer_drw, m1layer_pin, m1Layer_drw
from revedaEditor.common import layoutShapes as lshp
from revedaEditor.fileio.exportGDS import gdsExporter


@pytest.fixture(scope="module", autouse=True)
def init_qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


def _export(items, tmp_path: Path, unit=None, precision=None, dbu=1000):
    out = tmp_path / "out.gds"
    exporter = gdsExporter("top", items, out)
    if unit is not None:
        exporter.unit = unit
    if precision is not None:
        exporter.precision = precision
    exporter.dbu = dbu
    exporter.gdsExport()
    return gdstk.read_gds(str(out))


def _make_rect(x0=0, y0=0, x1=1000, y1=2000):
    return lshp.layoutRect(QPointF(x0, y0), QPointF(x1, y1), odLayer_drw)


def test_export_with_micron_user_unit_writes_true_physical_size(tmp_path: Path):
    """A 1000x2000 scene-unit rect at dbu=1000 is 1x2 um physically; with a
    1 um user unit the file must hold coordinates around (1, 2), not (1000,
    2000)."""
    library = _export([_make_rect()], tmp_path, unit=1e-6, precision=1e-9)
    cell = library["top"]
    (x0, y0), (x1, y1) = cell.bounding_box()
    # Bounding box in user units: 1 x 2 um.
    assert x1 - x0 == pytest.approx(1.0, abs=1e-6)
    assert y1 - y0 == pytest.approx(2.0, abs=1e-6)
    # Physical size in meters must be 1 x 2 um.
    assert (x1 - x0) * library.unit == pytest.approx(1e-6)
    assert (y1 - y0) * library.unit == pytest.approx(2e-6)


def test_export_default_nanometer_unit_keeps_integer_coordinates(tmp_path: Path):
    """With the default 1 nm user unit at dbu=1000 the scale factor is 1 and
    coordinates are written as-is (the historical behavior)."""
    library = _export([_make_rect()], tmp_path)
    cell = library["top"]
    (x0, y0), (x1, y1) = cell.bounding_box()
    assert x1 - x0 == pytest.approx(1000.0)
    assert y1 - y0 == pytest.approx(2000.0)
    # Still physically correct: 1000 user units of 1 nm each = 1 um.
    assert (x1 - x0) * library.unit == pytest.approx(1e-6)


def test_export_respects_nondefault_dbu(tmp_path: Path):
    """At dbu=2000 one scene unit is 0.5 nm; the same rect is half the size."""
    library = _export([_make_rect()], tmp_path, unit=1e-6, precision=1e-10,
                      dbu=2000)
    cell = library["top"]
    (x0, y0), (x1, y1) = cell.bounding_box()
    assert (x1 - x0) * library.unit == pytest.approx(0.5e-6)
    assert (y1 - y0) * library.unit == pytest.approx(1e-6)


def test_export_writes_pin_names_as_labels(tmp_path: Path):
    pin = lshp.layoutPin(
        QPoint(0, 0), QPoint(200, 400), "vdd", "Input", "Signal", m1layer_pin
    )
    library = _export([pin], tmp_path)
    cell = library["top"]
    pin_texts = [
        label for label in cell.labels
        if (label.layer, label.texttype) == (m1layer_pin.gdsLayer, m1layer_pin.datatype)
    ]
    assert len(pin_texts) == 1
    assert pin_texts[0].text == "vdd"
    # Label sits at the pin's middle.
    ox, oy = pin_texts[0].origin
    assert ox == pytest.approx(100.0)
    assert oy == pytest.approx(200.0)


def test_export_rects_do_not_emit_labels(tmp_path: Path):
    library = _export([_make_rect()], tmp_path)
    assert not library["top"].labels


def test_export_writes_instance_name_as_property_61(tmp_path: Path):
    instance = lshp.layoutInstance([])
    instance.libraryName = "lib"
    instance.cellName = "cell"
    instance.viewName = "layout"
    instance.instanceName = "XI7"
    instance.setPos(QPointF(100, 200))
    library = _export([instance], tmp_path)
    refs = library["top"].references
    assert len(refs) == 1
    assert (refs[0].get_gds_property(61) or "").rstrip("\x00 ") == "XI7"


def test_export_label_magnification_is_ten_scene_units_per_point(tmp_path: Path):
    label = lshp.layoutLabel(
        QPoint(0, 0), "txt", "Arial", "Regular", "12", "Center", "R0",
        m1Layer_drw,
    )
    library = _export([label], tmp_path)
    labels = library["top"].labels
    assert len(labels) == 1
    # 12 points * 10 scene units/point, default scale factor 1.
    assert labels[0].magnification == pytest.approx(120.0)


def test_export_label_magnification_scales_with_user_unit(tmp_path: Path):
    label = lshp.layoutLabel(
        QPoint(0, 0), "txt", "Arial", "Regular", "10", "Center", "R0",
        m1Layer_drw,
    )
    library = _export([label], tmp_path, unit=1e-6, precision=1e-9)
    labels = library["top"].labels
    # 100 scene units = 0.1 user units of 1 um each.
    assert labels[0].magnification == pytest.approx(0.1)


def test_export_scales_path_geometry(tmp_path: Path):
    from PySide6.QtCore import QLineF
    path = lshp.layoutPath(QLineF(0, 0, 1000, 0), m1Layer_drw, 100, 50, 50, 0)
    library = _export([path], tmp_path, unit=1e-6, precision=1e-9)
    cell = library["top"]
    (x0, y0), (x1, y1) = cell.bounding_box()
    # 1000 long plus 50 extensions at each end, 100 wide, in scene units.
    assert x1 - x0 == pytest.approx(1.1, abs=1e-6)
    assert y1 - y0 == pytest.approx(0.1, abs=1e-6)
