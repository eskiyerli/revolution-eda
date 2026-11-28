# SPDX-License-Identifier: MPL-2.0
#
# Revolution EDA
# Copyright (c) 2024-2026 Revolution Semiconductor

"""Schematic annotation shapes: persistence round-trip, interactive draw
flow, clipboard, style handling, and connectivity/netlisting exclusion."""

import json

import pytest
from PySide6.QtCore import QPoint
from PySide6.QtGui import QGuiApplication

import revedaEditor.common.net as snet
import revedaEditor.common.shapes as shp
import revedaEditor.fileio.schemaValidation as sv
from revedaEditor.tests.sceneTestUtils import makeSchematicScene


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


ANNOTATION_TYPES = (shp.schematicAnnotationLine, shp.schematicAnnotationRectangle,
                    shp.schematicAnnotationEllipse, shp.schematicAnnotationCircle,
                    shp.schematicAnnotationPolygon)


def _annotations(scene):
    return [item for item in scene.items() if isinstance(item, ANNOTATION_TYPES)]


def _populatedScene():
    scene = makeSchematicScene()
    # Keep Python refs: an unreferenced wrapper may be GC'd, removing the
    # item from the scene mid-test.
    shapes = [
        shp.schematicAnnotationLine(QPoint(0, 0), QPoint(100, 50), "dashed", 2),
        shp.schematicAnnotationRectangle(QPoint(10, 10), QPoint(110, 60), "solid", 3),
        shp.schematicAnnotationEllipse(QPoint(20, 20), QPoint(120, 70), "dashed", 1),
        shp.schematicAnnotationCircle(QPoint(200, 200), QPoint(250, 200), "solid", 4),
        shp.schematicAnnotationPolygon(
            [QPoint(0, 100), QPoint(50, 150), QPoint(100, 100)], "dashed", 2),
    ]
    for shape in shapes:
        scene.addItem(shape)
    scene._testShapes = shapes  # hold references for the test's lifetime
    return scene


# --------------------------------------------------------------------------
# persistence
# --------------------------------------------------------------------------

def test_annotation_records_roundtrip(qapp, tmp_path):
    scene = _populatedScene()
    file = tmp_path / "schematic.json"
    scene.saveSchematic(file)
    records = json.loads(file.read_text())
    byType = {r["type"]: r for r in records if r.get("type") in
              ("sal", "sar", "sae", "sac", "sap")}
    assert set(byType) == {"sal", "sar", "sae", "sac", "sap"}
    assert byType["sal"]["ls"] == "dashed" and byType["sal"]["lw"] == 2
    assert byType["sal"]["st"] == [0.0, 0.0]
    assert byType["sal"]["end"] == [100.0, 50.0]
    assert byType["sar"]["br"] == [10.0, 10.0, 110.0, 60.0]
    assert byType["sae"]["ls"] == "dashed"
    assert byType["sac"]["cen"] == [200.0, 200.0]
    assert byType["sac"]["r"] == 50.0
    assert len(byType["sap"]["ps"]) == 3

    scene2 = makeSchematicScene()
    scene2.editorWindow.configureGridSettings = lambda *a: None
    assert scene2.loadDesign(file)
    items = _annotations(scene2)
    assert len(items) == 5
    styles = {(type(item).__name__, item.lineStyle, item.lineWidth)
              for item in items}
    assert ("schematicAnnotationLine", "dashed", 2) in styles
    assert ("schematicAnnotationRectangle", "solid", 3) in styles
    assert ("schematicAnnotationEllipse", "dashed", 1) in styles
    assert ("schematicAnnotationCircle", "solid", 4) in styles
    assert ("schematicAnnotationPolygon", "dashed", 2) in styles
    line = next(item for item in items
                if isinstance(item, shp.schematicAnnotationLine))
    assert line.start == QPoint(0, 0)
    assert line.end == QPoint(100, 50)
    circle = next(item for item in items
                  if isinstance(item, shp.schematicAnnotationCircle))
    assert circle.centre == QPoint(200, 200)
    assert circle.radius == 50
    polygon = next(item for item in items
                   if isinstance(item, shp.schematicAnnotationPolygon))
    assert len(polygon.points) == 3


