"""``connectivity.pinGeometry.pin_point`` vs the live ``symbolPin``
(offscreen Qt) and real symbol records."""
import json
import pathlib

import pytest

from revedaEditor.connectivity import pinGeometry

PDK_PR = pathlib.Path(
    "/var/home/eskiyerli/onedrive_reveda/Projects/design_software/"
    "pdks/ihp_pdk/sg13g2_pr")


@pytest.fixture()
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def test_pin_point_matches_live_symbol_pin(qapp):
    """Grid check: ``mapToScene(start)`` of a real symbolPin equals
    ``pin_point`` for every ang/fl/loc/st combination."""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QGraphicsScene
    from revedaEditor.common import shapes as shp

    scene = QGraphicsScene()
    for ang in (0, 45, 90, 135, 180, 270):
        for fl in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
            for st in ((10, 20), (-40, 5), (80, -120)):
                for loc in ((0, 0), (40, -20), (130, -70)):
                    pin = shp.symbolPin(
                        QPoint(*st), "P", "Input", "Signal")
                    pin.setPos(QPoint(*loc))
                    pin.angle = ang
                    pin.flipTuple = fl
                    scene.addItem(pin)
                    sp = pin.mapToScene(pin.start)
                    mx, my = pinGeometry.pin_point(st, loc, ang, fl)
                    assert (sp.x(), sp.y()) == pytest.approx((mx, my)), \
                        (ang, fl, st, loc)
                    scene.removeItem(pin)


def _pin_map(symbol_json):
    records = json.loads(
        pathlib.Path(symbol_json).read_text(encoding="utf-8"))
    return {r["nam"]: pinGeometry.pin_point(
                r.get("st"), r.get("loc"), r.get("ang", 0),
                r.get("fl", (1, 1)))
            for r in records if isinstance(r, dict)
            and r.get("type") == "pin"}


@pytest.mark.skipif(not (PDK_PR / "sg13_lv_rf_nmos"
                         / "symbol.json").is_file(),
                    reason="IHP PDK symbol not on disk")
def test_rf_nmos_pins_do_not_collapse():
    """The flipped rf_nmos pin records must keep D and S distinct —
    the old loc+st math made both land on (80,120)."""
    pins = _pin_map(PDK_PR / "sg13_lv_rf_nmos" / "symbol.json")
    assert pins["D"] == pytest.approx((80.0, -120.0))
    assert pins["S"] == pytest.approx((80.0, 120.0))
    assert pins["D"] != pins["S"]


@pytest.mark.skipif(not (PDK_PR / "sg13_lv_nmos"
                         / "symbol.json").is_file(),
                    reason="IHP PDK symbol not on disk")
def test_lv_nmos_plain_pins_unchanged():
    """Symbols with ang=0 fl=(1,1) keep the old loc+st positions."""
    pins = _pin_map(PDK_PR / "sg13_lv_nmos" / "symbol.json")
    assert pins["D"] == pytest.approx((80.0, -120.0))
    assert pins["S"] == pytest.approx((80.0, 120.0))
    assert pins["G"] == pytest.approx((-80.0, 0.0))
    assert pins["B"] == pytest.approx((80.0, 0.0), abs=1.5)
