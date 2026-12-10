# SPDX-License-Identifier: MPL-2.0
#
# Revolution EDA
# Copyright (c) 2024-2026 Revolution Semiconductor

"""Short-load protection: a file that cannot be fully reconstructed must
never be silently written back over the good copy on disk. Scenes count
records that fail to load (`droppedLoadRecords`) and flag a failed load
(`loadFailed`); `loadIncomplete` gates saving on close."""

import json
import logging

import pytest
from PySide6.QtCore import QPoint

from revedaEditor.tests.sceneTestUtils import (
    makeLayoutScene, makeSchematicScene)


def _netRecord():
    return {
        "type": "scn", "st": [0, 0], "end": [100, 0], "w": 0,
        "nam": "a", "ns": 0,
    }


def test_malformed_schematic_record_is_dropped_and_counted(qapp):
    scene = makeSchematicScene()
    scene.createSchematicItems([_netRecord(), {"type": "scn"}])
    assert scene.droppedLoadRecords == 1
    assert scene.loadIncomplete
    # The valid record still loads.
    assert len(scene.findSceneNetsSet()) == 1


def test_unknown_record_types_are_not_counted(qapp):
    """Marker and hypothetical future records are not data loss."""
    scene = makeSchematicScene()
    scene.createSchematicItems([
        _netRecord(),
        {"type": "mrk", "rule": "x", "rects": []},
        {"type": "futureRecordType"},
    ])
    assert scene.droppedLoadRecords == 0
    assert not scene.loadIncomplete


def test_clean_load_is_not_incomplete(qapp):
    scene = makeSchematicScene()
    scene.createSchematicItems([_netRecord()])
    assert scene.droppedLoadRecords == 0
    assert not scene.loadFailed
    assert not scene.loadIncomplete


def test_corrupt_schematic_file_sets_load_failed(qapp, tmp_path):
    file = tmp_path / "schematic.json"
    file.write_bytes(b"{not valid json")
    scene = makeSchematicScene()
    assert scene.loadDesign(file) is False
    assert scene.loadFailed
    assert scene.loadIncomplete


def test_schematic_load_resets_protection_flags(qapp, tmp_path):
    """A successful reload clears state from an earlier failed load."""
    file = tmp_path / "schematic.json"
    file.write_bytes(b"{not valid json")
    scene = makeSchematicScene()
    scene.loadDesign(file)
    assert scene.loadIncomplete
    # Overwrite with an empty-but-valid schematic: header, grid settings.
    from revedaEditor.fileio import schemaValidation as sv
    file.write_text(json.dumps([sv.make_view_header("schematic"), {}]))
    scene.editorWindow.configureGridSettings = lambda *a: None
    scene.loadDesign(file)
    assert not scene.loadFailed
    assert scene.droppedLoadRecords == 0


def test_draft_symbol_survives_missing_bounding_box(qapp):
    """A sys record without the cached `br` box still yields a draft
    placeholder instead of raising and dropping the instance."""
    scene = makeSchematicScene()
    sysRecord = {
        "type": "sys", "lib": "noSuchLib", "cell": "noSuchCell",
        "view": "symbol", "ic": 1, "nam": "I1", "ld": {}, "loc": [0, 0],
    }
    scene.createSchematicItems([sysRecord])
    assert scene.droppedLoadRecords == 0
    instances = [item for item in scene.items()
                 if item.__class__.__name__ == "schematicSymbol"]
    assert len(instances) == 1
    assert instances[0].draft


def test_malformed_layout_record_is_dropped_and_counted(qapp):
    scene = makeLayoutScene()
    # Unknown layer name: passes schema shape but fails construction.
    scene.createLayoutItems([
        {"type": "Rect", "tl": [0, 0], "br": [10, 10], "ln": "no_such_layer"},
    ])
    assert scene.droppedLoadRecords == 1
    assert scene.loadIncomplete


def test_corrupt_layout_file_sets_load_failed(qapp, tmp_path):
    file = tmp_path / "layout.json"
    file.write_bytes(b"{not valid json")
    scene = makeLayoutScene()
    assert scene.loadDesign(file) is False
    assert scene.loadFailed
    assert scene.loadIncomplete