def test_annotation_records_schema_valid(qapp, tmp_path):
    scene = _populatedScene()
    file = tmp_path / "schematic.json"
    scene.saveSchematic(file)
    data = json.loads(file.read_text())
    sv.validate_design_data(data, "schematic")


def test_unknown_style_values_fall_back_to_defaults(qapp):
    scene = makeSchematicScene()
    factory_scene = scene
    import revedaEditor.fileio.loadJSON as lj
    factory = lj.schematicItems(factory_scene)
    item = factory.create({"type": "sal", "ls": "dotted", "lw": "x",
                           "st": [0, 0], "end": [10, 10]})
    assert item.lineStyle == "solid"
    assert item.lineWidth == 1


# --------------------------------------------------------------------------
# interactive draw flow
# --------------------------------------------------------------------------

def test_line_draw_commit_and_undo(qapp):
    scene = makeSchematicScene()
    scene.editModes.setMode("drawLine")
    scene._handleDrawAnnotationLine(QPoint(0, 0))
    assert scene._newAnnotationLine is not None
    scene._handleDrawAnnotationLine(QPoint(100, 50))
    assert scene._newAnnotationLine is None
    assert len(_annotations(scene)) == 1
    assert scene.undoStack.count() == 1
    scene.undoStack.undo()
    assert len(_annotations(scene)) == 0
    scene.undoStack.redo()
    assert len(_annotations(scene)) == 1


def test_degenerate_shapes_are_rejected(qapp):
    scene = makeSchematicScene()
    scene.editModes.setMode("drawRect")
    scene._handleDrawAnnotationRect(QPoint(10, 10))
    scene._handleDrawAnnotationRect(QPoint(10, 10))
    assert len(_annotations(scene)) == 0
    assert scene.undoStack.count() == 0

    scene.editModes.setMode("drawCircle")
    scene._handleDrawAnnotationCircle(QPoint(10, 10))
    scene._handleDrawAnnotationCircle(QPoint(10, 10))
    assert len(_annotations(scene)) == 0

    scene.editModes.setMode("drawLine")
    scene._handleDrawAnnotationLine(QPoint(10, 10))
    scene._handleDrawAnnotationLine(QPoint(10, 10))
    assert len(_annotations(scene)) == 0


def test_polygon_draw_finish_and_points(qapp):
    scene = makeSchematicScene()
    scene.editModes.setMode("drawPolygon")
    scene._handleDrawAnnotationPolygon(QPoint(0, 0))
    scene._handleDrawAnnotationPolygon(QPoint(100, 0))
    scene._handleDrawAnnotationPolygon(QPoint(50, 80))
    assert scene.finishAnnotationPolygon()
    assert scene._newAnnotationPolygon is None
    assert scene._polygonGuideLine is None
    polygons = [item for item in _annotations(scene)
                if isinstance(item, shp.schematicAnnotationPolygon)]
    assert len(polygons) == 1
    assert len(polygons[0].points) == 3


def test_polygon_needs_three_points(qapp):
    scene = makeSchematicScene()
    scene.editModes.setMode("drawPolygon")
    scene._handleDrawAnnotationPolygon(QPoint(0, 0))
    scene._handleDrawAnnotationPolygon(QPoint(100, 0))
    assert not scene.finishAnnotationPolygon()
    assert len(_annotations(scene)) == 0


def test_polygon_cancel_via_deselect(qapp):
    scene = makeSchematicScene()
    scene.editModes.setMode("drawPolygon")
    scene._handleDrawAnnotationPolygon(QPoint(0, 0))
    scene._handleDrawAnnotationPolygon(QPoint(100, 0))
    scene.deselectAll()
    assert scene._newAnnotationPolygon is None
    assert scene._polygonGuideLine is None
    assert len(_annotations(scene)) == 0


def test_drafts_not_saved(qapp, tmp_path):
    scene = makeSchematicScene()
    scene.editModes.setMode("drawLine")
    scene._handleDrawAnnotationLine(QPoint(0, 0))  # uncommitted draft
    file = tmp_path / "schematic.json"
    scene.saveSchematic(file)
    records = json.loads(file.read_text())
    assert not [r for r in records if r.get("type") == "sal"]


def test_style_options_feed_new_shapes(qapp):
    scene = makeSchematicScene()
    scene.annotationShapeOptions["line"] = {"lineStyle": "dashed", "lineWidth": 5}
    scene.editModes.setMode("drawLine")
    scene._handleDrawAnnotationLine(QPoint(0, 0))
    scene._handleDrawAnnotationLine(QPoint(100, 0))
    line = _annotations(scene)[0]
    assert line.lineStyle == "dashed"
    assert line.lineWidth == 5


# --------------------------------------------------------------------------
# clipboard
# --------------------------------------------------------------------------

def test_annotation_clipboard_roundtrip(qapp):
    scene = makeSchematicScene()
    line = shp.schematicAnnotationLine(QPoint(0, 0), QPoint(100, 50), "dashed", 2)
    scene.addItem(line)
    line.setSelected(True)
    assert scene.copySelectionToClipboard() == 1
    records = json.loads(QGuiApplication.clipboard().text())
    assert [r["type"] for r in records] == ["sal"]

    scene2 = makeSchematicScene()
    assert scene2.pasteClipboard(QPoint(300, 300)) == 1
    pasted = _annotations(scene2)
    assert len(pasted) == 1
    assert pasted[0].lineStyle == "dashed"
    assert pasted[0].lineWidth == 2


# --------------------------------------------------------------------------
# connectivity / netlisting exclusion
# --------------------------------------------------------------------------

def test_annotations_do_not_join_nets(qapp):
    scene = makeSchematicScene()
    netA = snet.schematicNet(QPoint(0, 0), QPoint(100, 0), 0)
    netA.name = "netA"
    scene.addItem(netA)
    netB = snet.schematicNet(QPoint(0, 50), QPoint(100, 50), 0)
    netB.name = "netB"
    scene.addItem(netB)
    # crossing shapes of every kind must not join the two nets
    shapes = [
        shp.schematicAnnotationLine(QPoint(50, -20), QPoint(50, 70)),
        shp.schematicAnnotationRectangle(QPoint(-10, -10), QPoint(110, 60)),
        shp.schematicAnnotationCircle(QPoint(50, 25), QPoint(90, 25)),
        shp.schematicAnnotationPolygon(
            [QPoint(0, 0), QPoint(100, 0), QPoint(100, 50)]),
    ]
    for shape in shapes:
        scene.addItem(shape)
    scene._testShapes = shapes  # keep wrappers alive for the test
    result = scene.rebuildConnectivity()
    nameA = result.segName[scene._connectivitySegIdByItem[netA]][0]
    nameB = result.segName[scene._connectivitySegIdByItem[netB]][0]
    assert nameA == "netA"
    assert nameB == "netB"
    for item in _annotations(scene):
        assert item not in scene._connectivitySegIdByItem
        assert item not in scene._connectivityPortIdByItem


def test_annotations_not_in_find_sets(qapp):
    scene = _populatedScene()
    assert not scene.findSceneNetsSet()
    assert not scene.findSceneSymbolSet()
    assert not scene.findSceneSchemPinsSet()


# --------------------------------------------------------------------------
# selection filter
# --------------------------------------------------------------------------

def test_select_shape_filter(qapp):
    scene = makeSchematicScene()
    line = shp.schematicAnnotationLine(QPoint(0, 0), QPoint(100, 50))
    scene.addItem(line)
    netItem = snet.schematicNet(QPoint(0, 100), QPoint(100, 100), 0)
    scene.addItem(netItem)
    scene.selectModes.setMode("selectShape")
    passed = scene._filterBySelectModes({line, netItem})
    assert passed == {line}
    scene.selectModes.setMode("selectAll")
    passed = scene._filterBySelectModes({line, netItem})
    assert passed == {line, netItem}


# --------------------------------------------------------------------------
# shape style behaviour
# --------------------------------------------------------------------------

def test_style_setters_validate_values(qapp):
    line = shp.schematicAnnotationLine(QPoint(0, 0), QPoint(10, 10))
    assert line.lineStyle == "solid"
    assert line.lineWidth == 1
    line.lineStyle = "dashed"
    assert line.lineStyle == "dashed"
    line.lineStyle = "bogus"
    assert line.lineStyle == "dashed"  # invalid values ignored
    line.lineWidth = 4
    assert line.lineWidth == 4
    line.lineWidth = 0
    assert line.lineWidth == 1  # zero clamps to minimum width


def test_annotation_pen_width_and_style(qapp):
    from PySide6.QtCore import Qt
    dashed = shp.schematicAnnotationLine(QPoint(0, 0), QPoint(10, 10), "dashed", 3)
    pen = dashed._annotationPen(False)
    assert pen.style() == Qt.DashLine
    assert pen.width() == 3
    solid = shp.schematicAnnotationLine(QPoint(0, 0), QPoint(10, 10), "solid", 1)
    pen = solid._annotationPen(False)
    assert pen.style() == Qt.SolidLine
    assert pen.width() == 1


# --------------------------------------------------------------------------
# stretching (S key, item-level machinery inherited from symbol shapes)
# --------------------------------------------------------------------------

def _makeView(scene):
    from PySide6.QtWidgets import QGraphicsView
    view = QGraphicsView(scene)
    view.resize(800, 600)
    view.show()
    view.centerOn(200, 100)
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    return view


def _armStretch(scene, item):
    item.setSelected(True)
    scene.editModes.setMode("stretchItem")
    scene.stretchSelectedItems()
    return item.stretch


def test_stretch_selected_items_arms_annotations(qapp):
    scene = makeSchematicScene()
    rect = shp.schematicAnnotationRectangle(QPoint(0, 0), QPoint(100, 50))
    scene.addItem(rect)
    rect.setSelected(True)
    scene.stretchSelectedItems()
    assert rect.stretch


def test_press_gate_only_when_armed(qapp):
    scene = makeSchematicScene()
    rect = shp.schematicAnnotationRectangle(QPoint(0, 0), QPoint(100, 50))
    scene.addItem(rect)
    assert not scene._pressOnArmedAnnotation(QPoint(50, 25))
    rect.stretch = True
    assert scene._pressOnArmedAnnotation(QPoint(50, 25))
    assert not scene._pressOnArmedAnnotation(QPoint(400, 400))


def test_polygon_capture_restore_geometry(qapp):
    poly = shp.schematicAnnotationPolygon(
        [QPoint(0, 0), QPoint(100, 0), QPoint(50, 80)])
    state = poly.captureGeometry()
    poly.points[1] = QPoint(120, 20)
    poly._updatePolygon()
    poly.restoreGeometry(state)
    assert poly.points[1] == QPoint(100, 0)


def test_rect_edge_stretch_end_to_end(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    scene = makeSchematicScene()
    view = _makeView(scene)
    try:
        rect = shp.schematicAnnotationRectangle(QPoint(0, 0), QPoint(100, 50))
        scene.addItem(rect)
        assert _armStretch(scene, rect)
        before = scene.undoStack.count()
        QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                         view.mapFromScene(100, 25))
        assert rect._stretchSide == "Right"
        target = view.mapFromScene(150, 25)
        QTest.mouseMove(view.viewport(), target)
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, target)
        assert rect.rect.width() == 150
        assert scene.undoStack.count() == before + 1
        assert not rect.stretch  # disarmed after the drag
        scene.undoStack.undo()
        assert rect.rect.width() == 100
    finally:
        view.close()


def test_line_end_stretch_end_to_end(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    scene = makeSchematicScene()
    view = _makeView(scene)
    try:
        line = shp.schematicAnnotationLine(QPoint(0, 0), QPoint(100, 0), "dashed", 2)
        scene.addItem(line)
        assert _armStretch(scene, line)
        before = scene.undoStack.count()
        QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                         view.mapFromScene(100, 0))
        assert line._stretchSide == "end"
        target = view.mapFromScene(170, 60)
        QTest.mouseMove(view.viewport(), target)
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, target)
        assert line.end == QPoint(170, 60)
        assert line.lineStyle == "dashed" and line.lineWidth == 2
        assert scene.undoStack.count() == before + 1
    finally:
        view.close()


def test_polygon_corner_stretch_end_to_end(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    scene = makeSchematicScene()
    view = _makeView(scene)
    try:
        poly = shp.schematicAnnotationPolygon(
            [QPoint(0, 0), QPoint(100, 0), QPoint(50, 80)])
        scene.addItem(poly)
        assert _armStretch(scene, poly)
        before = scene.undoStack.count()
        QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                         view.mapFromScene(100, 0))
        assert poly._selectedCornerIndex == 1
        target = view.mapFromScene(150, 40)
        QTest.mouseMove(view.viewport(), target)
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, target)
        assert poly.points[1] == QPoint(150, 40)
        assert scene.undoStack.count() == before + 1
        scene.undoStack.undo()
        assert poly.points[1] == QPoint(100, 0)
        scene.undoStack.redo()
        assert poly.points[1] == QPoint(150, 40)
    finally:
        view.close()


def test_circle_radius_stretch_end_to_end(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    scene = makeSchematicScene()
    view = _makeView(scene)
    try:
        circle = shp.schematicAnnotationCircle(QPoint(100, 100), QPoint(150, 100))
        scene.addItem(circle)
        assert _armStretch(scene, circle)
        before = scene.undoStack.count()
        QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                         view.mapFromScene(150, 100))
        assert circle._startStretch
        target = view.mapFromScene(180, 100)
        QTest.mouseMove(view.viewport(), target)
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier, target)
        assert circle.radius == 80
        assert scene.undoStack.count() == before + 1
    finally:
        view.close()


def test_armed_shape_press_does_not_start_wire_stretch(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    scene = makeSchematicScene()
    view = _makeView(scene)
    try:
        netItem = snet.schematicNet(QPoint(100, 0), QPoint(200, 0), 0)
        scene.addItem(netItem)
        line = shp.schematicAnnotationLine(QPoint(0, 0), QPoint(100, 0))
        scene.addItem(line)
        assert _armStretch(scene, line)
        # press on the shared endpoint: the shape wins, no wire stretch
        QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                         view.mapFromScene(100, 0))
        assert line._stretchSide == "end"
        assert scene._stretchNet is None
        assert scene._stretchBody is None
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                           view.mapFromScene(100, 0))
    finally:
        view.close()


def test_wire_stretch_unaffected_without_armed_shape(qapp):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    scene = makeSchematicScene()
    view = _makeView(scene)
    try:
        netItem = snet.schematicNet(QPoint(100, 0), QPoint(200, 0), 0)
        scene.addItem(netItem)
        scene.editModes.setMode("stretchItem")
        QTest.mousePress(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                         view.mapFromScene(200, 0))
        assert scene._stretchNet is not None or scene._stretchBody is not None
        scene._cancelStretch()
        QTest.mouseRelease(view.viewport(), Qt.LeftButton, Qt.NoModifier,
                           view.mapFromScene(200, 0))
    finally:
        view.close()


# --------------------------------------------------------------------------
# annotation notes (machine-readable text for downstream tools)
# --------------------------------------------------------------------------

def _notedScene():
    scene = makeSchematicScene()
    shapes = [
        shp.schematicAnnotationLine(QPoint(0, 0), QPoint(100, 50), "solid", 1,
                                    "line note"),
        shp.schematicAnnotationRectangle(QPoint(10, 10), QPoint(110, 60),
                                         "solid", 1, "rect note"),
        shp.schematicAnnotationEllipse(QPoint(20, 20), QPoint(120, 70),
                                       "solid", 1, "ellipse note"),
        shp.schematicAnnotationCircle(QPoint(200, 200), QPoint(250, 200),
                                      "solid", 1, "circle note"),
        shp.schematicAnnotationPolygon(
            [QPoint(0, 100), QPoint(50, 150), QPoint(100, 100)], "solid", 1,
            "polygon note"),
    ]
    for shape in shapes:
        scene.addItem(shape)
    scene._testShapes = shapes
    return scene


def test_annotation_notes_roundtrip(qapp, tmp_path):
    scene = _notedScene()
    file = tmp_path / "schematic.json"
    scene.saveSchematic(file)
    records = json.loads(file.read_text())
    byType = {r["type"]: r for r in records if r.get("type") in
              ("sal", "sar", "sae", "sac", "sap")}
    assert byType["sal"]["nt"] == "line note"
    assert byType["sar"]["nt"] == "rect note"
    assert byType["sae"]["nt"] == "ellipse note"
    assert byType["sac"]["nt"] == "circle note"
    assert byType["sap"]["nt"] == "polygon note"

    scene2 = makeSchematicScene()
    scene2.editorWindow.configureGridSettings = lambda *a: None
    assert scene2.loadDesign(file)
    items = _annotations(scene2)
    notes = {type(item).__name__: item.note for item in items}
    assert notes["schematicAnnotationLine"] == "line note"
    assert notes["schematicAnnotationRectangle"] == "rect note"
    assert notes["schematicAnnotationEllipse"] == "ellipse note"
    assert notes["schematicAnnotationCircle"] == "circle note"
    assert notes["schematicAnnotationPolygon"] == "polygon note"


def test_annotation_notes_schema_valid(qapp, tmp_path):
    scene = _notedScene()
    file = tmp_path / "schematic.json"
    scene.saveSchematic(file)
    records = json.loads(file.read_text())
    sv.validate_design_data(records, "schematic")


def test_annotation_empty_note_backward_compat(qapp, tmp_path):
    """Files written before the note field existed load with an empty note,
    and empty notes are omitted from the JSON (clean diffs)."""
    scene = _populatedScene()  # shapes without notes
    file = tmp_path / "schematic.json"
    scene.saveSchematic(file)
    records = json.loads(file.read_text())
    for record in records:
        if record.get("type") in ("sal", "sar", "sae", "sac", "sap"):
            assert "nt" not in record

    scene2 = makeSchematicScene()
    scene2.editorWindow.configureGridSettings = lambda *a: None
    assert scene2.loadDesign(file)
    for item in _annotations(scene2):
        assert item.note == ""


def test_annotation_note_multiline_roundtrip(qapp, tmp_path):
    scene = makeSchematicScene()
    note = "device: M1\naction: place near rim\npriority: high"
    shape = shp.schematicAnnotationRectangle(
        QPoint(0, 0), QPoint(100, 100), "solid", 1, note)
    scene.addItem(shape)
    scene._testShapes = [shape]
    file = tmp_path / "schematic.json"
    scene.saveSchematic(file)
    scene2 = makeSchematicScene()
    scene2.editorWindow.configureGridSettings = lambda *a: None
    assert scene2.loadDesign(file)
    loaded = _annotations(scene2)
    assert len(loaded) == 1
    assert loaded[0].note == note


def test_annotation_note_clipboard_roundtrip(qapp):
    scene = makeSchematicScene()
    shape = shp.schematicAnnotationRectangle(
        QPoint(0, 0), QPoint(100, 100), "dashed", 2, "clipboard note")
    scene.addItem(shape)
    shape.setSelected(True)
    assert scene.copySelectionToClipboard() == 1
    records = json.loads(QGuiApplication.clipboard().text())
    assert records[0]["nt"] == "clipboard note"

    scene2 = makeSchematicScene()
    assert scene2.pasteClipboard(QPoint(300, 300)) == 1
    pasted = _annotations(scene2)
    assert len(pasted) == 1
    assert pasted[0].note == "clipboard note"
    assert pasted[0].lineStyle == "dashed"
    assert pasted[0].lineWidth == 2


def test_annotation_note_mark_expands_bounding_rect(qapp):
    shape = shp.schematicAnnotationLine(QPoint(0, 0), QPoint(100, 0))
    baseRect = shape.boundingRect()
    shape.note = "note text"
    grownRect = shape.boundingRect()
    assert grownRect.width() >= baseRect.width() + 10
    assert grownRect.height() >= baseRect.height() + 12
    shape.note = ""
    assert shape.boundingRect() == baseRect


def test_annotation_note_setter(qapp):
    shape = shp.schematicAnnotationCircle(QPoint(0, 0), QPoint(50, 0),
                                          "solid", 1, "initial")
    assert shape.note == "initial"
    shape.note = "updated"
    assert shape.note == "updated"
    shape.note = None  # cleared defensively to empty string
    assert shape.note == ""
